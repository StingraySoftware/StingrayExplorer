"""
Dead-time service for dead-time model and FAD corrections.

Implemented per docs/superpowers/plans/2026-07-29-quicklook-remaining-pages.md.
"""

from copy import copy
from typing import Any, Dict, List, Optional

import numpy as np
from stingray import AveragedPowerspectrum, EventList
from stingray.deadtime.fad import FAD
from stingray.gti import generate_indices_of_segment_boundaries_unbinned
from stingray.utils import fix_segment_size_to_integer_samples

from models.event_selection import EventSelection

from .energy_grid import fft_segment_bytes, segment_counts
from .event_selection import selection_record
from .analysis_helpers import (
    analysis_event_copy,
    collect_warnings,
    common_gtis,
    finite_list,
    has_paired_fft_segment,
    isolate_fft_gtis,
    localize_fft_clock,
    overlap_error,
    pair_binning_error,
    segment_size_error,
)
from .base_service import BaseService
from .job_memory import JobMemoryBudget, MIB
from .scientific_compatibility import (
    cached_zhang_deadtime_model,
    compatible_event_dt,
    correct_pds_deadtime,
    stored_gti,
)
from .spectrum_products import input_snapshot
from .stored_results import deadtime_units, output_name_error, publish_record, stored_result_field

# Below this many averaged segments the FAD correction is unreliable
# (Bachetti & Huppenkothen 2018 / stingray docstring recommendation).
MIN_FAD_SEGMENTS = 30
FAD_TOLERANCE = 0.05  # Stingray default, a fraction of the theoretical scatter.


def _deadtime_grid_error(gti, duration, dt, *, sigma, budget: int) -> Optional[str]:
    """Estimate one FFT, live segment indexes and the model or FAD kernel.

    Include returned frequency columns, copied powers, phase arrays and
    Python list storage in addition to the segment index dictionaries.
    """
    paired = sigma is not None
    with np.errstate(over="ignore"):
        bins = np.rint(np.longdouble(duration) / dt)
        windows = np.sum(segment_counts(np.asarray(gti, dtype=np.longdouble), duration))
        estimates = [
            # The model also retains and serializes both standard-error
            # columns, including temporary copies for named publication.
            (bins * (384 if paired else 320), "time bins", "Increase dt or shorten the segment"),
            (fft_segment_bytes(windows, paired=paired), "segment boundaries",
             "Use longer segments or a shorter time selection"),
        ]
        if paired:
            # Four arrays for a Gaussian kernel spanning ±4 sigma.
            estimates.append(((8 * sigma + 1) * 32, "FAD smoothing", "Reduce the smoothing sigma"))
        else:
            # Zhang samples up to the largest positive frequency in Hz,
            # even if the original PDS has only a handful of frequencies.
            samples = max(10, np.ceil(np.longdouble(0.5) / dt))
            estimates.append((samples * 64, "Zhang model frequencies", "Increase dt"))
        if sum(size for size, *_ in estimates) > budget:
            _, axis, advice = max(estimates, key=lambda item: item[0])
            return (
                f"The dead-time grid exceeds the job memory budget ({budget // MIB:,} MiB). "
                f"The largest allocation is for {axis}. {advice}."
            )
    return None


def _check_fad_smoothing(sigma: float, warnings: List[str]) -> None:
    """Preflight the same discrete Gaussian that Stingray applies per segment."""
    # Match SciPy's float multiplication and division. At the theoretical
    # threshold, sigma squared can round down to a subnormal whose reciprocal
    # overflows. The Gaussian coefficient must be finite even at offset zero.
    sigma_squared = sigma * sigma
    if sigma <= 0 or sigma_squared == 0 or not np.isfinite(0.5 / sigma_squared):
        raise ValueError("FAD smoothing sigma is too small for a finite Gaussian kernel.")
    # Four-sigma truncation on each side. Bound the offset grid, squared
    # offsets, exponent and weights before even converting the radius to int.
    budget = JobMemoryBudget(1).worker_budget_bytes
    if sigma > budget / (8 * 4 * 8):
        raise ValueError(
            "The FAD smoothing kernel exceeds the job memory budget. "
            "Reduce the smoothing sigma in frequency bins."
        )
    if int(4 * sigma + 0.5) == 0:
        warnings.append(
            f"FAD sigma is {sigma:.6g} frequency bins. The Gaussian kernel spans "
            "only the centre bin, so no smoothing occurs. Near-zero Fourier "
            "differences can make the correction unstable. Review the smoothing "
            "width or use longer segments with the default width."
        )


