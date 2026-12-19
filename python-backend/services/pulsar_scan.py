"""Coherent acceleration grids and windowed transient pulsation searches."""

from decimal import Decimal, localcontext
from typing import Literal

import numpy as np
from pydantic import BaseModel, ConfigDict, Field, model_validator

from models.pulsar import PulsarRequest
from .base_service import BaseService
from .pulsar_products import (
    _decimal,
    pulsar_source_warnings,
    validate_pulsar_source_input,
)
from .spectrum_products import input_snapshot
from .stored_results import output_name_error, publish_record, stored_result_field


class ScanRequest(BaseModel):
    model_config = ConfigDict(strict=True, extra="forbid", allow_inf_nan=False)
    event_list_name: str = Field(min_length=1, max_length=256)
    expected_event_list_id: str = Field(min_length=1, max_length=256)
    mode: Literal["acceleration", "transient"]
    frequency_min: float = Field(ge=1e-12)
    frequency_max: float = Field(le=1e6)
    frequency_count: int = Field(ge=2, le=8192)
    nharm: int = Field(ge=1, le=16)
    reference_time: str | None = Field(default=None, max_length=128)
    acceleration_min: float | None = None
    acceleration_max: float | None = None
    acceleration_count: int | None = Field(default=None, ge=2, le=256)
    window_s: float | None = Field(default=None, gt=0)
    background: bool = False
    output_name: str | None = None

    @model_validator(mode="after")
    def parameters(self):
        PulsarRequest.validate_reference_time(self.reference_time)
        if self.frequency_min >= self.frequency_max:
            raise ValueError("Choose increasing positive frequencies")
        values = (self.acceleration_min, self.acceleration_max, self.acceleration_count)
        if self.mode == "transient":
            if (
                self.window_s is None
                or any(x is not None for x in values)
                or self.reference_time is not None
            ):
                raise ValueError(
                    "Transient searches require a duration and use a local window epoch"
                )
        elif (
            self.window_s is not None
            or None in values
            or self.acceleration_min >= self.acceleration_max
        ):
            raise ValueError("Choose an increasing acceleration grid")
        return self


def _grid(low, high, count):
    grid = np.linspace(low, high, count)
    if not np.all(np.isfinite(grid)) or np.any(grid[1:] <= grid[:-1]):
        raise ValueError("Grid points are indistinct or nonfinite")
    return grid


def _windows(data, duration):
    from .pulsar_math import _offsets, _native_decimal

    times = data["times"]
    step = Decimal(str(duration))
    windows = []
    dropped = 0
    with localcontext() as context:
        context.prec = 100
        for start, stop in data["gti"]:
            # Anchor decimal durations to each GTI once. Round each boundary
            # to the observation precision, never add rounded steps repeatedly.
            origin = Decimal(_native_decimal(start))
            dtype = np.result_type(
                times.dtype, np.asarray(start).dtype, np.float64
            ).type
            left = start
            for index in range(1, 258):
                target = origin + step * index
                # Compare the same native edges used to bin arrivals. A
                # mathematically later target can round exactly to the GTI
                # stop. A stop even one representable tick earlier is short.
                right = dtype(str(target))
                if right > stop:
                    break
                if right <= left:
                    raise ValueError("Window edges exceed clock precision")
                if len(windows) >= 256:
                    raise ValueError("Choose at most 256 complete windows")
                i, j = np.searchsorted(times, [left, right], side="left")
                offsets = _offsets(times[i:j], _native_decimal(left))
                windows.append(([_decimal(left), _decimal(right)], offsets))
                left = right
                if left == stop:
                    break
            dropped += int(np.searchsorted(times, stop) - np.searchsorted(times, left))
    if not windows:
        raise ValueError("No complete windows fit inside the GTIs")
    return windows, dropped


