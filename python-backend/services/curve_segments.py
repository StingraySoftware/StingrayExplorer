"""Rate and variability measurements on complete, consecutive light curve bins."""

import numpy as np
from pydantic import BaseModel, ConfigDict, Field

from .base_service import BaseService
from .curve_exposure import scaled_fractions
from .curve_transforms import observed_runs
from .lightcurve_service import _result_identity
from .spectrum_products import _decimal, _public_lineage
from .stored_results import output_name_error, publish_record, stored_result_field


class SegmentRequest(BaseModel):
    model_config = ConfigDict(strict=True, extra="forbid", allow_inf_nan=False)
    name: str = Field(min_length=1)
    expected_result_id: str = Field(min_length=1)
    segment_size: float = Field(gt=0)
    output_name: str | None = None
    background: bool = False


def measure(payload, emit=None):
    request = SegmentRequest.model_validate(payload["request"])
    curve = payload["curve"]
    indices, edges = observed_runs(curve)
    dt = float(curve.dt)
    samples = round(request.segment_size / dt)
    if not 2 <= samples <= len(indices) or not np.isclose(
        samples * dt, request.segment_size, rtol=1e-12, atol=0
    ):
        raise ValueError(
            "A segment must span a whole number of at least two observed bins"
        )
    groups = np.diff(edges) // samples
    total = int(groups.sum())
    if not 1 <= total <= 65536:
        raise ValueError(
            "Choose a duration producing 1–65,536 complete segments within good times"
        )
    if emit:
        emit("progress", (0.15, "Selecting complete segments between gaps"))
    retained = np.concatenate(
        [
            indices[i : i + count * samples]
            for i, count in zip(edges[:-1], groups)
            if count
        ]
    ).reshape(total, samples)
    fractions = getattr(curve, "frac_exp", None)
    if fractions is not None and not np.all(np.asarray(fractions)[retained] == 1):
        raise ValueError(
            "Correct partial exposures before measuring segment variability"
        )
    counts = np.asarray(curve.counts, dtype=np.longdouble)[retained]
    model = str(curve.err_dist).lower()
    if model == "poisson":
        if np.any(counts < 0):
            raise ValueError("Poisson variability requires nonnegative counts")
        # For observed N and exposure f, Var(N/f) is estimated by N/f².
        fractions = scaled_fractions(curve, retained)
        variance_counts = counts if fractions is None else counts / fractions
        noise = variance_counts.mean(axis=1) / dt**2
    elif model == "gauss":
        if (
            getattr(curve, "_counts_err", None) is None
            and getattr(curve, "_countrate_err", None) is None
        ):
            raise ValueError("Gaussian noise requires supplied measurement errors")
        errors = np.asarray(curve.counts_err, dtype=np.longdouble)[retained]
        if not np.isfinite(errors).all() or np.any(errors < 0):
            raise ValueError("Measurement errors must be finite and nonnegative")
        noise = np.mean((errors / dt) ** 2, axis=1)
    else:
        raise ValueError(
            "Choose a light curve with Poisson or Gaussian measurement errors"
        )
    if emit:
        emit("progress", (0.6, "Computing rates and sample variances"))
    rate = counts.mean(axis=1) / dt
    variance = counts.var(axis=1, ddof=1) / dt**2
    excess = variance - noise
    valid = excess >= 0
    intrinsic = np.sqrt(np.maximum(excess, 0))
    positive = valid & (rate > 0)
    fractional = np.divide(intrinsic, rate, where=positive, out=np.zeros_like(rate))
    t = np.asarray(curve.time, dtype=np.longdouble)
    start = t[retained[:, 0]] - dt / 2
    stop = t[retained[:, -1]] + dt / 2

    def column(values, mask=None):
        data = np.asarray(values, dtype=float)
        if not np.isfinite(data).all():
            raise ValueError("The segment measurements exceed the finite output range")
        return (
            data.tolist()
            if mask is None
            else [float(v) if ok else None for v, ok in zip(data, mask)]
        )

    dropped = len(indices) - total * samples
    warnings = list(payload["warnings"])
    if dropped:
        warnings.append(f"Omitted {dropped} trailing bins in incomplete segments.")
    if not positive.all():
        warnings.append(
            "Negative excess variance has no real intrinsic rms. Fractional variability also requires a positive mean."
        )
    warnings.append(
        "Measurement errors are treated as independent. No correction for background or dead time is applied."
    )
    return dict(
        lightcurve_name=request.name,
        lightcurve_id=request.expected_result_id,
        dt=dt,
        segment_size=samples * dt,
        samples_per_segment=samples,
        n_segments=total,
        error_model=model,
        discarded_tail_bins=dropped,
        excluded_bins=len(t) - len(indices),
        start=column(start),
        stop=column(stop),
        time=column(start + (stop - start) / 2),
        mean_rate=column(rate),
        mean_rate_error=column(np.sqrt(noise / samples)),
        sample_rms=column(np.sqrt(variance)),
        noise_variance=column(noise),
        excess_variance=column(excess),
        intrinsic_rms=column(intrinsic, valid),
        fractional_variability=column(fractional, positive),
        warnings=warnings,
    )


