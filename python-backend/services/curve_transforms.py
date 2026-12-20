"""Non-destructive operations on identified, binned light curves."""

from copy import deepcopy
from typing import Annotated, Literal

import numpy as np
from astropy import units as u
from astropy.table import Column, MaskedColumn
from astropy.utils.masked import Masked
from pydantic import BaseModel, ConfigDict, Field, model_validator
from stingray import Lightcurve

from .analysis_helpers import collect_warnings, event_gtis, timing_reference_error
from .base_service import BaseService
from .curve_corrections import subtract_background, subtract_baseline
from .curve_response import predict_response
from .curve_exposure import (
    accepted_bins, exact_bin_grid, exposure_selection, normalize_exposure, require_curve_samples,
)
from .lightcurve_service import _result_identity
from .scientific_compatibility import stored_gti
from .spectrum_products import _decimal, _public_lineage, attach_spectrum_identity
from .utility_helpers import validate_derived_name


class CurveTransformRequest(BaseModel):
    model_config = ConfigDict(strict=True, extra="forbid", allow_inf_nan=False)
    method: Literal[
        "trim",
        "split",
        "shift",
        "epoch",
        "join",
        "exposure",
        "subtract_background",
        "baseline",
        "impulse",
        "relativistic",
    ]
    name: str = Field(min_length=1)
    expected_result_id: str = Field(min_length=1)
    output_name: str = Field(min_length=1, max_length=64)
    second_name: str | None = Field(default=None, min_length=1)
    second_result_id: str | None = Field(default=None, min_length=1)
    start: float | None = None
    stop: float | None = None
    offset: float | None = None
    # Decimal text preserves the exact native reference epoch shared by
    # a different curve. Existing numeric clients keep their binary64 input.
    mjdref: (
        float
        | Annotated[
            str,
            Field(
                max_length=128,
                pattern=r"^[+-]?(?:\d+(?:\.\d*)?|\.\d+)(?:[eE][+-]?\d+)?$",
            ),
        ]
        | None
    ) = None
    smoothing: float | None = Field(default=None, gt=0, le=1e9)
    asymmetry: float | None = Field(default=None, gt=0, lt=1)
    iterations: int | None = Field(default=None, ge=1, le=100)
    background_scale: float | None = Field(default=None, gt=0)
    min_exposure: float | None = Field(default=None, ge=0, le=1)
    delay_bins: int | None = Field(default=None, ge=0, le=65_535)
    width_bins: int | None = Field(default=None, ge=1, le=65_536)
    intensity: float | None = Field(default=None, gt=0)
    background: bool = False

    @model_validator(mode="after")
    def options(self):
        required = {
            "trim": {"start", "stop"},
            "split": set(),
            "exposure": {"min_exposure"},
            "baseline": {"smoothing", "asymmetry", "iterations"},
            "impulse": {"delay_bins", "width_bins", "intensity"},
            "relativistic": set(),
            "subtract_background": (
                {"second_name", "second_result_id", "background_scale"}
                if self.second_name is not None
                else set()
            ),
            "shift": {"offset"},
            "epoch": {"mjdref"},
            "join": {"second_name", "second_result_id"},
        }
        provided = {
            key
            for key in (
                "smoothing",
                "asymmetry",
                "iterations",
                "background_scale",
                "min_exposure",
                "delay_bins",
                "width_bins",
                "intensity",
                "start",
                "stop",
                "offset",
                "mjdref",
                "second_name",
                "second_result_id",
            )
            if getattr(self, key) is not None
        }
        if provided != required[self.method]:
            raise ValueError(f"Incorrect parameters for {self.method}")
        if self.method == "impulse" and self.delay_bins + self.width_bins > 65_536:
            raise ValueError("Delay plus response width cannot exceed 65,536 bins")
        if self.method == "trim" and self.start >= self.stop:
            raise ValueError("Trim start must precede stop")
        if (
            self.name == self.second_name
            or self.expected_result_id == self.second_result_id
        ):
            raise ValueError("Choose distinct curves for this operation")
        problem = validate_derived_name(self.output_name)
        if problem:
            raise ValueError(problem)
        return self


