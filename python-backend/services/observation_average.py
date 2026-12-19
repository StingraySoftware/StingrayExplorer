"""Average complete Fourier segments without crossing observation boundaries."""

from typing import Literal

import numpy as np
from pydantic import BaseModel, ConfigDict, Field, model_validator
from stingray import AveragedPowerspectrum

from .analysis_helpers import collect_warnings, event_gtis, timing_reference_error
from .base_service import BaseService
from .curve_exposure import scaled_fractions
from .curve_transforms import observed_runs
from .scientific_compatibility import stored_gti
from .spectrum_service import SpectrumService
from .state_manager import StateManager
from .utility_helpers import MAX_GTI_ROWS, validate_derived_name


class ObservationAverageRequest(BaseModel):
    model_config = ConfigDict(extra="forbid", allow_inf_nan=False)
    lightcurve_names: list[str] = Field(min_length=2, max_length=16)
    expected_lightcurve_ids: list[str] = Field(min_length=2, max_length=16)
    norm: Literal["leahy", "frac", "abs", "none"] = "leahy"
    segment_size: float = Field(strict=True, gt=0)
    output_name: str | None = None
    background: bool = Field(default=False, strict=True)

    @model_validator(mode="after")
    def distinct(self):
        if len(self.lightcurve_names) != len(self.expected_lightcurve_ids):
            raise ValueError("Provide one result ID per observation")
        for keys in (self.lightcurve_names, self.expected_lightcurve_ids):
            if not all(keys) or len(set(keys)) != len(keys):
                raise ValueError("Choose distinct observations")
        return self


def _segments(curve, samples, row):
    indices, edges = observed_runs(curve)
    if str(curve.err_dist).lower() != "poisson" or np.any(curve.counts[indices] < 0):
        raise ValueError("Observation averaging requires nonnegative Poisson counts")
    fractions = scaled_fractions(curve, indices)
    if fractions is not None and np.any(fractions != 1):
        raise ValueError("Exposure-scaled counts do not have Poisson noise")
    raw = getattr(curve, "frac_exp", None)
    if raw is not None and (
        np.shape(raw) != curve.time.shape or np.any(np.asarray(raw)[indices] != 1)
    ):
        raise ValueError("Use fully exposed bins for observation averaging")
    dt = np.longdouble(curve.dt)
    blocks, intervals = [], []
    empty = tail = used = 0
    for start, stop in zip(edges[:-1], edges[1:]):
        length = stop - start
        tail += int(length % samples)
        if length < samples:
            continue
        pick = indices[start : stop - length % samples]
        runs = np.asarray(curve.counts[pick], dtype=float).reshape(-1, samples)
        keep = np.any(runs != 0, axis=1)
        empty += int(np.count_nonzero(~keep))
        if not keep.any():
            continue
        blocks.append(runs[keep])
        used += len(blocks[-1])
        limits = np.flatnonzero(np.diff(np.r_[False, keep, False])).reshape(-1, 2)
        first = np.longdouble(curve.time[pick[0]]) - dt / 2
        intervals.extend(first + limits * (dt * samples))
        if len(intervals) > MAX_GTI_ROWS:
            raise ValueError("Too many separate Fourier windows")
    if not used:
        raise ValueError(f"{row['name']} has no complete nonempty segments")
    # Reconstructing an edge from a centre can extend an otherwise
    # touching interval by one rounding step. Clip each end to the GTI
    # containing its outermost bin, before testing for real overlaps.
    if stored_gti(curve) is not None:
        gtis = event_gtis(curve)
        intervals = np.asarray(intervals, dtype=np.longdouble)
        centers = intervals + np.array([dt / 2, -dt / 2])
        which = np.searchsorted(gtis[:, 0], centers, side="right") - 1
        if np.any(which < 0) or np.any(which[:, 0] != which[:, 1]):
            raise ValueError(
                "Fourier segments must stay within a single good-time interval"
            )
        bounds = gtis[which[:, 0]]
        intervals[:, 0] = np.maximum(intervals[:, 0], bounds[:, 0])
        intervals[:, 1] = np.minimum(intervals[:, 1], bounds[:, 1])
    row.update(
        n_segments=used,
        dropped_tail_bins=tail,
        empty_segments=empty,
        exposure_s=float(used * samples * dt),
        analysis_gti=intervals,
        mission=curve.mission,
        instrument=curve.instr,
        timesys=getattr(curve, "timesys", None),
        timeref=getattr(curve, "timeref", None),
        ephem=getattr(curve, "ephem", None),
    )
    return blocks, intervals


