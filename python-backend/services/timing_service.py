"""
Timing service for timing analysis operations.

Handles bispectrum, power colors, and other timing analysis.
"""

from datetime import datetime, timezone
from uuid import uuid4
from typing import Any, Dict, Optional

import numpy as np
from stingray import DynamicalPowerspectrum
from stingray.gti import generate_indices_of_segment_boundaries_unbinned

from models.event_selection import EventSelection

from .base_service import BaseService
from .event_selection import (
    EventSelectionError,
    band_overlap_warning,
    selection_record,
)
from .scientific_compatibility import compatible_bispectrum
from .scientific_compatibility import (
    INTRINSIC_COHERENCE_UNAVAILABLE,
    averaged_intrinsic_coherence,
    averaged_lag_error_method,
    averaged_phase_lag_errors,
    averaged_raw_coherence,
)
from .analysis_helpers import (
    analysis_event_copy,
    collect_warnings,
    common_gtis,
    continuous_event_lightcurve,
    overlap_error as _overlap_error,
    pair_binning_error,
    segment_size_error as _segment_size_error,
)
from .power_color_helpers import (
    BAND_ORDER,
    HEIL_HUE_CENTER,
    integrate_power_colors,
    validate_power_color_inputs,
)
from .job_memory import JobMemoryBudget
from .stored_results import output_name_error, stored_identity
from .utility_helpers import operation_provenance


def _finite_list(arr) -> list:
    """Convert a float array to a list, replacing non-finite values with None."""
    values = np.asarray(arr, dtype=float)
    if np.isfinite(values).all():
        return values.tolist()
    return [float(v) if np.isfinite(v) else None for v in values]


def check_bispectrum_allocation(bins: int, maxlag: int) -> None:
    """Budget the long lag-by-time matrices before constructing a bin grid."""
    width = 2 * abs(maxlag) + 1
    # Toeplitz, repeated signal and their product, plus light curve binning,
    # square cumulant, window, complex FFT and real projections.
    estimated = 8 * (3 * width * bins + 8 * bins + 12 * width * width)
    budget = JobMemoryBudget(1).worker_budget_bytes
    if estimated > budget:
        raise ValueError(
            f"Bispectrum needs an estimated {estimated // 1024**2:,} MiB of working memory "
            f"(budget {budget // 1024**2:,} MiB). Increase dt, reduce maxlag or select a shorter interval."
        )