def _validate(curve):
    time, counts = np.asarray(curve.time), np.asarray(curve.counts)
    if (
        time.ndim != 1
        or not time.size
        or counts.shape != time.shape
        or time.dtype.kind not in "iuf"
        or counts.dtype.kind not in "iuf"
        or not np.isfinite(time).all()
        or not np.isfinite(counts).all()
        or np.ndim(curve.dt)
        or not np.isfinite(curve.dt)
        or curve.dt <= 0
    ):
        raise ValueError(
            "A finite real series with a positive scalar bin width is required"
        )
    dt = np.longdouble(curve.dt)
    precision = np.finfo(time.dtype).eps if time.dtype.kind == "f" else 0
    tolerance = 4 * max(precision, np.finfo(float).eps) * max(1, np.max(np.abs(time)))
    t = time.astype(np.longdouble)
    if exact_bin_grid(time, dt):
        tolerance = 0
    if tolerance >= dt / 4 or np.any(np.diff(t) < dt - tolerance):
        raise ValueError(
            "The sampled bins overlap, are unordered or lack timestamp precision"
        )
    if stored_gti(curve) is not None:
        event_gtis(curve)
    return t, dt, tolerance


def observed_runs(curve, start=None, stop=None):
    """Return original bin indices in consecutive, fully exposed time windows."""
    t, dt, tol = _validate(curve)
    left, right = t - dt / 2, t + dt / 2
    keep = accepted_bins(curve)
    if stored_gti(curve) is not None:
        gti = event_gtis(curve)
        idx = np.searchsorted(gti[:, 0], left + tol, side="right") - 1
        keep &= (idx >= 0) & (right <= gti[idx, 1] + tol)
    if start is not None:
        keep &= left >= start - tol
    if stop is not None:
        keep &= right <= stop + tol
    indices = np.flatnonzero(keep)
    if not indices.size:
        raise ValueError("There are no complete bins inside the requested good times")
    require_curve_samples(curve, indices, errors=curve.err_dist == "gauss")
    breaks = np.flatnonzero(np.diff(t[indices]) > dt + tol) + 1
    return indices, np.r_[0, breaks, len(indices)]


def _edges(times, dt):
    tol = 0 if exact_bin_grid(times, dt) else (
        4 * np.finfo(float).eps * max(1, np.max(np.abs(times)))
    )
    breaks = np.flatnonzero(np.diff(times) > dt + tol) + 1
    return np.column_stack(
        (
            times[np.r_[0, breaks]] - dt / 2,
            times[np.r_[breaks, len(times)] - 1] + dt / 2,
        )
    )


def _build(curves, indices, times, intervals, epoch):
    """Copy aligned sample columns explicitly, avoiding a join that averages overlaps."""
    base = curves[0]

    def gather(key):
        columns = [getattr(curve, key, None) for curve in curves]
        if all(col is None for col in columns):
            return None
        if any(
            col is None or np.shape(col) != np.shape(curve.time)
            for col, curve in zip(columns, curves)
        ):
            raise ValueError(f"Incompatible {key} columns")
        unit = getattr(columns[0], "unit", None)
        if any(getattr(col, "unit", None) != unit for col in columns[1:]):
            raise ValueError(f"Cannot combine {key} columns with different units")
        selected = [col[index] for col, index in zip(columns, indices, strict=True)]
        values = np.concatenate([np.asarray(part) for part in selected])
        mask = None
        if any(np.ma.is_masked(part) for part in selected):
            mask = np.concatenate([np.ma.getmaskarray(part) for part in selected])
        if isinstance(columns[0], Column):
            options = dict(unit=unit, name=columns[0].name, copy=False)
            if mask is not None:
                return MaskedColumn(values, mask=mask, **options)
            return Column(values, **options)
        if unit is not None:
            quantity = u.Quantity(values, unit=unit, dtype=None, copy=False)
            return Masked(quantity, mask=mask, copy=False) if mask is not None else quantity
        return np.ma.array(values, mask=mask, copy=False) if mask is not None else values

    # Supplied standard errors must survive unchanged. Do not materialise a
    # synthetic error array on a Poisson source that never supplied one.
    has_errors = any(
        getattr(curve, "_counts_err", None) is not None
        or getattr(curve, "_countrate_err", None) is not None
        for curve in curves
    )
    result = Lightcurve(
        times,
        gather("counts"),
        dt=base.dt,
        gti=intervals,
        mjdref=epoch,
        err=gather("counts_err") if has_errors or base.err_dist == "gauss" else None,
        err_dist=base.err_dist,
        bg_counts=gather("bg_counts"),
        bg_ratio=gather("bg_ratio"),
        frac_exp=gather("frac_exp"),
        skip_checks=True,
        mission=base.mission,
        instr=base.instr,
        header=deepcopy(base.header) if len(curves) == 1 else None,
    )
    for key in ("timesys", "timeref", "ephem", "notes"):
        setattr(result, key, deepcopy(getattr(base, key, None)))
    for key in set.union(*(set(curve.array_attrs()) for curve in curves)) - {
        "bg_counts",
        "bg_ratio",
        "frac_exp",
    }:
        setattr(result, key, gather(key))
    _validate(result)
    if not np.array_equal(result.time, times) or np.longdouble(result.mjdref) != epoch:
        raise ValueError(
            "The installed light curve reader cannot preserve the transformed times or reference epoch"
        )
    return result