def calculate(payload, emit=None):
    from . import pulsar_math as math

    request = ScanRequest.model_validate(payload["request"])
    source = payload["source"]
    data = math.prepare_pulsar_data(
        source["time"], source["gti"], request.reference_time
    )
    warnings = [*pulsar_source_warnings(source), *data["warnings"]]
    if math.PULSAR_LIMITS[
        "max_search_work"
    ] < request.frequency_count * request.nharm * len(data["times"]):
        raise ValueError("The event-frequency-harmonic search work budget is exceeded")
    freq = _grid(request.frequency_min, request.frequency_max, request.frequency_count)
    moving = request.mode == "acceleration"
    if moving:
        accel = _grid(
            request.acceleration_min,
            request.acceleration_max,
            request.acceleration_count,
        )
        span = float(np.max(np.abs(data["gti_offsets"])))
        drift = max(abs(accel[0]), abs(accel[-1])) / 299792458
        if drift * span >= 1:
            raise ValueError("The implied velocity change reaches light speed")
        if drift * span >= 0.01:
            warnings.append(
                "At least one trial spans a velocity change of 1% of light speed or more. Interpret the frequency derivative only. A physical acceleration requires a relativistic model."
            )
        for a in (accel[0], accel[-1]):
            for f in (freq[0], freq[-1]):
                for t in (data["gti_offsets"][0, 0], data["gti_offsets"][-1, 1]):
                    math._frequency(f * (1 - a * t / 299792458))
        math._phase_precision(
            dict(data, derivatives=(drift * freq[-1], 0)),
            freq[-1],
            max(4, request.nharm),
        )
        rows = [(float(a), data["time_offsets"]) for a in accel]
        windows = []
        warnings.append(
            "Constant apparent acceleration. Positive means receding. Intrinsic spin drift and orbital curvature can mimic or distort this signal."
        )
    else:
        windows_data, dropped = _windows(data, request.window_s)
        rows = [(0.0, times) for _, times in windows_data]
        windows = [bounds for bounds, _ in windows_data]
        math._phase_precision(
            {"gti_offsets": np.array([request.window_s])},
            freq[-1],
            max(4, request.nharm),
        )
        warnings.append(
            "Use complete, disjoint windows inside each continuous GTI. "
            f"Discarded {dropped} {'photon' if dropped == 1 else 'photons'} in partial tails. "
            "Windows with fewer than two photons have no statistic."
        )
    if (
        len(rows) * len(freq) > 65536
        or sum(len(times) for _, times in rows) * len(freq) * request.nharm
        > math.PULSAR_LIMITS["max_search_work"]
    ):
        raise ValueError(
            "Reduce the grid to 65,536 cells and 100 million event-frequency-harmonic evaluations"
        )
    scores, counts, derivatives = [], [], []
    for row, (acceleration, offsets) in enumerate(rows):
        if emit:
            emit("progress", (row / len(rows), "Evaluating unbinned harmonic power"))
        for f in freq:
            fdot = -float(f) * (acceleration / 299792458)
            if acceleration and (not fdot or not np.isfinite(fdot)):
                raise ValueError("The requested frequency drift is not representable")
            derivatives.append(fdot)
            counts.append(len(offsets))
            if len(offsets) < 2:
                scores.append(None)
                continue
            phases = math.phase_values(offsets, float(f), (fdot,) if fdot else ())
            value = float(math.z_n_events(phases, request.nharm))
            if not np.isfinite(value) or value < 0:
                raise ValueError("Invalid harmonic power")
            scores.append(value)
    usable = [i for i, v in enumerate(scores) if v is not None]
    if not usable:
        raise ValueError("No search row has at least two photons")
    best = max(usable, key=scores.__getitem__)
    warnings.append(
        "Descriptive Z² only. Gaps, clock resolution and incomplete phase coverage can produce peaks. There is no search-wide detection probability for these trials."
    )
    return dict(
        dataset_id=request.expected_event_list_id,
        mode=request.mode,
        freq=np.tile(freq, len(rows)).tolist(),
        statistic=scores,
        photons=counts,
        row=np.repeat(np.arange(len(rows)), len(freq)).tolist(),
        windows=windows,
        reference_time=data["reference_time"] if moving else None,
        **(
            dict(acceleration=np.repeat(accel, len(freq)).tolist(), fdot=derivatives)
            if moving
            else {}
        ),
        best_index=best,
        nharm=request.nharm,
        warnings=warnings,
    )


class ScanService(BaseService):
    def run(self, request, manager=None):
        try:
            if issue := output_name_error(self.state, request.output_name):
                raise ValueError(issue)
            name, identity = request.event_list_name, request.expected_event_list_id
            events, source = self.state.capture_pulsar_source(name, identity)
            if source["gti"] is None or not len(source["time"]):
                raise ValueError("Select photons with explicit good times")
            session = source["identity"]["backend_session_id"]
            parent = input_snapshot(name, events, identity)
            parent["source_digest"] = source["source_digest"]
            payload = dict(request=request.model_dump(), source=source)

            def publish(data):
                with self.state.guard_event_source(name, identity):
                    if (
                        session != self.state.session_id
                        or data["dataset_id"] != identity
                        or data["mode"] != request.mode
                    ):
                        raise ValueError("The search source changed during analysis")
                    validate_pulsar_source_input(
                        {"input_snapshot": source},
                        self.state.get_event_data(name),
                        source["identity"],
                    )
                    units = {"freq": "Hz", "photons": "ct", "statistic": ""}
                    if request.mode == "acceleration":
                        units.update(acceleration="m / s2", fdot="Hz / s")
                    error = publish_record(
                        self.state,
                        request.output_name,
                        data,
                        operation="pulsar_scan",
                        input_source=parent,
                        parameters={
                            **request.model_dump(exclude={"background", "output_name"}),
                            "statistic": "unbinned_Z2_n",
                            "window_convention": "[start, stop)",
                            "effective_epoch_s": data["reference_time"],
                        },
                        units=units,
                        non_column_fields=["windows"],
                    )
                    if error:
                        raise ValueError(error)
                    stored = stored_result_field(self.state, request.output_name)
                return dict(
                    kind="pulsar_scan",
                    name=request.output_name or "",
                    result_id=stored.get("stored_result", {}).get("result_id", ""),
                ), self.create_result(
                    True,
                    data,
                    "Pulsation grid measured",
                    warnings=data["warnings"],
                    **stored,
                )

            if not request.background:
                return publish(calculate(payload))[1]
            job = manager.submit_analysis_job(
                target="services.pulsar_scan:calculate",
                payload=payload,
                display_name="Search pulsation grid",
                publish=publish,
            )
            return self.create_result(
                True, {"job_id": job.id}, "Pulsation grid submitted"
            )
        except Exception as exc:
            return self.handle_error(exc, "Searching pulsation grid")
