"""
Colour-colour and hardness-intensity diagrams from an event list.

Every value comes from Stingray's own estimators,
``EventList.get_color_evolution`` and ``EventList.get_intensity_evolution``
(unchanged in every supported release, 2.2.0 to 2.3.2):

* a colour is the ratio of the photon counts in a second (hard) band to the
  counts in a first (soft) band in each segment,
  ``C = N_hard / N_soft``, with Stingray's uncertainty
  ``C * (sqrt(N_soft) / N_soft + sqrt(N_hard) / N_hard)``: the relative
  Poisson errors added linearly, which is larger than the quadrature sum and
  so a conservative bound for independent bands. A segment with no photons in
  either band has no colour (Stingray returns NaN and warns);
* an intensity is the count rate in one band, ``N / T`` with ``T`` the
  segment length, and the Poisson uncertainty ``sqrt(N) / T``.

Bands are half-open, ``[low, high)``, in keV, or in PI channels with
``use_pi`` (``EventList.get_energy_mask``). Segments of ``segment_size``
seconds are laid out inside each good-time interval
(``stingray.gti.time_intervals_from_gtis``); without a segment size each GTI
is one segment. The colour-colour diagram plots colour 2 against colour 1,
the hardness-intensity diagram the intensity against the chosen colour.

Two release-independent behaviours of ``analyze_segments`` are handled here:
the evenly-sampled branch that mis-segments photon lists is avoided with
``scientific_compatibility.time_segmented_events``, and segments holding at
most one photon, which Stingray drops from the values but not from the
returned segment edges, are removed from the edges too so that every value
keeps the time of its own segment.
"""

from typing import Any, Dict, List, Optional, Sequence, Tuple
from warnings import filterwarnings

import numpy as np

from models.event_selection import NonSpectralEventSelection

from .analysis_helpers import analysis_event_copy, collect_warnings, finite_list, localize_fft_clock
from .base_service import BaseService
from .energy_grid import GTI_EPSILON, color_grid_error, segment_counts
from .event_selection import selection_record
from .scientific_compatibility import time_segmented_events
from .stored_results import output_name_error, publish_record, stored_result_field

OPERATION = "color_evolution"

HID_COLORS = ("color1", "color2")

COLOR_ERROR_METHOD = (
    "Stingray EventList.get_color_evolution: C * (sqrt(N_soft)/N_soft + "
    "sqrt(N_hard)/N_hard), relative Poisson errors added linearly"
)
INTENSITY_ERROR_METHOD = (
    "Stingray EventList.get_intensity_evolution: sqrt(N) / T, Poisson counts "
    "over the segment length T"
)

# Stingray warns once per affected segment; these are summarised instead.
_SKIPPED_SEGMENT_TEXT = "has one data point or less"
_EMPTY_BAND_TEXT = "No counts in one of the energy ranges"

Band = Tuple[float, float]

_NO_SEGMENT_MESSAGE = (
    "No segment holds more than one photon; use longer segments or a longer observation"
)


def _band_list(band: Sequence[float]) -> List[float]:
    return [float(band[0]), float(band[1])]


def _overlap(first: Band, second: Band) -> bool:
    return max(first[0], second[0]) < min(first[1], second[1])


def _kept_segments(times: np.ndarray, starts, stops) -> np.ndarray:
    """Which segments ``analyze_segments`` evaluated, in its own terms.

    In the time-interval branch Stingray slices the photons with
    ``searchsorted`` on the segment edges and skips a segment when
    ``stop - start <= 1``, without removing its edges from the result.
    """
    first = np.searchsorted(times, starts)
    last = np.searchsorted(times, stops)
    return (last - first) > 1


