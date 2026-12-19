"""Binned sums and measurement errors for independently weighted photons."""

from copy import deepcopy

import numpy as np
from pydantic import BaseModel, ConfigDict, Field
from stingray import Lightcurve

from models.event_selection import EventSelection
from .analysis_helpers import collect_warnings, event_gtis
from .base_service import BaseService
from .event_selection import _within, apply_event_selection
from .lightcurve_service import (
    _array_digest,
    _decimate_for_plot,
    DEFAULT_MAX_PLOT_POINTS,
)
from .scientific_compatibility import compatible_event_dt, stored_gti
from .spectrum_products import attach_spectrum_identity, input_snapshot
from .utility_helpers import (
    MAX_EXPORT_ROWS,
    MAX_GTI_ROWS,
    MAX_STATE_SNAPSHOT_BYTES,
    MAX_STATE_SNAPSHOT_CELLS,
    validate_derived_name,
)


class WeightedRequest(BaseModel):
    model_config = ConfigDict(extra="forbid", allow_inf_nan=False)
    event_list_name: str = Field(min_length=1, max_length=256)
    expected_dataset_id: str = Field(min_length=1, max_length=128)
    selection: EventSelection | None = None
    weight_column: str = Field(pattern=r"^[a-zA-Z][a-zA-Z0-9_.]{0,67}$")
    dt: float = Field(strict=True, gt=0)
    output_name: str = Field(min_length=1, max_length=64)
    background: bool = Field(default=False, strict=True)


def _weights(events, name):
    key = name.lower().replace(".", "_")
    if key in {"pi", "energy", "detector_id", "time", "gti", "dt", "mask"}:
        raise ValueError("Select an additional event weight column")
    values = vars(events).get(key)
    if (
        not isinstance(values, np.ndarray)
        or values.shape != events.time.shape
        or values.dtype.kind not in "iuf"
    ):
        raise ValueError(
            "Load a numeric weight column with one value per event in Additional Columns"
        )
    # Selection has already removed excluded rows. Converting a remaining
    # masked array with asarray would silently expose its underlying values.
    if np.ma.is_masked(values):
        raise ValueError(
            "The selected weight column contains masked rows. "
            "Select photons with valid weights before binning."
        )
    values = np.asarray(values, dtype=float)
    if not np.isfinite(values).all() or not np.any(values):
        raise ValueError("Event weights must be finite and cannot all be zero")
    return key, values


def _grid(gti, dt):
    """Allocate only complete observed bins, including those with no arrivals."""
    origin = gti[0, 0]
    width = np.longdouble(dt)
    if not np.isfinite(width) or width <= 0 or np.max(np.abs(gti)) / width > 2**40:
        raise ValueError("Choose a bin width resolvable at this time reference")
    offsets = (gti - origin) / width
    rounded = np.rint(offsets)
    # Snap only representational differences at an integral clock boundary.
    tol = 4 * np.finfo(float).eps * np.maximum(1, np.abs(offsets))
    offsets = np.where(np.abs(offsets - rounded) <= tol, rounded, offsets)
    start = np.ceil(offsets[:, 0]).astype(np.int64)
    stop = np.floor(offsets[:, 1]).astype(np.int64)
    keep = stop > start
    start, stop = start[keep], stop[keep]
    if not len(start) or np.sum(stop - start) > MAX_EXPORT_ROWS:
        raise ValueError(
            "Choose a width yielding 1 to 2,000,000 complete observed bins"
        )
    indexes = np.concatenate([np.arange(i, j) for i, j in zip(start, stop)])
    left = origin + indexes * width
    right = origin + (indexes + 1) * width
    edges = np.column_stack((origin + start * width, origin + stop * width))
    edges[:, 0] = np.maximum(edges[:, 0], gti[keep, 0])
    edges[:, 1] = np.minimum(edges[:, 1], gti[keep, 1])
    return left, right, edges


