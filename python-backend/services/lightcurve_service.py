"""
Lightcurve service for lightcurve operations.

Handles creation and manipulation of lightcurves.
"""

from copy import deepcopy
import hashlib
import os
from pathlib import PurePath
from typing import Any, Dict, List, Optional

import numpy as np
from astropy.io import fits
from stingray import Lightcurve
from stingray.gti import cross_two_gtis

from .analysis_helpers import collect_warnings, event_gtis
from models.event_selection import EventSelection

from .base_service import BaseService
from .curve_corrections import rebin_corrections
from .curve_exposure import accepted_bins, require_curve_samples
from .scientific_compatibility import (
    binned_gti_mask,
    compatible_event_lightcurve,
    rebin_lightcurve_with_standard_errors,
)
from .lightcurve_files import (
    LightcurveFileError,
    describe_lightcurve_hdus,
    read_lightcurve_fits,
)
from .spectrum_products import attach_spectrum_identity, input_snapshot
from .utility_helpers import open_verified_read_grant, validate_derived_name

# Cap on points transferred for plotting. The full-resolution Lightcurve stays
# in StateManager; only the JSON payload is strided.
DEFAULT_MAX_PLOT_POINTS = 200_000


def _require_lightcurve_destination(name):
    # Stored names are project keys. Keep established labels (including
    # punctuation and spaces) but never write an empty or invisible key.
    if not isinstance(name, str) or not name.strip():
        raise ValueError("Provide a nonblank light curve name")


def _decimate_for_plot(time, counts, max_points):
    """Stride-decimate arrays for display. Returns (time, counts, stride).

    max_points: Cap on points in the JSON payload; None or 0 sends full resolution.
    """
    n = len(time)
    if not max_points or max_points < 0 or n <= max_points:
        return time, counts, 1
    stride = int(np.ceil(n / max_points))
    return time[::stride], counts[::stride], stride


def _preview_statistics(curve, stride, *, include_stats=False):
    """Describe the full accepted grid while preserving the original plot rows."""
    result = {}
    counts = curve.counts
    if getattr(curve, "exposure_accepted", None) is not None:
        valid = accepted_bins(curve)
        if not valid.all():
            shown = valid[::stride]
            result["n_accepted"] = int(np.count_nonzero(valid))
            result["plot_exposure_accepted"] = shown.tolist()
            if stride > 1 and len(shown) > 1:
                # A rejected bin may fall entirely between plotted samples.
                blocks = valid[: (len(shown) - 1) * stride].reshape(-1, stride)
                skipped = ~blocks[:, 1:].all(axis=1)
                if skipped.any():
                    result["plot_gap_before"] = [False, *skipped.tolist()]
            if not result["n_accepted"]:
                return result
            counts = counts[valid]
    result["count_rate_mean"] = float(np.mean(counts / curve.dt))
    if include_stats:
        result["count_stats"] = {
            "mean": float(np.mean(counts)),
            "std": float(np.std(counts)),
            "min": float(np.min(counts)),
            "max": float(np.max(counts)),
        }
    return result


def _validated_gtis(value: Any, label: str) -> np.ndarray:
    """Require explicit, finite, ordered observing intervals before binning."""
    try:
        intervals = np.asarray(value, dtype=np.longdouble)
    except (TypeError, ValueError) as exception:
        raise ValueError(
            f"{label} must have shape (N, 2) with numeric bounds"
        ) from exception
    if intervals.size == 0:
        raise ValueError(f"{label} must be a non-empty array of intervals")
    if intervals.ndim != 2 or intervals.shape[1] != 2:
        raise ValueError(f"{label} must have shape (N, 2)")
    if not np.isfinite(intervals).all():
        raise ValueError(f"{label} bounds must be finite")
    if np.any(intervals[:, 1] <= intervals[:, 0]):
        raise ValueError(f"{label} must have start < stop for every interval")
    if np.any(intervals[1:, 0] < intervals[:-1, 0]):
        raise ValueError(f"{label} must be ordered by start time")
    if np.any(intervals[1:, 0] < intervals[:-1, 1]):
        raise ValueError(f"{label} intervals must not overlap")
    return intervals


