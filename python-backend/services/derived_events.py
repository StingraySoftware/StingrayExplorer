"""Derive new named EventLists from loaded ones, recording their parentage.

Each product is a new stored EventList with an ``event_lineage`` record: the
operation, its parameters and each parent's name, dataset identity and size
(and the parent's own lineage when it was itself derived). Parents are never
modified. Every operation used here exists in all supported Stingray releases.
"""

from contextlib import ExitStack
from copy import copy, deepcopy
from typing import Any, Dict, List, Optional

import numpy as np
import stingray
from astropy.utils.masked import Masked
from stingray.filters import get_deadtime_mask

from models.event_selection import EventSelection

from .analysis_helpers import _reference_value
from .base_service import BaseService
from .event_selection import _PRESERVED_FIELDS, apply_event_selection
from .scientific_compatibility import stored_gti
from .spectrum_products import _decimal, _public_lineage
from .utility_helpers import MAX_EXPORT_ROWS, validate_derived_name

GTI_STRATEGIES = ("infer", "intersection", "union", "append", "none")


def _join_clock(reference, events, name, shifts):
    """Align the same physical time scale to the first input's reference epoch."""
    for field in ("timesys", "timeref", "ephem"):
        if _reference_value(events, field) != _reference_value(reference, field):
            raise ValueError(f"Incompatible {field.upper()} values. Align the clocks before joining.")
    source = _reference_value(events, "mjdref")
    target = _reference_value(reference, "mjdref")
    aligned = copy(events)
    if source != target:
        # A relative tolerance on MJDREF can treat hours as zero. Express
        # both arrival times and GTIs on one origin before Stingray sorts.
        if source is None or target is None or _reference_value(events, "timesys") not in {
            "tdb", "tt", "tai", "tcb", "tcg", "gps",
        }:
            raise ValueError("Align MJDREF explicitly before joining these time scales.")
        offset = (source - target) * 86400
        aligned = events.change_mjdref(target)
        for before, after in (
            (events.time, aligned.time),
            (stored_gti(events), stored_gti(aligned)),
        ):
            if before is None:
                continue
            if not np.isfinite(after).all() or np.any(after == before):
                raise ValueError("Cannot resolve the MJDREF shift at the available precision.")
            if not np.array_equal(after - offset, before):
                raise ValueError("Changing MJDREF would lose timestamp precision.")
        shifts.append({
            "name": name, "source_mjdref": _decimal(source),
            "target_mjdref": _decimal(target), "offset_s": _decimal(offset),
        })
    # Keep equivalent aliases from becoming a comma-separated clock name.
    for field in ("timesys", "timeref", "ephem"):
        setattr(aligned, field, getattr(reference, field, None))
    return aligned


def _join_photons(first, second, strategy):
    """Keep row masks in Stingray's exact order, including tied arrival times."""
    # NumPy concatenate inside EventList.join drops active masks. Carry
    # each affected mask as a parallel column through the same permutation.
    # Use detached wrappers and never replace a user-supplied column.
    sources = copy(first), copy(second)
    masks = {}
    for field in set(first.array_attrs()) | set(second.array_attrs()):
        columns = [getattr(source, field, None) for source in sources]
        if all(column is not None and not np.ma.is_masked(column) for column in columns):
            continue
        key = f"join_mask_{len(masks)}"
        while any(hasattr(source, key) for source in sources):
            key += "_"
        for source, column in zip(sources, columns, strict=True):
            mask = (
                np.ones(len(source.time), dtype=bool)
                if column is None
                else np.ma.getmaskarray(column)
            )
            setattr(source, key, mask)
        masks[field] = key

    joined = sources[0].join(sources[1], strategy=strategy)
    for field, key in masks.items():
        mask = getattr(joined, key)
        delattr(joined, key)
        values = getattr(joined, field, None)
        if values is None or not np.any(mask):
            continue
        if np.shape(values) != np.shape(mask):
            raise ValueError("Cannot align missing measurements with the joined photons.")
        if getattr(values, "unit", None) is not None:
            values = Masked(values, mask=mask, copy=False)
        else:
            values = np.ma.array(values, mask=mask, copy=False)
        setattr(joined, field, values)
    return joined


