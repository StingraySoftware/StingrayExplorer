"""Timmer–Koenig draws on the Fourier grid of a recorded observation."""

from typing import Literal

import numpy as np
from pydantic import BaseModel, ConfigDict, Field, model_validator

from .base_service import BaseService
from .fit_products import fit_identity
from .modeling_service import eligible_psd, frequency_grid_encoding, power_evaluation_encoding
from .pulsar_products import _snapshot_digest
from .spectrum_products import _public_lineage
from .stored_results import output_name_error, publish_record, stored_result_field


class PsdSimulationRequest(BaseModel):
    model_config = ConfigDict(strict=True, extra="forbid", allow_inf_nan=False)
    name: str = Field(min_length=1, max_length=256)
    expected_result_id: str = Field(min_length=1, max_length=256)
    mode: Literal["measured", "power_law", "fit"]
    index: float | None = Field(default=None, ge=-6, le=6)
    fit_name: str | None = Field(default=None, min_length=1, max_length=256)
    expected_fit_id: str | None = Field(default=None, min_length=1, max_length=256)
    seed: int = Field(ge=0, le=2**32 - 1)
    rms: float = Field(gt=0, le=1)
    output_name: str | None = Field(default=None, min_length=1, max_length=64)

    @model_validator(mode="after")
    def check_mode(self):
        if (self.index is not None) != (self.mode == "power_law"):
            raise ValueError("Supply the index only for a power law")
        for value in (self.fit_name, self.expected_fit_id):
            if (value is not None) != (self.mode == "fit"):
                raise ValueError("A fitted shape requires the fit name and identity")
        return self


