"""Conditional pulse injection and recovery on an observed photon stream."""

import numpy as np
from pydantic import BaseModel, ConfigDict, Field, model_validator

from .base_service import BaseService
from .pulsar_products import pulsar_source_warnings, validate_pulsar_source_input
from .spectrum_products import input_snapshot
from .stored_results import output_name_error, publish_record, stored_result_field


class PulseRecoveryRequest(BaseModel):
    model_config = ConfigDict(strict=True, extra="forbid", allow_inf_nan=False)
    event_list_name: str = Field(min_length=1, max_length=256)
    expected_event_list_id: str = Field(min_length=1, max_length=256)
    frequency: float = Field(ge=1e-12, le=1e6)
    step_hz: float = Field(gt=0, le=1e6)
    half_steps: int = Field(ge=1, le=256)
    amplitude: float = Field(ge=0, le=1)
    peak_phase: float = Field(ge=0, lt=1)
    trials: int = Field(ge=2, le=256)
    seed: int = Field(ge=0, le=4294967295)
    output_name: str | None = Field(default=None, max_length=64)

    def grid(self):
        return self.frequency + np.arange(-self.half_steps, self.half_steps + 1) * self.step_hz

    @model_validator(mode="after")
    def check_grid(self):
        grid = self.grid()
        if grid[0] < 1e-12 or grid[-1] > 1e6 or np.any(np.diff(grid) <= 0):
            raise ValueError("Choose distinct frequencies between 1e-12 and 1e6 Hz")
        return self


def _budget(request, count):
    from .pulsar_math import PULSAR_LIMITS

    if count < 2:
        raise ValueError("Select at least two recorded photons")
    work = (2 * request.trials + 1) * (2 * request.half_steps + 1) * count
    if work > PULSAR_LIMITS["max_search_work"]:
        raise ValueError("Reduce trials, grid or source to at most 100 million event evaluations")


def _scores(times, grid):
    from .pulsar_math import phase_values, z_n_events

    values = np.array([z_n_events(phase_values(times, float(f)), 1) for f in grid])
    if not np.isfinite(values).all() or np.any(values < 0):
        raise ValueError("Nonfinite or negative Rayleigh power")
    return values


def _summarize(scores, prefix, center, trials):
    from scipy.stats import binomtest

    peaks = np.argmax(scores, axis=1)
    unique = (scores == scores.max(axis=1, keepdims=True)).sum(axis=1) == 1
    counts = np.bincount(peaks[unique], minlength=scores.shape[1])
    successes = int(counts[center])
    interval = binomtest(successes, trials).proportion_ci(confidence_level=.95, method="wilson")
    return {
        prefix + "_mean": scores.mean(axis=0).tolist(),
        prefix + "_sd": scores.std(axis=0, ddof=1).tolist(),
        prefix + "_peaks": counts.tolist(),
        prefix + "_ties": int(np.count_nonzero(~unique)),
        prefix + "_fraction": successes / trials,
        prefix + "_low": float(interval.low),
        prefix + "_high": float(interval.high),
    }