def parent_record(name, events, dataset_id):
    """Describe one parent without copying photons or private file details."""
    record = {"name": name, "dataset_id": dataset_id, "n_events": len(events.time)}
    lineage = getattr(events, "event_lineage", None)
    if lineage is not None:
        record["lineage"] = deepcopy(lineage)
    return record


def make_lineage(operation, parents, parameters):
    return _public_lineage(
        {
            "operation": operation,
            "parents": parents,
            "parameters": parameters,
            "stingray_version": stingray.__version__,
        }
    )


def _fixed_deadtime_mask(times, duration, paralyzable):
    """Check Stingray's blind-window endpoints on the measured time grid."""
    # This is the mask used by EventList.apply_deadtime. The additional
    # output's uf_mask in 2.3.2 is all True even when it rejects photons.
    times = times.astype(np.result_type(times.dtype, np.float64), copy=False)
    mask = get_deadtime_mask(times, duration, paralyzable=paralyzable)
    if paralyzable:
        # Every arrival resets the clock. Adding duration to the previous
        # absolute time can round the end down onto the next arrival.
        live = np.diff(times) >= duration
        changed = np.count_nonzero(mask[1:] != live)
        if changed:
            mask[1:] = live
        return mask, changed

    # Only a kept photon starts a window. Even on the relative clock used
    # by Stingray, a short delay can round onto a later time. Check both
    # the next accepted event and the last rejection in each window.
    accepted = np.flatnonzero(mask)
    changed = 0
    resume = 0
    # Cap validation temporaries for long event streams.
    for offset in range(0, len(accepted), 65536):
        rows = accepted[offset:offset + 65536]
        next_rows = accepted[offset + 1:offset + 1 + len(rows)]
        ends = np.empty_like(rows)
        ends[-1] = len(times) - 1
        ends[:len(next_rows)] = next_rows - 1
        starts = times[rows]
        inconsistent = times[ends] - starts >= duration
        inconsistent[:len(next_rows)] |= times[next_rows] - starts[:len(next_rows)] < duration
        for row in rows[inconsistent]:
            if row < resume:
                continue
            # A correction can shift subsequent triggers. After both
            # histories accept the same photon, their clocks agree again.
            trigger = times[row]
            for i in range(row + 1, len(times)):
                live = times[i] - trigger >= duration
                if live and mask[i]:
                    resume = i
                    break
                if live != mask[i]:
                    changed += 1
                    mask[i] = live
                if live:
                    trigger = times[i]
            else:
                return mask, changed
    return mask, changed


def _detector_deadtime(times, column, duration, paralyzable):
    """Apply a separate window per ID while preserving the original row order."""
    if len(times) > MAX_EXPORT_ROWS:
        raise ValueError(f"Independent detector windows support up to {MAX_EXPORT_ROWS:,} photons")
    if np.ma.is_masked(column):
        raise ValueError("Detector IDs contain masked rows. Select valid photons first.")
    detectors = np.asarray(column)
    if detectors.shape != times.shape or detectors.dtype.kind not in "iu" or np.any(detectors < 0):
        raise ValueError("Independent clocks need one nonnegative integer detector ID per photon")
    # Sort row indices only. Stable order matters for simultaneous arrivals.
    order = np.argsort(detectors, kind="stable")
    ids, starts = np.unique(detectors[order], return_index=True)
    if len(ids) > 64:
        raise ValueError("Independent clocks support up to 64 detector IDs")
    mask = np.empty(times.size, dtype=bool)
    changed = 0
    for indices in np.split(order, starts[1:]):
        mask[indices], corrections = _fixed_deadtime_mask(times[indices], duration, paralyzable)
        changed += corrections
    return mask, changed, ids.tolist()


