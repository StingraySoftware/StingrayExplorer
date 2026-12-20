"""
Spectrum service for spectral analysis operations.

Handles power spectrum, cross spectrum, and dynamical power spectrum operations.
"""

from typing import Any, Dict, Optional
from contextlib import ExitStack
from copy import deepcopy
from uuid import uuid4

import numpy as np
import stingray
from stingray import (
    AveragedPowerspectrum,
    DynamicalPowerspectrum,
    Powerspectrum,
)
from stingray import stats as stingray_stats
from stingray.fourier import (
    integrate_power_in_frequency_range,
    poisson_level,
    unnormalize_periodograms,
)

from models.event_selection import EventSelection

from .base_service import BaseService
from .event_selection import EventSelectionError, band_overlap_warning
from .scientific_compatibility import (
    align_dynamical_windows,
    compatible_event_lightcurve,
    compatible_modulation_upper_limit,
    fft_segment_note,
    stored_gti,
)
from .analysis_helpers import (
    analysis_event_copy,
    averaged_event_cross_spectrum,
    collect_warnings,
    common_gtis,
    event_gtis,
    overlap_error as _overlap_error,
    pair_binning_error,
    single_event_cross_spectrum,
    segment_size_error as _segment_size_error,
)
from .spectrum_products import (
    _decimal,
    _public_lineage,
    attach_spectrum_identity,
    input_snapshot,
    spectrum_identity,
    spectrum_projection,
)
from .spectrum_binning import (
    frequency_bin_widths, propagate_cross_errors, rebin_history, rebin_linear_spectrum,
    repair_legacy_power_errors, require_spectrum_measurements,
)
from .display_projection import dynamical_projection
from .utility_helpers import MAX_GTI_ROWS, validate_derived_name


_POWER_GAPS = (
    "A single power spectrum requires continuous exposure. Select one interval, "
    "use averaged power or choose the GTI periodogram on a stored light curve."
)


def _full_power_interval(curve):
    """Check a complete regular grid in chunks without an index per sample."""
    from .curve_exposure import exact_bin_grid

    if any(
        getattr(curve, key, None) is not None
        for key in ("exposure_accepted", "frac_exp", "input_frac_exp")
    ):
        return None
    time, counts = np.asarray(curve.time), np.asarray(curve.counts)
    if (
        time.ndim != 1
        or len(time) < 3
        or time.dtype.kind != "f"
        or counts.shape != time.shape
        or counts.dtype.kind not in "iuf"
        or np.ndim(curve.dt)
        or not np.isfinite(curve.dt)
        or curve.dt <= 0
    ):
        return None
    dt = np.longdouble(curve.dt)
    origin = np.longdouble(time[0])
    start, stop = origin - dt / 2, np.longdouble(time[-1]) + dt / 2
    if not np.isfinite([start, stop]).all() or start >= stop:
        return None
    scale = max(abs(origin), abs(time[-1]), 1)
    # Native RXTE clocks can be exactly resolved even when four times the
    # absolute timestamp roundoff would exceed a quarter of one sample.
    tolerance = 0 if exact_bin_grid(time, dt) else min(
        dt / 8, 4 * max(np.finfo(time.dtype).eps, np.finfo(float).eps) * scale
    )
    if stored_gti(curve) is not None:
        gti = event_gtis(curve)
        if (
            len(gti) != 1
            or gti[0, 0] > start + tolerance
            or gti[0, 1] < stop - tolerance
        ):
            return None
        start, stop = max(start, gti[0, 0]), min(stop, gti[0, 1])
    for lo in range(0, len(time), 65_536):
        hi = min(len(time), lo + 65_536)
        offsets = time[lo:hi].astype(np.longdouble) - origin
        expected = np.arange(lo, hi, dtype=np.longdouble) * dt
        if (
            not np.all(np.abs(offsets - expected) <= tolerance)
            or not np.isfinite(counts[lo:hi]).all()
        ):
            return None
    return np.array([[start, stop]])


def _power_grid(curve, warnings, *, averaged):
    """Constrain the detached FFT input to complete, accepted sampling runs."""
    from .curve_exposure import require_curve_samples, scaled_fractions
    from .curve_transforms import observed_runs

    if any(
        np.ma.isMaskedArray(getattr(curve, key, None))
        for key in ("time", "counts", "frac_exp", "input_frac_exp", "exposure_accepted")
    ):
        raise ValueError("Resolve masked samples before computing power")
    require_curve_samples(curve, errors=curve.err_dist == "gauss")
    full_interval = _full_power_interval(curve)
    if full_interval is not None:
        curve.gti = full_interval
        return curve
    indices, edges = observed_runs(curve)
    if not averaged and len(edges) != 2:
        raise ValueError(_POWER_GAPS)
    if len(edges) - 1 > MAX_GTI_ROWS:
        raise ValueError(
            "Too many separate Fourier windows. Select a shorter interval."
        )
    if len(indices) < 3:
        raise ValueError("Power spectra require at least three complete bins")
    fractions = getattr(curve, "frac_exp", None)
    if fractions is not None and (
        np.shape(fractions) != curve.time.shape
        or np.any(np.asarray(fractions)[indices] != 1)
    ):
        raise ValueError(
            "Use Correct exposure before computing power from partially exposed bins"
        )
    applied = scaled_fractions(curve, indices)
    if applied is not None and np.any(applied != 1):
        if curve.err_dist == "poisson":
            raise ValueError(
                "Use Correct exposure to propagate errors for exposure-scaled counts before computing power"
            )
        warnings.append("Exposure-scaled bins use their propagated measurement errors.")

    # Powerspectrum(lc) reads every count even with an explicit GTI. The
    # averaged estimator instead uses GTIs to restart its segment grid.
    half = np.longdouble(curve.dt) / 2
    times = np.asarray(curve.time, dtype=np.longdouble)
    intervals = np.column_stack(
        (
            times[indices[edges[:-1]]] - half,
            times[indices[edges[1:] - 1]] + half,
        )
    )
    dropped = len(times) - len(indices)
    if dropped:
        warnings.append(
            f"Excluded {dropped} bins outside complete GTIs or rejected by exposure checks."
        )
        if not averaged:
            curve = curve.apply_mask(slice(indices[0], indices[-1] + 1), inplace=False)
            curve.tstart = intervals[0, 0]
            curve.tseg = intervals[0, 1] - intervals[0, 0]
    curve.gti = intervals
    return curve


def _power_to_lists(power) -> tuple:
    """Split a (possibly complex) power array into JSON-safe magnitude and phase lists.

    Returns (power_list, phase_list_or_None). Non-finite values become None so
    strict JSON (and JS JSON.parse) never sees NaN/Infinity.
    """
    arr = np.asarray(power)
    if np.iscomplexobj(arr):
        mag = np.abs(arr)
        phase = np.angle(arr)
        return _finite_list(mag), _finite_list(phase)
    return _finite_list(arr), None


def _finite_list(arr) -> list:
    """Convert a float array to a list, replacing non-finite values with None."""
    values = np.asarray(arr, dtype=float)
    if np.isfinite(values).all():
        return values.tolist()
    return [float(v) if np.isfinite(v) else None for v in values]


def _finite_scalar(value):
    value = float(np.real(value))
    return value if np.isfinite(value) else None


POWER_NORMS = ("leahy", "frac", "abs", "none")