def compute(payload, emit=None):
    request = WeightedRequest.model_validate(payload["request"])
    if emit:
        emit("progress", (0.1, "Selecting weighted photons"))
    events = apply_event_selection(payload["events"], request.selection)
    key, weights = _weights(events, request.weight_column)
    messages = [
        "Fixed weights and independent photon arrivals assumed. Errors are the square root of the sum of squared weights. Weight uncertainty is excluded."
    ]
    if stored_gti(events) is None:
        messages.append(
            "No stored GTIs. Using the first to last photon span as inferred exposure."
        )
    gti = event_gtis(events)
    if len(gti) > MAX_GTI_ROWS:
        raise ValueError("Select at most 10,000 good-time intervals")
    with collect_warnings(messages):
        dt = compatible_event_dt(events, request.dt)
        left, right, edges = _grid(gti, dt)
        counts = np.zeros(len(left), dtype=float)
        variance = np.zeros_like(counts)
        contributed = 0
        for start in range(0, len(weights), 65536):
            if emit:
                emit(
                    "progress",
                    (
                        0.2 + 0.6 * start / len(weights),
                        "Accumulating weights and variances",
                    ),
                )
            part = slice(start, start + 65536)
            times = events.time[part]
            index = np.searchsorted(left, times, side="right") - 1
            keep = (index >= 0) & (times < right[index]) & _within(times, edges)
            selected = weights[part][keep]
            contributed += len(selected)
            with np.errstate(over="raise", invalid="raise", under="raise"):
                np.add.at(counts, index[keep], selected)
                np.add.at(variance, index[keep], selected**2)
        if not np.any(variance):
            raise ValueError("No nonzero weights contribute to complete observed bins")
        if not np.isfinite(counts / dt).all() or not np.isfinite(variance).all():
            raise ValueError(
                "Weighted count rates or variances exceed numerical limits"
            )
        curve = Lightcurve(
            left + np.longdouble(dt) / 2,
            counts,
            err=np.sqrt(variance),
            err_dist="gauss",
            dt=dt,
            gti=edges,
            mjdref=events.mjdref,
            skip_checks=True,
        )
        for field in ("timesys", "timeref", "ephem", "mission", "instr", "header"):
            setattr(curve, field, deepcopy(getattr(events, field, None)))
    if np.any(weights < 0):
        messages.append(
            "Signed event weights were supplied. Net bin values can be negative."
        )
    if emit:
        emit("progress", (0.9, "Recording event weight provenance"))
    attach_spectrum_identity(
        curve,
        operation="weighted_lightcurve",
        backend_session_id=payload["session"],
        inputs=[
            input_snapshot(request.event_list_name, events, request.expected_dataset_id)
        ],
        parameters={
            "dt": dt,
            "requested_dt": request.dt,
            "output_name": request.output_name,
            "weight_column": key,
            "weight_sha256_float64_le": _array_digest(weights),
            "contributing_events": contributed,
            "variance": "sum_squared_weights",
            "bin_policy": "complete_half_open_bins_on_selected_gti_grid",
        },
        warnings=messages,
        result_kind="lightcurve",
    )
    return curve


class WeightedService(BaseService):
    def run(self, request, manager=None):
        try:
            name, source = request.output_name, request.event_list_name
            issue = validate_derived_name(name)
            if issue:
                raise ValueError(issue)
            session = self.state.session_id
            events = self.state.copy_event_data(
                source,
                max_events=MAX_EXPORT_ROWS,
                max_cells=MAX_STATE_SNAPSHOT_CELLS,
                max_bytes=MAX_STATE_SNAPSHOT_BYTES,
                expected_dataset_id=request.expected_dataset_id,
            )
            if events is None:
                raise ValueError("The selected observation is no longer available")
            payload = dict(request=request.model_dump(), events=events, session=session)

            def publish(curve):
                identity = curve.result_identity
                (parent,) = identity["inputs"]
                if (
                    identity["backend_session_id"] != session
                    or identity["operation"] != "weighted_lightcurve"
                    or identity["parameters"]["output_name"] != name
                    or identity["parameters"]["weight_column"]
                    != request.weight_column.lower().replace(".", "_")
                    or (parent["name"], parent["dataset_id"])
                    != (source, request.expected_dataset_id)
                ):
                    raise ValueError("Weighted result does not match the request")
                time, counts, stride = _decimate_for_plot(
                    curve.time, curve.counts, DEFAULT_MAX_PLOT_POINTS
                )
                data = {
                    "name": name,
                    "time": time.astype(float).tolist(),
                    "counts": counts.tolist(),
                    "n_bins": len(curve.time),
                    "dt": float(curve.dt),
                    "plot_stride": stride,
                    "time_range": [float(curve.time[0]), float(curve.time[-1])],
                    "count_rate_mean": float(
                        np.mean(curve.counts / curve.dt, dtype=np.longdouble)
                    ),
                    **deepcopy(identity),
                }
                with self.state.guard_event_source(source, request.expected_dataset_id):
                    if self.state.session_id != session:
                        raise ValueError("The analysis session changed")
                    if not self.state.add_lightcurve_data_if_absent(name, curve):
                        raise ValueError("This light curve name already exists")
                return dict(
                    kind="weighted_lightcurve",
                    name=name,
                    result_id=identity["result_id"],
                ), self.create_result(
                    True,
                    data,
                    "Stored weighted light curve",
                    warnings=data["warnings"].copy(),
                )

            if not request.background:
                return publish(compute(payload))[1]
            job = manager.submit_analysis_job(
                target="services.weighted_events:compute",
                payload=payload,
                display_name="Weighted light curve",
                publish=publish,
            )
            return self.create_result(
                True, {"job_id": job.id}, "Weighted light curve submitted"
            )
        except Exception as exc:
            return self.handle_error(exc, "Binning weighted events")
