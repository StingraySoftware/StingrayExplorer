"""Descriptive complex least squares with a constant magnitude and delay."""

import math

import numpy as np
from pydantic import Field, model_validator
from scipy.optimize import brentq

from .base_service import BaseService
from .cross_products import CrossSource, check_channels, cross_source
from .spectrum_binning import require_unrebinned_frequencies
from .spectrum_products import _public_lineage
from .stored_results import output_name_error, publish_record, stored_result_field


class DelayRequest(CrossSource):
    minimum_frequency: float = Field(ge=0)
    maximum_frequency: float = Field(gt=0)
    maximum_delay: float = Field(gt=0)
    background: bool = False

    @model_validator(mode="after")
    def check_band(self):
        if self.minimum_frequency >= self.maximum_frequency:
            raise ValueError("Choose increasing frequency bounds")
        return self


def capture(state, request):
    spectrum, parent = cross_source(state, request)
    try:
        require_unrebinned_frequencies(spectrum)
    except ValueError as exc:
        raise ValueError(
            "Fit the original complex cross spectrum before frequency rebinning"
        ) from exc
    check_channels(parent)
    frequency = np.asarray(spectrum.freq)
    if np.any(frequency <= 0) or not np.all(np.diff(frequency) > 0):
        raise ValueError("Use increasing positive cross-spectrum frequencies")
    if np.ma.isMaskedArray(spectrum.power) or np.ma.isMaskedArray(spectrum.freq):
        raise ValueError("Masked cross powers are unsupported")
    keep = (frequency >= request.minimum_frequency) & (
        frequency <= request.maximum_frequency
    )
    if not 3 <= keep.sum() <= 65536:
        raise ValueError("Choose 3–65,536 original frequency bins")
    f = frequency[keep]
    z = np.asarray(spectrum.power)[keep]
    # Retain today's binary64 calculation whenever both projections are
    # exact. Otherwise preserve the native FFT inputs for every trial.
    with np.errstate(over="ignore", under="ignore", invalid="ignore"):
        f64, z64 = f.astype(float), z.astype(complex)
    portable = np.array_equal(f, f64) and np.array_equal(z, z64)
    return dict(
        freq=f64 if portable else f,
        power=z64 if portable else z,
        native=not portable,
        parent=parent,
        norm=spectrum.norm,
        request=request.model_dump(),
    )


def calculate(payload, emit=None):
    f = payload["freq"]
    z = payload["power"]
    request = DelayRequest.model_validate(payload["request"])
    limit = request.maximum_delay
    if not np.isfinite(limit * f[-1]) or limit * f[-1] > 128:
        raise ValueError("Reduce the maximum delay or upper frequency for this scan")
    steps = max(32, math.ceil(32 * limit * f[-1]))
    if (2 * steps + 1) * len(f) > 8_000_000:
        raise ValueError("Reduce the delay range or frequency band for this scan")
    if limit > 0.5 / float(np.min(np.diff(f))) or not np.allclose(
        np.diff(f), np.diff(f)[0], rtol=1.0e-7, atol=0
    ):
        raise ValueError(
            "Use a uniform spectrum and at most half the Fourier segment duration"
        )
    scale = np.max(np.abs(z))
    if not np.isfinite(scale) or scale <= 0:
        raise ValueError("No finite nonzero cross power in the selected band")
    power = z / scale
    pi = np.arccos(np.longdouble(-1)) if payload.get("native") else np.pi
    omega = 2 * pi * f
    if emit:
        emit("progress", (0.1, "Scanning delay in the complex plane"))

    def projection(delay):
        return np.mean(power * np.exp(-1j * omega * delay)).real

    def slope(delay):
        return np.mean((f / f[-1]) * power * np.exp(-1j * omega * delay)).imag

    grid = np.linspace(-limit, limit, 2 * steps + 1)
    if np.any(np.diff(grid) <= 0):
        raise ValueError("The delay grid is below floating-point resolution")
    scores = np.array([projection(t) for t in grid])
    if emit:
        emit("progress", (0.65, "Refining the strongest delay maximum"))
    i = int(np.argmax(scores))
    delay = grid[i]
    lo, hi = grid[max(0, i - 1)], grid[min(i + 1, 2 * steps)]
    if slope(lo) >= 0 and slope(hi) <= 0:
        root = brentq(slope, lo, hi, xtol=1.0e-14 * limit)
        if projection(root) >= scores[i]:
            delay = root
    amplitude = projection(delay)
    if (
        amplitude <= 128 * np.finfo(float).eps
        or np.ptp(scores) <= 128 * np.finfo(float).eps
    ):
        raise ValueError(
            "No resolvable positive-amplitude delay maximum in this interval"
        )
    fitted = amplitude * np.exp(1j * omega * delay)
    ratio = float(np.sum(abs(power - fitted) ** 2) / np.sum(abs(power) ** 2))
    predictions = fitted * scale
    residual = z - predictions
    if not np.isfinite(predictions).all() or not np.isfinite(residual).all():
        raise ValueError("The fitted powers are outside the numeric range")
    messages = list(payload["parent"].get("warnings", []))
    messages.append(
        "Unweighted complex least squares with a common nonnegative magnitude and one delay. Positive delay means the first channel lags the second. Descriptive only. No uncertainty or detection significance is inferred."
    )
    if abs(delay) == limit:
        messages.append("The optimum is on the delay boundary.")
    if np.any(
        (scores >= amplitude - 1e-8)
        & (np.abs(grid - delay) > 2.1 * (grid[1] - grid[0]))
    ):
        messages.append(
            "Competing delays have comparable projections. The selected maximum may be ambiguous."
        )
    if payload.get("native"):
        messages.append(
            "Native precision cross powers and frequencies are retained in the stored table; the delay parameter is binary64 and display values use binary64."
        )
    return dict(
        freq=f,
        cross_real=z.real.copy(),
        cross_imag=z.imag.copy(),
        model_real=predictions.real.copy(),
        model_imag=predictions.imag.copy(),
        residual_real=residual.real.copy(),
        residual_imag=residual.imag.copy(),
        delay=float(delay),
        amplitude=float(amplitude * scale),
        relative_residual_power=ratio,
        scan_points=len(grid),
        norm=payload["norm"],
        warnings=messages,
        parent_result_id=request.expected_result_id,
    )


