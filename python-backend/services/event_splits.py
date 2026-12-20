"""Lossless detector partitions and half-open, exposure-aware time partitions."""

from copy import copy
from decimal import Decimal, localcontext
from typing import Literal

import numpy as np
from pydantic import BaseModel, ConfigDict, Field, model_validator

from .analysis_helpers import event_gtis
from .base_service import BaseService
from .derived_events import DerivedEventService, make_lineage, parent_record
from .event_selection import _within
from .scientific_compatibility import stored_gti
from .spectrum_products import _decimal
from .utility_helpers import (
    MAX_EXPORT_ROWS,
    MAX_GTI_ROWS,
    MAX_STATE_SNAPSHOT_BYTES,
    MAX_STATE_SNAPSHOT_CELLS,
    validate_derived_name,
)

MAX_PARTS = 64


class EventSplitRequest(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True, allow_inf_nan=False)
    event_list_name: str = Field(min_length=1, max_length=256)
    expected_dataset_id: str = Field(min_length=1, max_length=128)
    prefix: str = Field(min_length=1, max_length=61)
    method: Literal["detector", "gti", "time"]
    duration: float | None = Field(default=None, gt=0)
    background: bool = False

    @model_validator(mode="after")
    def check_fields(self):
        if (self.method == "time") != (self.duration is not None):
            raise ValueError("Only a fixed-time split requires a duration")
        issue = validate_derived_name(self.prefix)
        if issue:
            raise ValueError(issue)
        return self


def _wider_than_float64(values):
    """Storage in longdouble does not itself imply a wider measured clock."""
    if values.dtype.kind == "f" and values.dtype.itemsize <= 8:
        return False
    with np.errstate(over="ignore", under="ignore"):
        for start in range(0, len(values), 65536):
            native = np.asarray(values[start : start + 65536], dtype=np.longdouble)
            if np.any(native != native.astype(np.float64)):
                return True
    return False


def _groups(events, request):
    # Validate before converting to ndarray. Conversion exposes the values
    # behind masks, including for detector splits without a GTI table.
    if np.ma.is_masked(events.time):
        raise ValueError("Event times contain masked rows. Select valid photons before splitting.")
    times = np.asarray(events.time)
    if (
        times.ndim != 1
        or times.dtype.kind not in "iuf"
        or not len(times)
        or not np.isfinite(times).all()
    ):
        raise ValueError("A nonempty finite photon time vector is required")
    intervals = stored_gti(events)
    if intervals is not None and np.size(intervals):
        if len(intervals) > MAX_GTI_ROWS:
            raise ValueError("At most 10,000 stored GTIs can be split")
        event_gtis(events)  # Validate without merging adjacent source rows below.
        intervals = np.array(intervals, dtype=np.longdouble, copy=True)
    if request.method == "detector":
        column = getattr(events, "detector_id", None)
        if np.ma.is_masked(column):
            raise ValueError("Detector IDs contain masked rows. Select valid photons before splitting.")
        detectors = np.asarray(column)
        if detectors.shape != times.shape or detectors.dtype.kind not in "iu":
            raise ValueError(
                "Detector splitting requires one integer detector ID per photon"
            )
        identifiers, labels = np.unique(detectors, return_inverse=True)
        if len(identifiers) > MAX_PARTS:
            raise ValueError("At most 64 detectors can be split at once")
        for index, detector in enumerate(identifiers):
            yield (
                np.flatnonzero(labels == index),
                intervals,
                {"detector_id": int(detector)},
            )
        return
    if intervals is None or not np.size(intervals):
        raise ValueError("Time and GTI splits require explicit good-time intervals")
    if request.method == "gti":
        if len(intervals) > MAX_PARTS:
            raise ValueError("At most 64 GTIs can be split at once")
        windows = intervals
    else:
        first, last = intervals[0, 0], intervals[-1, 1]
        # Anchor every boundary to the submitted decimal duration. Multiplying
        # 0.3 by three in binary64 would create a spurious fourth window at
        # 0.9. Round each edge once to the observation's timestamp precision.
        step = Decimal(str(request.duration))
        extended = np.finfo(np.longdouble).nmant > np.finfo(np.float64).nmant and (
            getattr(events, "high_precision", False)
            or _wider_than_float64(times)
            or _wider_than_float64(intervals)
        )
        origin = Decimal(str(first if extended else float(first)))
        finish = Decimal(str(last if extended else float(last)))
        edges = [first]
        # Preserve every decimal place in origin + step * index, including
        # IEEE binary128's greater than 28 significant digits. The multiplier
        # is at most two decimal digits and addition can carry one more.
        exponent = min(origin.as_tuple().exponent, step.as_tuple().exponent)
        highest = max(origin.adjusted(), step.adjusted() + 2)
        with localcontext() as context:
            context.prec = max(context.prec, highest - exponent + 3)
            for index in range(1, MAX_PARTS + 1):
                target = origin + step * index
                if target >= finish:
                    edge = last
                else:
                    edge = np.longdouble(str(target) if extended else float(target))
                    edge = min(edge, last)
                if edge <= edges[-1]:
                    raise ValueError("Duration is below the available timestamp precision")
                edges.append(edge)
                if edge == last:
                    break
        if edges[-1] < last:
            raise ValueError("Choose a longer duration for at most 64 time windows")
        windows = np.column_stack((edges[:-1], edges[1:]))
    inside = _within(times, intervals)
    for index, (start, stop) in enumerate(windows):
        if request.method == "gti":
            retained = intervals[index : index + 1].copy()
        else:
            retained = intervals[
                (intervals[:, 1] > start) & (intervals[:, 0] < stop)
            ].copy()
            if not len(retained):
                continue
            retained[0, 0] = max(retained[0, 0], start)
            retained[-1, 1] = min(retained[-1, 1], stop)
        indices = np.flatnonzero(inside & (times >= start) & (times < stop))
        yield (
            indices,
            retained,
            {"window": index + 1, "start_s": _decimal(start), "stop_s": _decimal(stop)},
        )