WHITE_NOISE_ASSUMPTION = (
    "Ideal Poisson noise with no dead time or background (Leahy 2, frac "
    "2/rate, abs 2 x rate). Dead time lowers the real level; measure it above "
    "the highest signal frequency and enter it as a custom level if needed."
)


def _white_noise_subtracted(identity) -> bool:
    """Whether any step in a spectrum's lineage removed its white noise."""
    provenance = identity.get("provenance") or {}
    while provenance:
        if provenance.get("operation") == "subtract_white_noise":
            return True
        provenance = provenance.get("parent_provenance") or {}
    return False


class SpectrumService(BaseService):
    """
    Service for spectral analysis operations.

    Handles power spectrum, cross spectrum, and dynamical power spectrum.
    """

    def _source(self, name, selection=None, expected_dataset_id=None):
        captured = (
            self.state.copy_event_data_with_identity(name, selection)
            if expected_dataset_id is None
            else self.state.copy_event_data_with_identity(
                name, selection, expected_dataset_id=expected_dataset_id
            )
        )
        if captured is None:
            raise ValueError(f"EventList '{name}' not found")
        event_list, dataset_id = captured
        snapshot = input_snapshot(name, event_list, dataset_id)
        return event_list, snapshot

    def _lightcurve_source(self, name, dt, selection, expected_lightcurve_id=None):
        """A stored light curve as a spectral source, with its own lineage."""
        if selection is not None and not selection.is_empty():
            raise EventSelectionError(
                "Photon selections apply to event lists; a light curve has no "
                "photons to select. Remove the selection or choose an event list."
            )
        captured = self.state.copy_lightcurve_data_with_identity(
            name, expected_result_id=expected_lightcurve_id
        )
        if captured is None:
            raise ValueError(f"Light curve '{name}' not found")
        lightcurve, result_id = captured
        if dt is not None and not np.isclose(dt, lightcurve.dt, rtol=1e-9, atol=0):
            raise ValueError(
                f"Light curve '{name}' has {lightcurve.dt} s bins; leave dt empty "
                "to use them, or rebin the light curve first"
            )
        identity = getattr(lightcurve, "result_identity", None) or {}
        times = np.asarray(lightcurve.time)
        source = {
            "name": name,
            "kind": "lightcurve",
            "result_id": result_id,
            "dt": float(lightcurve.dt),
            "n_bins": int(times.size),
            "time_range": [_decimal(np.min(times)), _decimal(np.max(times))],
            "mjdref": _decimal(getattr(lightcurve, "mjdref", None)),
            "lineage": _public_lineage(
                {
                    key: identity.get(key)
                    for key in ("operation", "inputs", "parameters", "warnings")
                }
            ),
        }
        return lightcurve, source

    def _complete(
        self, spectrum, name, operation, inputs, parameters, warnings, *, parent=None, pinned=False
    ):
        """Freeze inputs/settings, validate the projection, then publish atomically."""
        if parent is not None:
            # A derived normalization/binning does not remove the scientific
            # caveats of its source. Keep the response sink and frozen record
            # in agreement without modifying the parent's warning list.
            warnings[:] = list(
                dict.fromkeys([*parent[0].get("warnings", []), *warnings])
            )
        if name is not None:
            problem = validate_derived_name(name)
            if problem:
                raise ValueError(problem)
        parameters = deepcopy(parameters)
        if getattr(spectrum, "dyn_ps", None) is not None:
            # A bounded display is insufficient to recover the full product.
            # Keep unnamed dynamical spectra addressable for projects/export.
            if name is None:
                name = f"dynamical-{uuid4()}"
            parameters["effective_output_name"] = name
        if "dt" in parameters:
            parameters["requested_dt"] = parameters["dt"]
        actual_dt = (
            getattr(spectrum, "sample_time", None)
            if hasattr(spectrum, "dyn_ps")
            else getattr(spectrum, "dt", None)
        )
        if actual_dt is not None:
            parameters["dt"] = float(actual_dt)
        if "segment_size" in parameters:
            parameters["requested_segment_size"] = parameters["segment_size"]
        actual_segment = getattr(spectrum, "segment_size", None)
        if actual_segment is not None:
            parameters["segment_size"] = float(actual_segment)
            if operation in ("averaged_power_spectrum", "averaged_cross_spectrum"):
                note = fft_segment_note(
                    parameters["segment_size"], parameters["requested_segment_size"], parameters["dt"]
                )
                if note and note not in warnings:
                    warnings.append(note)
        parameters["norm"] = getattr(spectrum, "norm", parameters.get("norm"))
        averaging = getattr(spectrum, "m", None)
        if (
            operation.startswith("averaged_")
            and averaging is not None
            and np.ndim(averaging) == 0
        ):
            parameters["n_segments"] = int(averaging)
        elif parent is not None:
            original = parent[0]["provenance"].get("original_parameters", {})
            if "n_segments" in original:
                parameters["n_segments"] = original["n_segments"]
        if getattr(spectrum, "gti", None) is not None:
            parameters["analysis_gti"] = (
                np.asarray(spectrum.gti, dtype=np.longdouble).astype(str).tolist()
            )
        curves = bool(inputs) and all(item.get("kind") == "lightcurve" for item in inputs)
        input_kind = "event_lists"
        if curves:
            input_kind = "lightcurve" if len(inputs) == 1 else "lightcurve_pair"
            if parameters.get("observation_averaging") or (
                parent and parent[0]["provenance"].get("input_source", {}).get("kind") == "lightcurve_collection"
            ):
                input_kind = "lightcurve_collection"
        identity = attach_spectrum_identity(
            spectrum,
            operation=operation,
            backend_session_id=self.state.session_id,
            inputs=inputs,
            input_kind=input_kind,
            parameters=parameters,
            warnings=warnings,
            parent=parent,
        )
        if getattr(spectrum, "dyn_ps", None) is not None:
            data = {
                **dynamical_projection(spectrum),
                "metadata": {"units": {"freq": "Hz", "time": "s"}},
                **identity,
            }
        else:
            data = spectrum_projection(spectrum)
        data["name"] = name
        data["norm"] = getattr(spectrum, "norm", None)
        data["white_noise_subtracted"] = _white_noise_subtracted(identity)
        for field in ("dt", "segment_size", "requested_segment_size"):
            if field in parameters:
                data[field] = parameters[field]
        if "n_segments" in parameters:
            data["n_segments"] = parameters["n_segments"]
        if averaging is not None:
            data["n_averaged"] = np.asarray(averaging).tolist()
        with ExitStack() as guards:
            # A derived product pins only its immediate parent. Unpinned
            # single-source requests retain their original snapshot semantics.
            if parent is not None and pinned:
                guards.enter_context(
                    self.state.guard_spectrum_source(parent[1], parent[0]["result_id"])
                )
            elif pinned or operation in ("cross_spectrum", "averaged_cross_spectrum"):
                for source in inputs:
                    if curves:
                        guards.enter_context(
                            self.state.guard_lightcurve_source(source["name"], source["result_id"])
                        )
                    else:
                        guards.enter_context(
                            self.state.guard_event_source(source["name"], source["dataset_id"])
                        )
            if name is not None and not self.state.add_spectrum_data_if_absent(
                name, spectrum
            ):
                raise ValueError(
                    f"Spectrum '{name}' already exists; choose a unique output name"
                )
        return data

    def create_power_spectrum(
        self,
        event_list_name: Optional[str] = None,
        dt: Optional[float] = None,
        norm: str = "leahy",
        output_name: Optional[str] = None,
        selection: Optional[EventSelection] = None,
        lightcurve_name: Optional[str] = None,
        expected_lightcurve_id: Optional[str] = None,
        expected_dataset_id: Optional[str] = None,
    ) -> Dict[str, Any]:
        """
        Create a power spectrum from an EventList.

        Args:
            event_list_name: Name of the EventList in state
            dt: Time binning in seconds
            norm: Normalization type ("leahy", "frac", "abs", "none")
            output_name: Optional name to save the spectrum

        Returns:
            Result dictionary with power spectrum data
        """
        try:
            if (event_list_name is None) == (lightcurve_name is None):
                raise ValueError(
                    "Choose exactly one source: an event list or a light curve"
                )
            if lightcurve_name is not None:
                if expected_dataset_id is not None:
                    raise ValueError("An expected dataset identity requires an event list")
                lc, source = self._lightcurve_source(
                    lightcurve_name, dt, selection, expected_lightcurve_id
                )
            else:
                if not self.state.has_event_data(event_list_name):
                    return self.create_result(
                        success=False,
                        data=None,
                        message=f"EventList '{event_list_name}' not found",
                        error=None,
                    )
                event_list, source = self._source(
                    event_list_name, selection, expected_dataset_id
                )
                lc = None
            warnings = (
                list(source["lineage"].get("warnings") or []) if lc is not None else []
            )
            with collect_warnings(warnings):
                if lc is None:
                    if len(event_gtis(event_list)) != 1:
                        raise ValueError(_POWER_GAPS)
                    lc = compatible_event_lightcurve(event_list, dt)
                lc = _power_grid(lc, warnings, averaged=False)
                ps = Powerspectrum(lc, norm=norm)
            ps_data = self._complete(
                ps,
                output_name,
                "power_spectrum",
                [source],
                {"dt": dt, "norm": norm, "output_name": output_name},
                warnings,
                pinned=expected_dataset_id is not None or expected_lightcurve_id is not None,
            )
            ps_data["freq_range"] = [float(ps.freq[0]), float(ps.freq[-1])]

            return self.create_result(
                success=True,
                data=ps_data,
                message=f"Power spectrum created (dt={ps.dt}s, norm={norm})",
                warnings=warnings,
            )

        except Exception as e:
            return self.handle_error(
                e,
                "Creating power spectrum",
                event_list=event_list_name,
                dt=dt,
                norm=norm,
            )

    def create_averaged_power_spectrum(
        self,
        event_list_name: Optional[str] = None,
        dt: Optional[float] = None,
        segment_size: Optional[float] = None,
        norm: str = "leahy",
        output_name: Optional[str] = None,
        selection: Optional[EventSelection] = None,
        lightcurve_name: Optional[str] = None,
        expected_lightcurve_id: Optional[str] = None,
        expected_dataset_id: Optional[str] = None,
        stream_segments: bool = False,
    ) -> Dict[str, Any]:
        """
        Create an averaged power spectrum from an EventList.

        Args:
            event_list_name: Name of the EventList in state
            dt: Time binning in seconds
            segment_size: Segment size in seconds for averaging
            norm: Normalization type
            output_name: Optional name to save the spectrum

        Returns:
            Result dictionary with averaged power spectrum data
        """
        try:
            if (event_list_name is None) == (lightcurve_name is None):
                raise ValueError(
                    "Choose exactly one source: an event list or a light curve"
                )
            if stream_segments and lightcurve_name is not None:
                raise ValueError("Segment streaming requires an event list")
            if lightcurve_name is not None:
                if expected_dataset_id is not None:
                    raise ValueError("An expected dataset identity requires an event list")
                lc, source = self._lightcurve_source(
                    lightcurve_name, dt, selection, expected_lightcurve_id
                )
                effective_dt = float(lc.dt)
            else:
                if not self.state.has_event_data(event_list_name):
                    return self.create_result(
                        success=False,
                        data=None,
                        message=f"EventList '{event_list_name}' not found",
                        error=None,
                    )
                lc = None
                effective_dt = dt

            seg_error = _segment_size_error(segment_size, effective_dt)
            if seg_error:
                return self.create_result(
                    success=False, data=None, message=seg_error, error=None
                )

            if lc is None:
                event_list, source = self._source(
                    event_list_name, selection, expected_dataset_id
                )
            warnings = (
                list(source["lineage"].get("warnings") or []) if lc is not None else []
            )
            with collect_warnings(warnings):
                if stream_segments:
                    from .streamed_spectrum import streamed_event_power

                    ps = streamed_event_power(event_list, dt, segment_size, norm)
                else:
                    if lc is None:
                        lc = compatible_event_lightcurve(event_list, dt)
                    else:
                        lc = _power_grid(lc, warnings, averaged=True)
                    ps = AveragedPowerspectrum.from_lightcurve(lc, segment_size, norm=norm)
            ps_data = self._complete(
                ps,
                output_name,
                "averaged_power_spectrum",
                [source],
                {
                    "dt": dt,
                    "segment_size": segment_size,
                    "norm": norm,
                    "output_name": output_name,
                    **({"stream_segments": True} if stream_segments else {}),
                },
                warnings,
                pinned=expected_dataset_id is not None or expected_lightcurve_id is not None,
            )

            return self.create_result(
                success=True,
                data=ps_data,
                message=f"Averaged power spectrum created (segment={ps_data['segment_size']}s)",
                warnings=warnings,
            )

        except Exception as e:
            return self.handle_error(
                e,
                "Creating averaged power spectrum",
                event_list=event_list_name,
                dt=dt,
                segment_size=segment_size,
                norm=norm,
            )

    def create_cross_spectrum(
        self,
        event_list_1_name: str,
        event_list_2_name: str,
        dt: float,
        norm: str = "leahy",
        output_name: Optional[str] = None,
        selection_1: Optional[EventSelection] = None,
        selection_2: Optional[EventSelection] = None,
        expected_dataset_ids: Optional[tuple[str, str]] = None,
    ) -> Dict[str, Any]:
        """
        Create a cross spectrum from two EventLists.

        Args:
            event_list_1_name: Name of first EventList
            event_list_2_name: Name of second EventList
            dt: Time binning in seconds
            norm: Normalization type
            output_name: Optional name to save the spectrum

        Returns:
            Result dictionary with cross spectrum data
        """
        try:
            if not self.state.has_event_data(event_list_1_name):
                return self.create_result(
                    success=False,
                    data=None,
                    message=f"EventList '{event_list_1_name}' not found",
                    error=None,
                )

            if not self.state.has_event_data(event_list_2_name):
                return self.create_result(
                    success=False,
                    data=None,
                    message=f"EventList '{event_list_2_name}' not found",
                    error=None,
                )

            first_id, second_id = expected_dataset_ids or (None, None)
            event_list_1, source_1 = self._source(event_list_1_name, selection_1, first_id)
            event_list_2, source_2 = self._source(event_list_2_name, selection_2, second_id)

            overlap_error = _overlap_error(event_list_1, event_list_2)
            if overlap_error:
                return self.create_result(
                    success=False, data=None, message=overlap_error, error=None
                )
            binning_error = pair_binning_error(event_list_1, event_list_2, dt)
            if binning_error:
                return self.create_result(
                    success=False, data=None, message=binning_error, error=None
                )

            warnings = []
            band_warning = band_overlap_warning(
                self.state.get_event_data(event_list_1_name),
                event_list_1_name,
                selection_1,
                event_list_2_name,
                selection_2,
            )
            if band_warning:
                warnings.append(band_warning)
            with collect_warnings(warnings):
                cs = single_event_cross_spectrum(
                    analysis_event_copy(event_list_1),
                    analysis_event_copy(event_list_2),
                    dt=dt,
                    norm=norm,
                    gti=common_gtis(event_list_1, event_list_2),
                    warnings=warnings,
                )
            cs_data = self._complete(
                cs,
                output_name,
                "cross_spectrum",
                [source_1, source_2],
                {"dt": dt, "norm": norm, "output_name": output_name},
                warnings,
            )

            return self.create_result(
                success=True,
                data=cs_data,
                message=f"Cross spectrum created (dt={dt}s)",
                warnings=warnings,
            )

        except Exception as e:
            return self.handle_error(
                e,
                "Creating cross spectrum",
                event_list_1=event_list_1_name,
                event_list_2=event_list_2_name,
                dt=dt,
                norm=norm,
            )

    def create_averaged_cross_spectrum(
        self,
        event_list_1_name: str,
        event_list_2_name: str,
        dt: float,
        segment_size: float,
        norm: str = "leahy",
        output_name: Optional[str] = None,
        selection_1: Optional[EventSelection] = None,
        selection_2: Optional[EventSelection] = None,
        expected_dataset_ids: Optional[tuple[str, str]] = None,
    ) -> Dict[str, Any]:
        """
        Create an averaged cross spectrum from two EventLists.

        Args:
            event_list_1_name: Name of first EventList
            event_list_2_name: Name of second EventList
            dt: Time binning in seconds
            segment_size: Segment size in seconds
            norm: Normalization type
            output_name: Optional name to save the spectrum

        Returns:
            Result dictionary with averaged cross spectrum data
        """
        try:
            if not self.state.has_event_data(event_list_1_name):
                return self.create_result(
                    success=False,
                    data=None,
                    message=f"EventList '{event_list_1_name}' not found",
                    error=None,
                )

            if not self.state.has_event_data(event_list_2_name):
                return self.create_result(
                    success=False,
                    data=None,
                    message=f"EventList '{event_list_2_name}' not found",
                    error=None,
                )

            seg_error = _segment_size_error(segment_size, dt)
            if seg_error:
                return self.create_result(
                    success=False, data=None, message=seg_error, error=None
                )

            first_id, second_id = expected_dataset_ids or (None, None)
            event_list_1, source_1 = self._source(event_list_1_name, selection_1, first_id)
            event_list_2, source_2 = self._source(event_list_2_name, selection_2, second_id)

            overlap_error = _overlap_error(
                event_list_1, event_list_2, segment_size=segment_size
            )
            if overlap_error:
                return self.create_result(
                    success=False, data=None, message=overlap_error, error=None
                )
            binning_error = pair_binning_error(event_list_1, event_list_2, dt)
            if binning_error:
                return self.create_result(
                    success=False, data=None, message=binning_error, error=None
                )

            # Bin both event lists on the common exposure grid. Converting them
            # separately to light curves anchors their grids at different GTI
            # starts and can manufacture a phase/lag for identical photons.
            warnings = []
            band_warning = band_overlap_warning(
                self.state.get_event_data(event_list_1_name),
                event_list_1_name,
                selection_1,
                event_list_2_name,
                selection_2,
            )
            if band_warning:
                warnings.append(band_warning)
            with collect_warnings(warnings):
                clock_parameters = {}
                cs, fft_origin = averaged_event_cross_spectrum(
                    clock_parameters=clock_parameters,
                    first=analysis_event_copy(event_list_1),
                    second=analysis_event_copy(event_list_2),
                    dt=dt,
                    segment_size=segment_size,
                    norm=norm,
                    gti=common_gtis(event_list_1, event_list_2),
                )
            cs_data = self._complete(
                cs,
                output_name,
                "averaged_cross_spectrum",
                [source_1, source_2],
                {
                    "dt": dt,
                    "fft_origin_s": fft_origin,
                    **clock_parameters,
                    "segment_size": segment_size,
                    "norm": norm,
                    "output_name": output_name,
                },
                warnings,
            )

            return self.create_result(
                success=True,
                data=cs_data,
                message=f"Averaged cross spectrum created (segment={cs_data['segment_size']}s)",
                warnings=warnings,
            )

        except Exception as e:
            return self.handle_error(
                e,
                "Creating averaged cross spectrum",
                event_list_1=event_list_1_name,
                event_list_2=event_list_2_name,
                dt=dt,
                segment_size=segment_size,
                norm=norm,
            )

    def submit_spectrum_job(self, job_manager, operation, params):
        """Bind the submitted sources before entering the shared worker queue."""
        labels = {
            "power_spectrum": "Power spectrum",
            "averaged_power_spectrum": "Averaged power spectrum",
            "cross_spectrum": "Cross spectrum",
            "averaged_cross_spectrum": "Averaged cross spectrum",
        }
        try:
            label = labels[operation]
            name = params.get("output_name")
            state = self.state
            session = state.session_id
            if name is not None:
                problem = validate_derived_name(name)
                if problem:
                    raise ValueError(problem)
                if state.get_spectrum_data(name) is not None:
                    raise ValueError(f"Spectrum '{name}' already exists; choose a new name")

            events, curves = {}, {}
            # Two bands of the same observation need two ordered inputs but
            # only one captured event list. Apply selections in the worker.
            expected = []
            first_id, second_id = params.get("expected_dataset_ids") or (None, None)
            for key, pinned in (
                ("event_list_name", params.get("expected_dataset_id")),
                ("event_list_1_name", first_id),
                ("event_list_2_name", second_id),
            ):
                source = params.get(key)
                if source is None:
                    continue
                if source not in events:
                    captured = state.copy_event_data_with_identity(
                        source, expected_dataset_id=pinned
                    )
                    if captured is None:
                        raise ValueError(f"EventList '{source}' not found")
                    events[source] = captured
                elif pinned is not None and pinned != events[source][1]:
                    raise ValueError("The original event list was replaced. Reselect both bands.")
                expected.append((source, "dataset_id", events[source][1]))
            curve = params.get("lightcurve_name")
            if curve is not None:
                captured = state.copy_lightcurve_data_with_identity(
                    curve,
                    expected_result_id=params.get("expected_lightcurve_id"),
                    freeze_samples=True,
                )
                if captured is None:
                    raise ValueError(f"Light curve '{curve}' not found")
                curves[curve] = captured
                expected.append((curve, "result_id", captured[1]))
            event_ids = {key: value[1] for key, value in events.items()}
            curve_ids = {key: value[1] for key, value in curves.items()}

            def publish(worker_result):
                response = worker_result["response"]
                if not response["success"]:
                    raise ValueError(response.get("message") or "Spectrum analysis failed")
                data = response["data"]
                stored = worker_result["stored"]
                inputs = data.get("inputs") or []
                if (
                    data.get("operation") != operation
                    or data.get("backend_session_id") != session
                    or data.get("name") != name
                    or not data.get("result_id")
                    or len(inputs) != len(expected)
                    or any(
                        item.get("name") != source or item.get(key) != identity
                        for item, (source, key, identity) in zip(inputs, expected)
                    )
                ):
                    raise ValueError("Spectrum does not match the submitted request")
                if name is not None:
                    identity = spectrum_identity(stored)
                    if any(data.get(key) != value for key, value in identity.items()):
                        raise ValueError("Stored spectrum does not match its projection")
                snapshots = {key: value[0] for key, value in curves.items()}
                with state.guard_lightcurve_group(curve_ids, snapshots):
                    state.publish_spectrum_job(name, stored, session, event_ids, curve_ids)
                return {
                    "name": name or "",
                    "kind": operation,
                    "result_id": data["result_id"],
                }, response

            job = job_manager.submit_analysis_job(
                target="services.analysis_jobs:spectrum_analysis",
                payload={
                    "session_id": session,
                    "operation": operation,
                    "params": params,
                    "events": events,
                    "curves": curves,
                },
                display_name=label,
                publish=publish,
            )
            return self.create_result(
                True, {"job_id": job.id}, f"{label} started in the background"
            )
        except Exception as error:
            return self.handle_error(error, "Starting spectrum analysis")

    def submit_dynamical_power_spectrum_job(
        self,
        job_manager,
        event_list_name: str,
        dt: float,
        segment_size: float,
        norm: str = "leahy",
        output_name: Optional[str] = None,
        selection: Optional[EventSelection] = None,
        expected_dataset_id: Optional[str] = None,
    ) -> Dict[str, Any]:
        """Run create_dynamical_power_spectrum in a cancellable worker process."""
        try:
            if output_name is not None:
                problem = validate_derived_name(output_name)
                if problem:
                    raise ValueError(problem)
                if self.state.get_spectrum_data(output_name) is not None:
                    raise ValueError(
                        f"Spectrum '{output_name}' already exists; choose a new name"
                    )
            state = self.state
            session = state.session_id
            captured = (
                self.state.copy_event_data_with_identity(event_list_name)
                if expected_dataset_id is None
                else self.state.copy_event_data_with_identity(
                    event_list_name, expected_dataset_id=expected_dataset_id
                )
            )
            if captured is None:
                return self.create_result(
                    success=False,
                    data=None,
                    message=f"EventList '{event_list_name}' not found",
                    error=None,
                )
            events, dataset_id = captured

            def publish(worker_result):
                response = worker_result["response"]
                if not response.get("success"):
                    raise ValueError(response.get("message") or "The analysis failed")
                stored = worker_result["stored"]
                data = response["data"]
                result_name = data.get("name")
                identity = getattr(stored, "result_identity", None) or {}
                sources = identity.get("inputs") or []
                if (
                    not result_name
                    or (output_name is not None and result_name != output_name)
                    or not data.get("result_id")
                    or identity.get("result_id") != data["result_id"]
                    or identity.get("backend_session_id") != session
                    or data.get("backend_session_id") != session
                    or len(sources) != 1
                    or sources[0].get("name") != event_list_name
                    or sources[0].get("dataset_id") != dataset_id
                ):
                    raise ValueError(
                        "The dynamical spectrum did not match the submitted request"
                    )
                state.publish_spectrum_job(
                    result_name, stored, session, {event_list_name: dataset_id}
                )
                summary = {
                    "name": result_name or "",
                    "kind": "dynamical_power_spectrum",
                    "result_id": data.get("result_id") or "",
                }
                return summary, response

            job = job_manager.submit_analysis_job(
                target="services.analysis_jobs:dynamical_power_spectrum",
                payload={
                    "events": events,
                    "event_list_name": event_list_name,
                    "dataset_id": dataset_id,
                    "session_id": session,
                    "selection": selection.model_dump(exclude_none=True)
                    if selection is not None
                    else None,
                    "params": {
                        "dt": dt,
                        "segment_size": segment_size,
                        "norm": norm,
                        "output_name": output_name,
                    },
                },
                display_name="Dynamical power spectrum",
                publish=publish,
            )
            return self.create_result(
                success=True,
                data={"job_id": job.id},
                message="Dynamical power spectrum started as a background job",
            )
        except Exception as e:
            return self.handle_error(
                e, "Starting a dynamical power spectrum job", event_list=event_list_name
            )

    def create_dynamical_power_spectrum(
        self,
        event_list_name: str,
        dt: float,
        segment_size: float,
        norm: str = "leahy",
        output_name: Optional[str] = None,
        selection: Optional[EventSelection] = None,
        expected_dataset_id: Optional[str] = None,
    ) -> Dict[str, Any]:
        """
        Create a dynamical power spectrum from an EventList.

        Args:
            event_list_name: Name of the EventList in state
            dt: Time binning in seconds
            segment_size: Segment size in seconds
            norm: Normalization type
            output_name: Optional name to save the spectrum

        Returns:
            Result dictionary with dynamical power spectrum data
        """
        try:
            if not self.state.has_event_data(event_list_name):
                return self.create_result(
                    success=False,
                    data=None,
                    message=f"EventList '{event_list_name}' not found",
                    error=None,
                )

            seg_error = _segment_size_error(segment_size, dt)
            if seg_error:
                return self.create_result(
                    success=False, data=None, message=seg_error, error=None
                )

            event_list, source = self._source(
                event_list_name, selection, expected_dataset_id
            )
            warnings = []
            with collect_warnings(warnings):
                lc = compatible_event_lightcurve(event_list, dt)
                dps = DynamicalPowerspectrum(lc, segment_size=segment_size, norm=norm)
                align_dynamical_windows(dps, lc, segment_size)
            dps_data = self._complete(
                dps,
                output_name,
                "dynamical_power_spectrum",
                [source],
                {
                    "dt": dt,
                    "segment_size": segment_size,
                    "norm": norm,
                    "output_name": output_name,
                },
                warnings,
                pinned=expected_dataset_id is not None,
            )

            return self.create_result(
                success=True,
                data=dps_data,
                message=f"Dynamical power spectrum created (segment={dps_data['segment_size']}s)",
                warnings=warnings,
            )

        except Exception as e:
            return self.handle_error(
                e,
                "Creating dynamical power spectrum",
                event_list=event_list_name,
                dt=dt,
                segment_size=segment_size,
                norm=norm,
            )

    def rebin_spectrum(
        self,
        name: str,
        rebin_factor: float,
        log: bool = False,
        output_name: Optional[str] = None,
        expected_result_id: Optional[str] = None,
    ) -> Dict[str, Any]:
        """
        Rebin a spectrum.

        Args:
            name: Name of the spectrum to rebin
            rebin_factor: Rebinning factor
            log: If True, use logarithmic rebinning
            output_name: Optional name for rebinned spectrum

        Returns:
            Result dictionary with rebinned spectrum data
        """
        try:
            if not self.state.has_spectrum_data(name):
                return self.create_result(
                    success=False,
                    data=None,
                    message=f"Spectrum '{name}' not found",
                    error=None,
                )

            spectrum = self.state.copy_spectrum_for_analysis(
                name, expected_result_id=expected_result_id
            )
            if spectrum is None:
                raise ValueError(f"Spectrum '{name}' not found")
            parent_identity = spectrum_identity(spectrum)

            require_spectrum_measurements(spectrum)
            widths = frequency_bin_widths(spectrum)
            if any(
                operation.get("log") for operation in rebin_history(spectrum)
            ) or not np.allclose(widths, widths[0], rtol=1e-7, atol=0):
                raise ValueError(
                    "Rebinning a logarithmically or variably binned spectrum is "
                    "not supported: its frequency-bin weights cannot be safely "
                    "combined by Stingray. Rebin the original spectrum or a "
                    "uniformly rebinned parent instead."
                )

            warnings = []
            error_settings = {}
            with collect_warnings(warnings):
                if log:
                    rebinned = spectrum.rebin_log(rebin_factor)
                else:
                    rebinned = rebin_linear_spectrum(
                        spectrum, rebin_factor, warnings, settings=error_settings
                    )
                    if repair_legacy_power_errors(spectrum, rebinned, rebin_factor):
                        error_settings["linear_error_propagation"] = "weighted_quadrature"
                        warnings.append(
                            "Corrected legacy Stingray linear rebinning of power uncertainties "
                            "using the quadrature sum of weighted standard errors."
                        )
                    if propagate_cross_errors(spectrum, rebinned, rebin_factor):
                        error_settings["complex_error_propagation"] = "component_quadrature"
                        warnings.append(
                            "Real and imaginary errors are propagated separately in "
                            "quadrature assuming independent input frequency bins."
                        )
                    if not float(rebin_factor).is_integer():
                        warnings.append(
                            "Fractional frequency groups share input powers. "
                            "The reported errors omit between-group covariance."
                        )
            data = self._complete(
                rebinned,
                output_name,
                "rebin_spectrum",
                parent_identity["inputs"],
                {
                    **error_settings,
                    "rebin_factor": rebin_factor,
                    "log": log,
                    "output_name": output_name,
                    "norm": spectrum.norm,
                },
                warnings,
                parent=(parent_identity, name),
                pinned=expected_result_id is not None,
            )

            return self.create_result(
                success=True,
                data=data,
                message=f"Spectrum rebinned ({'log' if log else 'linear'}, factor={rebin_factor})",
                warnings=warnings,
            )

        except Exception as e:
            return self.handle_error(
                e, "Rebinning spectrum", name=name, rebin_factor=rebin_factor, log=log
            )

    def _power_spectrum_for_toolkit(self, name, expected_result_id):
        """A detached stored single or averaged power spectrum and its identity."""
        spectrum = self.state.copy_spectrum_for_analysis(
            name, expected_result_id=expected_result_id
        )
        if spectrum is None:
            raise ValueError(f"Spectrum '{name}' not found")
        if (
            getattr(spectrum, "dyn_ps", None) is not None
            or getattr(spectrum, "type", None) != "powerspectrum"
        ):
            raise ValueError(
                f"'{name}' is not a single or averaged power spectrum; this tool "
                "works on power spectra only"
            )
        require_spectrum_measurements(spectrum)
        frequency_bin_widths(spectrum)
        return spectrum, spectrum_identity(spectrum)

    def _poisson_noise(self, spectrum):
        """The ideal Poisson white-noise level in the spectrum's normalisation."""
        if getattr(spectrum, "err_dist", "poisson") != "poisson":
            raise ValueError(
                "The ideal white-noise level assumes Poisson counts, but this "
                f"spectrum comes from data with {spectrum.err_dist} errors. "
                "Enter a level measured from the spectrum instead."
            )
        mean_rate = float(spectrum.nphots / (spectrum.n * spectrum.dt))
        level = float(
            poisson_level(spectrum.norm, meanrate=mean_rate, n_ph=spectrum.nphots)
        )
        return level, mean_rate

    def _unnormalised_level(self, spectrum, level):
        """Express a level in unnormalised powers, the way to_norm reads them."""
        variance = None
        if getattr(spectrum, "err_dist", "poisson") != "poisson":
            variance = spectrum.variance
        return unnormalize_periodograms(
            level,
            spectrum.dt,
            spectrum.n,
            spectrum.nphots,
            variance=variance,
            norm=spectrum.norm,
            power_type=getattr(spectrum, "power_type", "all"),
        )

    def renormalize_spectrum(
        self,
        name: str,
        norm: str,
        output_name: Optional[str] = None,
        expected_result_id: Optional[str] = None,
    ) -> Dict[str, Any]:
        """Store a copy of a power spectrum in another normalisation (to_norm)."""
        try:
            if norm not in POWER_NORMS:
                raise ValueError(
                    f"Unknown normalisation '{norm}'; choose one of "
                    f"{', '.join(POWER_NORMS)}"
                )
            spectrum, parent_identity = self._power_spectrum_for_toolkit(
                name, expected_result_id
            )
            if spectrum.norm == norm:
                raise ValueError(f"'{name}' is already in {norm} normalisation")
            warnings = []
            with collect_warnings(warnings):
                renormalised = spectrum.to_norm(norm)
            data = self._complete(
                renormalised,
                output_name,
                "renormalize_spectrum",
                parent_identity["inputs"],
                {"norm": norm, "from_norm": spectrum.norm, "output_name": output_name},
                warnings,
                parent=(parent_identity, name),
                pinned=expected_result_id is not None,
            )
            return self.create_result(
                success=True,
                data=data,
                message=f"Spectrum renormalised from {spectrum.norm} to {norm}",
                warnings=warnings,
            )
        except Exception as e:
            return self.handle_error(e, "Renormalising spectrum", name=name, norm=norm)

    def white_noise_level(
        self, name: str, expected_result_id: Optional[str] = None
    ) -> Dict[str, Any]:
        """The ideal Poisson white-noise level of a stored power spectrum."""
        try:
            spectrum, identity = self._power_spectrum_for_toolkit(
                name, expected_result_id
            )
            level, mean_rate = self._poisson_noise(spectrum)
            data = {
                "name": name,
                "result_id": identity["result_id"],
                "norm": spectrum.norm,
                "level": level,
                "mean_rate": mean_rate,
                "n_photons": float(spectrum.nphots),
                "white_noise_subtracted": _white_noise_subtracted(identity),
                "assumption": WHITE_NOISE_ASSUMPTION,
            }
            return self.create_result(
                success=True,
                data=data,
                message=f"White-noise level {level:.6g} ({spectrum.norm})",
            )
        except Exception as e:
            return self.handle_error(e, "Estimating the white-noise level", name=name)

    def subtract_white_noise(
        self,
        name: str,
        output_name: Optional[str] = None,
        level: Optional[float] = None,
        expected_result_id: Optional[str] = None,
    ) -> Dict[str, Any]:
        """Store a copy of a power spectrum with a white-noise level removed.

        The level is the ideal Poisson one unless the caller gives a measured
        level in the spectrum's normalisation. The unnormalised powers lose it
        too, so a later to_norm keeps the noise removed.
        """
        try:
            spectrum, parent_identity = self._power_spectrum_for_toolkit(
                name, expected_result_id
            )
            if _white_noise_subtracted(parent_identity):
                raise ValueError(f"White noise was already subtracted from '{name}'")
            if level is None:
                level, _ = self._poisson_noise(spectrum)
                level_source = "poisson"
            else:
                level = float(level)
                if not np.isfinite(level) or level <= 0:
                    raise ValueError("A white-noise level must be a positive number")
                level_source = "custom"
            warnings = []
            with collect_warnings(warnings):
                subtracted = deepcopy(spectrum)
                subtracted.power = spectrum.power - level
                if getattr(spectrum, "unnorm_power", None) is not None:
                    subtracted.unnorm_power = spectrum.unnorm_power - (
                        self._unnormalised_level(spectrum, level)
                    )
            data = self._complete(
                subtracted,
                output_name,
                "subtract_white_noise",
                parent_identity["inputs"],
                {
                    "white_noise_level": level,
                    "level_source": level_source,
                    "norm": spectrum.norm,
                    "output_name": output_name,
                },
                warnings,
                parent=(parent_identity, name),
                pinned=expected_result_id is not None,
            )
            return self.create_result(
                success=True,
                data=data,
                message=f"Subtracted white-noise level {level:.6g} ({spectrum.norm})",
                warnings=warnings,
            )
        except Exception as e:
            return self.handle_error(
                e, "Subtracting white noise", name=name, level=level
            )

    def band_rms(
        self,
        name: str,
        min_freq: float,
        max_freq: float,
        noise: str = "poisson",
        noise_level: Optional[float] = None,
        expected_result_id: Optional[str] = None,
    ) -> Dict[str, Any]:
        """Fractional rms and integrated power between two frequencies.

        ``noise`` is "poisson" (subtract the ideal level), "custom" (subtract
        ``noise_level``, in the spectrum's normalisation) or "none" (for a
        spectrum whose white noise is already removed).
        """
        try:
            spectrum, identity = self._power_spectrum_for_toolkit(
                name, expected_result_id
            )
            min_freq, max_freq = float(min_freq), float(max_freq)
            if not min_freq < max_freq:
                raise ValueError(
                    "The lower frequency must be below the upper frequency"
                )
            # Match Stingray's actual center-selected bin membership. A
            # binary64 display coordinate can round a native frequency
            # just outside the requested band onto its boundary.
            freq = np.asarray(spectrum.freq)
            widths = frequency_bin_widths(spectrum)
            low_edge = freq[0] - widths[0] / 2
            high_edge = freq[-1] + widths[-1] / 2
            if min_freq < low_edge or max_freq > high_edge:
                raise ValueError(
                    f"The band {min_freq:g}-{max_freq:g} Hz is outside the "
                    f"spectrum's frequency range {low_edge:.6g}-{high_edge:.6g} Hz"
                )
            n_bins = int(np.count_nonzero((freq >= min_freq) & (freq <= max_freq)))
            if n_bins == 0:
                raise ValueError(
                    f"There are no frequency bins between {min_freq:g} and "
                    f"{max_freq:g} Hz; widen the band"
                )
            subtracted = _white_noise_subtracted(identity)
            if noise == "poisson":
                if subtracted:
                    raise ValueError(
                        f"White noise was already subtracted from '{name}'; "
                        "choose no further noise subtraction"
                    )
                level, _ = self._poisson_noise(spectrum)
                stingray_level = None
            elif noise == "custom":
                if (
                    noise_level is None
                    or not np.isfinite(noise_level)
                    or noise_level < 0
                ):
                    raise ValueError(
                        "Give a non-negative noise level in the spectrum's normalisation"
                    )
                level = stingray_level = float(noise_level)
            elif noise == "none":
                level = stingray_level = 0.0
            else:
                raise ValueError(f"Unknown noise handling '{noise}'")
            warnings = []
            with collect_warnings(warnings):
                rms, rms_err = spectrum.compute_rms(
                    min_freq, max_freq, poisson_noise_level=stingray_level
                )
                overlaps = (freq + widths / 2 > min_freq) & (
                    freq - widths / 2 < max_freq
                )
                errors = getattr(spectrum, "power_err", None)
                if errors is None:
                    # Older products can omit optional uncertainties. Form the
                    # full aligned error array before the integrator masks the
                    # band; it otherwise divides masked powers by unmasked m.
                    errors = np.abs(spectrum.power) / np.sqrt(
                        np.broadcast_to(spectrum.m, freq.shape)
                    )
                if np.count_nonzero(overlaps) == 1:
                    # Upstream overwrites its first-bin correction with its
                    # last-bin correction when both edges lie in one bin.
                    # The contribution is the density times the clipped width.
                    index = int(np.flatnonzero(overlaps)[0])
                    included_width = min(
                        max_freq, freq[index] + widths[index] / 2
                    ) - max(min_freq, freq[index] - widths[index] / 2)
                    integrated = (spectrum.power[index] - level) * included_width
                    error = np.asarray(errors)[index]
                    integrated_err = abs(error) * included_width
                else:
                    integrated, integrated_err = integrate_power_in_frequency_range(
                        spectrum.freq,
                        spectrum.power,
                        [min_freq, max_freq],
                        power_err=errors,
                        df=widths,
                        m=spectrum.m,
                        poisson_power=level,
                    )
            rms, rms_err = _finite_scalar(rms), _finite_scalar(rms_err)
            # Stingray reports power below the noise as exactly 0 +/- 0, which
            # no real measurement produces; it is undefined, not zero.
            if rms is None or (rms == 0 and rms_err == 0):
                rms = rms_err = None
                warnings.append(
                    "The band's power does not exceed the subtracted noise, so its "
                    "fractional rms is undefined"
                )
            data = {
                "name": name,
                "result_id": identity["result_id"],
                "norm": spectrum.norm,
                "band": [min_freq, max_freq],
                "n_bins": n_bins,
                "rms": rms,
                "rms_err": rms_err,
                "integrated_power": _finite_scalar(integrated),
                "integrated_power_err": _finite_scalar(integrated_err),
                "rms_bin_policy": "whole_bins_with_centers_in_band",
                "integration_bin_policy": "clip_bins_to_band_edges",
                "noise": noise,
                "white_noise_level": level,
                "white_noise_subtracted": subtracted,
                "stingray_version": stingray.__version__,
            }
            return self.create_result(
                success=True,
                data=data,
                message=f"Fractional rms in {min_freq:g}-{max_freq:g} Hz",
                warnings=warnings,
            )
        except Exception as e:
            return self.handle_error(
                e, "Computing band rms", name=name, min_freq=min_freq, max_freq=max_freq
            )

    def _noise_statistics_spectrum(self, name, expected_result_id):
        """A stored power spectrum whose powers follow the Leahy noise statistics.

        Returns the spectrum, its identity and a Leahy copy (to_norm when the
        spectrum is stored in another normalisation).
        """
        spectrum, identity = self._power_spectrum_for_toolkit(name, expected_result_id)
        if getattr(spectrum, "err_dist", "poisson") != "poisson":
            raise ValueError(
                "Significances and upper limits assume Poisson counts, but this "
                f"spectrum comes from data with {spectrum.err_dist} errors"
            )
        if _white_noise_subtracted(identity):
            raise ValueError(
                f"White noise was subtracted from '{name}', so its powers no longer "
                "follow the noise distribution these statistics assume; use the "
                "spectrum it was derived from"
            )
        leahy = spectrum if spectrum.norm == "leahy" else spectrum.to_norm("leahy")
        return spectrum, identity, leahy

    def significant_powers(
        self,
        name: str,
        threshold: float = 0.01,
        trial_correction: bool = True,
        expected_result_id: Optional[str] = None,
        max_rows: int = 50,
    ) -> Dict[str, Any]:
        """Powers whose white-noise false-alarm probability is below a threshold.

        Uses Powerspectrum.classical_significances. With trial correction the
        p-values are post-trial over every frequency bin. Rows are sorted from
        the most significant; ``max_rows`` caps the list but not the count.
        """
        try:
            threshold = float(threshold)
            if not 0 < threshold <= 1:
                raise ValueError("The threshold must be greater than 0 and at most 1")
            if int(max_rows) < 1:
                raise ValueError("max_rows must be at least 1")
            spectrum, identity, leahy = self._noise_statistics_spectrum(
                name, expected_result_id
            )
            n_bins = int(np.size(leahy.power))
            n_trials = n_bins if trial_correction else 1
            leahy_power = np.asarray(leahy.power, dtype=float)
            averages = np.broadcast_to(np.asarray(leahy.m), leahy_power.shape)
            warnings = []
            with collect_warnings(warnings):
                p_values, indices = leahy.classical_significances(
                    threshold=threshold, trial_correction=bool(trial_correction)
                )
                indices = np.asarray(indices, dtype=int)
                log_p = np.empty(indices.size)
                for m in np.unique(averages[indices]):
                    group = averages[indices] == m
                    log_p[group] = stingray_stats.pds_logprobability(
                        leahy_power[indices[group]],
                        ntrial=n_trials,
                        n_summed_spectra=m,
                    )
                order = np.lexsort((-leahy_power[indices], log_p))[: int(max_rows)]
                rows = []
                for position in order:
                    index = int(indices[position])
                    rows.append(
                        {
                            "index": index,
                            "frequency": float(leahy.freq[index]),
                            "power": _finite_scalar(spectrum.power[index]),
                            "leahy_power": _finite_scalar(leahy_power[index]),
                            "m": _finite_scalar(averages[index]),
                            "p_value": _finite_scalar(p_values[position]),
                            "log_p_value": _finite_scalar(log_p[position]),
                            "sigma": _finite_scalar(
                                stingray_stats.equivalent_gaussian_Nsigma_from_logp(
                                    log_p[position]
                                )
                            ),
                        }
                    )
                detection_level = None
                if np.size(leahy.m) == 1:
                    detection_level = _finite_scalar(
                        stingray_stats.pds_detection_level(
                            epsilon=threshold,
                            ntrial=n_trials,
                            n_summed_spectra=int(leahy.m),
                        )
                    )
            if np.any((np.asarray(p_values) == 0) & np.isfinite(log_p)):
                warnings.append(
                    "Some very small probabilities rounded to zero. Read ln p for "
                    "these powers. The logarithm and equivalent Gaussian significance "
                    "use extreme-tail approximations."
                )
            # Every normalisation is a fixed multiple of Leahy; the ideal noise
            # levels (Leahy 2) give the factor.
            scale = self._poisson_noise(spectrum)[0] / 2
            data = {
                "name": name,
                "result_id": identity["result_id"],
                "norm": spectrum.norm,
                "converted_to_leahy": spectrum.norm != "leahy",
                "threshold": threshold,
                "trial_correction": bool(trial_correction),
                "n_trials": n_trials,
                "p_value_scope": "post-trial" if trial_correction else "single-trial",
                "n_bins": n_bins,
                "m": _finite_scalar(leahy.m) if np.size(leahy.m) == 1 else None,
                "n_significant": int(indices.size),
                "rows": rows,
                "detection_level": detection_level,
                "detection_level_in_norm": (
                    None if detection_level is None else detection_level * scale
                ),
                "assumption": (
                    "Powers follow the white-noise chi-squared distribution with 2M "
                    "degrees of freedom: Poisson counts, no other variability, and no "
                    "dead time or pile-up."
                ),
                "stingray_version": stingray.__version__,
            }
            return self.create_result(
                success=True,
                data=data,
                message=f"{indices.size} power(s) below p = {threshold:g}",
                warnings=warnings,
            )
        except Exception as e:
            return self.handle_error(
                e, "Finding significant powers", name=name, threshold=threshold
            )

    def modulation_upper_limit(
        self,
        name: str,
        min_freq: Optional[float] = None,
        max_freq: Optional[float] = None,
        confidence: float = 0.95,
        expected_result_id: Optional[str] = None,
    ) -> Dict[str, Any]:
        """Upper limit on a sinusoidal modulation from the highest power in a band."""
        try:
            confidence = float(confidence)
            if not 0 < confidence < 1:
                raise ValueError("The confidence must be between 0 and 1")
            if min_freq is not None and min_freq < 0:
                raise ValueError("The lower frequency must not be negative")
            if (
                min_freq is not None
                and max_freq is not None
                and not min_freq < max_freq
            ):
                raise ValueError(
                    "The lower frequency must be below the upper frequency"
                )
            spectrum, identity, leahy = self._noise_statistics_spectrum(
                name, expected_result_id
            )
            warnings = []
            with collect_warnings(warnings):
                limit = compatible_modulation_upper_limit(
                    leahy, min_freq, max_freq, c=confidence
                )
                amplitude = limit["amplitude_upper_limit"]
                pulsed_fraction = (
                    None
                    if amplitude is None
                    else float(stingray_stats.pf_from_a(amplitude))
                )
            if limit["warning"]:
                warnings.append(limit["warning"])
            index = limit["index"]
            data = {
                "name": name,
                "result_id": identity["result_id"],
                "norm": spectrum.norm,
                "band": [min_freq, max_freq],
                "confidence": confidence,
                "peak_frequency": limit["frequency"],
                "peak_power": _finite_scalar(spectrum.power[index]),
                "peak_leahy_power": limit["leahy_power"],
                "m": limit["m"],
                "n_photons_per_segment": float(leahy.nphots),
                "nyq_ratio": limit["nyq_ratio"],
                "signal_power_upper_limit": limit["signal_power_upper_limit"],
                "amplitude_upper_limit": amplitude,
                "pulsed_fraction_upper_limit": pulsed_fraction,
                "stingray_version": stingray.__version__,
            }
            return self.create_result(
                success=True,
                data=data,
                message=f"Modulation upper limit at {confidence:.0%} confidence",
                warnings=warnings,
            )
        except Exception as e:
            return self.handle_error(
                e,
                "Computing the modulation upper limit",
                name=name,
                confidence=confidence,
            )

    def list_spectra(self) -> Dict[str, Any]:
        """List all loaded spectra."""
        try:
            spec_data = self.state.get_spectrum_data()

            summaries = []
            for name, spec in spec_data:
                spec_type = type(spec).__name__
                summaries.append(
                    {
                        "name": name,
                        "type": spec_type,
                        "n_freq": len(spec.freq) if hasattr(spec, "freq") else None,
                        "result_id": getattr(spec, "result_identity", {}).get(
                            "result_id"
                        ),
                        "backend_session_id": getattr(spec, "result_identity", {}).get(
                            "backend_session_id"
                        ),
                    }
                )

            return self.create_result(
                success=True,
                data=summaries,
                message=f"Found {len(summaries)} spectrum/spectra",
            )

        except Exception as e:
            return self.handle_error(e, "Listing spectra")

    def delete_spectrum(self, name: str, expected_result_id: Optional[str] = None) -> Dict[str, Any]:
        """Delete a spectrum from state."""
        try:
            with self.state.guard_spectrum_source(name, expected_result_id):
                if not self.state.remove_spectrum_data(name):
                    return self.create_result(
                        success=False,
                        data=None,
                        message=f"Spectrum '{name}' not found",
                        error=None,
                    )

            return self.create_result(
                success=True,
                data={"name": name},
                message=f"Spectrum '{name}' deleted",
            )

        except Exception as e:
            return self.handle_error(e, "Deleting spectrum", name=name)