def _segment_edges(gti: np.ndarray, segment_size: Optional[float]):
    """The segment edges ``analyze_segments`` lays out for an event list.

    The time-interval branch of ``StingrayTimeseries.analyze_segments`` (every
    supported release) uses ``gti[:, 0]`` and ``gti[:, 1]`` without a segment
    size and ``stingray.gti.time_intervals_from_gtis(gti, segment_size)``
    otherwise.
    """
    if segment_size is None:
        return gti[:, 0], gti[:, 1]
    from stingray.gti import time_intervals_from_gtis

    return time_intervals_from_gtis(gti, segment_size)


def _segment_groups(events, size, stops):
    """Split only where a nominal window extends into a later GTI.

    Stingray accepts slightly short GTIs but searches the entire event list
    up to the nominal stop. Separate the photons at each affected boundary
    while retaining its normal segment duration and Poisson estimator.
    """
    gti = events.gti
    if size is None or len(gti) == 1:
        yield events, slice(None)
        return
    counts = segment_counts(gti, size).astype(np.intp)
    ends = np.cumsum(counts)
    if ends[-1] != len(stops):
        raise ValueError("Cannot associate the colour segments with their GTIs")
    candidates = np.flatnonzero(counts[:-1])
    split = candidates[stops[ends[candidates] - 1] > gti[candidates + 1, 0]] + 1
    if not split.size:
        yield events, slice(None)
        return

    first = start = 0
    for last in np.append(split, len(gti)):
        end = ends[last - 1]
        intervals = gti[first:last]
        lo, hi = np.searchsorted(events.time, [intervals[0, 0], intervals[-1, 1]])
        group = events.apply_mask(slice(lo, hi))
        group.gti = intervals
        yield group, slice(start, end)
        first, start = last, end


