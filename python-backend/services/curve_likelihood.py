"""Profile a constant rate using count data or a stationary Gaussian process."""

from typing import Literal

import numpy as np
from pydantic import BaseModel, ConfigDict, Field, model_validator
from scipy.special import gammaln, xlogy

from .base_service import BaseService
from .curve_exposure import exposure_selection, measurement_variance
from .curve_transforms import observed_runs
from .lightcurve_service import _result_identity
from .pulsar_products import _snapshot_digest
from .spectrum_products import _decimal, _public_lineage
from .stored_results import output_name_error, publish_record, stored_result_field


class LikelihoodRequest(BaseModel):
    model_config = ConfigDict(strict=True, extra="forbid", allow_inf_nan=False)
    name: str = Field(min_length=1)
    expected_result_id: str = Field(min_length=1)
    method: Literal["poisson", "ou"]
    stationary_rms: float | None = Field(default=None, gt=0)
    correlation_time: float | None = Field(default=None, gt=0)
    background: bool = False
    output_name: str | None = None

    @model_validator(mode="after")
    def kernel(self):
        for value in (self.correlation_time, self.stationary_rms):
            if (value is not None) != (self.method == "ou"):
                raise ValueError(
                    "Only OU requires both a correlation time and stationary rms"
                )
        return self


def observations(curve, method):
    if curve is None or curve.time is None or not 2 <= len(curve.time) <= 100_000:
        raise ValueError("Choose a stored light curve with 2–100,000 bins")
    if any(
        np.ma.isMaskedArray(getattr(curve, key, None))
        for key in (
            "time",
            "counts",
            "_counts_err",
            "_countrate_err",
            "frac_exp",
            "input_frac_exp",
            "exposure_accepted",
        )
    ):
        raise ValueError("Masked curve values are unsupported")
    idx, _ = observed_runs(curve)
    dt = float(curve.dt)
    raw = getattr(curve, "frac_exp", None)
    scaled = getattr(curve, "input_frac_exp", None)
    if raw is not None or scaled is not None:
        idx, fractions, _ = exposure_selection(curve, idx, 0.0, [])
    else:
        fractions = np.ones(len(idx))
    if len(idx) < 2:
        raise ValueError("At least two observed bins are required")
    time = np.asarray(curve.time, dtype=np.longdouble)[idx]
    offsets = np.asarray(time - time[0], dtype=float)
    exposure = np.asarray(fractions * dt, dtype=float)
    counts = np.asarray(curve.counts, dtype=np.longdouble)[idx]
    values = counts * fractions if scaled is not None else counts
    data = dict(
        bin_index=idx,
        offset=offsets,
        exposure=exposure,
        origin=_decimal(time[0]),
        mjdref=_decimal(curve.mjdref),
        dt=dt,
        n_input=len(curve.time),
    )
    if (
        not np.all(np.diff(offsets) > 0)
        or not np.isfinite(offsets).all()
        or not np.isfinite(exposure).all()
        or np.any(exposure <= 0)
    ):
        raise ValueError("Time offsets or exposure cannot be represented")
    if method == "poisson":
        if (
            curve.err_dist != "poisson"
            or np.any(values < 0)
            or np.any(values > 2**53 - 1)
        ):
            raise ValueError("Use nonnegative observed Poisson counts")
        integral = np.rint(values)
        tol = (
            np.minimum(1.0e-6, 8 * np.finfo(float).eps * np.maximum(1, integral))
            if scaled is not None
            else 0
        )
        if np.any(np.abs(integral - values) > tol):
            raise ValueError("A Poisson likelihood requires integer photon counts")
        data.update(counts=integral.astype(np.int64))
    else:
        if curve.err_dist != "gauss":
            raise ValueError(
                "The OU model requires a Gaussian light curve with measured errors"
            )
        variance = (
            measurement_variance(curve, idx)
            / (dt if scaled is not None else exposure) ** 2
        )
        data.update(
            rate=np.asarray(values / exposure, dtype=float),
            variance=np.asarray(variance, dtype=float),
        )
        if (
            np.any(data["variance"] <= 0)
            or not np.isfinite(data["variance"]).all()
            or not np.isfinite(data["rate"]).all()
        ):
            raise ValueError(
                "Use finite rates and strictly positive measurement errors"
            )
    for key in ("timesys", "timeref", "ephem"):
        value = getattr(curve, key, None)
        if value is not None:
            data[key] = str(value)
    return data