def compute(payload, emit=None):
    request = ObservationAverageRequest.model_validate(payload["request"])
    state = StateManager()
    state.session_id = payload["session"]
    service = SpectrumService(state)
    inputs, messages, windows, groups = [], [], [], []
    reference = payload["curves"][request.lightcurve_names[0]]
    dt = float(reference.dt)
    if not np.isfinite(dt) or dt <= 0:
        raise ValueError("Invalid sample duration")
    samples = round(request.segment_size / dt)
    if not 3 <= samples <= 2**20 or not np.isclose(
        samples * dt, request.segment_size, rtol=1e-12, atol=0
    ):
        raise ValueError("Use a whole number of 3 to 1,048,576 bins per segment")
    for i, (name, identity) in enumerate(
        zip(request.lightcurve_names, request.expected_lightcurve_ids, strict=True)
    ):
        if emit:
            emit(
                "progress",
                (
                    0.05 + 0.35 * i / len(request.lightcurve_names),
                    "Checking observation windows",
                ),
            )
        state.add_lightcurve_data_with_identity(name, payload["curves"][name], identity)
        curve, source = service._lightcurve_source(name, None, None, identity)
        issue = timing_reference_error(reference, curve)
        if issue:
            raise ValueError(issue)
        if any(
            getattr(reference, k) != getattr(curve, k)
            for k in ("dt", "mission", "instr")
        ):
            raise ValueError(
                "Use the same bin width, mission and instrument for all observations"
            )
        blocks, intervals = _segments(curve, samples, source)
        groups.extend(blocks)
        windows.extend(
            (interval, stored_gti(curve) is not None) for interval in intervals
        )
        if len(windows) > MAX_GTI_ROWS:
            raise ValueError("Select at most 10,000 separate Fourier windows")
        inputs.append(source)
        messages.extend(source["lineage"].get("warnings") or [])
        if source["dropped_tail_bins"] or source["empty_segments"]:
            messages.append(
                f"{name} excluded {source['dropped_tail_bins']} trailing bins and {source['empty_segments']} empty segments."
            )
    # Once clipped to explicit GTIs, an overlapping bin cannot be fixed
    # by relabelling it: its counts are already part of both transforms.
    # Preserve the old roundoff allowance for implicit, non-exact edges.
    windows.sort(key=lambda entry: entry[0][0])
    for (previous, declared), (current, other) in zip(windows, windows[1:]):
        if current[0] < previous[1]:
            scale = max(1, abs(previous[1]), abs(current[0]))
            tolerance = 4 * np.finfo(float).eps * scale
            if (
                (declared and other)
                or (dt / 2) % np.spacing(float(scale)) == 0
                or previous[1] - current[0] > tolerance
                or tolerance >= dt / 4
            ):
                raise ValueError(
                    "Overlapping analysis intervals would double-count exposure"
                )
            current[0] = previous[1]
    windows = np.asarray([pair for pair, _ in windows], dtype=np.longdouble)
    for source in inputs:
        source["analysis_gti"] = np.asarray(source["analysis_gti"]).astype(str).tolist()
    messages.append(
        "Verify that source selection, calibration and observing conditions are comparable. All segments share one mean count rate."
    )
    total = sum(row["n_segments"] for row in inputs)

    def segments():
        number = 0
        for group in groups:
            for segment in group:
                if emit and number % max(1, total // 20) == 0:
                    emit(
                        "progress",
                        (0.4 + 0.5 * number / total, "Averaging observation segments"),
                    )
                number += 1
                yield segment

    with collect_warnings(messages):
        spectrum = AveragedPowerspectrum.from_lc_iterable(
            segments(),
            dt,
            segment_size=samples * dt,
            norm=request.norm,
            silent=True,
            use_common_mean=True,
        )
    if (
        int(spectrum.m) != total
        or not np.isfinite(spectrum.power).all()
        or not np.isfinite(spectrum.power_err).all()
    ):
        raise ValueError(
            "The averaged spectrum lost segments or produced invalid powers"
        )
    spectrum.gti = windows
    spectrum.mjdref = reference.mjdref
    data = service._complete(
        spectrum,
        request.output_name,
        "averaged_power_spectrum",
        inputs,
        dict(
            dt=dt,
            segment_size=request.segment_size,
            norm=request.norm,
            output_name=request.output_name,
            observation_averaging="pooled_segments",
            exposure_s=total * samples * dt,
            samples_per_segment=samples,
        ),
        messages,
    )
    return dict(data=data, stored=spectrum if request.output_name else None)


class ObservationAverageService(BaseService):
    def run(self, request, manager=None):
        try:
            session = self.state.session_id
            name = request.output_name
            if name is not None:
                issue = validate_derived_name(name)
                if issue:
                    raise ValueError(issue)
                if self.state.get_spectrum_data(name) is not None:
                    raise ValueError("Spectrum already exists. Choose a new name.")
            ids = dict(
                zip(
                    request.lightcurve_names,
                    request.expected_lightcurve_ids,
                    strict=True,
                )
            )
            curves = self.state.snapshot_lightcurve_group(ids, max_total=4_000_000)
            payload = dict(request=request.model_dump(), session=session, curves=curves)

            def publish(result):
                data, stored = result["data"], result["stored"]
                if (
                    data["name"] != name
                    or data["backend_session_id"] != session
                    or data["operation"] != "averaged_power_spectrum"
                    or data["parameters"]["observation_averaging"] != "pooled_segments"
                    or [(row["name"], row["result_id"]) for row in data["inputs"]]
                    != list(ids.items())
                    or (
                        name
                        and stored.result_identity["result_id"] != data["result_id"]
                    )
                ):
                    raise ValueError("The submitted observations changed")
                with self.state.guard_lightcurve_group(ids, curves):
                    self.state.publish_spectrum_job(name, stored, session, {}, ids)
                return dict(
                    kind="averaged_power_spectrum",
                    name=name or "",
                    result_id=data["result_id"],
                ), self.create_result(
                    True,
                    data,
                    "Averaged observations",
                    warnings=data["warnings"],
                )

            if not request.background:
                return publish(compute(payload))[1]
            job = manager.submit_analysis_job(
                target="services.observation_average:compute",
                payload=payload,
                display_name="Average observations",
                publish=publish,
            )
            return self.create_result(
                True, {"job_id": job.id}, "Observation average submitted"
            )
        except Exception as exc:
            return self.handle_error(exc, "Averaging observations")
