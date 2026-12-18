"""Generate and validate clock-labelled interval tables for the GTI workbench."""

from typing import Annotated, Literal

import numpy as np
from pydantic import BaseModel, ConfigDict, Field, model_validator

from .curve_transforms import observed_runs
from .gti_service import _interval_payload, _safe_data, _validate_gti_array
from .lightcurve_service import _result_identity
from .scientific_compatibility import stored_gti
from .spectrum_products import _decimal
from .utility_helpers import MAX_GTI_ROWS, operation_provenance

Reference = Literal["absolute_mission_time", "relative_seconds"]
Row = Annotated[list[float], Field(min_length=2, max_length=2)]
MAX_CONDITION_BINS = 1_000_000


class TableModel(BaseModel):
    model_config = ConfigDict(strict=True, extra="forbid", allow_inf_nan=False)


class EdgeFilter(TableModel):
    trim_start_s: float = Field(default=0, ge=0)
    trim_stop_s: float = Field(default=0, ge=0)
    min_duration_s: float = Field(default=0, ge=0)


class Condition(EdgeFilter):
    name: str = Field(min_length=1, max_length=256)
    expected_result_id: str = Field(min_length=1, max_length=128)
    quantity: Literal["counts", "rate"]
    minimum: float | None = None
    maximum: float | None = None

    @model_validator(mode="after")
    def limits(self):
        if self.minimum is None and self.maximum is None:
            raise ValueError("Supply at least one threshold")
        if (
            self.minimum is not None
            and self.maximum is not None
            and self.minimum >= self.maximum
        ):
            raise ValueError("The maximum must exceed the minimum")
        return self


class IntervalFilter(EdgeFilter):
    gtis: list[Row] = Field(min_length=1, max_length=MAX_GTI_ROWS)
    time_reference: Reference


class TableMetadata(TableModel):
    time_reference: Reference
    time_unit: Literal["s"] = "s"
    mjdref: str | None = Field(
        default=None,
        max_length=64,
        pattern=r"^[+-]?(?:[0-9]+\.?[0-9]*|\.[0-9]+)(?:[eE][+-]?[0-9]+)?$",
    )
    timesys: str | None = Field(default=None, max_length=64)
    timeref: str | None = Field(default=None, max_length=64)
    condition: Condition | None = None
    edge_filter: EdgeFilter | None = None
    input_sha256: str | None = Field(default=None, pattern=r"^[0-9a-f]{64}$")

    @model_validator(mode="after")
    def timing(self):
        if self.mjdref is not None and not np.isfinite(float(self.mjdref)):
            raise ValueError("MJDREF must be finite")
        if self.time_reference == "relative_seconds" and any(
            x is not None
            for x in (self.mjdref, self.timesys, self.timeref, self.condition)
        ):
            raise ValueError("Relative times cannot declare a mission clock")
        return self


def validated(rows):
    array, problem = _validate_gti_array(rows)
    if problem:
        raise ValueError(problem)
    return array


def trim(gtis, settings, warnings):
    left, right = gtis[:, 0], gtis[:, 1]
    with np.errstate(over="ignore"):
        start = left + settings.trim_start_s
        stop = right - settings.trim_stop_s
    if (settings.trim_start_s and np.any(start == left)) or (
        settings.trim_stop_s and np.any(stop == right)
    ):
        raise ValueError("The requested edge trim is below the timestamp precision")
    keep = (stop > start) & (stop - start >= settings.min_duration_s)
    if not keep.any():
        raise ValueError("No intervals remain after trimming and duration filtering")
    if not keep.all():
        warnings.append(
            f"Removed {int((~keep).sum())} short or empty intervals after trimming."
        )
    return validated(np.column_stack((start[keep], stop[keep])))


def result(array, meta, operation, source, warnings):
    metadata = meta.model_dump(exclude_none=True)
    data = {
        **_interval_payload(array),
        "time_reference": meta.time_reference,
        "time_unit": meta.time_unit,
        "metadata": metadata,
        "provenance": operation_provenance(
            operation, input_source=source, parameters=metadata
        ),
    }
    return _safe_data(data, warnings)


def filter_intervals(request):
    warnings = []
    edges = EdgeFilter.model_validate(
        request.model_dump(exclude={"gtis", "time_reference"})
    )
    array = trim(validated(request.gtis), edges, warnings)
    meta = TableMetadata(time_reference=request.time_reference, edge_filter=edges)
    return result(
        array,
        meta,
        "gti.filter",
        {"type": "manual_gtis", "gtis": request.gtis},
        warnings,
    )


def condition_intervals(state, request):
    session = state.session_id
    captured = state.copy_lightcurve_data_with_identity(
        request.name, request.expected_result_id
    )
    if not captured:
        raise ValueError("The selected light curve no longer exists")
    curve, identity = captured
    parent = _result_identity(curve, identity, session)
    warnings = list(parent.get("warnings", []))
    if np.size(curve.time) > MAX_CONDITION_BINS:
        raise ValueError("GTI generation is limited to 1,000,000 light-curve bins")
    if stored_gti(curve) is None:
        warnings.append("No stored GTIs. Only the sampled bin windows were considered.")
    indices, breaks = observed_runs(curve)
    dt = np.longdouble(curve.dt)
    values = np.asarray(curve.counts, dtype=np.longdouble)[indices]
    if request.quantity == "rate":
        with np.errstate(over="ignore"):
            values = values / dt
        if not np.isfinite(values).all():
            raise ValueError("The count rate cannot be represented")
    selected = np.ones(len(values), dtype=bool)
    exposure = getattr(curve, "frac_exp", None)
    if exposure is not None:
        exp = np.asarray(exposure)
        if (
            exp.shape != curve.time.shape
            or exp.dtype.kind not in "iuf"
            or not np.isfinite(exp).all()
            or np.any((exp < 0) | (exp > 1))
        ):
            raise ValueError(
                "Fractional exposures must be aligned values between zero and one"
            )
        selected &= exp[indices] == 1
        if not selected.all():
            warnings.append(
                f"Excluded {int((~selected).sum())} bins with incomplete exposure."
            )
    if request.minimum is not None:
        selected &= values >= request.minimum
    if request.maximum is not None:
        selected &= values < request.maximum
    if not selected.any():
        raise ValueError("No fully exposed bins match the condition")
    start = selected & ~np.r_[False, selected[:-1]]
    end = selected & ~np.r_[selected[1:], False]
    start[breaks[:-1]] = selected[breaks[:-1]]
    end[breaks[1:] - 1] = selected[breaks[1:] - 1]
    if np.count_nonzero(start) > MAX_GTI_ROWS:
        raise ValueError("The condition produces more than 10,000 intervals")
    time = np.asarray(curve.time, dtype=np.longdouble)
    rows = np.column_stack((time[indices[start]] - dt / 2, time[indices[end]] + dt / 2))
    array = trim(validated(rows), request, warnings)
    meta = TableMetadata(
        time_reference="absolute_mission_time",
        mjdref=_decimal(getattr(curve, "mjdref", None)),
        timesys=getattr(curve, "timesys", None),
        timeref=getattr(curve, "timeref", None),
        condition=request,
    )
    source = {
        "type": "lightcurve",
        "name": request.name,
        "result_id": identity,
        "dt_s": float(dt),
    }
    data = result(array, meta, "gti.condition", source, warnings)
    with state.guard_lightcurve_source(request.name, identity):
        if session != state.session_id:
            raise ValueError("The workspace changed during GTI generation")
        return data