def partition(payload, emit=None):
    request = EventSplitRequest.model_validate(payload["request"])
    # apply_mask can cache an inferred GTI while copying metadata. Keep it
    # off the publication snapshot, even when running in this process.
    events = copy(payload["events"])
    parent = parent_record(request.event_list_name, events, request.expected_dataset_id)
    products = {}
    for number, (indices, intervals, parameters) in enumerate(
        _groups(events, request), 1
    ):
        if emit:
            emit(
                "progress", (number / (MAX_PARTS + 1), f"Creating event list {number}")
            )
        name = f"{request.prefix}_{number:02}"
        product = events.apply_mask(indices, inplace=False)
        DerivedEventService._keep_metadata(events, product)
        product.gti = None if intervals is None else np.array(intervals, copy=True)
        if hasattr(product, "event_selection"):
            del product.event_selection
        product.event_lineage = make_lineage(
            "split_" + request.method,
            [parent],
            {"output_name": name, "duration_s": request.duration, **parameters},
        )
        products[name] = product
    return products


class EventSplitService(BaseService):
    def run(self, request, manager=None):
        try:
            session = self.state.session_id
            source, identity = request.event_list_name, request.expected_dataset_id
            events = self.state.copy_event_data(
                source,
                max_events=MAX_EXPORT_ROWS,
                max_cells=MAX_STATE_SNAPSHOT_CELLS,
                max_bytes=MAX_STATE_SNAPSHOT_BYTES,
                expected_dataset_id=identity,
            )
            if events is None:
                raise ValueError("The selected observation is no longer available")
            count = len(events.time)
            payload = dict(request=request.model_dump(), events=events)

            def publish(products):
                if not 1 <= len(products) <= MAX_PARTS:
                    raise ValueError("Invalid event split product count")
                summaries = []
                for number, (name, product) in enumerate(products.items(), 1):
                    lineage = product.event_lineage
                    (parent,) = lineage["parents"]
                    params = lineage["parameters"]
                    if (
                        name != f"{request.prefix}_{number:02}"
                        or params["output_name"] != name
                        or lineage["operation"] != "split_" + request.method
                        or (parent["name"], parent["dataset_id"], parent["n_events"])
                        != (source, identity, count)
                    ):
                        raise ValueError(
                            "The event partition does not match the submitted request"
                        )
                    summaries.append(
                        dict(
                            name=name,
                            n_events=len(product.time),
                            **{
                                key: params[key]
                                for key in ("detector_id", "start_s", "stop_s")
                                if key in params
                            },
                        )
                    )
                excluded = count - sum(item["n_events"] for item in summaries)
                if excluded < 0 or (excluded and request.method == "detector"):
                    raise ValueError("Inconsistent photon count in event split")
                warnings = (
                    [
                        f"Excluded {excluded:,} photons outside the half-open stored GTIs."
                    ]
                    if excluded
                    else []
                )
                ids = self.state.publish_event_group(
                    products, session, source, identity, events
                )
                for item in summaries:
                    item["dataset_id"] = ids[item["name"]]
                first = summaries[0]
                return {
                    "kind": "event_split",
                    "name": first["name"],
                    "dataset_id": first["dataset_id"],
                }, self.create_result(
                    True,
                    dict(
                        products=summaries,
                        source_dataset_id=identity,
                        method=request.method,
                        excluded=excluded,
                        warnings=warnings,
                    ),
                    f"Created {len(products)} event lists",
                    warnings=warnings,
                )

            if not request.background:
                return publish(partition(payload))[1]
            job = manager.submit_analysis_job(
                target="services.event_splits:partition",
                payload=payload,
                display_name="Split event list",
                publish=publish,
            )
            return self.create_result(True, {"job_id": job.id}, "Event split submitted")
        except Exception as exc:
            return self.handle_error(exc, "Splitting an event list")