class DerivedEventService(BaseService):
    """Create filtered, joined, sorted and dead-time-applied EventLists."""

    def _capture(self, name, expected_dataset_id=None):
        captured = self.state.copy_event_data_with_identity(
            name, expected_dataset_id=expected_dataset_id
        )
        if captured is None:
            raise ValueError(f"EventList '{name}' not found")
        # Check before any clock alignment, permutation or dead-time window
        # calculation can use the underlying value of a masked timestamp.
        source, _ = captured
        if np.ma.is_masked(source.time) or np.ma.is_masked(stored_gti(source)):
            raise ValueError("Deriving event lists requires event times and GTIs without masked rows.")
        return captured

    def _publish(self, output_name, events, operation, parents, parameters):
        # A stored product's history lives in its lineage; a selection record
        # describes only what one analysis applied to its input.
        if hasattr(events, "event_selection"):
            del events.event_selection
        events.event_lineage = make_lineage(operation, parents, parameters)
        with ExitStack() as stack:
            for parent in parents:
                stack.enter_context(
                    self.state.guard_event_source(parent["name"], parent["dataset_id"])
                )
            if not self.state.add_event_data_if_absent(output_name, events):
                raise ValueError(f"EventList name '{output_name}' already exists")
            output_id = self.state.get_event_identity(output_name)
        data = {
            "name": output_name,
            "dataset_id": output_id,
            "n_events": int(len(events.time)),
            "lineage": deepcopy(events.event_lineage),
        }
        return self.create_result(
            success=True,
            data=data,
            message=(
                f"Created EventList '{output_name}' ({data['n_events']:,} events) "
                f"by {operation.replace('_', ' ')}"
            ),
        )

    @staticmethod
    def _check_name(output_name):
        problem = validate_derived_name(output_name)
        if problem:
            raise ValueError(problem)

    def derive_filtered(
        self, event_list_name: str, selection: EventSelection, output_name: str,
        expected_dataset_id: Optional[str] = None,
    ) -> Dict[str, Any]:
        """Store the photons a selection keeps as a new EventList."""
        try:
            self._check_name(output_name)
            if selection is None or selection.is_empty():
                raise ValueError("Filtering needs a selection with at least one criterion")
            parent, dataset_id = self._capture(event_list_name, expected_dataset_id)
            selected = apply_event_selection(parent, selection)
            # Keep the analysis span in lineage. A channel or detector cut
            # cannot establish live exposure when the parent has no GTI.
            if (stored_gti(parent) is None and selection.time_intervals is None
                    and selection.gti is None):
                selected.gti = None
            return self._publish(
                output_name,
                selected,
                "filter",
                [parent_record(event_list_name, parent, dataset_id)],
                {"selection": deepcopy(selected.event_selection)},
            )
        except Exception as error:
            return self.handle_error(
                error, "Filtering an EventList", event_list=event_list_name
            )

    def derive_joined(
        self,
        event_list_names: List[str],
        output_name: str,
        gti_strategy: str = "infer",
        expected_dataset_ids: Optional[List[str]] = None,
    ) -> Dict[str, Any]:
        """Join EventLists (e.g. NuSTAR FPMA and FPMB) into one time-ordered list."""
        try:
            self._check_name(output_name)
            if len(event_list_names) < 2 or len(set(event_list_names)) != len(
                event_list_names
            ):
                raise ValueError("Joining needs at least two different EventLists")
            if gti_strategy not in GTI_STRATEGIES:
                raise ValueError(
                    "gti_strategy must be one of: " + ", ".join(GTI_STRATEGIES)
                )
            if expected_dataset_ids is not None and len(expected_dataset_ids) != len(event_list_names):
                raise ValueError("Provide one dataset ID per joined event list")
            captured = [
                (name, *self._capture(name, expected_dataset_ids[i] if expected_dataset_ids else None))
                for i, name in enumerate(event_list_names)
            ]
            reference = joined = captured[0][1]
            shifts = []
            for name, events, _ in captured[1:]:
                aligned = _join_clock(reference, events, name, shifts)
                joined = _join_photons(joined, aligned, gti_strategy)
            joined.energy_origin = "joined"
            return self._publish(
                output_name,
                joined,
                "join",
                [parent_record(name, events, dataset) for name, events, dataset in captured],
                {"gti_strategy": gti_strategy, **({"epoch_shifts": shifts} if shifts else {})},
            )
        except Exception as error:
            return self.handle_error(
                error, "Joining EventLists", event_lists=", ".join(event_list_names)
            )

    def derive_sorted(
        self, event_list_name: str, output_name: str, expected_dataset_id: Optional[str] = None
    ) -> Dict[str, Any]:
        """Store a copy with photons in time order, keeping every column aligned."""
        try:
            self._check_name(output_name)
            parent, dataset_id = self._capture(event_list_name, expected_dataset_id)
            ordered = copy(parent).sort(inplace=False)
            if stored_gti(parent) is None:
                ordered.gti = None
            self._keep_metadata(parent, ordered)
            return self._publish(
                output_name,
                ordered,
                "sort",
                [parent_record(event_list_name, parent, dataset_id)],
                {},
            )
        except Exception as error:
            return self.handle_error(
                error, "Sorting an EventList", event_list=event_list_name
            )

    def derive_deadtime(
        self,
        event_list_name: str,
        dead_time: float,
        output_name: str,
        paralyzable: bool = False,
        dt_sigma: Optional[float] = None,
        expected_dataset_id: Optional[str] = None,
        per_detector: bool = False,
    ) -> Dict[str, Any]:
        """Simulate detector dead time by removing photons inside dead windows."""
        try:
            self._check_name(output_name)
            if not np.isfinite(dead_time) or dead_time <= 0:
                raise ValueError("dead_time must be finite and greater than zero")
            parent, dataset_id = self._capture(event_list_name, expected_dataset_id)
            times = np.asarray(parent.time)
            if times.ndim != 1 or not times.size or not np.isfinite(times).all():
                raise ValueError("Dead time requires a nonempty finite photon time vector")
            if np.any(times[1:] < times[:-1]):
                raise ValueError(
                    "Dead time needs time-ordered photons; sort the EventList first"
                )
            if dt_sigma is not None and (not np.isfinite(dt_sigma) or dt_sigma < 0):
                raise ValueError("dt_sigma must be finite and nonnegative")
            changed = 0
            detector_settings = {}
            if per_detector and dt_sigma:
                raise ValueError("Independent detector clocks require a fixed dead time")
            if dt_sigma:
                dead = copy(parent).apply_deadtime(
                    dead_time,
                    inplace=False,
                    paralyzable=paralyzable,
                    dt_sigma=dt_sigma,
                )
            else:
                if per_detector:
                    mask, changed, ids = _detector_deadtime(
                        times, getattr(parent, "detector_id", None), dead_time, paralyzable
                    )
                    detector_settings = {"per_detector": True, "detector_ids": ids}
                else:
                    mask, changed = _fixed_deadtime_mask(times, dead_time, paralyzable)
                dead = copy(parent).apply_mask(mask, inplace=False)
            if stored_gti(parent) is None:
                dead.gti = None
            self._keep_metadata(parent, dead)
            return self._publish(
                output_name,
                dead,
                "apply_deadtime",
                [parent_record(event_list_name, parent, dataset_id)],
                {
                    "dead_time": float(dead_time),
                    "paralyzable": bool(paralyzable),
                    "dt_sigma": None if dt_sigma is None else float(dt_sigma),
                    **detector_settings,
                    **({"boundary_corrections": int(changed)} if changed else {}),
                },
            )
        except Exception as error:
            return self.handle_error(
                error, "Applying dead time", event_list=event_list_name
            )

    @staticmethod
    def _keep_metadata(source, product):
        for field in _PRESERVED_FIELDS:
            if hasattr(source, field):
                setattr(product, field, deepcopy(getattr(source, field)))