class SegmentService(BaseService):
    def run(self, request, manager=None):
        name, identity, output = (
            request.name,
            request.expected_result_id,
            request.output_name,
        )
        try:
            session = self.state.session_id
            problem = output_name_error(self.state, output)
            if problem:
                raise ValueError(problem)
            captured = self.state.copy_lightcurve_data_with_identity(
                name, expected_result_id=identity, freeze_samples=True
            )
            if captured is None:
                raise ValueError("The selected light curve no longer exists")
            curve, _ = captured
            parent = _result_identity(curve, identity, session)
            payload = dict(
                request=request.model_dump(),
                curve=curve,
                warnings=parent.get("warnings", []),
            )

            def publish(data):
                with self.state.guard_lightcurve_source(name, identity, snapshot=curve):
                    if (
                        self.state.session_id != session
                        or data["lightcurve_id"] != identity
                        or data["lightcurve_name"] != name
                        or not np.isclose(
                            data["segment_size"],
                            request.segment_size,
                            rtol=1e-12,
                            atol=0,
                        )
                    ):
                        raise ValueError(
                            "Segment result does not match the selected light curve"
                        )
                    error = publish_record(
                        self.state,
                        output,
                        data,
                        operation="lightcurve_segments",
                        input_source={
                            "kind": "lightcurve",
                            "name": name,
                            "result_id": identity,
                            "mjdref": _decimal(curve.mjdref),
                            "lineage": _public_lineage(parent),
                        },
                        parameters={
                            "segment_size": request.segment_size,
                            "variance_ddof": 1,
                            "error_model": data["error_model"],
                            "dt": data["dt"],
                        },
                        units={
                            "start": "s",
                            "stop": "s",
                            "time": "s",
                            "mean_rate": "ct / s",
                            "mean_rate_error": "ct / s",
                            "sample_rms": "ct / s",
                            "intrinsic_rms": "ct / s",
                            "noise_variance": "ct2 / s2",
                            "excess_variance": "ct2 / s2",
                            "fractional_variability": "",
                        },
                    )
                    if error:
                        raise ValueError(error)
                    stored = stored_result_field(self.state, output)
                return {
                    "kind": "lightcurve_segments",
                    "name": output or "",
                    "result_id": stored.get("stored_result", {}).get("result_id", ""),
                }, self.create_result(
                    True,
                    data,
                    "Segment variability measured",
                    warnings=data["warnings"],
                    **stored,
                )

            if not request.background:
                return publish(measure(payload))[1]
            job = manager.submit_analysis_job(
                target="services.curve_segments:measure",
                payload=payload,
                display_name="Light curve segment variability",
                publish=publish,
            )
            return self.create_result(
                True, {"job_id": job.id}, "Segment analysis submitted"
            )
        except Exception as exc:
            return self.handle_error(exc, "Measuring light curve segments")