class DelayService(BaseService):
    def run(self, request, manager=None):
        try:
            session = self.state.session_id
            name = request.output_name
            issue = output_name_error(self.state, name)
            if issue:
                raise ValueError(issue)
            payload = capture(self.state, request)
            identity = request.expected_result_id

            def publish(data):
                # The public plot uses JavaScript numbers. The scientific
                # product keeps the native arrays, including their residuals.
                columns = {
                    key: np.asarray(value) for key, value in data.items()
                    if key == "freq" or key.endswith(("_real", "_imag"))
                }
                with np.errstate(over="ignore", under="ignore", invalid="ignore"):
                    projected = {key: value.astype(float) for key, value in columns.items()}
                if (
                    any(not np.isfinite(value).all() or np.any((columns[key] != 0) & (value == 0))
                        for key, value in projected.items())
                    or not np.all(np.diff(projected["freq"]) > 0)
                    or not np.isfinite([data["delay"], data["amplitude"], data["relative_residual_power"]]).all()
                    or data["amplitude"] <= 0
                ):
                    raise ValueError("The fitted powers are outside the finite display range")
                public = {**data, **{key: value.tolist() for key, value in projected.items()}}
                with self.state.guard_spectrum_source(request.name, identity):
                    live = capture(self.state, request)
                    if (
                        session != self.state.session_id
                        or data["parent_result_id"] != identity
                        or data["norm"] != live["norm"]
                        or not np.array_equal(live["freq"], payload["freq"])
                        or not np.array_equal(live["power"], payload["power"])
                        or not np.array_equal(live["freq"], data["freq"])
                        or not np.array_equal(live["power"].real, data["cross_real"])
                        or not np.array_equal(live["power"].imag, data["cross_imag"])
                    ):
                        raise ValueError("The source cross spectrum changed")
                    unit = {
                        "leahy": "",
                        "frac": "1 / Hz",
                        "abs": "ct2 / (Hz s2)",
                        "none": "ct2",
                    }[data["norm"]]
                    units = {
                        "freq": "Hz",
                        **{
                            key: unit
                            for key in data
                            if key.endswith(("_real", "_imag"))
                        },
                    }
                    issue = publish_record(
                        self.state,
                        name,
                        public,
                        columns=columns if payload["native"] else None,
                        operation="cross_delay",
                        input_source=dict(
                            kind="spectrum",
                            name=request.name,
                            result_id=identity,
                            lineage=_public_lineage(payload["parent"]),
                        ),
                        parameters=dict(
                            **request.model_dump(exclude={"background"}),
                            method="unweighted_complex_least_squares",
                            sign="positive_first_lags_second",
                        ),
                        units=units,
                    )
                    if issue:
                        raise ValueError(issue)
                    stored = stored_result_field(self.state, name)
                return dict(
                    name=name or "",
                    kind="cross_delay",
                    result_id=stored.get("stored_result", {}).get("result_id", ""),
                ), self.create_result(
                    True,
                    {**public, "metadata": {"units": units}},
                    "Fitted cross-spectrum delay",
                    warnings=data["warnings"],
                    **stored,
                )

            if not request.background:
                return publish(calculate(payload))[1]
            job = manager.submit_analysis_job(
                target="services.cross_delay:calculate",
                payload=payload,
                display_name="Cross-spectrum delay fit",
                publish=publish,
            )
            return self.create_result(True, dict(job_id=job.id), "Submitted delay fit")
        except Exception as error:
            return self.handle_error(error, "Fitting cross-spectrum delay")