def _nustar_module(events) -> Optional[str]:
    mission = str(getattr(events, "mission", "")).strip().lower()
    instrument = str(getattr(events, "instr", "")).strip().upper()
    if mission == "nustar" and instrument in ("FPMA", "FPMB"):
        return f"NuSTAR {instrument}"
    return None


def _nustar_local_clock(events):
    return (
        _nustar_module(events) is not None
        and str(getattr(events, "timesys", "")).strip().upper() == "TT"
        and str(getattr(events, "timeref", "")).strip().upper() == "LOCAL"
    )


def _single_counter(events) -> Optional[str]:
    """Identify a single physical counter from known instrument metadata.

    Detector numbers alone are local to the instrument. For example NuSTAR
    FPMA and FPMB can both contain DET_ID 0, and all four chips in a module
    share that module's dead time. A mixed list can also include
    counters outside the common exposure, so do not infer a conflict there.
    """
    module = _nustar_module(events)
    if module:
        return module
    mission = str(getattr(events, "mission", "")).strip().lower()
    instrument = str(getattr(events, "instr", "")).strip().lower()
    if mission in ("xte", "rxte") and instrument == "pca":
        label, valid = "RXTE PCA PCU", range(5)
    elif mission == "astrosat" and instrument in ("laxpc", "laxpc1", "laxpc2", "laxpc3"):
        label, valid = "AstroSat LAXPC", range(1, 4)
    else:
        return None

    column = getattr(events, "detector_id", None)
    ids = np.asarray(column)
    if (
        ids.shape != (len(events.time),)
        or ids.dtype.kind not in "iu"
        or np.ma.is_masked(column)
    ):
        return None
    counter = int(ids.min())
    if counter in valid and ids.max() == counter:
        return f"{label} {counter}"
    return None


def _gti_exposure(event_list) -> float:
    """Total good time in seconds (sum of GTI durations, not last - first).

    EventList.gti is auto-derived from the event times when it was never set,
    so this is always defined for a non-empty list.
    """
    gti = np.atleast_2d(np.asarray(event_list.gti, dtype=float))
    return float(np.sum(gti[:, 1] - gti[:, 0]))


def _finite_or_none(value) -> Optional[float]:
    """Coerce a stingray-meta scalar to a JSON-safe float, or None.

    Every array column in this service is sanitized with `finite_list`, but
    scalars pulled straight out of `results.meta` are not. FAD's smoothed
    Fourier difference (`smooth_real`) can be exactly zero -- e.g. when the
    two inputs are byte-identical -- which turns `fad_delta` (and, in
    principle, any other meta scalar derived from that same division) into
    NaN. An unguarded `float(nan)` would pass success=True all the way to
    `json.dumps(..., allow_nan=False)` and blow up the response. This is the
    scalar equivalent of `finite_list`.
    """
    try:
        f = float(value)
    except (TypeError, ValueError):
        return None
    return f if np.isfinite(f) else None


def _detached_copy(event_list, intervals) -> EventList:
    """Give FAD detached, sorted photons inside the shared half-open GTIs.

    FAD assigns new GTIs on both inputs. Assigning GTIs alone does not
    exclude arrivals in the small endpoint tolerance of the Fourier grid.
    The detached wrapper shares arrays when no filtering is needed.
    """
    working = copy(event_list)
    working.gti = intervals.copy()
    return analysis_event_copy(working, filter_gtis=True)