def poisson_fit(source):
    counts = source["counts"]
    exposure = source["exposure"]
    total = sum(map(int, counts))
    live = float(np.sum(exposure))
    if total > 2**53 - 1 or not np.isfinite(live):
        raise ValueError("Total counts or exposure exceed the precision limit")
    rate = total / live
    expected = rate * exposure
    # log P(n|mu) = log P(n|n) - D(n||mu), with stable large-n terms.
    n = counts.astype(float)
    logmode = xlogy(n, n) - n - gammaln(n + 1)
    large = n >= 1.0e4
    inverse = 1 / n[large]
    logmode[large] = (
        -0.5 * np.log(2 * np.pi * n[large])
        - inverse / 12
        + inverse**3 / 360
        - inverse**5 / 1260
    )
    deviation = expected.copy()
    positive = n > 0
    if np.any(positive):
        from .psd_fit_math import _gamma_deviation

        deviation[positive] = -n[positive] * _gamma_deviation(
            expected[positive], n[positive]
        )
    residual = np.sign(n - expected) * np.sqrt(2 * np.maximum(deviation, 0))
    return dict(
        mean_rate=rate,
        mean_error=np.sqrt(total) / live if total else None,
        rate=n / exposure,
        predicted_rate=np.full(len(n), rate),
        residual=residual,
        log_density=logmode - deviation,
    )


def ou_fit(source, rms, tau):
    """Whiten both observations and the mean design in a scalar OU filter."""
    t = source["offset"]
    y = source["rate"]
    errors = source["variance"]
    stationary = rms * rms
    if not np.isfinite(stationary) or stationary <= 0:
        raise ValueError("Unrepresentable stationary variance")
    steps = np.diff(t) / tau
    decay = np.exp(-steps)
    diffusion = -stationary * np.expm1(-2 * steps)
    variance = stationary
    intercept = design = 0.0
    scaled = np.empty_like(y)
    basis = np.empty_like(y)
    deviations = np.empty_like(y)
    for i, datum in enumerate(y):
        if i:
            intercept *= decay[i - 1]
            design *= decay[i - 1]
            variance = variance * decay[i - 1] ** 2 + diffusion[i - 1]
        predictive = variance + errors[i]
        sd = np.sqrt(predictive)
        deviations[i] = sd
        scaled[i] = (datum - intercept) / sd
        basis[i] = (1 - design) / sd
        gain = variance / predictive
        intercept += gain * (datum - intercept)
        design += gain * (1 - design)
        variance = gain * errors[i]
    information = basis @ basis
    if not np.isfinite(information) or information <= 0:
        raise ValueError("The constant mean cannot be resolved")
    mean = (basis @ scaled) / information
    residual = scaled - mean * basis
    return dict(
        mean_rate=mean,
        mean_error=information**-0.5,
        rate=y,
        predicted_rate=y - deviations * residual,
        residual=residual,
        log_density=-0.5 * (np.log(2 * np.pi) + residual**2) - np.log(deviations),
    )