def _result_identity(
    lightcurve: Any, result_id: str, session_id: str
) -> dict[str, Any]:
    """Read a detached calculation record, preserving legacy handles honestly."""
    recorded = getattr(lightcurve, "result_identity", None)
    if recorded is not None:
        if not isinstance(recorded, dict) or recorded.get("result_id") != result_id:
            raise ValueError("The stored light curve has inconsistent result identity")
        return deepcopy(recorded)
    return {
        "schema": "stingray-explorer.lightcurve-result.v1",
        "result_id": result_id,
        "backend_session_id": session_id,
        "operation": "unrecorded_lightcurve",
        "inputs": [],
        "parameters": {},
        "warnings": [
            "The original creation parameters were not recorded for this light curve."
        ],
        "provenance": {},
    }


def _array_digest(values: np.ndarray) -> str:
    """Fingerprint actual float64 numeric inputs without retaining duplicate arrays."""
    canonical = np.ascontiguousarray(values, dtype="<f8")
    return hashlib.sha256(memoryview(canonical)).hexdigest()


class LightcurveService(BaseService):
    """
    Service for Lightcurve operations.

    Handles creation and manipulation of lightcurves without any UI dependencies.
    """

    def create_lightcurve_from_event_list(
        self,
        event_list_name: str,
        dt: float,
        output_name: str,
        gti: Optional[List[List[float]]] = None,
        max_points: Optional[int] = DEFAULT_MAX_PLOT_POINTS,
        selection: Optional[EventSelection] = None,
        expected_dataset_id: Optional[str] = None,
    ) -> Dict[str, Any]:
        """
        Create a Lightcurve from an EventList.

        Args:
            event_list_name: Name of the EventList in state
            dt: Time binning in seconds
            output_name: Name to save the lightcurve as
            gti: Optional ordered Good Time Intervals, intersected with the
                EventList's observing intervals. Only fully covered bins on
                the original light-curve grid are retained.
            max_points: Cap on points in the JSON payload; None or 0 sends full resolution.

        Returns:
            Result dictionary with lightcurve data
        """
        warning_messages: list[str] = []
        try:
            _require_lightcurve_destination(output_name)
            source = self.state.copy_event_data_with_identity(
                event_list_name, selection, expected_dataset_id=expected_dataset_id
            )
            if source is None:
                return self.create_result(
                    success=False,
                    data=None,
                    message=f"EventList '{event_list_name}' not found",
                    error=None,
                )

            event_list, dataset_id = source

            if not np.isfinite(dt) or dt <= 0:
                raise ValueError("dt must be finite and greater than zero")

            native_gtis = event_gtis(event_list)
            effective_gtis = native_gtis
            requested_gtis = None
            if gti is not None:
                requested_gtis = _validated_gtis(gti, "Requested GTIs")
                effective_gtis = cross_two_gtis(native_gtis, requested_gtis)
                if effective_gtis.size == 0:
                    raise ValueError(
                        "Requested GTIs have no overlap with the EventList GTIs"
                    )

            # Preserve the EventList's bin origin and instrument-compatible dt.
            # to_lc creates a detached Lightcurve, but does not remove gap bins
            # or carry all timing metadata from its input.
            with collect_warnings(warning_messages):
                lc = compatible_event_lightcurve(event_list, dt)
            if len(lc.time) == 0:
                raise ValueError(
                    "The GTI selection contains no complete light-curve bins"
                )
            lc.gti = effective_gtis.copy()
            # Stingray's default mask permits a 0.1%-of-dt boundary tolerance.
            # Permit only floating-point roundoff here: e.g. a nominal final
            # edge at 64 s can be slightly above 64 when dt=0.001 is represented
            # in binary. This does not admit observably partial boundary bins.
            rounding_scale = max(
                1.0,
                float(np.max(np.abs(lc.time))),
                float(np.max(np.abs(effective_gtis))),
            )
            rounding_epsilon = 4 * np.finfo(lc.time.dtype).eps * rounding_scale / lc.dt
            # No padding is needed when the origin and half steps are
            # exact multiples of the coarsest timestamp spacing. Even
            # one representable step can put a photon outside a GTI.
            spacing = np.spacing(lc.time.dtype.type(rounding_scale))
            exact_grid = native_gtis[0, 0] % spacing == 0 and (lc.dt / 2) % spacing == 0
            if exact_grid or rounding_epsilon >= 0.001:
                rounding_epsilon = 0.0
            good_bins = binned_gti_mask(
                lc.time, effective_gtis, dt=lc.dt, epsilon=rounding_epsilon
            )
            if not np.any(good_bins):
                raise ValueError(
                    "The GTI selection contains no complete light-curve bins"
                )
            kept_indices = np.flatnonzero(good_bins)
            # Consecutive original-grid bins form one observed interval. Keep
            # separate runs separate: joining filtered arrays would turn gaps
            # into exposure. Clip only machine-roundoff edge differences back
            # to the selected intervals.
            run_starts = np.r_[0, np.flatnonzero(np.diff(kept_indices) > 1) + 1]
            run_stops = np.r_[run_starts[1:] - 1, len(kept_indices) - 1]
            lc = lc.apply_mask(good_bins, inplace=True)
            kept_times = np.asarray(lc.time, dtype=np.longdouble)
            half_bin = np.longdouble(lc.dt) / 2
            bin_exposure = np.column_stack(
                (kept_times[run_starts] - half_bin, kept_times[run_stops] + half_bin)
            )
            lc.gti = cross_two_gtis(bin_exposure, effective_gtis)
            lc.tstart = lc.gti[0, 0]
            lc.tseg = lc.gti[-1, 1] - lc.gti[0, 0]
            # Record the unrounded selection separately from actual binned
            # exposure. Decimal strings preserve extended-precision bounds and
            # remain safe to serialize as ordinary application metadata.
            lc.gti_selection = {
                "input_event_list": event_list_name,
                "bin_policy": "retain_complete_original_grid_bins",
                "boundary_encoding": "decimal_seconds",
                "requested_gti": (
                    requested_gtis.astype(str).tolist()
                    if requested_gtis is not None
                    else None
                ),
                "intersected_gti": effective_gtis.astype(str).tolist(),
            }
            for attribute in (
                "timesys",
                "timeref",
                "ephem",
                "mission",
                "instr",
                "header",
            ):
                setattr(lc, attribute, deepcopy(getattr(event_list, attribute, None)))

            identity = attach_spectrum_identity(
                lc,
                operation="lightcurve_from_event_list",
                backend_session_id=self.state.session_id,
                inputs=[input_snapshot(event_list_name, event_list, dataset_id)],
                parameters={
                    "requested_dt": float(dt),
                    "dt": float(lc.dt),
                    "output_name": output_name,
                    "gti": requested_gtis.astype(float).tolist()
                    if requested_gtis is not None
                    else None,
                    "gti_selection": deepcopy(lc.gti_selection),
                },
                warnings=warning_messages,
                result_kind="lightcurve",
            )

            # Prepare response data
            plot_time, plot_counts, stride = _decimate_for_plot(
                lc.time, lc.counts, max_points
            )
            lc_data = {
                "name": output_name,
                "time": plot_time.astype(float).tolist(),
                "counts": plot_counts.astype(float).tolist(),
                "dt": float(lc.dt),
                "n_bins": len(lc.time),
                "plot_stride": stride,
                "time_range": [float(lc.time.min()), float(lc.time.max())],
                "count_rate_mean": float(np.mean(lc.counts / lc.dt)),
                **deepcopy(identity),
            }

            # Validate the complete result before publishing a stored product.
            # In particular, an empty selection must never leave a broken LC
            # behind when deriving time_range fails.
            # Legacy requests may omit the expected ID. The captured ID is
            # still required at publication if the source name was reused.
            with self.state.guard_event_source(event_list_name, dataset_id):
                if not self.state.add_lightcurve_data_if_absent(output_name, lc):
                    raise ValueError(
                        f"Lightcurve '{output_name}' already exists; choose a new output name"
                    )

            return self.create_result(
                success=True,
                data=lc_data,
                message=f"Lightcurve '{output_name}' created (dt={lc.dt}s, {len(lc.time)} bins)",
                warnings=deepcopy(identity["warnings"]),
            )

        except Exception as e:
            result = self.handle_error(
                e, "Creating lightcurve", event_list=event_list_name, dt=dt
            )
            result["warnings"] = warning_messages
            return result

    def create_lightcurve_from_arrays(
        self,
        times: List[float],
        counts: List[float],
        dt: float,
        output_name: str,
    ) -> Dict[str, Any]:
        """
        Create a Lightcurve from time and count arrays.

        Args:
            times: Array of time values
            counts: Array of count values
            dt: Time binning in seconds
            output_name: Name to save the lightcurve as

        Returns:
            Result dictionary with lightcurve data
        """
        warning_messages: list[str] = []
        try:
            _require_lightcurve_destination(output_name)
            times_arr = np.asarray(times, dtype=float).copy()
            counts_arr = np.asarray(counts, dtype=float).copy()
            if not np.isfinite(dt) or dt <= 0:
                raise ValueError("dt must be finite and greater than zero")
            if (
                times_arr.ndim != 1
                or counts_arr.ndim != 1
                or times_arr.size == 0
                or times_arr.size != counts_arr.size
                or not np.isfinite(times_arr).all()
                or not np.isfinite(counts_arr).all()
            ):
                raise ValueError(
                    "Time and count arrays must be nonempty, finite and aligned"
                )

            with collect_warnings(warning_messages):
                lc = Lightcurve(times_arr, counts_arr, dt=dt, skip_checks=True)

            identity = attach_spectrum_identity(
                lc,
                operation="lightcurve_from_arrays",
                backend_session_id=self.state.session_id,
                inputs=[
                    {
                        "name": "input arrays",
                        "kind": "arrays",
                        "n_bins": len(times_arr),
                        "time_range": [
                            float(np.min(times_arr)),
                            float(np.max(times_arr)),
                        ],
                        "time_sha256": _array_digest(times_arr),
                        "counts_sha256": _array_digest(counts_arr),
                        "numeric_encoding": "little-endian float64",
                    }
                ],
                parameters={
                    "requested_dt": float(dt),
                    "dt": float(lc.dt),
                    "output_name": output_name,
                },
                warnings=warning_messages,
                result_kind="lightcurve",
                input_kind="arrays",
            )

            lc_data = {
                "name": output_name,
                "time": lc.time.astype(float).tolist(),
                "counts": lc.counts.astype(float).tolist(),
                "dt": float(lc.dt),
                "n_bins": len(lc.time),
                **deepcopy(identity),
            }

            if not self.state.add_lightcurve_data_if_absent(output_name, lc):
                raise ValueError(
                    f"Lightcurve '{output_name}' already exists; choose a new output name"
                )

            return self.create_result(
                success=True,
                data=lc_data,
                message=f"Lightcurve '{output_name}' created from arrays",
                warnings=deepcopy(identity["warnings"]),
            )

        except Exception as e:
            result = self.handle_error(e, "Creating lightcurve from arrays", dt=dt)
            result["warnings"] = warning_messages
            return result

    def rebin_lightcurve(
        self,
        name: str,
        rebin_factor: float,
        output_name: str,
        max_points: Optional[int] = DEFAULT_MAX_PLOT_POINTS,
        expected_result_id: Optional[str] = None,
    ) -> Dict[str, Any]:
        """
        Rebin a lightcurve.

        Args:
            name: Name of the lightcurve to rebin
            rebin_factor: Rebinning factor
            output_name: Name for the rebinned lightcurve
            max_points: Cap on points in the JSON payload; None or 0 sends full resolution.

        Returns:
            Result dictionary with rebinned lightcurve data
        """
        warning_messages: list[str] = []
        try:
            _require_lightcurve_destination(output_name)
            source = self.state.copy_lightcurve_data_with_identity(
                name, expected_result_id=expected_result_id
            )
            if source is None:
                return self.create_result(
                    success=False,
                    data=None,
                    message=f"Lightcurve '{name}' not found",
                    error=None,
                )

            lightcurve, parent_id = source
            require_curve_samples(lightcurve, errors=True)
            if not np.isfinite(rebin_factor) or rebin_factor <= 0:
                raise ValueError("rebin_factor must be finite and greater than zero")
            parent_identity = _result_identity(
                lightcurve, parent_id, self.state.session_id
            )
            warning_messages.extend(parent_identity.get("warnings", []))
            # stingray's first positional param is dt_new (absolute); we promise
            # factor semantics, so pass f= explicitly.
            with collect_warnings(warning_messages):
                rebinned_lc, uncertainty_workaround = (
                    rebin_lightcurve_with_standard_errors(lightcurve, rebin_factor)
                )
                rebin_corrections(
                    lightcurve, rebinned_lc, rebin_factor, warning_messages
                )
            if not float(rebin_factor).is_integer():
                # Weighted sums of shared photons are no longer independent
                # Poisson draws, even if some resulting sums are integers.
                rebinned_lc.err_dist = "gauss"
                warning_messages.append(
                    "Fractional rebinning shares input bins between adjacent samples. "
                    "The propagated standard errors exclude correlations between bins. "
                    "Use whole-bin factors for Poisson analysis."
                )
            # Stingray constructs a fresh object but does not carry these
            # scientific metadata fields across, and its GTIs retain fractional
            # tail exposure even when rebinning discarded the last partial bin.
            for attribute in (
                "timesys",
                "timeref",
                "ephem",
                "mission",
                "instr",
                "header",
                "gti_selection",
            ):
                if hasattr(lightcurve, attribute):
                    setattr(
                        rebinned_lc, attribute, deepcopy(getattr(lightcurve, attribute))
                    )
            rebinned_times = np.asarray(rebinned_lc.time, dtype=np.longdouble)
            half_bin = np.longdouble(rebinned_lc.dt) / 2
            retained_exposure = []
            for start, stop in rebinned_lc.gti:
                inside = rebinned_times[
                    (rebinned_times >= start) & (rebinned_times < stop)
                ]
                if inside.size:
                    retained_exposure.append(
                        [
                            max(start, inside[0] - half_bin),
                            min(stop, inside[-1] + half_bin),
                        ]
                    )
            rebinned_lc.gti = np.asarray(retained_exposure, dtype=np.longdouble)
            rebinned_lc.tstart = rebinned_lc.gti[0, 0]
            rebinned_lc.tseg = rebinned_lc.gti[-1, 1] - rebinned_lc.gti[0, 0]

            identity = attach_spectrum_identity(
                rebinned_lc,
                operation="lightcurve_rebin",
                backend_session_id=self.state.session_id,
                inputs=deepcopy(parent_identity["inputs"]),
                parameters={
                    "name": name,
                    "rebin_factor": float(rebin_factor),
                    "legacy_uncertainty_workaround": uncertainty_workaround,
                    "dt": float(rebinned_lc.dt),
                    "output_name": output_name,
                },
                warnings=warning_messages,
                parent=(parent_identity, name),
                result_kind="lightcurve",
                input_kind="lightcurve",
            )

            plot_time, plot_counts, stride = _decimate_for_plot(
                rebinned_lc.time, rebinned_lc.counts, max_points
            )
            lc_data = {
                "name": output_name,
                "time": plot_time.astype(float).tolist(),
                "counts": plot_counts.astype(float).tolist(),
                "dt": float(rebinned_lc.dt),
                "n_bins": len(rebinned_lc.time),
                "plot_stride": stride,
                **_preview_statistics(rebinned_lc, stride),
                **deepcopy(identity),
            }

            with self.state.guard_lightcurve_source(name, parent_id):
                if not self.state.add_lightcurve_data_if_absent(output_name, rebinned_lc):
                    raise ValueError(
                        f"Lightcurve '{output_name}' already exists; choose a new output name"
                    )

            return self.create_result(
                success=True,
                data=lc_data,
                message=f"Lightcurve rebinned (factor={rebin_factor})",
                warnings=deepcopy(identity["warnings"]),
            )

        except Exception as e:
            result = self.handle_error(
                e, "Rebinning lightcurve", name=name, rebin_factor=rebin_factor
            )
            result["warnings"] = warning_messages
            return result

    def get_lightcurve_data(
        self, name: str, max_points: Optional[int] = DEFAULT_MAX_PLOT_POINTS,
        expected_result_id: Optional[str] = None,
    ) -> Dict[str, Any]:
        """
        Get lightcurve data for plotting.

        Args:
            name: Name of the lightcurve
            max_points: Cap on points in the JSON payload; None or 0 sends full resolution.

        Returns:
            Result dictionary with lightcurve data
        """
        try:
            source = self.state.copy_lightcurve_data_with_identity(
                name, expected_result_id=expected_result_id
            )
            if source is None:
                return self.create_result(
                    success=False,
                    data=None,
                    message=f"Lightcurve '{name}' not found",
                    error=None,
                )

            lc, result_id = source
            identity = _result_identity(lc, result_id, self.state.session_id)

            plot_time, plot_counts, stride = _decimate_for_plot(
                lc.time, lc.counts, max_points
            )
            lc_data = {
                "name": name,
                "time": plot_time.astype(float).tolist(),
                "counts": plot_counts.astype(float).tolist(),
                "dt": float(lc.dt),
                "n_bins": len(lc.time),
                "plot_stride": stride,
                "time_range": [float(lc.time.min()), float(lc.time.max())],
                **_preview_statistics(lc, stride, include_stats=True),
                **deepcopy(identity),
            }

            return self.create_result(
                success=True,
                data=lc_data,
                message=f"Lightcurve '{name}' data retrieved",
                warnings=deepcopy(identity["warnings"]),
            )

        except Exception as e:
            return self.handle_error(e, "Getting lightcurve data", name=name)

    def inspect_lightcurve_file(
        self, file_path: str, file_grant: str
    ) -> Dict[str, Any]:
        """Describe the light-curve tables in a natively selected FITS file."""
        try:
            with open_verified_read_grant(file_path, file_grant) as granted:
                granted.stream.seek(0)
                with fits.open(granted.stream, memmap=False) as hdul:
                    tables = describe_lightcurve_hdus(hdul)
            if not tables:
                raise LightcurveFileError(
                    "This file has no light-curve table: no extension has a TIME "
                    "column and a RATE, RATE1 or COUNTS column."
                )
            return self.create_result(
                success=True,
                data={"tables": tables},
                message=f"Found {len(tables)} light-curve table(s)",
            )
        except Exception as error:
            return self.handle_error(error, "Inspecting a light-curve file")

    def load_lightcurve_file(
        self,
        file_path: str,
        file_grant: str,
        output_name: str,
        hdu: Optional[Any] = None,
        rate_column: Optional[str] = None,
        band: Optional[int] = None,
        mjdref: Optional[float] = None,
        max_points: Optional[int] = DEFAULT_MAX_PLOT_POINTS,
        fracexp_limit: float = 0.9,
    ) -> Dict[str, Any]:
        """Store a light curve read from a natively selected mission FITS file."""
        try:
            problem = validate_derived_name(output_name)
            if problem:
                raise ValueError(problem)
            with open_verified_read_grant(file_path, file_grant) as granted:
                # Astropy may close the stream it reads. Keep the granted
                # descriptor open to verify the same file after both passes.
                descriptor = granted.stream.fileno()
                before = os.fstat(descriptor)
                changed = "The selected light curve changed while reading. Select it again."
                if before.st_size != granted.size_bytes:
                    raise LightcurveFileError(changed)
                digest = hashlib.sha256()
                remaining = granted.size_bytes
                while remaining:
                    block = granted.stream.read(min(remaining, 1 << 20))
                    if not block:
                        raise LightcurveFileError(changed)
                    digest.update(block)
                    remaining -= len(block)
                with os.fdopen(os.dup(descriptor), "rb") as stream:
                    lc, provenance, warnings = read_lightcurve_fits(
                        stream,
                        hdu=hdu,
                        rate_column=rate_column,
                        band=band,
                        mjdref=mjdref,
                        fracexp_limit=fracexp_limit,
                    )
                after = os.fstat(descriptor)
                if (
                    before.st_size != after.st_size
                    or before.st_mtime_ns != after.st_mtime_ns
                    or before.st_ctime_ns != after.st_ctime_ns
                ):
                    raise LightcurveFileError(changed)
                source_name = PurePath(str(granted.path)).name

            source = {
                "kind": "fits_file",
                "source_name": source_name,
                "sha256": digest.hexdigest(),
                **provenance,
            }
            identity = attach_spectrum_identity(
                lc,
                operation="lightcurve_from_fits",
                backend_session_id=self.state.session_id,
                inputs=[source],
                parameters={
                    "output_name": output_name,
                    "hdu": hdu,
                    "rate_column": rate_column,
                    "band": band,
                    "mjdref": mjdref,
                    "dt": float(lc.dt),
                },
                warnings=warnings,
                result_kind="lightcurve",
                input_kind="file",
            )
            plot_time, plot_counts, stride = _decimate_for_plot(
                lc.time, lc.counts, max_points
            )
            lc_data = {
                "name": output_name,
                "time": plot_time.astype(float).tolist(),
                "counts": plot_counts.astype(float).tolist(),
                "dt": float(lc.dt),
                "n_bins": len(lc.time),
                "plot_stride": stride,
                "time_range": [float(lc.time.min()), float(lc.time.max())],
                **_preview_statistics(lc, stride),
                **deepcopy(identity),
            }
            if not self.state.add_lightcurve_data_if_absent(output_name, lc):
                raise ValueError(
                    f"Lightcurve '{output_name}' already exists; choose a new output name"
                )
            return self.create_result(
                success=True,
                data=lc_data,
                message=(
                    f"Loaded light curve '{output_name}' from {source_name} "
                    f"({len(lc.time)} bins of {lc.dt} s)"
                ),
                warnings=warnings,
            )
        except Exception as error:
            return self.handle_error(error, "Loading a light-curve file")

    def list_lightcurves(self) -> Dict[str, Any]:
        """List all loaded lightcurves."""
        try:
            summaries = []
            for name in self.state.list_lightcurve_names():
                source = self.state.copy_lightcurve_data_with_identity(name)
                if source is None:
                    continue
                lc, result_id = source
                summaries.append(
                    {
                        "name": name,
                        "n_bins": len(lc.time),
                        "dt": float(lc.dt),
                        "time_range": [float(lc.time.min()), float(lc.time.max())],
                        **_result_identity(lc, result_id, self.state.session_id),
                    }
                )

            return self.create_result(
                success=True,
                data=summaries,
                message=f"Found {len(summaries)} lightcurve(s)",
            )

        except Exception as e:
            return self.handle_error(e, "Listing lightcurves")

    def delete_lightcurve(self, name: str, expected_result_id: Optional[str] = None) -> Dict[str, Any]:
        """Delete a lightcurve from state."""
        try:
            with self.state.guard_lightcurve_source(name, expected_result_id):
                if not self.state.remove_lightcurve_data(name):
                    return self.create_result(
                        success=False,
                        data=None,
                        message=f"Lightcurve '{name}' not found",
                        error=None,
                    )

            return self.create_result(
                success=True,
                data={"name": name},
                message=f"Lightcurve '{name}' deleted",
            )

        except Exception as e:
            return self.handle_error(e, "Deleting lightcurve", name=name)