class DeadtimeService(BaseService):
    """Service for dead-time correction operations."""

    def calculate_pds_correction(
        self,
        event_list_name: str,
        dt: float,
        segment_size: float,
        dead_time: float,
        background_rate: float = 0.0,
        limit_k: int = 200,
        selection: Optional[EventSelection] = None,
        output_name: Optional[str] = None,
        expected_dataset_id: Optional[str] = None,
    ) -> Dict[str, Any]:
        """
        Model-based (Zhang+95, non-paralyzable) dead-time correction of a PDS.

        Args:
            event_list_name: Name of the EventList in state
            dt: Time binning in seconds
            segment_size: Segment length in seconds for the averaged PDS
            dead_time: Detector dead time per event in seconds
            background_rate: Background count rate in counts/s
            limit_k: Number of terms in the Zhang+95 series expansion

        Returns:
            Result dictionary with uncorrected and corrected power spectra
        """
        warning_messages: List[str] = []
        try:
            if not self.state.has_event_data(event_list_name):
                return self.create_result(
                    success=False,
                    data=None,
                    message=f"EventList '{event_list_name}' not found",
                    error=None,
                )

            name_error = output_name_error(self.state, output_name)
            if name_error:
                return self.create_result(
                    success=False, data=None, message=name_error, error=None
                )
            if isinstance(limit_k, bool) or not isinstance(limit_k, (int, np.integer)) or limit_k <= 0:
                raise ValueError("limit_k must be a positive integer")
            if not np.isfinite(background_rate) or background_rate < 0:
                raise ValueError("background_rate must be finite and nonnegative")
            if not np.isfinite(dead_time) or dead_time <= 0:
                return self.create_result(
                    success=False,
                    data=None,
                    message=(
                        f"dead_time must be positive (got {dead_time}s); "
                        "there is nothing to correct for a zero dead time"
                    ),
                    error=None,
                )

            seg_error = segment_size_error(segment_size, dt)
            if seg_error:
                return self.create_result(
                    success=False, data=None, message=seg_error, error=None
                )

            captured = self.state.copy_event_data_with_identity(
                event_list_name, selection, expected_dataset_id=expected_dataset_id
            )
            if captured is None:
                return self.create_result(False, message="The original event list was deleted")
            selected_events, dataset_id = captured
            if _nustar_module(selected_events):
                warning_messages.append(
                    "NuSTAR detector-wide events and vetoes outside the selected source "
                    "can contribute dead time. The Zhang model uses the selected detected "
                    "rate plus the requested background_rate. Use a justified total rate "
                    "and the housekeeping-based livetime for exposure measurements."
                )
            if _nustar_local_clock(selected_events):
                warning_messages.append(
                    "The NuSTAR input uses the TT LOCAL spacecraft clock. Apply the mission "
                    "timing corrections before comparing periods with a Solar System ephemeris."
                )
            selected_n_events = (
                0 if selected_events.time is None else int(len(selected_events.time))
            )
            if selected_n_events == 0:
                return self.create_result(
                    success=False,
                    data=None,
                    message=f"EventList '{event_list_name}' contains no events",
                    error=None,
                )

            stored_gtis = stored_gti(selected_events)
            if stored_gtis is not None and np.asarray(stored_gtis).size == 0:
                return self.create_result(
                    success=False,
                    data=None,
                    message=(
                        f"EventList '{event_list_name}' has no good-time exposure; "
                        "cannot derive a count rate"
                    ),
                )
            # Stingray may accept a segment ending up to 10 microseconds
            # after a GTI stop. Never count an excluded endpoint photon.
            event_list = analysis_event_copy(selected_events, filter_gtis=True)
            gti_exposure = _gti_exposure(event_list)
            if gti_exposure <= 0:
                return self.create_result(
                    success=False,
                    data=None,
                    message=(
                        f"EventList '{event_list_name}' has no good-time exposure; "
                        "cannot derive a count rate"
                    ),
                    error=None,
                )
            with collect_warnings(warning_messages):
                actual_dt = compatible_event_dt(event_list, dt)
                actual_segment_size, _ = fix_segment_size_to_integer_samples(
                    segment_size, actual_dt
                )
                actual_error = segment_size_error(actual_segment_size, actual_dt)
                if actual_error:
                    raise ValueError(actual_error)
                if actual_segment_size > gti_exposure:
                    return self.create_result(
                        success=False,
                        data=None,
                        message=(
                            f"segment_size ({actual_segment_size:g}s) is longer than "
                            f"the total good-time exposure ({gti_exposure:.1f}s)"
                        ),
                        warnings=warning_messages,
                    )
                fft_origin = localize_fft_clock(
                    event_list.gti, actual_segment_size, event_list
                )
                grid_error = _deadtime_grid_error(
                    event_list.gti, actual_segment_size, actual_dt, sigma=None,
                    budget=JobMemoryBudget(1).worker_budget_bytes,
                )
                if grid_error:
                    return self.create_result(False, message=grid_error, warnings=warning_messages)
                guard = isolate_fft_gtis(actual_segment_size, warning_messages, event_list)
                # Match the event FFT's half-open complete segments and its
                # exclusion of intervals containing fewer than two photons.
                # This cheap preflight avoids upstream None-result dereferences
                # for fully screened, sparse, or too-fragmented observations.
                try:
                    usable_segment = any(
                        stop_index - start_index >= 2
                        for _, _, start_index, stop_index in (
                            generate_indices_of_segment_boundaries_unbinned(
                                event_list.time, event_list.gti, actual_segment_size
                            )
                        )
                    )
                except AssertionError as exception:
                    if "No GTIs" not in str(exception):
                        raise
                    usable_segment = False
                if not usable_segment:
                    return self.create_result(
                        success=False,
                        data=None,
                        message=(
                            "No complete segment contains at least two photons "
                            "inside the GTIs; shorten segment_size or choose an "
                            "observation with more events."
                        ),
                        warnings=warning_messages,
                    )
                # norm is hard-locked to "leahy": deadtime_correct() applies
                # `2 / model` assuming the Leahy white-noise level of 2.
                pds = AveragedPowerspectrum.from_events(
                    event_list, dt=actual_dt, segment_size=segment_size, norm="leahy"
                )

            # `nphots` is the mean photon count of the segments actually
            # accepted into the FFT. Counting all selected photons over the
            # full GTI exposure includes out-of-GTI photons, incomplete tails,
            # short GTIs and sparse segments which did not form this PDS.
            actual_dt = float(pds.dt)
            actual_segment_size = float(pds.n * pds.dt)
            n_segments = int(pds.m)
            n_events = int(round(float(pds.nphots) * n_segments))
            exposure = actual_segment_size * n_segments
            rate = float(pds.nphots) / actual_segment_size
            if not np.isclose(actual_segment_size, segment_size, rtol=1e-10, atol=0):
                warning_messages.append(
                    f"segment_size was rounded from {segment_size:g}s to "
                    f"{actual_segment_size:g}s to contain whole time bins."
                )
            if n_events != selected_n_events or not np.isclose(
                exposure, gti_exposure, rtol=1e-10, atol=0
            ):
                warning_messages.append(
                    f"{n_events} of the {selected_n_events} selected photons and "
                    f"{exposure:g}s of the {gti_exposure:g}s GTI exposure "
                    "contributed to the averaged PDS. The detected rate uses "
                    "only accepted complete segments; photons outside those "
                    "segments are excluded."
                )

            # stingray raises a bare ValueError from inside the numba model for
            # this; pre-empt it with a message naming the actual numbers.
            occupancy = (rate + background_rate) * dead_time
            if occupancy >= 1:
                return self.create_result(
                    success=False,
                    data=None,
                    message=(
                        "(rate + background_rate) x dead_time must be less than 1 "
                        "for a physical correction: detected rate "
                        f"{rate:.2f} c/s + background {background_rate:.2f} c/s "
                        f"over dead time {dead_time}s gives {occupancy:.2f}. "
                        "Lower the dead time or check the event list."
                    ),
                    error=None,
                    warnings=warning_messages,
                )

            with collect_warnings(warning_messages):
                corrected = correct_pds_deadtime(
                    pds,
                    dead_time=dead_time,
                    rate=rate,
                    background_rate=background_rate,
                    limit_k=limit_k,
                )

                # Evaluate the model on the identical grid even at zero
                # measured power, where inverting the correction gives 0/0.
                model = cached_zhang_deadtime_model(
                    pds.freq, dead_time, rate, actual_dt, limit_k, background_rate
                )
            if not np.isfinite(model).all() or np.any(model <= 0):
                warning_messages.append(
                    "The Zhang series returned nonpositive or nonfinite model power. "
                    "Check the rate, binning and number of correction terms."
                )

            result_data = {
                "freq": finite_list(pds.freq),
                "power_model": finite_list(model),
                "power_uncorrected": finite_list(pds.power),
                "power_corrected": finite_list(corrected.power),
                "rate": float(rate),
                "n_events": n_events,
                "exposure": exposure,
                "selected_n_events": selected_n_events,
                "gti_exposure": gti_exposure,
                "rate_population": "accepted_pds_segments",
                "n_segments": n_segments,
                "dt": actual_dt,
                "segment_size": actual_segment_size,
                "requested_dt": float(dt),
                "requested_segment_size": float(segment_size),
                "dead_time": float(dead_time),
                "background_rate": float(background_rate),
                "limit_k": int(limit_k),
                "norm": "leahy",
                "warnings": warning_messages,
                "selection": selection_record(event_list),
            }
            # Stingray propagates its periodogram standard errors with the
            # same factor as the powers. Keep undefined or unphysical
            # errors unavailable while preserving the original powers.
            for label, spectrum in (("uncorrected", pds), ("corrected", corrected)):
                errors = getattr(spectrum, "power_err", None)
                if errors is None:
                    continue
                values = np.ma.asarray(errors, dtype=float).filled(np.nan)
                if values.shape != np.shape(pds.freq):
                    warning_messages.append(f"The {label} power uncertainties are not aligned with the frequency grid.")
                    continue
                if np.any(np.isfinite(values) & (values < 0)):
                    warning_messages.append(
                        f"Some {label} power uncertainties are negative and are reported as unavailable."
                    )
                result_data[f"power_{label}_err"] = finite_list(np.where(values >= 0, values, np.nan))
            with self.state.guard_event_source(event_list_name, dataset_id):
                stored_error = publish_record(
                    self.state,
                    output_name,
                    result_data,
                    operation="deadtime_pds_correction",
                    input_source={
                        "kind": "event_list",
                        "name": event_list_name,
                        "dataset_id": dataset_id,
                        "selection": selection_record(event_list),
                        **({"inputs": [input_snapshot(event_list_name, selected_events, dataset_id)]}
                           if output_name is not None else {}),
                    },
                    parameters={
                        "dt": actual_dt,
                        "segment_size": actual_segment_size,
                        "requested_dt": float(dt),
                        "requested_segment_size": float(segment_size),
                        "dead_time": float(dead_time),
                        "background_rate": float(background_rate),
                        "limit_k": int(limit_k),
                        "norm": "leahy",
                        "model": "Zhang et al. (1995) non-paralyzable",
                        "fft_origin_s": fft_origin,
                        **guard,
                    },
                    units={
                        key: unit
                        for key, unit in deadtime_units("deadtime_pds_correction", result_data["norm"]).items()
                        if key in result_data
                    },
                )
            if stored_error:
                return self.create_result(
                    success=False,
                    data=None,
                    message=stored_error,
                    error=None,
                    warnings=warning_messages,
                )

            return self.create_result(
                success=True,
                data=result_data,
                message=(
                    f"Dead-time corrected PDS ({n_segments} segments, "
                    f"detected rate {rate:.1f} c/s)"
                ),
                warnings=warning_messages,
                **stored_result_field(self.state, output_name),
            )

        except Exception as e:
            result = self.handle_error(
                e,
                "Applying model dead-time correction",
                event_list=event_list_name,
                dt=dt,
                segment_size=segment_size,
                dead_time=dead_time,
            )
            result["warnings"] = warning_messages
            return result

    def calculate_fad_correction(
        self,
        event_list_1_name: str,
        event_list_2_name: str,
        dt: float,
        segment_size: float,
        norm: str = "frac",
        smoothing_length: Optional[float] = None,
        selection_1: Optional[EventSelection] = None,
        selection_2: Optional[EventSelection] = None,
        output_name: Optional[str] = None,
        expected_dataset_ids: Optional[tuple[Optional[str], Optional[str]]] = None,
    ) -> Dict[str, Any]:
        """
        Fourier Amplitude Difference correction from two independent detectors.

        Args:
            event_list_1_name: Name of the first detector's EventList
            event_list_2_name: Name of the second detector's EventList
            dt: Time binning in seconds
            segment_size: Segment length in seconds
            norm: Power spectrum normalization (frac/leahy/abs/none)
            smoothing_length: Sigma (standard deviation) of the Gaussian
                filter stingray uses to smooth the FAD diagnostic in
                frequency space, in units of frequency BINS (array samples)
                -- NOT seconds, despite the field name. stingray passes this
                value straight to `scipy.ndimage.gaussian_filter1d` on the
                per-segment power spectrum, whose bin spacing is
                df = 1/segment_size, so the physical smoothing width in Hz
                is smoothing_length / segment_size: the same numeric value
                smooths a different physical frequency range depending on
                segment_size. When left as None, stingray defaults to
                `3 * segment_size` (segment_size in seconds, reused verbatim
                as a bin count), which happens to give a
                segment_size-independent physical width of 3 Hz -- unlike
                any value supplied explicitly here.

        Returns:
            Result dictionary with FAD-corrected periodograms
        """
        try:
            for name in (event_list_1_name, event_list_2_name):
                if not self.state.has_event_data(name):
                    return self.create_result(
                        success=False,
                        data=None,
                        message=f"EventList '{name}' not found",
                        error=None,
                    )

            seg_error = segment_size_error(segment_size, dt) or output_name_error(
                self.state, output_name
            )
            if seg_error:
                return self.create_result(
                    success=False, data=None, message=seg_error, error=None
                )

            if norm not in ("leahy", "frac", "abs", "none"):
                raise ValueError("Unknown FAD normalization")
            if smoothing_length is not None and (
                not np.isfinite(smoothing_length) or smoothing_length <= 0
            ):
                raise ValueError("The smoothing length must be finite and positive")

            if event_list_1_name == event_list_2_name and (
                selection_1 is not None or selection_2 is not None
            ):
                return self.create_result(
                    success=False,
                    data=None,
                    message=(
                        "FAD needs two independent detectors observing the same "
                        "source simultaneously. Two selections of one EventList "
                        "come from the same detector and share its dead time, so "
                        "the Fourier amplitude difference cannot separate the "
                        "dead-time distortion from the source signal. Choose a "
                        "second detector's EventList (for example FPMA and FPMB); "
                        "each input can still take its own selection."
                    ),
                    error=None,
                )

            # A legacy draft may have a newly selected ID for just one counter.
            first, second = expected_dataset_ids or (None, None)
            a = self.state.copy_event_data_with_identity(
                event_list_1_name, selection_1, expected_dataset_id=first
            )
            b = self.state.copy_event_data_with_identity(
                event_list_2_name, selection_2, expected_dataset_id=second
            )
            if a is None or b is None:
                return self.create_result(False, message="An original detector event list was deleted")
            events1, first_id = a
            events2, second_id = b

            # Preflight the degenerate inputs stingray fails on cryptically
            # deep inside FAD (a bare IndexError/AssertionError/ZeroDivision
            # with no mention of which event list or GTI caused it):
            #   - an event list with no events at all -- note `EventList.time`
            #     is `None`, not an empty array, when the list is genuinely
            #     empty, so `len(events.time)` cannot be used directly here.
            #   - an event list with events but zero good-time exposure (e.g.
            #     a fully-screened observation with `gti` reduced to zero
            #     rows).
            for name, events in (
                (event_list_1_name, events1),
                (event_list_2_name, events2),
            ):
                n_events = 0 if events.time is None else len(events.time)
                if n_events == 0:
                    return self.create_result(
                        success=False,
                        data=None,
                        message=f"EventList '{name}' contains no events",
                        error=None,
                    )
                if _gti_exposure(events) <= 0:
                    return self.create_result(
                        success=False,
                        data=None,
                        message=(
                            f"EventList '{name}' has no good-time exposure "
                            "(its GTI is empty); cannot compute the FAD "
                            "diagnostic"
                        ),
                        error=None,
                    )

            # FAD rounds the number of bins for its FFT but uses the supplied
            # duration for each event histogram. Give both the identical grid.
            requested_segment_size = float(segment_size)
            segment_size = float(np.rint(segment_size / dt) * dt)
            ovl_error = pair_binning_error(events1, events2, dt) or overlap_error(
                events1, events2, segment_size
            )
            if ovl_error:
                return self.create_result(
                    success=False, data=None, message=ovl_error, error=None
                )

            # Keep the existing unselected self-comparison diagnostic. Separate
            # names (e.g. saved PI bands) do not imply independent dead times.
            if event_list_1_name != event_list_2_name:
                counter = _single_counter(events1)
                if counter is not None and counter == _single_counter(events2):
                    return self.create_result(
                        False,
                        message=(
                            f"FAD needs two independent detectors. Both inputs "
                            f"come from {counter} and share its dead time. "
                            "Choose a simultaneous observation from a different detector."
                        ),
                    )

            warning_messages: List[str] = []
            if _nustar_module(events1) or _nustar_module(events2):
                warning_messages.append(
                    "NuSTAR FAD corrects Fourier powers. Absolute livetime and exposure "
                    "require housekeeping-based measurements. The PRIOR column of a "
                    "screened or aperture-filtered list omits other detector events."
                )
            if _nustar_local_clock(events1) or _nustar_local_clock(events2):
                warning_messages.append(
                    "The NuSTAR inputs use the TT LOCAL spacecraft clock. Apply the "
                    "mission timing corrections before comparing periods with a Solar System ephemeris."
                )
            if not np.isclose(requested_segment_size, segment_size, rtol=1e-12, atol=0):
                warning_messages.append(
                    f"FAD segment_size was rounded from {requested_segment_size:g}s to "
                    f"{segment_size:g}s to contain whole time bins."
                )
            _check_fad_smoothing(
                3 * segment_size if smoothing_length is None else float(smoothing_length),
                warning_messages,
            )
            with collect_warnings(warning_messages):
                # strict=False (stingray's default): a non-compliant FAD
                # diagnostic must degrade to a warning, never a RuntimeError.
                shared = common_gtis(events1, events2)
                first_input = _detached_copy(events1, shared)
                second_input = _detached_copy(events2, shared)
                fft_origin = localize_fft_clock(shared, segment_size, first_input, second_input)
                grid_error = _deadtime_grid_error(
                    first_input.gti, segment_size, dt,
                    sigma=3 * segment_size if smoothing_length is None else float(smoothing_length),
                    budget=JobMemoryBudget(1).worker_budget_bytes,
                )
                if grid_error:
                    return self.create_result(False, message=grid_error, warnings=warning_messages)
                guard = isolate_fft_gtis(
                    segment_size, warning_messages, first_input, second_input
                )
                if not has_paired_fft_segment(first_input, second_input, segment_size):
                    return self.create_result(
                        False,
                        message=(
                            "FAD requires simultaneous data from both detectors. Each needs "
                            "at least two photons in the same complete segment. Try a longer segment or "
                            "check the selected common good times."
                        ),
                        warnings=warning_messages,
                    )
                results = FAD(
                    first_input,
                    second_input,
                    segment_size,
                    dt=dt,
                    norm=norm,
                    smoothing_length=smoothing_length,
                    tolerance=FAD_TOLERANCE,
                    strict=False,
                )

            n_segments = int(results.meta["M"])
            # `fad_delta` is `(std - stdtheor) / stdtheor`, where `std` comes
            # from dividing by the smoothed Fourier difference; that smoothed
            # value can be exactly zero (e.g. the two inputs are
            # byte-identical), producing a NaN that must never reach the
            # response unguarded (json.dumps(..., allow_nan=False) would
            # raise and take the whole request down with an unhandled 500).
            fad_delta = _finite_or_none(results.meta["fad_delta"])
            if n_segments < MIN_FAD_SEGMENTS:
                warning_messages.append(
                    f"Only {n_segments} segments were averaged (fewer than "
                    f"{MIN_FAD_SEGMENTS}); the FAD correction is unreliable below "
                    "that. Shorten segment_size or use a longer observation."
                )
            if fad_delta is None:
                warning_messages.append(
                    "The FAD compliance diagnostic (fad_delta) could not be "
                    "computed. A zero smoothed Fourier difference can cause this, "
                    "for example with identical event lists. Check that the inputs "
                    "come from independent, simultaneous detectors before using the correction."
                )
            elif not bool(results.meta["is_compliant"]):
                direction = "below" if fad_delta < 0 else "above"
                warning_messages.append(
                    "FAD diagnostic failed. The scatter of the averaged, corrected Fourier "
                    f"differences is {abs(fad_delta):.2%} {direction} the theoretical value. "
                    f"The deviation must be less than {FAD_TOLERANCE:.0%}. Check for "
                    "independent detectors and simultaneous exposure, and review the "
                    "segment length and smoothing width."
                )

            # `cs` is complex (the corrected cross spectrum); serialize its
            # magnitude for the headline trace and keep the real part (the
            # signed cospectrum) alongside it.
            cs = np.asarray(results["cs"])

            result_data = {
                "freq": finite_list(results["freq"]),
                "pds1": finite_list(results["pds1"]),
                "pds2": finite_list(results["pds2"]),
                "ptot": finite_list(results["ptot"]),
                "cs": finite_list(np.abs(cs)),
                "cs_real": finite_list(cs.real),
                "n_segments": n_segments,
                "dt": _finite_or_none(results.meta["dt"]),
                "requested_segment_size": requested_segment_size,
                "segment_size": float(segment_size),
                "norm": str(results.meta["norm"]),
                "smoothing_length": _finite_or_none(results.meta["smoothing_length"]),
                "is_compliant": bool(results.meta["is_compliant"]),
                "fad_delta": fad_delta,
                "warnings": warning_messages,
                "selections": [
                    selection_record(events1),
                    selection_record(events2),
                ],
            }
            with (
                self.state.guard_event_source(event_list_1_name, first_id),
                self.state.guard_event_source(event_list_2_name, second_id),
            ):
                stored_error = publish_record(
                    self.state,
                    output_name,
                    result_data,
                    operation="deadtime_fad_correction",
                    input_source={
                        "kind": "event_list_pair",
                        "names": [event_list_1_name, event_list_2_name],
                        "dataset_ids": [first_id, second_id],
                        "selections": [
                            selection_record(events1),
                            selection_record(events2),
                        ],
                        **({"inputs": [
                            input_snapshot(event_list_1_name, events1, first_id),
                            input_snapshot(event_list_2_name, events2, second_id),
                        ]} if output_name is not None else {}),
                    },
                    parameters={
                        "dt": result_data["dt"],
                        "requested_dt": float(dt),
                        "requested_segment_size": requested_segment_size,
                        "segment_size": float(segment_size),
                        "norm": norm,
                        "requested_smoothing_length": (
                            None if smoothing_length is None else float(smoothing_length)
                        ),
                        "smoothing_length": result_data["smoothing_length"],
                        "fad_tolerance": FAD_TOLERANCE,
                        "fft_origin_s": fft_origin,
                        **guard,
                        # cs holds |cs| of the corrected cross spectrum; cs_real
                        # its real part (the signed cospectrum).
                        "cs_columns": {"cs": "magnitude", "cs_real": "real part"},
                    },
                    units=deadtime_units("deadtime_fad_correction", result_data["norm"]),
                )
            if stored_error:
                return self.create_result(
                    success=False, data=None, message=stored_error, error=None
                )

            return self.create_result(
                success=True,
                data=result_data,
                message=(
                    f"FAD correction computed ({n_segments} segments, norm={norm})"
                ),
                warnings=warning_messages,
                **stored_result_field(self.state, output_name),
            )

        except Exception as e:
            return self.handle_error(
                e,
                "Applying FAD dead-time correction",
                event_list_1=event_list_1_name,
                event_list_2=event_list_2_name,
                dt=dt,
                segment_size=segment_size,
            )