def calculate(payload, emit=None):
    from . import pulsar_math as timing

    request = PulseRecoveryRequest.model_validate(payload["request"])
    source = payload["source"]
    _budget(request, len(source["time"]))
    grid = request.grid()
    data = timing.prepare_pulsar_data(source["time"], source["gti"])
    timing._phase_precision(data, float(grid[-1]), 4)
    times = data["time_offsets"]
    if len(times) < 2 or times[0] == times[-1]:
        raise ValueError("Need distinct arrival times within explicit good-time intervals")
    phase = timing.phase_values(times, request.frequency)
    modulation = np.cos(2 * np.pi * (phase - request.peak_phase))
    probability = (1 + request.amplitude * modulation) / (1 + request.amplitude)
    # Independent random streams keep control sampling from changing future
    # injection trials. Both arms use only indices of actual recorded photons.
    inject, control = [
        np.random.Generator(np.random.PCG64(s))
        for s in np.random.SeedSequence(request.seed).spawn(2)
    ]
    baseline = _scores(times, grid)
    injected, controls, sizes = [], [], []
    for trial in range(request.trials):
        if emit:
            emit("progress", (trial / request.trials, f"Pulse recovery {trial + 1}/{request.trials}"))
        selected = times[inject.random(len(times)) < probability]
        size = len(selected)
        sizes.append(size)
        if size < 2:
            continue
        indices = np.sort(control.choice(len(times), size=size, replace=False))
        injected.append(_scores(selected, grid))
        controls.append(_scores(times[indices], grid))
    if len(injected) < 2:
        raise ValueError("Fewer than two usable trials. Select more photons or lower the amplitude")
    warnings = [
        *pulsar_source_warnings(source), *data["warnings"],
        "Thinning modulates all recorded arrivals, including background. The imposed amplitude describes the selection probability.",
        "A recovery requires a unique maximum at the central frequency. Ties and draws with fewer than two photons count as misses.",
        "Intervals describe random thinning of this observation only. Intrinsic variability, time resolution and the observing window affect both arms. No detection significance is inferred.",
    ]
    return dict(
        dataset_id=request.expected_event_list_id, source_digest=source["source_digest"],
        reference_time=data["reference_time"], selected_photons=len(times),
        frequency=grid.tolist(), observed=baseline.tolist(), center=request.half_steps,
        trials=request.trials, retained=sizes, usable=len(injected),
        amplitude=request.amplitude, peak_phase=request.peak_phase, seed=request.seed,
        **_summarize(np.array(injected), "injected", request.half_steps, request.trials),
        **_summarize(np.array(controls), "control", request.half_steps, request.trials),
        warnings=warnings,
    )


class PulseRecoveryService(BaseService):
    def submit(self, request, manager):
        try:
            name, identity = request.event_list_name, request.expected_event_list_id
            output = request.output_name
            if issue := output_name_error(self.state, output):
                raise ValueError(issue)
            events, source = self.state.capture_pulsar_source(name, identity)
            if source["gti"] is None:
                raise ValueError("Pulse recovery requires explicit good-time intervals")
            _budget(request, len(source["time"]))
            parent = input_snapshot(name, events, identity)
            parent["source_digest"] = source["source_digest"]
            settings = request.model_dump()

            def publish(data):
                with self.state.guard_event_source(name, identity):
                    if (
                        self.state.session_id != source["identity"]["backend_session_id"]
                        or data["source_digest"] != source["source_digest"]
                        or data["dataset_id"] != identity
                        or data["trials"] != request.trials
                        or data["frequency"] != request.grid().tolist()
                        or data["seed"] != request.seed
                        or data["amplitude"] != request.amplitude
                        or data["peak_phase"] != request.peak_phase
                    ):
                        raise ValueError("Pulse recovery does not match the requested observation and grid")
                    validate_pulsar_source_input(
                        {"input_snapshot": source}, self.state.get_event_data(name), source["identity"]
                    )
                    issue = publish_record(
                        self.state, output, data, operation="pulse_recovery",
                        input_source=parent,
                        parameters=dict(
                            **settings, effective_epoch_s=data["reference_time"],
                            gti_convention="[start, stop)", statistic="unbinned_Z2_1",
                            selection="(1 + amplitude*cos(2*pi*(phase-peak_phase))) / (1 + amplitude)",
                            control="uniform without replacement, matched photon count",
                            rng="SeedSequence.spawn(2), PCG64, injection then control",
                            recovery="unique central maximum over all trials",
                            interval="Wilson 95% conditional on observation",
                            scatter="sample SD over usable trials",
                        ),
                        units={"frequency": "Hz", "observed": "", "injected_mean": "",
                               "control_mean": "", "injected_sd": "", "control_sd": ""},
                        non_column_fields=["retained"],
                    )
                    if issue:
                        raise ValueError(issue)
                    stored = stored_result_field(self.state, output)
                return dict(
                    kind="pulse_recovery", name=output or "",
                    result_id=stored.get("stored_result", {}).get("result_id", ""),
                ), self.create_result(
                    True, data, "Pulse recovery complete", warnings=data["warnings"], **stored
                )

            job = manager.submit_analysis_job(
                target="services.pulse_recovery:calculate",
                payload=dict(request=settings, source=source),
                display_name="Pulse injection and recovery", publish=publish,
            )
            return self.create_result(True, {"job_id": job.id}, "Submitted pulse recovery")
        except Exception as exc:
            return self.handle_error(exc, "Preparing pulse recovery")