class TimingService(BaseService):
    """
    Service for timing analysis operations.

    Handles bispectrum, power colors, and higher-order timing analysis.
    """

    def _timing_result(self, name, data, message, warnings, *, native=None):
        """Publish once, returning the identity of this calculation even on a later delete."""
        fields = {}
        if name is not None:
            data["provenance"].update(
                result_id=uuid4().hex,
                backend_session_id=self.state.session_id,
                created_at=datetime.now(timezone.utc).isoformat(),
            )
            record = data if native is None else native
            if not self.state.add_analysis_result_if_absent(name, record):
                return self.create_result(
                    False,
                    message=f"Analysis result '{name}' already exists and cannot be replaced; choose a new output name",
                    warnings=warnings,
                )
            fields["stored_result"] = stored_identity(name, record)
        return self.create_result(
            True, data=data, message=message, warnings=warnings, **fields
        )

    def submit_timing_job(self, job_manager, method, params):
        """Capture immutable event inputs and admit the job to the shared budget."""
        labels = {
            "create_bispectrum": "Bispectrum",
            "calculate_power_colors": "Power colors",
            "calculate_time_lags": "Time lags",
            "calculate_coherence": "Coherence",
        }
        try:
            label = labels[method]
            name = params.get("output_name")
            problem = output_name_error(self.state, name)
            if problem:
                return self.create_result(False, message=problem)
            session = self.state.session_id
            captured = {}
            for key in ("event_list_name", "event_list_1_name", "event_list_2_name"):
                source = params.get(key)
                if source is None or source in captured:
                    continue
                snapshot = self.state.copy_event_data_with_identity(source)
                if snapshot is None:
                    return self.create_result(
                        False, message=f"EventList '{source}' not found"
                    )
                captured[source] = snapshot
            sources = {key: value[1] for key, value in captured.items()}

            def publish(worker_result):
                response = worker_result["response"]
                if not response["success"]:
                    raise ValueError(response["message"] or "Timing analysis failed")
                record = worker_result["stored"]
                identity = response.get("stored_result", {})
                if name is not None and (
                    record is None
                    or not identity.get("result_id")
                    or identity != stored_identity(name, record)
                    or identity.get("backend_session_id") != session
                    or response["data"].get("name") != name
                ):
                    raise ValueError(
                        "The timing result did not match the submitted request"
                    )
                self.state.publish_timing_job(name, record, session, sources)
                return {
                    "name": name or "",
                    "kind": identity.get("kind", method),
                    "result_id": identity.get("result_id", ""),
                }, response

            job = job_manager.submit_analysis_job(
                target="services.analysis_jobs:timing_analysis",
                payload={
                    "method": method,
                    "params": params,
                    "session_id": session,
                    "sources": captured,
                },
                display_name=label,
                publish=publish,
            )
            return self.create_result(
                True, {"job_id": job.id}, f"{label} started in the background"
            )
        except Exception as error:
            return self.handle_error(error, "Starting timing analysis")

    def create_bispectrum(
        self,
        event_list_name: str,
        dt: float,
        maxlag: int = 25,
        scale: str = "unbiased",
        window: str = "uniform",
        output_name: Optional[str] = None,
        selection: Optional[EventSelection] = None,
    ) -> Dict[str, Any]:
        """
        Create a bispectrum from an EventList.

        The bispectrum is used to detect non-linear interactions and
        non-Gaussian features in the data.

        Args:
            event_list_name: Name of the EventList in state
            dt: Time binning in seconds
            maxlag: Maximum lag for bispectrum calculation
            scale: Scaling type ("biased" or "unbiased")
            window: Window function type
            output_name: Optional name to save the result

        Returns:
            Result dictionary with bispectrum data
        """
        scientific_warnings = []
        problem = output_name_error(self.state, output_name)
        if problem:
            return self.create_result(False, message=problem)
        try:
            if not self.state.has_event_data(event_list_name):
                return self.create_result(
                    success=False,
                    data=None,
                    message=f"EventList '{event_list_name}' not found",
                    error=None,
                )

            event_list = self.state.event_data_for_analysis(event_list_name, selection)
            with collect_warnings(scientific_warnings):
                lc = continuous_event_lightcurve(
                    event_list,
                    dt,
                    analysis="Bispectrum",
                    check_bins=lambda bins: check_bispectrum_allocation(bins, maxlag),
                )
                bs = compatible_bispectrum(
                    lc, maxlag=maxlag, scale=scale, window=window
                )
            provenance = operation_provenance(
                "timing_bispectrum",
                input_source={
                    "kind": "event_list",
                    "name": event_list_name,
                    "selection": selection_record(event_list),
                },
                parameters={
                    "requested_dt": float(dt),
                    "dt": float(lc.dt),
                    "maxlag": maxlag,
                    "scale": scale,
                    "window": window,
                    "analysis_gti": np.asarray(lc.gti).astype(str).tolist(),
                    "bin_policy": "continuous_gti_complete_half_open_bins",
                    "output_name": output_name,
                },
            )
            # Bispectrum objects are saved losslessly by the project codec.
            # Retain warnings and effective binning on that stored product as
            # well as the response, rather than losing them on reopen.
            bs.warnings = list(scientific_warnings)
            bs.provenance = provenance

            bs_data = {
                "name": output_name,
                "freq": bs.freq.tolist(),
                "lags": bs.lags.tolist(),
                "bispec_mag": bs.bispec_mag.tolist(),
                "bispec_phase": bs.bispec_phase.tolist(),
                # cum3 omitted from the payload — large and unused by the UI;
                # recompute server-side if ever needed.
                "maxlag": maxlag,
                "scale": scale,
                "window": window,
                "selection": selection_record(event_list),
                "dt": float(lc.dt),
                "requested_dt": float(dt),
                "warnings": list(scientific_warnings),
                "provenance": provenance,
            }

            return self._timing_result(
                output_name,
                bs_data,
                f"Bispectrum created (maxlag={maxlag})",
                scientific_warnings,
                native=bs,
            )

        except Exception as e:
            result = self.handle_error(
                e,
                "Creating bispectrum",
                event_list=event_list_name,
                dt=dt,
                maxlag=maxlag,
            )
            result["warnings"] = scientific_warnings
            return result

    def calculate_power_colors(
        self,
        event_list_name: str,
        dt: float,
        segment_size: float,
        freq_ranges: Dict[str, tuple],
        output_name: Optional[str] = None,
        selection: Optional[EventSelection] = None,
    ) -> Dict[str, Any]:
        """Per-segment, integrated fractional variances and Heil C/A, B/D colours.

        Common-mean normalization requires each segment's Poisson density to be
        2 * segment_rate / common_mean_rate**2. Instrumental dead time/background
        are not corrected here. Unlike the paper's averaged
        observation spectra, these are exploratory per-segment measurements.
        """
        scientific_warnings = []
        problem = output_name_error(self.state, output_name)
        if problem:
            return self.create_result(False, message=problem)
        try:
            if not self.state.has_event_data(event_list_name):
                return self.create_result(
                    False, message=f"EventList '{event_list_name}' not found"
                )
            bands = validate_power_color_inputs(dt, segment_size, freq_ranges)
            event_list = analysis_event_copy(
                self.state.event_data_for_analysis(event_list_name, selection)
            )
            binning_error = pair_binning_error(event_list, event_list, dt)
            if binning_error:
                raise ValueError(binning_error)
            times = np.asarray(event_list.time)
            if times.ndim != 1 or times.size == 0 or not np.isfinite(times).all():
                raise ValueError(
                    "Event times must be a nonempty finite one-dimensional array"
                )
            segments = list(
                generate_indices_of_segment_boundaries_unbinned(
                    times, event_list.gti, segment_size
                )
            )
            segment_counts = np.asarray(
                [stop_index - start_index for _, _, start_index, stop_index in segments]
            )
            retained = segment_counts >= 2
            if not retained.any():
                raise ValueError(
                    "No complete segment contains at least two photons inside the GTIs"
                )
            segment_times = np.asarray(
                [(float(start) + float(stop)) / 2 for start, stop, _, _ in segments]
            )
            with collect_warnings(scientific_warnings):
                dps = DynamicalPowerspectrum(
                    event_list, segment_size=segment_size, norm="frac", sample_time=dt
                )
            actual_segment_size = 1 / float(dps.df)
            # Validate the actual FFT, including any Stingray rounding, before
            # integrating: never silently crop a requested frequency range.
            validate_power_color_inputs(dt, actual_segment_size, bands)
            if not np.isclose(actual_segment_size, segment_size, rtol=1e-10, atol=0):
                raise ValueError(
                    "Stingray changed the requested segment_size; choose an integer number of dt samples"
                )
            if not np.isfinite(dps.meanrate) or dps.meanrate <= 0:
                raise ValueError("A finite positive detected count rate is required")
            if dps.dyn_ps.shape[1] != int(retained.sum()):
                raise ValueError(
                    "Stingray periodogram columns do not match the retained GTI segments"
                )
            segment_rates = segment_counts / actual_segment_size
            if not np.isclose(
                segment_rates[retained].mean(), dps.meanrate, rtol=1e-10, atol=0
            ):
                raise ValueError(
                    "Stingray's common mean differs from the counted segment rates"
                )
            # avg_pds_from_iterable normalizes every sub-periodogram by one
            # common mean squared. A changing segment rate changes its Poisson
            # density even though the fractional normalization is fixed.
            poisson_power = 2 / float(dps.meanrate)
            segment_noise = 2 * segment_rates / float(dps.meanrate) ** 2
            powers = dps.dyn_ps
            if not retained.all():
                powers = np.full((len(dps.freq), len(segments)), np.nan)
                powers[:, retained] = dps.dyn_ps
                scientific_warnings.append(
                    f"{int((~retained).sum())} segments have fewer than two photons (including segments with no photons); their variances and colours are null at the original time positions."
                )
            integrated = integrate_power_colors(
                dps.freq, powers, float(dps.df), bands, segment_noise
            )
            invalid_count = integrated["valid_segments"].count(False)
            if invalid_count:
                scientific_warnings.append(
                    f"{invalid_count} of {len(segment_times)} segments lack a positive >=3 sigma variance detection in all four bands; their power colours are null."
                )
            contiguous = all(
                np.isclose(bands[low][1], bands[high][0], rtol=1e-12, atol=0)
                for low, high in zip(BAND_ORDER, BAND_ORDER[1:])
            )
            if not contiguous:
                scientific_warnings.append(
                    "The four bands leave frequency gaps, so the total rms on the hue-rms diagram sums only the band variances, not the full range from A's minimum to D's maximum as in Heil et al. (2015)."
                )
            uncertain_hues = sum(
                1 for error in integrated["hue_err"] if error is not None and error > 30
            )
            if uncertain_hues:
                scientific_warnings.append(
                    f"{uncertain_hues} hue values have propagated errors above 30 degrees; points near the diagram centre make the linearised hue error unreliable."
                )
            if any(count < 30 for count in integrated["band_bin_counts"].values()):
                scientific_warnings.append(
                    "At least one band has fewer than 30 Fourier bins. Propagated Gaussian errors and the 3 sigma detection screen are approximate; use longer segments or averaged spectra for inference."
                )
            scientific_warnings.append(
                "Assumes ideal Poisson counting noise: each segment uses 2 * segment count rate / common mean count rate squared, without background or detector dead-time correction. Per-segment colours are exploratory; the Heil paper averages observation spectra and fits the white-noise level."
            )
            result_data = {
                "name": output_name,
                **integrated,
                "time": segment_times.tolist(),
                "freq_ranges": bands,
                "band_order": list(BAND_ORDER),
                "normalization": "frac",
                "variance_unit": "fractional rms squared",
                "poisson_power": poisson_power,
                "poisson_power_by_segment": segment_noise.tolist(),
                "segment_count_rates": segment_rates.tolist(),
                "common_mean_count_rate": float(dps.meanrate),
                "normalization_reference": "common mean detected count rate across segments with at least two photons",
                "dt": dt,
                "segment_size": actual_segment_size,
                "df": float(dps.df),
                "detection_sigma": 3,
                "hue_center": list(HEIL_HUE_CENTER),
                "total_rms_bands_contiguous": bool(contiguous),
                "warnings": scientific_warnings,
                "selection": selection_record(event_list),
                "metadata": {
                    "units": {
                        "time": "s",
                        "power_colors": "(rms/mean)^2",
                        "band_variance_errors": "(rms/mean)^2",
                        "pc1": "1",
                        "pc1_err": "1",
                        "pc2": "1",
                        "pc2_err": "1",
                        "hue": "deg",
                        "hue_err": "deg",
                        "total_rms": "rms/mean",
                        "total_rms_err": "rms/mean",
                    },
                    "power_color_definition": {"pc1": "C/A", "pc2": "B/D"},
                    "hue_definition": "stingray.power_colors.hue_from_power_color(PC1, PC2, center=hue_center), wrapped to [0, 360) degrees: clockwise angle of (log10 PC1, log10 PC2) about the Heil et al. (2015) centre, measured from the -45 degree (upper-left) direction",
                    "hue_uncertainty": "linear propagation of the same periodogram errors through log10 colours and the hue angle, including covariance of bins shared by bands; unreliable near the centre",
                    "total_rms_definition": "sqrt(A + B + C + D variances), null unless the sum is positive; equals the 0.0039-16 Hz rms of Heil et al. (2015) for the canonical contiguous bands",
                    "uncertainty": "observed periodogram P/sqrt(m), m=1; integrated errors and covariance-aware ratio derivatives in quadrature",
                    "validity_policy": "all four band variances positive and >=3 sigma; null ratios preserve time alignment",
                    "measurement": "per-segment exploratory",
                    "poisson_model": "2 * segment_count_rate / common_mean_count_rate**2",
                    "normalization_reference": "common mean detected count rate across retained segments",
                },
                "provenance": operation_provenance(
                    "timing_power_colors",
                    input_source={
                        "kind": "event_list",
                        "name": event_list_name,
                        "selection": selection_record(event_list),
                    },
                    parameters={
                        "dt": dt,
                        "segment_size": actual_segment_size,
                        "freq_ranges": bands,
                        "output_name": output_name,
                    },
                    method="Fourier-bin overlap integration of common-mean fractional-rms density minus per-segment theoretical Poisson noise; hue from stingray.power_colors.hue_from_power_color",
                    poisson_model="2 * segment_count_rate / common_mean_count_rate**2",
                    reference="https://arxiv.org/html/1405.2024v2",
                ),
            }
            return self._timing_result(
                output_name,
                result_data,
                f"Integrated power colours calculated for {len(segment_times)} segments",
                scientific_warnings,
            )
        except EventSelectionError:
            raise
        except ValueError as error:
            return self.create_result(
                False, message=str(error), warnings=scientific_warnings
            )
        except Exception as error:
            result = self.handle_error(
                error,
                "Calculating power colors",
                event_list=event_list_name,
                dt=dt,
                segment_size=segment_size,
            )
            result["warnings"] = scientific_warnings
            return result

    def _event_pair(self, first, second, selection_1, selection_2, expected_ids):
        """Check the identities of the exact snapshots supplied to a timing handoff."""
        if expected_ids is None:
            return (
                self.state.event_data_for_analysis(first, selection_1),
                self.state.event_data_for_analysis(second, selection_2),
            )
        a = self.state.copy_event_data_with_identity(first, selection_1)
        b = self.state.copy_event_data_with_identity(second, selection_2)
        if a is None or b is None or (a[1], b[1]) != tuple(expected_ids):
            return None
        return a[0], b[0]

    def calculate_time_lags(
        self,
        event_list_1_name: str,
        event_list_2_name: str,
        dt: float,
        segment_size: Optional[float],
        freq_range: Optional[tuple] = None,
        output_name: Optional[str] = None,
        selection_1: Optional[EventSelection] = None,
        selection_2: Optional[EventSelection] = None,
        spectrum_type: str = "averaged",
        expected_dataset_ids: Optional[tuple[str, str]] = None,
    ) -> Dict[str, Any]:
        """
        Calculate time and phase lags between two event lists.

        The phase lag is the argument of the cross spectrum,
        ``numpy.angle(C)`` in radians on (-pi, pi], and the time lag is
        ``phase_lag / (2 pi f)`` (Stingray ``Crossspectrum.phase_lag`` and
        ``time_lag``). For an averaged cross spectrum Stingray's
        ``AveragedCrossspectrum.phase_lag`` and ``time_lag`` also return the
        Bendat & Piersol (2011) uncertainty ``sqrt((1 - g^2) / (2 g^2 m))``
        (divided by 2 pi f for the time lag), valid for many averages.
        A single (non-averaged) cross spectrum, ``spectrum_type="single"``,
        has no lag uncertainties: Stingray returns none and none are invented.

        Args:
            event_list_1_name: Name of first EventList
            event_list_2_name: Name of second EventList
            dt: Time binning in seconds
            segment_size: Segment size in seconds (averaged spectra only)
            freq_range: Optional frequency range to calculate lags for
            output_name: Optional name to save the result
            spectrum_type: "averaged" (segments) or "single" (one cross
                spectrum over the single common good-time interval)

        Returns:
            Result dictionary with time and phase lags
        """
        scientific_warnings = []
        problem = output_name_error(self.state, output_name)
        if problem:
            return self.create_result(False, message=problem)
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

            if spectrum_type not in ("averaged", "single"):
                return self.create_result(
                    False,
                    message="spectrum_type must be 'averaged' or 'single'",
                )
            averaged = spectrum_type == "averaged"
            if averaged:
                if segment_size is None:
                    return self.create_result(
                        False,
                        message="An averaged cross spectrum needs a segment size",
                    )
                seg_error = _segment_size_error(segment_size, dt)
                if seg_error:
                    return self.create_result(
                        success=False, data=None, message=seg_error, error=None
                    )
            elif not np.isfinite(dt) or dt <= 0:
                return self.create_result(
                    False, message="dt must be a finite positive number of seconds"
                )

            from stingray import AveragedCrossspectrum, Crossspectrum

            pair = self._event_pair(
                event_list_1_name,
                event_list_2_name,
                selection_1,
                selection_2,
                expected_dataset_ids,
            )
            if pair is None:
                return self.create_result(
                    False,
                    message="A source event list was deleted or replaced. Select the current inputs again.",
                )
            event_list_1, event_list_2 = pair
            band_warning = band_overlap_warning(
                self.state.get_event_data(event_list_1_name),
                event_list_1_name,
                selection_1,
                event_list_2_name,
                selection_2,
            )
            if band_warning:
                scientific_warnings.append(band_warning)

            overlap_error = _overlap_error(
                event_list_1,
                event_list_2,
                segment_size=segment_size if averaged else None,
            )
            if overlap_error:
                return self.create_result(
                    success=False, data=None, message=overlap_error, error=None
                )

            binning_error = pair_binning_error(event_list_1, event_list_2, dt)
            if binning_error:
                return self.create_result(False, message=binning_error)
            event_list_1 = analysis_event_copy(event_list_1)
            event_list_2 = analysis_event_copy(event_list_2)
            gti = common_gtis(event_list_1, event_list_2)
            if not averaged:
                # Stingray requires one GTI for a non-averaged cross spectrum;
                # spanning gaps would Fourier-transform the empty intervals.
                if len(gti) != 1:
                    return self.create_result(
                        False,
                        message=(
                            "A single (non-averaged) cross spectrum needs one "
                            "continuous common good-time interval; these event "
                            f"lists share {len(gti)}. Average over segments instead."
                        ),
                    )
                span_error = _segment_size_error(float(gti[0, 1] - gti[0, 0]), dt)
                if span_error:
                    return self.create_result(
                        False,
                        message=span_error.replace(
                            "segment_size", "the common good-time interval"
                        ),
                    )
            with collect_warnings(scientific_warnings):
                if averaged:
                    cs = AveragedCrossspectrum.from_events(
                        event_list_1,
                        event_list_2,
                        dt=dt,
                        segment_size=segment_size,
                        norm="leahy",
                        silent=True,
                        gti=gti,
                    )
                else:
                    cs = Crossspectrum.from_events(
                        event_list_1,
                        event_list_2,
                        dt=dt,
                        norm="leahy",
                        gti=gti,
                    )

            # AveragedCrossspectrum.time_lag()/phase_lag() return (lag, err);
            # Crossspectrum.time_lag()/phase_lag() return the lag only.
            with collect_warnings(scientific_warnings):
                lag_result = cs.time_lag()
                phase_result = cs.phase_lag()
            if isinstance(lag_result, tuple):
                time_lags, time_lags_err = lag_result
            else:
                time_lags, time_lags_err = lag_result, None
            if isinstance(phase_result, tuple):
                phase_lags, phase_lags_err = phase_result
            else:
                phase_lags, phase_lags_err = phase_result, None
            if phase_lags_err is not None:
                # Releases before 2.3.0 compute these differently; use the
                # Stingray 2.3 values so every release gives the same errors.
                backported = averaged_phase_lag_errors(cs)
                if backported is not None:
                    phase_lags_err = backported
                    time_lags_err = backported / (
                        2 * np.pi * np.asarray(cs.freq, dtype=float)
                    )

            freq = np.asarray(cs.freq, dtype=float)
            time_lags = np.real(np.asarray(time_lags))
            phase_lags = np.real(np.asarray(phase_lags))
            if time_lags_err is not None:
                time_lags_err = np.real(np.asarray(time_lags_err))
            if phase_lags_err is not None:
                phase_lags_err = np.real(np.asarray(phase_lags_err))

            if time_lags.shape != freq.shape:
                raise ValueError(
                    f"Unexpected time_lag() result shape {time_lags.shape}"
                )
            if phase_lags.shape != freq.shape:
                raise ValueError(
                    f"Unexpected phase_lag() result shape {phase_lags.shape}"
                )

            if freq_range:
                mask = (freq >= freq_range[0]) & (freq <= freq_range[1])
                freq = freq[mask]
                time_lags = time_lags[mask]
                phase_lags = phase_lags[mask]
                if time_lags_err is not None:
                    time_lags_err = time_lags_err[mask]
                if phase_lags_err is not None:
                    phase_lags_err = phase_lags_err[mask]

            if averaged:
                undefined = ~np.isfinite(np.asarray(phase_lags_err, dtype=float))
                if undefined.any():
                    scientific_warnings.append(
                        f"{int(undefined.sum())} of {undefined.size} lag "
                        "uncertainties are undefined (zero or invalid raw "
                        "coherence); those error bars are null."
                    )
            else:
                scientific_warnings.append(
                    "Lag uncertainties are unavailable for a single (non-averaged) "
                    "cross spectrum: Stingray's Crossspectrum.phase_lag and "
                    "time_lag return no errors. Average over segments for error bars."
                )

            lag_units = {"freq": "Hz", "time_lags": "s"}
            if time_lags_err is not None:
                lag_units["time_lags_err"] = "s"
            lag_units["phase_lags"] = "rad"
            if phase_lags_err is not None:
                lag_units["phase_lags_err"] = "rad"
            n_segments = int(np.max(cs.m)) if averaged else 1
            effective_segment = float(cs.segment_size) if averaged else None
            lag_error_method = (
                averaged_lag_error_method()
                if averaged
                else "unavailable for a single cross spectrum"
            )
            result_data = {
                "name": output_name,
                "dt": float(cs.dt),
                "segment_size": effective_segment,
                "requested_segment_size": segment_size if averaged else None,
                "spectrum_type": spectrum_type,
                "n_segments": n_segments,
                "warnings": scientific_warnings,
                "selections": [
                    selection_record(event_list_1),
                    selection_record(event_list_2),
                ],
                "freq": freq.tolist(),
                "time_lags": _finite_list(time_lags),
                "time_lags_err": (
                    _finite_list(time_lags_err) if time_lags_err is not None else None
                ),
                "phase_lags": _finite_list(phase_lags),
                "phase_lags_err": (
                    _finite_list(phase_lags_err) if phase_lags_err is not None else None
                ),
                "lag_error_method": lag_error_method,
                "freq_range": freq_range,
                "metadata": {
                    "units": lag_units,
                    "non_column_fields": ["freq_range"],
                    "phase_lag_definition": "numpy.angle of the Stingray cross spectrum, radians on (-pi, pi]; time_lags = phase_lags / (2 pi freq)",
                },
                "provenance": operation_provenance(
                    "timing_time_lags",
                    input_source={
                        "kind": "event_list_pair",
                        "names": [event_list_1_name, event_list_2_name],
                        **(
                            {"dataset_ids": list(expected_dataset_ids)}
                            if expected_dataset_ids is not None
                            else {}
                        ),
                        "selections": [
                            selection_record(event_list_1),
                            selection_record(event_list_2),
                        ],
                    },
                    parameters={
                        "dt": float(cs.dt),
                        "segment_size": effective_segment,
                        "requested_segment_size": segment_size if averaged else None,
                        "spectrum_type": spectrum_type,
                        "freq_range": freq_range,
                        "output_name": output_name,
                    },
                    lag_error_method=lag_error_method,
                ),
            }

            return self._timing_result(
                output_name,
                result_data,
                "Time and phase lags calculated",
                scientific_warnings,
            )

        except Exception as e:
            result = self.handle_error(
                e,
                "Calculating time lags",
                event_list_1=event_list_1_name,
                event_list_2=event_list_2_name,
                dt=dt,
                segment_size=segment_size,
            )
            result["warnings"] = scientific_warnings
            return result

    def calculate_coherence(
        self,
        event_list_1_name: str,
        event_list_2_name: str,
        dt: float,
        segment_size: float,
        output_name: Optional[str] = None,
        selection_1: Optional[EventSelection] = None,
        selection_2: Optional[EventSelection] = None,
        intrinsic_adjust_bias: bool = False,
        expected_dataset_ids: Optional[tuple[str, str]] = None,
    ) -> Dict[str, Any]:
        """
        Calculate raw and intrinsic coherence between two event lists.

        ``coherence`` is the raw coherence with the finite-average noise bias
        removed, ``(|<C>|^2 - b^2) / (<P1> <P2>)`` (Ingram 2019, MNRAS 489,
        3927; Stingray ``AveragedCrossspectrum.raw_coherence``). The intrinsic
        coherence also subtracts the Poisson levels from both powers,
        ``(|<C>|^2 - b^2) / ((<P1> - N1)(<P2> - N2))`` (Vaughan & Nowak 1997,
        ApJ 474, L43; ``stingray.fourier.intrinsic_coherence``), with the
        VN97 eq. 8 uncertainty. It is undefined (null) where a power is within
        3 sigma of its Poisson level, needs Stingray 2.3.0 or newer, and is
        reported unavailable otherwise; see
        :func:`scientific_compatibility.averaged_intrinsic_coherence`.

        Args:
            event_list_1_name: Name of first EventList
            event_list_2_name: Name of second EventList
            dt: Time binning in seconds
            segment_size: Segment size in seconds
            output_name: Optional name to save the result
            intrinsic_adjust_bias: Iterate the intrinsic-coherence noise bias
                on the coherence itself (Ingram 2019, sec. 5)

        Returns:
            Result dictionary with coherence data
        """
        scientific_warnings = []
        problem = output_name_error(self.state, output_name)
        if problem:
            return self.create_result(False, message=problem)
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

            from stingray import AveragedCrossspectrum

            pair = self._event_pair(
                event_list_1_name,
                event_list_2_name,
                selection_1,
                selection_2,
                expected_dataset_ids,
            )
            if pair is None:
                return self.create_result(
                    False,
                    message="A source event list was deleted or replaced. Select the current inputs again.",
                )
            event_list_1, event_list_2 = pair
            band_warning = band_overlap_warning(
                self.state.get_event_data(event_list_1_name),
                event_list_1_name,
                selection_1,
                event_list_2_name,
                selection_2,
            )
            if band_warning:
                scientific_warnings.append(band_warning)

            overlap_error = _overlap_error(
                event_list_1, event_list_2, segment_size=segment_size
            )
            if overlap_error:
                return self.create_result(
                    success=False, data=None, message=overlap_error, error=None
                )

            binning_error = pair_binning_error(event_list_1, event_list_2, dt)
            if binning_error:
                return self.create_result(False, message=binning_error)
            event_list_1 = analysis_event_copy(event_list_1)
            event_list_2 = analysis_event_copy(event_list_2)
            with collect_warnings(scientific_warnings):
                cs = AveragedCrossspectrum.from_events(
                    event_list_1,
                    event_list_2,
                    dt=dt,
                    segment_size=segment_size,
                    norm="leahy",
                    silent=True,
                    gti=common_gtis(event_list_1, event_list_2),
                )

            # Stingray's coherence() returns (coherence, uncertainty) for
            # averaged cross spectra (Vaughan & Nowak 1997).
            with collect_warnings(scientific_warnings):
                coh_result = averaged_raw_coherence(cs)
            if isinstance(coh_result, tuple):
                coherence_vals, coherence_err = coh_result
            else:
                coherence_vals, coherence_err = coh_result, None

            coherence_vals = np.real(np.asarray(coherence_vals))
            if coherence_vals.shape != np.asarray(cs.freq).shape:
                raise ValueError(
                    f"Unexpected coherence() result shape {coherence_vals.shape}"
                )

            # g^2 is 0 where the noise bias exceeds the cross power, as in
            # Stingray 2.3; any other invalid uncertainty becomes a null bar.
            if coherence_err is not None:
                coherence_err = np.asarray(coherence_err, dtype=float)
                bad_error = ~np.isfinite(coherence_err) | (coherence_err < 0)
                if bad_error.any():
                    scientific_warnings.append(
                        "Some coherence uncertainties are undefined; affected error bars are null."
                    )
                    coherence_err = np.where(bad_error, np.nan, coherence_err)
            # Intrinsic coherence (VN97): undefined bins stay null, never
            # clipped or filled, and unsupported releases say so explicitly.
            with collect_warnings(scientific_warnings):
                intrinsic = averaged_intrinsic_coherence(
                    cs, adjust_bias=intrinsic_adjust_bias
                )
            n_averaged = int(np.max(cs.m))
            intrinsic_vals = intrinsic_err = None
            intrinsic_unavailable = None
            if intrinsic is None:
                intrinsic_unavailable = INTRINSIC_COHERENCE_UNAVAILABLE
                scientific_warnings.append(INTRINSIC_COHERENCE_UNAVAILABLE)
            else:
                intrinsic_vals, intrinsic_err = intrinsic
                if intrinsic_vals.shape != np.asarray(cs.freq).shape:
                    raise ValueError(
                        "Unexpected intrinsic_coherence() result shape "
                        f"{intrinsic_vals.shape}"
                    )
                n_bins = intrinsic_vals.size
                if n_averaged < 50:
                    scientific_warnings.append(
                        "Intrinsic coherence and its uncertainty assume Gaussian "
                        "statistics from at least 50 averaged segments; only "
                        f"{n_averaged} were averaged. Use more or shorter segments."
                    )
                low_power = np.isnan(intrinsic_vals)
                if low_power.any():
                    scientific_warnings.append(
                        f"{int(low_power.sum())} of {n_bins} frequency bins have a "
                        "power within 3 sigma of its Poisson level (too few counts "
                        "or too little variability); intrinsic coherence is "
                        "undefined there and left null."
                    )
                zero = ~low_power & (intrinsic_vals == 0)
                if zero.any():
                    scientific_warnings.append(
                        f"{int(zero.sum())} of {n_bins} frequency bins have a noise "
                        "bias larger than the squared cross-spectrum amplitude; "
                        "intrinsic coherence is 0 there with an undefined "
                        "uncertainty."
                    )
                bad_intrinsic_error = ~np.isfinite(intrinsic_err) | (intrinsic_err < 0)
                intrinsic_err = np.where(bad_intrinsic_error, np.nan, intrinsic_err)
            coherence_units = {"freq": "Hz", "coherence": "1"}
            if coherence_err is not None:
                coherence_units["coherence_err"] = "1"
            if intrinsic is not None:
                coherence_units["intrinsic_coherence"] = "1"
                coherence_units["intrinsic_coherence_err"] = "1"
            result_data = {
                "name": output_name,
                "dt": float(cs.dt),
                "segment_size": float(cs.segment_size),
                "requested_segment_size": segment_size,
                "warnings": scientific_warnings,
                "selections": [
                    selection_record(event_list_1),
                    selection_record(event_list_2),
                ],
                # The FITS clock can promote this axis to longdouble. Its
                # tolist() retains NumPy scalars that FastAPI cannot encode.
                # Match the lag and cross-spectrum JSON projections.
                "freq": np.asarray(cs.freq, dtype=float).tolist(),
                "coherence": _finite_list(coherence_vals),
                "coherence_err": (
                    _finite_list(coherence_err) if coherence_err is not None else None
                ),
                "n_segments": int(cs.m) if hasattr(cs, "m") else None,
                "intrinsic_coherence": (
                    _finite_list(intrinsic_vals) if intrinsic_vals is not None else None
                ),
                "intrinsic_coherence_err": (
                    _finite_list(intrinsic_err) if intrinsic_err is not None else None
                ),
                "intrinsic_coherence_unavailable": intrinsic_unavailable,
                "intrinsic_adjust_bias": bool(intrinsic_adjust_bias),
                "metadata": {
                    "units": coherence_units,
                    "coherence_definition": "Ingram (2019) raw coherence max(|<C>|^2 - b^2, 0) / (<P1><P2>), b^2 the m-average noise bias, 0 above 500 averages, as Stingray 2.3 AveragedCrossspectrum.raw_coherence; 0 where the bias exceeds the cross power; uncertainty VN97 sqrt(2) g^2 (1 - g^2) / sqrt(g^2 m), at least 1/m",
                    "intrinsic_coherence_definition": "Vaughan & Nowak (1997) (|<C>|^2 - b^2) / ((<P1> - N1)(<P2> - N2)) from stingray.fourier.intrinsic_coherence; b^2 from Ingram (2019), 0 above 500 averages; uncertainty VN97 eq. 8 (high powers, high coherence); null where a power is within 3 sigma of its Poisson level; not clipped to [0, 1]",
                },
                "provenance": operation_provenance(
                    "timing_coherence",
                    input_source={
                        "kind": "event_list_pair",
                        "names": [event_list_1_name, event_list_2_name],
                        **(
                            {"dataset_ids": list(expected_dataset_ids)}
                            if expected_dataset_ids is not None
                            else {}
                        ),
                        "selections": [
                            selection_record(event_list_1),
                            selection_record(event_list_2),
                        ],
                    },
                    parameters={
                        "dt": float(cs.dt),
                        "segment_size": float(cs.segment_size),
                        "requested_segment_size": segment_size,
                        "coherence_estimator": "raw_noise_bias_corrected_with_n_averaged",
                        "intrinsic_coherence_estimator": (
                            None
                            if intrinsic is None
                            else "vaughan_nowak_1997_adjusted_bias"
                            if intrinsic_adjust_bias
                            else "vaughan_nowak_1997"
                        ),
                        "intrinsic_adjust_bias": bool(intrinsic_adjust_bias),
                        "output_name": output_name,
                    },
                ),
            }

            return self._timing_result(
                output_name,
                result_data,
                "Coherence calculated",
                scientific_warnings,
            )

        except Exception as e:
            result = self.handle_error(
                e,
                "Calculating coherence",
                event_list_1=event_list_1_name,
                event_list_2=event_list_2_name,
                dt=dt,
                segment_size=segment_size,
            )
            result["warnings"] = scientific_warnings
            return result