def _parts(curves, request, warnings, details):
    first = curves[0]
    t, dt, tol = _validate(first)
    epoch = np.longdouble(first.mjdref)
    if not np.isfinite(epoch):
        raise ValueError("Invalid reference epoch")
    if request.method in ("shift", "epoch"):
        require_curve_samples(first, errors=True)
        if request.method == "epoch":
            new_epoch = np.longdouble(request.mjdref)
            if not np.isfinite(new_epoch):
                raise ValueError("Invalid reference epoch")
            offset = (epoch - new_epoch) * 86400
        else:
            new_epoch = epoch
            offset = np.longdouble(request.offset)
        times = t + offset
        if not np.isfinite(times).all() or np.any(
            np.abs((times - offset) - t) > max(tol, dt * 1e-10)
        ):
            raise ValueError("The shift would lose timestamp precision")
        if offset and np.any(times == t):
            raise ValueError("The shift cannot be resolved at this epoch")
        intervals = stored_gti(first)
        if intervals is not None:
            intervals = np.asarray(intervals, dtype=np.longdouble) + offset
        if request.method == "shift":
            warnings.append(
                "Time shift changes the physical arrival times. No clock correction was inferred."
            )
        yield (
            request.output_name,
            _build(curves, [slice(None)], times, intervals, new_epoch),
        )
        return

    indices, edges = observed_runs(first, request.start, request.stop)
    if request.method in ("impulse", "relativistic"):
        prediction = predict_response(first, indices, edges, request, warnings, details)
        _validate(prediction)
        yield request.output_name, prediction
        return
    if request.method == "baseline":
        times = t[indices]
        output = _build(curves, [indices], times, _edges(times, dt), epoch)
        subtract_baseline(first, indices, edges, output, request, warnings)
        yield request.output_name, output
        return
    if request.method == "subtract_background":
        times = t[indices]
        output = _build([first], [indices], times, _edges(times, dt), epoch)
        other_indices = observed_runs(curves[1])[0] if len(curves) > 1 else None
        subtract_background(
            curves, indices, output, request.background_scale, warnings, other_indices
        )
        yield request.output_name, output
        return
    if request.method == "exposure":
        pick, fractions, divide = exposure_selection(
            first, indices, request.min_exposure, warnings
        )
        times = t[pick]
        output = _build(curves, [pick], times, _edges(times, dt), epoch)
        normalize_exposure(first, output, pick, fractions, divide, warnings)
        yield request.output_name, output
        return
    if request.method == "split":
        if len(edges) > 65:
            raise ValueError(
                "Split at most 64 contiguous runs at once. Trim the range first."
            )
        for i, (start, stop) in enumerate(zip(edges[:-1], edges[1:]), 1):
            pick = indices[start:stop]
            times = t[pick]
            yield (
                f"{request.output_name}_{i:02}",
                _build(curves, [pick], times, _edges(times, dt), epoch),
            )
        return
    times = t[indices]
    selected = [indices]
    if request.method == "join":
        second = curves[1]
        error = timing_reference_error(first, second)
        if error:
            raise ValueError(error)
        for key in ("dt", "err_dist", "mission", "instr"):
            if getattr(first, key) != getattr(second, key):
                raise ValueError(f"Cannot join curves with different {key}")
        other, _ = observed_runs(second)
        other_times = np.asarray(second.time, dtype=np.longdouble)[other]
        if other_times[0] < times[0]:
            curves = [second, first]
            indices, other = other, indices
            times, other_times = other_times, times
        if other_times[0] - times[-1] < dt - tol:
            raise ValueError(
                "Join requires disjoint observations without interleaved or overlapping bins"
            )
        selected = [indices, other]
        times = np.concatenate((times, other_times))
        if first.header is not None or second.header is not None:
            warnings.append(
                "The two original file headers remain on their respective sources."
            )
    yield request.output_name, _build(curves, selected, times, _edges(times, dt), epoch)