class ColorService(BaseService):
    """Service for colour and intensity evolution of an event list."""

    def _resolve_event_list(
        self, event_list_name: str, selection, use_pi: bool, expected_dataset_id=None
    ):
        """Capture the selected photons and their dataset identity together."""
        captured = self.state.copy_event_data_with_identity(
            event_list_name, selection, expected_dataset_id=expected_dataset_id
        )
        if captured is None:
            return None, f"EventList '{event_list_name}' not found"
        event_list, dataset_id = captured
        if event_list.time is None or len(event_list.time) == 0:
            return None, f"EventList '{event_list_name}' contains no events"
        column = "pi" if use_pi else "energy"
        if getattr(event_list, column, None) is None:
            what = "PI channel" if use_pi else "energy"
            return None, (
                f"EventList '{event_list_name}' has no {what} column; colours "
                f"and intensities in {'PI channels' if use_pi else 'keV'} need "
                f"a per-event {what}"
            )
        # Sorted photons inside the GTIs on a detached wrapper: analyze_segments
        # slices with searchsorted, which assumes sorted times.
        working = analysis_event_copy(event_list, filter_gtis=True)
        if working.time is None or len(working.time) == 0:
            return (
                None,
                f"EventList '{event_list_name}' contains no photons within its GTIs",
            )
        values = getattr(working, column)
        if np.ma.is_masked(values):
            return None, f"Colours require a {column} column without masked rows within the GTIs."
        if any(
            not np.isfinite(values[first : first + 65536]).all()
            for first in range(0, len(values), 65536)
        ):
            return None, f"Colours cannot use non-finite {column} values within the GTIs."
        return (working, dataset_id), None

    @staticmethod
    def _band_errors(bands: Dict[str, Optional[Band]], use_pi: bool) -> Optional[str]:
        unit = "PI channel" if use_pi else "keV"
        for label, band in bands.items():
            if band is None:
                continue
            low, high = float(band[0]), float(band[1])
            if not (np.isfinite(low) and np.isfinite(high)):
                return f"{label}: band edges must be finite"
            if low < 0:
                return f"{label}: the lower edge ({low:g} {unit}) must not be negative"
            if low >= high:
                return (
                    f"{label}: the lower edge ({low:g} {unit}) must be below the "
                    f"upper edge ({high:g} {unit})"
                )
        return None

    def color_evolution(
        self,
        event_list_name: str,
        color1_soft: Band,
        color1_hard: Band,
        intensity_band: Band,
        segment_size: Optional[float] = None,
        color2_soft: Optional[Band] = None,
        color2_hard: Optional[Band] = None,
        hid_color: str = "color1",
        use_pi: bool = False,
        selection: Optional[NonSpectralEventSelection] = None,
        output_name: Optional[str] = None,
        expected_dataset_id: Optional[str] = None,
    ) -> Dict[str, Any]:
        """Colours and intensity per segment for CCD and HID diagrams.

        ``color1`` and the optional ``color2`` are each
        ``get_color_evolution([soft, hard], segment_size, use_pi)``, so a
        colour is hard-band counts over soft-band counts; ``intensity`` is
        ``get_intensity_evolution(intensity_band, segment_size, use_pi)`` in
        counts per second. ``hid_color`` names the colour the
        hardness-intensity diagram uses.
        """
        try:
            captured, error = self._resolve_event_list(
                event_list_name, selection, use_pi, expected_dataset_id
            )
            error = error or output_name_error(self.state, output_name)
            if error:
                return self.create_result(False, None, error, None)

            event_list, dataset_id = captured
            if (color2_soft is None) != (color2_hard is None):
                return self.create_result(
                    False,
                    None,
                    "Colour 2 needs both a soft and a hard band, or neither",
                    None,
                )
            has_color2 = color2_soft is not None
            if hid_color not in HID_COLORS:
                return self.create_result(
                    False,
                    None,
                    f"hid_color '{hid_color}' is not supported; use one of "
                    f"{', '.join(HID_COLORS)}",
                    None,
                )
            if hid_color == "color2" and not has_color2:
                return self.create_result(
                    False,
                    None,
                    "The hardness-intensity diagram uses colour 2, but no colour 2 "
                    "bands were given",
                    None,
                )
            band_error = self._band_errors(
                {
                    "Colour 1 soft band": color1_soft,
                    "Colour 1 hard band": color1_hard,
                    "Colour 2 soft band": color2_soft,
                    "Colour 2 hard band": color2_hard,
                    "Intensity band": intensity_band,
                },
                use_pi,
            )
            if band_error:
                return self.create_result(False, None, band_error, None)
            if segment_size is not None and not (
                np.isfinite(segment_size) and segment_size > 0
            ):
                return self.create_result(
                    False,
                    None,
                    f"segment_size ({segment_size}s) must be a positive number of "
                    "seconds",
                    None,
                )

            gti = np.asarray(event_list.gti, dtype=np.longdouble)
            durations = gti[:, 1] - gti[:, 0]
            if segment_size is not None and not np.any(
                durations + GTI_EPSILON >= segment_size
            ):
                return self.create_result(
                    False,
                    None,
                    f"segment_size ({segment_size:g}s) is longer than every "
                    f"good-time interval (the longest is {np.max(durations):g}s); "
                    "choose a shorter segment or use whole GTIs",
                    None,
                )

            error = color_grid_error(
                gti, segment_size, photon_count=len(event_list.time),
                has_color2=has_color2,
            )
            if error:
                return self.create_result(False, None, error, None)

            warnings: List[str] = []
            for label, soft, hard in (
                ("Colour 1", color1_soft, color1_hard),
                ("Colour 2", color2_soft, color2_hard),
            ):
                if soft is not None and _overlap(soft, hard):
                    warnings.append(
                        f"{label}: the soft and hard bands overlap, so they share "
                        "photons; Stingray's colour uncertainty assumes "
                        "independent bands"
                    )

            segmented = time_segmented_events(event_list)
            size = None if segment_size is None else float(segment_size)
            # analyze_segments steps from the GTI epoch with arange. At high
            # mission times its rounded step can move photons between windows.
            # Only translate the working copy. Return absolute times below.
            origin = "0" if size is None else localize_fft_clock(gti, size, segmented)
            offset = np.longdouble(origin)
            gti = segmented.gti
            # When every segment holds at most one photon, analyze_segments
            # returns no results at all and the colour estimators fail while
            # unpacking them; say why before calling Stingray.
            planned_starts, planned_stops = _segment_edges(gti, size)
            stingray_messages: List[str] = []
            pieces = []
            n_skipped = 0
            isolated = 0

            def measured(estimator, bands, left, right, count):
                starts, stops, values, errors = estimator(
                    bands, segment_size=size, use_pi=use_pi
                )
                if (
                    np.size(values) != count
                    or np.size(errors) != count
                    or not np.array_equal(starts, left)
                    or not np.array_equal(stops, right)
                ):
                    raise ValueError(
                        "Stingray returned colours that cannot be matched to their "
                        "segments; no diagram is shown rather than misplaced points"
                    )
                return values, errors

            with collect_warnings(stingray_messages):
                # Empty intervals are counted explicitly below. Do not retain
                # a separate warning string per interval per colour and rate.
                filterwarnings("ignore", message=r"Segment .*has one data point or less")
                groups = _segment_groups(segmented, size, planned_stops)
                for isolated, (group, section) in enumerate(groups):
                    left, right = planned_starts[section], planned_stops[section]
                    kept = _kept_segments(group.time, left, right)
                    count = int(kept.sum())
                    n_skipped += kept.size - count
                    if not count:
                        continue
                    first = measured(
                        group.get_color_evolution,
                        [_band_list(color1_soft), _band_list(color1_hard)],
                        left, right, count,
                    )
                    second = ()
                    if has_color2:
                        second = measured(
                            group.get_color_evolution,
                            [_band_list(color2_soft), _band_list(color2_hard)],
                            left, right, count,
                        )
                    rates = measured(
                        group.get_intensity_evolution, _band_list(intensity_band),
                        left, right, count,
                    )
                    pieces.append((left[kept], right[kept], *first, *rates, *second))

            if not pieces:
                return self.create_result(False, None, _NO_SEGMENT_MESSAGE, None)
            combined = pieces[0] if len(pieces) == 1 else tuple(
                np.concatenate(column) for column in zip(*pieces, strict=True)
            )
            starts, stops, color1, color1_err, rate, rate_err, *second = combined
            if has_color2:
                color2, color2_err = second
            n_kept = len(starts)
            del pieces, planned_starts, planned_stops, left, right, group, kept
            if isolated:
                warnings.append(
                    "Stingray's GTI endpoint tolerance reaches a later GTI. "
                    "The affected intervals were evaluated separately to keep "
                    "photons in their own GTIs."
                )
            if n_skipped:
                warnings.append(
                    f"{n_skipped} segment{'s' if n_skipped != 1 else ''} with at "
                    "most one photon were skipped by Stingray and have no values"
                )
            for message in stingray_messages:
                if _SKIPPED_SEGMENT_TEXT in message:
                    continue
                if _EMPTY_BAND_TEXT in message:
                    message = (
                        "Some segments have no photons in a colour's soft or "
                        "hard band; their colour is undefined and shown as a gap"
                    )
                if message not in warnings:
                    warnings.append(message)

            exposure_total = float(np.sum(durations))
            # Stingray's endpoint tolerance can put the last nominal stop
            # just outside its GTI. Clip only the exposure, preserving the
            # actual windows used by get_intensity_evolution for N/T.
            parent = np.searchsorted(gti[:, 0], starts, side="right") - 1
            covered = np.maximum(0, np.minimum(stops, gti[parent, 1]) - starts)
            exposure_used = float(np.sum(covered))
            lost = float(np.sum((stops - starts) - covered))
            if lost > 0:
                warnings.append(
                    "Stingray's GTI endpoint tolerance extends a segment beyond "
                    f"its GTI. Coverage excludes {lost:.6g} s outside good time. "
                    "The intensity and its uncertainty use the nominal segment length."
                )
            if segment_size is not None:
                dropped = int(np.count_nonzero(durations + GTI_EPSILON < segment_size))
                if dropped:
                    warnings.append(
                        f"{dropped} good-time interval{'s are' if dropped != 1 else ' is'} "
                        f"shorter than segment_size ({segment_size:g}s) and "
                        f"{'were' if dropped != 1 else 'was'} skipped: "
                        f"{exposure_used:g}s of the {exposure_total:g}s of "
                        "exposure is in the diagrams"
                    )

            color_values = [np.asarray(color1, dtype=float)]
            if has_color2:
                color_values.append(np.asarray(color2, dtype=float))
            for label, values in zip(("Colour 1", "Colour 2"), color_values):
                if values.size and not np.isfinite(values).any():
                    warnings.append(
                        f"{label} is undefined in every segment: one of its bands "
                        "holds no photons. Check the bands against the event "
                        "list's energy range"
                    )

            band_unit = "PI" if use_pi else "keV"
            data: Dict[str, Any] = {
                "source_event_list_name": event_list_name,
                "source_dataset_id": dataset_id,
                "time": finite_list(offset + 0.5 * (starts + stops)),
                "start": finite_list(offset + starts),
                "stop": finite_list(offset + stops),
                "color1": finite_list(color1),
                "color1_error": finite_list(color1_err),
                "color2": finite_list(color2) if has_color2 else None,
                "color2_error": finite_list(color2_err) if has_color2 else None,
                "intensity": finite_list(rate),
                "intensity_error": finite_list(rate_err),
                "color1_soft_band": _band_list(color1_soft),
                "color1_hard_band": _band_list(color1_hard),
                "color2_soft_band": _band_list(color2_soft) if has_color2 else None,
                "color2_hard_band": _band_list(color2_hard) if has_color2 else None,
                "intensity_band": _band_list(intensity_band),
                "band_unit": band_unit,
                "use_pi": bool(use_pi),
                "hid_color": hid_color,
                "segment_size": size,
                "n_segments": n_kept,
                "n_skipped_segments": n_skipped,
                "exposure_total": exposure_total,
                "exposure_used": exposure_used,
                "color_error_method": COLOR_ERROR_METHOD,
                "intensity_error_method": INTENSITY_ERROR_METHOD,
                "warnings": warnings,
                "selection": selection_record(event_list),
            }
            with self.state.guard_event_source(event_list_name, dataset_id):
                stored_error = publish_record(
                    self.state,
                    output_name,
                    data,
                    operation=OPERATION,
                    input_source={
                        "kind": "event_list",
                        "name": event_list_name,
                        "dataset_id": dataset_id,
                        "selection": selection_record(event_list),
                    },
                    parameters={
                        "color1_bands": [
                            _band_list(color1_soft),
                            _band_list(color1_hard),
                        ],
                        "color2_bands": (
                            [_band_list(color2_soft), _band_list(color2_hard)]
                            if has_color2
                            else None
                        ),
                        "intensity_band": _band_list(intensity_band),
                        "segment_size": size,
                        "segment_origin_s": origin,
                        **({"isolated_gti_boundaries": isolated} if isolated else {}),
                        "use_pi": bool(use_pi),
                        "hid_color": hid_color,
                        "segmentation": (
                            "whole GTIs"
                            if size is None
                            else "time_intervals_from_gtis segments inside each GTI"
                        ),
                    },
                    units={
                        "time": "s",
                        "start": "s",
                        "stop": "s",
                        "intensity": "ct / s",
                        "intensity_error": "ct / s",
                    },
                    non_column_fields=(
                        "color1_soft_band",
                        "color1_hard_band",
                        "color2_soft_band",
                        "color2_hard_band",
                        "intensity_band",
                    ),
                )
            if stored_error:
                return self.create_result(False, None, stored_error, None)
            return self.create_result(
                True,
                data,
                f"Computed colours and intensity in {n_kept} segments",
                **stored_result_field(self.state, output_name),
            )
        except Exception as exc:
            return self.handle_error(
                exc, "Calculating colour evolution", event_list=event_list_name
            )