def calculate(payload, emit=None):
    if emit:
        emit("progress", (0.2, "Evaluating the light curve likelihood"))
    source = payload["source"]
    request = LikelihoodRequest.model_validate(payload["request"])
    warnings = list(payload["warnings"])
    if request.method == "poisson":
        result = poisson_fit(source)
        warnings.append(
            "Independent photon counts at a constant incident rate. Residuals are signed square roots of Poisson deviances. The rate error is a large-count approximation."
        )
        if result["mean_error"] is None:
            warnings.append(
                "Zero observed photons. The maximum is at the boundary, with no symmetric rate error."
            )
    else:
        result = ou_fit(source, request.stationary_rms, request.correlation_time)
        warnings.append(
            "Stationary exponential covariance at bin centers with fixed rms and time scale. Gaussian measurement errors are independent. Residuals are standardized innovations. The fitted mean error excludes kernel uncertainty."
        )
    result["log_likelihood"] = float(np.sum(result["log_density"]))
    if any(
        value is not None and not np.isfinite(value).all() for value in result.values()
    ):
        raise ValueError("Likelihood or residuals cannot be represented")
    result.update(
        bin_index=source["bin_index"],
        offset=source["offset"],
        exposure=source["exposure"],
    )
    data = {
        key: value.tolist()
        if isinstance(value, np.ndarray)
        else float(value)
        if value is not None
        else None
        for key, value in result.items()
    }
    return dict(
        **data,
        method=request.method,
        origin=source["origin"],
        lightcurve_id=request.expected_result_id,
        n_input=source["n_input"],
        source_digest=payload["digest"],
        warnings=warnings,
    )


class CurveLikelihood(BaseService):
    def run(self, request, manager=None):
        try:
            session = self.state.session_id
            name = request.output_name
            issue = output_name_error(self.state, name)
            if issue:
                raise ValueError(issue)
            captured = self.state.copy_lightcurve_data_with_identity(
                request.name, expected_result_id=request.expected_result_id
            )
            if captured is None:
                raise ValueError("The selected light curve was removed")
            curve, identity = captured
            parent = _result_identity(curve, identity, session)
            source = observations(curve, request.method)
            digest = _snapshot_digest(source)
            payload = dict(
                source=source,
                digest=digest,
                request=request.model_dump(),
                warnings=parent.get("warnings", []),
            )

            def publish(data):
                with self.state.guard_lightcurve_source(request.name, identity):
                    live = self.state.get_lightcurve_data(request.name)
                    if (
                        session != self.state.session_id
                        or data["method"] != request.method
                        or data["lightcurve_id"] != identity
                        or data["source_digest"] != digest
                        or digest
                        != _snapshot_digest(observations(live, request.method))
                    ):
                        raise ValueError("The captured curve changed during fitting")
                    issue = publish_record(
                        self.state,
                        name,
                        data,
                        operation="curve_likelihood",
                        input_source=dict(
                            kind="lightcurve",
                            name=request.name,
                            result_id=identity,
                            lineage=_public_lineage(parent),
                            mjdref=source["mjdref"],
                            source_digest=digest,
                        ),
                        parameters=dict(
                            **request.model_dump(exclude={"background"}),
                            dt=source["dt"],
                            origin=source["origin"],
                        ),
                        units=dict(
                            offset="s",
                            exposure="s",
                            rate="ct / s",
                            predicted_rate="ct / s",
                            residual="",
                            log_density="",
                        ),
                    )
                    if issue:
                        raise ValueError(issue)
                    stored = stored_result_field(self.state, name)
                return dict(
                    kind="curve_likelihood",
                    name=name or "",
                    result_id=stored.get("stored_result", {}).get("result_id", ""),
                ), self.create_result(
                    True,
                    data,
                    "Fitted light curve",
                    warnings=data["warnings"],
                    **stored,
                )

            if not request.background:
                return publish(calculate(payload))[1]
            job = manager.submit_analysis_job(
                target="services.curve_likelihood:calculate",
                payload=payload,
                display_name="Light curve likelihood",
                publish=publish,
            )
            return self.create_result(
                True, dict(job_id=job.id), "Submitted light curve fit"
            )
        except Exception as error:
            return self.handle_error(error, "Fitting light curve")