def transform(payload, emit=None):
    request = CurveTransformRequest.model_validate(payload["request"])
    curves = payload["curves"]
    inputs, warnings = [], []
    for curve, (name, identity) in zip(curves, payload["sources"].items(), strict=True):
        parent = _result_identity(curve, identity, payload["session"])
        warnings.extend(parent["warnings"])
        inputs.append(
            {
                "kind": "lightcurve",
                "name": name,
                "result_id": identity,
                "mjdref": _decimal(curve.mjdref),
                "dt": float(curve.dt),
                "lineage": _public_lineage(
                    {key: parent[key] for key in ("operation", "inputs", "parameters")}
                ),
            }
        )
    if emit:
        emit("progress", (0.2, "Checking bin edges and good times"))
    details = {}
    with collect_warnings(warnings):
        products = dict(_parts(curves, request, warnings, details))
    if emit:
        emit("progress", (0.8, "Recording light curve identities"))
    for name, curve in products.items():
        problem = validate_derived_name(name)
        if problem:
            raise ValueError(problem)
        attach_spectrum_identity(
            curve,
            operation="lightcurve_" + request.method,
            backend_session_id=payload["session"],
            inputs=inputs,
            parameters={
                **request.model_dump(exclude={"background"}, exclude_none=True),
                **details,
                "effective_output_name": name,
                "dt": float(curve.dt),
                "effective_mjdref": _decimal(curve.mjdref),
                "n_bins": len(curve.time),
            },
            warnings=warnings,
            result_kind="lightcurve",
            input_kind="lightcurve" if len(inputs) == 1 else "lightcurve_pair",
        )
    return products


class CurveTransformService(BaseService):
    def run(self, request, manager=None):
        try:
            session = self.state.session_id
            sources = {request.name: request.expected_result_id}
            if request.second_name is not None:
                sources[request.second_name] = request.second_result_id
            snapshots = self.state.snapshot_lightcurve_group(sources)
            payload = dict(
                request=request.model_dump(),
                sources=sources,
                curves=list(snapshots.values()),
                session=session,
            )

            def publish(products):
                summaries = []
                messages = []
                if not 1 <= len(products) <= (64 if request.method == "split" else 1):
                    raise ValueError("Invalid transformation product count")
                for i, (name, curve) in enumerate(products.items(), 1):
                    expected = request.output_name + (
                        f"_{i:02}" if request.method == "split" else ""
                    )
                    identity = curve.result_identity
                    if (
                        name != expected
                        or identity["operation"] != "lightcurve_" + request.method
                        or identity["backend_session_id"] != session
                        or identity["parameters"]["effective_output_name"] != expected
                        or [
                            (item["name"], item["result_id"])
                            for item in identity["inputs"]
                        ]
                        != list(sources.items())
                    ):
                        raise ValueError(
                            "The transformed curve does not match the submitted request"
                        )
                    messages.extend(identity["warnings"])
                    summaries.append(
                        dict(
                            name=name,
                            result_id=identity["result_id"],
                            n_bins=len(curve.time),
                            start=_decimal(curve.time[0]),
                            stop=_decimal(curve.time[-1]),
                            mjdref=_decimal(curve.mjdref),
                            dt=float(curve.dt),
                        )
                    )
                messages = list(dict.fromkeys(messages))
                self.state.publish_lightcurve_group(products, session, sources, snapshots)
                first = summaries[0]
                return {
                    "kind": "lightcurve_" + request.method,
                    "name": first["name"],
                    "result_id": first["result_id"],
                }, self.create_result(
                    True,
                    {
                        "products": summaries,
                        "result_id": first["result_id"],
                        "backend_session_id": session,
                        "method": request.method,
                        "warnings": messages,
                    },
                    "Stored transformed light curves",
                    warnings=messages,
                )

            if not request.background:
                return publish(transform(payload))[1]
            job = manager.submit_analysis_job(
                target="services.curve_transforms:transform",
                payload=payload,
                display_name="Light curve " + request.method,
                publish=publish,
            )
            return self.create_result(
                True, {"job_id": job.id}, "Light curve transformation submitted"
            )
        except Exception as exc:
            return self.handle_error(exc, "Transforming light curves")