def capture(state, request):
    spectrum = state.copy_spectrum_for_analysis(request.name, request.expected_result_id)
    if spectrum is None:
        raise ValueError("The selected power spectrum was deleted")
    if np.size(spectrum.freq) > 16_383:
        raise ValueError("Select a shorter interval or use shorter averaged segments")
    parent, frequency, power, m = eligible_psd(spectrum)
    n, dt = int(spectrum.n), float(spectrum.dt)
    if n % 2 or not 8 <= n <= 32_768:
        raise ValueError("Choose an even Fourier length from 8 to 32,768 time bins")
    grid = np.fft.rfftfreq(n, dt)[1:]
    if len(frequency) != n // 2 - 1 or not np.allclose(
        frequency, grid[:-1], rtol=1e-12, atol=0
    ):
        raise ValueError("Use the full original frequency grid below Nyquist")
    mean = float(spectrum.nphots) / n
    if not np.isfinite(mean) or mean <= 0:
        raise ValueError("The measured counts per bin must be finite and positive")
    lineage = dict(
        kind="spectrum", name=request.name, result_id=request.expected_result_id,
        lineage=_public_lineage(parent), spectrum_norm=spectrum.norm, averages=m,
        gti=np.asarray(spectrum.gti, dtype=np.longdouble).astype(str).tolist(),
    )
    warnings = list(parent.get("warnings") or [])
    encoding = frequency_grid_encoding(spectrum.freq, frequency)
    if encoding is not None:
        lineage["frequency_grid_encoding"] = encoding
        warnings.append("The native source Fourier coordinates are evaluated at their nearest float64 centers in this simulation.")
    # The last irfft ordinate has no imaginary part. Always include a
    # zero Nyquist bin so the final measured bin retains both quadratures.
    shape = np.zeros(n // 2)
    if request.mode == "fit":
        fit = state.copy_psd_fit(request.fit_name, request.expected_fit_id)
        if fit is None:
            raise ValueError("The selected fit was deleted")
        identity = fit_identity(fit)
        if "grouping" in fit or fit["parent"] != {
            "name": request.name, "result_id": request.expected_result_id,
            "backend_session_id": parent["backend_session_id"],
        }:
            raise ValueError("Choose a fit of this exact ungrouped spectrum")
        state._check_fit_bins(spectrum, fit)
        shape[fit["input_snapshot"]["frequency_indices"]] = fit["model_power"]
        lineage["fit"] = _public_lineage(dict(
            name=request.fit_name, model=fit["model"], parameters=fit["parameters"],
            **identity,
        ))
        warnings.extend(fit["warnings"])
        warnings.append("Power outside the fitted bins is zero. Fit uncertainty is not sampled.")
    elif request.mode == "measured":
        power_encoding = power_evaluation_encoding(spectrum)
        if power_encoding is not None:
            lineage["power_evaluation_encoding"] = power_encoding
            warnings.append(
                "The source normalized powers retain their native precision; "
                "the measured simulation shape uses their nearest float64 values after verifying the original normalization."
            )
        shape[:-1] = np.asarray(power, dtype=float)
    else:
        shape[:-1] = grid[:-1] ** (-request.index)
    peak = float(np.max(shape))
    if not np.isfinite(shape).all() or np.any(shape < 0) or peak <= 0:
        raise ValueError("The PSD shape must be finite, non-negative and nonzero")
    if request.mode != "power_law":
        warnings.append("The input shape includes any noise floor. No extra Poisson noise is added.")
    warnings.append(
        "Simulated Gaussian counts on a relative clock. The requested fractional rms sets "
        "the amplitude. The observation window and gaps are not simulated."
    )
    return dict(
        n=n, dt=dt, mean=mean, scale=peak, shape=shape / peak,
        lineage=lineage, warnings=list(dict.fromkeys(warnings)),
        observed_power=np.array(power, copy=True), frequency=np.array(frequency, copy=True),
    )


def calculate(payload, emit=None):
    """Run only in the dedicated one-shot analysis worker."""
    from stingray.simulator.simulator import Simulator

    source = payload["source"]
    request = PsdSimulationRequest.model_validate(payload["request"])
    n, dt, mean = source["n"], source["dt"], source["mean"]
    if emit:
        emit("progress", (0.25, "Drawing Fourier amplitudes and phases"))
    simulator = Simulator(
        dt=dt, N=n, mean=mean, rms=request.rms, random_state=request.seed,
        red_noise=1, poisson=False,
    )
    # Stingray 2.3.2 uses the module generator for Fourier coefficients
    # despite its random_state argument. Never seed the backend process.
    previous = np.random.get_state()
    try:
        np.random.seed(request.seed)
        curve = simulator.simulate(source["shape"])
    finally:
        np.random.set_state(previous)
    if emit:
        emit("progress", (0.8, "Checking the mean and fractional rms"))
    counts = np.asarray(curve.counts, dtype=float)
    if (
        counts.shape != (n,) or not np.isfinite(counts).all()
        or not np.array_equal(curve.time, np.arange(n) * dt)
        or not np.isclose(counts.mean(), mean, rtol=1e-12, atol=0)
        or not np.isclose(counts.std() / mean, request.rms, rtol=1e-10, atol=0)
    ):
        raise ValueError("The simulator could not resolve the requested grid or amplitude")
    warnings = list(source["warnings"])
    if (counts < 0).any():
        warnings.append("Negative simulated values are retained. They cannot be photon rates.")
    return dict(
        spectrum_name=request.name, spectrum_id=request.expected_result_id,
        source_digest=_snapshot_digest(source), n=n, dt=dt, mean=mean,
        rms=request.rms, mode=request.mode, seed=request.seed, warnings=warnings,
        time=curve.time.tolist(), counts=counts.tolist(),
        frequency=np.fft.rfftfreq(n, dt)[1:].tolist() + [None] * (n // 2),
        shape=source["shape"].tolist() + [None] * (n // 2),
    )


class PsdSimulationService(BaseService):
    def submit(self, request, manager):
        try:
            with self.state._lock:
                session = self.state.session_id
                name = request.output_name
                problem = output_name_error(self.state, name)
                if problem:
                    raise ValueError(problem)
                source = capture(self.state, request)
                digest = _snapshot_digest(source)
            settings = request.model_dump()

            def publish(data):
                with self.state._lock:
                    if (
                        self.state.session_id != session
                        or data["source_digest"] != digest
                        or data["spectrum_id"] != request.expected_result_id
                        or data["seed"] != request.seed
                        or data["mode"] != request.mode
                        or data["rms"] != request.rms
                        or data["n"] != source["n"]
                        or _snapshot_digest(capture(self.state, request)) != digest
                    ):
                        raise ValueError("The simulation source changed during calculation")
                    issue = publish_record(
                        self.state, name, data, operation="psd_simulation",
                        input_source=dict(**source["lineage"], source_digest=digest),
                        parameters=dict(
                            **settings, n=source["n"], dt=source["dt"], mean=source["mean"],
                            method="Stingray Simulator.simulate(array), Timmer–Koenig",
                            red_noise=1, poisson=False, shape_divisor=source["scale"],
                            layout="time and counts, independent frequency and peak-normalized shape with trailing blanks",
                            scalar_units={"dt": "s", "mean": "ct"},
                        ),
                        units={"time": "s", "counts": "ct", "frequency": "Hz"},
                    )
                    if issue:
                        raise ValueError(issue)
                    stored = stored_result_field(self.state, name)
                return dict(
                    kind="psd_simulation", name=name or "",
                    result_id=stored.get("stored_result", {}).get("result_id", ""),
                ), self.create_result(
                    True, data, "Simulated one PSD realization", warnings=data["warnings"], **stored
                )

            job = manager.submit_analysis_job(
                target="services.psd_simulation:calculate",
                payload=dict(request=settings, source=source),
                display_name="Timmer-Koenig simulation", publish=publish,
            )
            return self.create_result(True, {"job_id": job.id}, "Submitted PSD simulation")
        except Exception as exc:
            return self.handle_error(exc, "Preparing PSD simulation")
