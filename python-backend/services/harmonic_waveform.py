"""Two measured Fourier harmonics and their phase-resolved count rate."""

import numpy as np
from pydantic import BaseModel, ConfigDict, Field

from .base_service import BaseService
from .curve_likelihood import observations
from .curve_pairs import _observed_grid
from .lightcurve_service import _result_identity
from .pulsar_products import _snapshot_digest
from .scientific_compatibility import stored_gti
from .spectrum_products import _public_lineage
from .stored_results import output_name_error, publish_record, stored_result_field


class WaveformRequest(BaseModel):
    model_config = ConfigDict(strict=True, extra="forbid", allow_inf_nan=False)
    name: str = Field(min_length=1)
    expected_result_id: str = Field(min_length=1)
    fundamental_bin: int = Field(ge=1, le=24_999)
    phase_samples: int = Field(default=64, ge=8, le=512)
    output_name: str | None = None
    background: bool = False


def _source(curve, k):
    source = observations(curve, "poisson")
    n, dt = source["n_input"], source["dt"]
    positions, _ = _observed_grid(
        curve, np.longdouble(curve.time[0]), np.longdouble(dt)
    )
    if (
        (stored_gti(curve) is not None and len(stored_gti(curve)) != 1)
        or len(positions) != n
        or np.any(np.diff(positions) != 1)
    ):
        raise ValueError("Select one continuous, fully observed interval without gaps")
    if 4 * k >= n:
        raise ValueError("The second harmonic must lie strictly below Nyquist")
    total = sum(map(int, source["counts"]))
    if not 0 < total < 2**53:
        raise ValueError(
            "Choose an interval with detected photons and an exactly representable total"
        )
    return source


def calculate(payload, emit=None):
    from stingray.spectroscopy import waveform

    request = WaveformRequest.model_validate(payload["request"])
    source = payload["source"]
    n, dt = source["n_input"], source["dt"]
    k = request.fundamental_bin
    if emit:
        emit("progress", (0.2, "Measuring both Fourier harmonics"))
    # FFT order is not sorted. Index the two positive bins directly instead
    # of calling searchsorted on fftfreq, as in Stingray 2.3.2 get_parameters.
    coeff = np.fft.fft(source["counts"].astype(float))
    total = coeff[0].real
    modes = coeff[[k, 2 * k]]
    if np.any(abs(modes) <= 64 * np.finfo(float).eps * total):
        raise ValueError(
            "A harmonic has zero or unresolved amplitude, so its phase is undefined"
        )
    rms = np.sqrt(2) * abs(modes) / total
    phi1, phi2 = np.angle(modes)
    phase = np.arange(request.phase_samples) / request.phase_samples
    angle = 2 * np.pi * phase
    mean = total / (n * dt)
    # Stingray uses cos(x - phi); forward time reconstruction requires
    # cos(theta + arg(FFT)), so evaluate at x = -theta.
    rate = waveform(-angle, mean, *rms, phi1, phi2)
    if emit:
        emit("progress", (0.7, "Propagating photon counting errors"))
    # The linear weight of photon j is D2(theta - 2 pi k j/n)/(n dt).
    # D2 squared has coefficients 5,4,3,2,1. Using the full transform also
    # handles higher terms wrapping around Nyquist on short segments.
    variance = np.full(len(angle), 5 * total)
    for h in range(1, 5):
        variance += 2 * (5 - h) * (np.exp(1j * h * angle) * coeff[h * k]).real
    tolerance = 128 * np.finfo(float).eps * total
    if np.any(variance < -tolerance):
        raise ValueError("The counting-error variance could not be resolved")
    err = np.sqrt(np.maximum(0, variance)) / (n * dt)
    if not np.isfinite(rate).all() or not np.isfinite(err).all():
        raise ValueError("The waveform exceeds numeric precision")
    warnings = list(payload["warnings"])
    warnings.append(
        "The measured harmonics include counting noise. This reconstruction does not establish a QPO detection."
    )
    warnings.append(
        "Errors are pointwise Poisson estimates at fixed frequencies. Phase samples are correlated."
    )
    if np.any(rate < 0):
        warnings.append(
            "The two-harmonic approximation reaches negative rates. Values are retained without clipping."
        )
    return dict(
        lightcurve_name=request.name,
        lightcurve_id=request.expected_result_id,
        source_digest=_snapshot_digest(source),
        n=n,
        dt=dt,
        fundamental_bin=k,
        frequency_hz=k / (n * dt),
        mean_rate=float(mean),
        first_fractional_rms=float(rms[0]),
        second_fractional_rms=float(rms[1]),
        first_phase_rad=float(phi1),
        second_phase_rad=float(phi2),
        phase_difference_rad=float((phi2 / 2 - phi1) % np.pi),
        phase=angle.tolist(),
        rate=rate.tolist(),
        rate_err=err.tolist(),
        warnings=warnings,
    )


class WaveformService(BaseService):
    def run(self, request, manager=None):
        try:
            session = self.state.session_id
            identity, name = request.expected_result_id, request.output_name
            issue = output_name_error(self.state, name)
            if issue:
                return self.create_result(False, message=issue)
            curve = self.state.copy_lightcurve_data(
                request.name, max_points=100_000, expected_result_id=identity
            )
            if curve is None:
                raise ValueError("The selected light curve was deleted")
            parent = _result_identity(curve, identity, session)
            source = _source(curve, request.fundamental_bin)
            digest = _snapshot_digest(source)
            payload = dict(
                request=request.model_dump(),
                source=source,
                warnings=parent.get("warnings") or [],
            )

            def publish(data):
                with self.state.guard_lightcurve_source(
                    request.name, identity, snapshot=curve
                ):
                    if (
                        self.state.session_id != session
                        or data["lightcurve_id"] != identity
                        or data["lightcurve_name"] != request.name
                        or data["source_digest"] != digest
                        or data["fundamental_bin"] != request.fundamental_bin
                        or len(data["phase"]) != request.phase_samples
                    ):
                        raise ValueError(
                            "Waveform does not match the submitted light curve"
                        )
                    issue = publish_record(
                        self.state,
                        name,
                        data,
                        operation="harmonic_waveform",
                        input_source=dict(
                            kind="lightcurve",
                            name=request.name,
                            result_id=identity,
                            source_digest=digest,
                            lineage=_public_lineage(parent),
                            mjdref=source["mjdref"],
                            gti=None
                            if stored_gti(curve) is None
                            else np.asarray(stored_gti(curve)).astype(str).tolist(),
                            **{
                                key: getattr(curve, key, None)
                                for key in (
                                    "mission",
                                    "instr",
                                    "timesys",
                                    "timeref",
                                    "ephem",
                                )
                            },
                        ),
                        parameters=dict(
                            **request.model_dump(exclude={"background"}),
                            dt=source["dt"],
                            n=source["n_input"],
                            first_bin_center=source["origin"],
                            frequency_hz=data["frequency_hz"],
                            phase_origin="first bin center, increasing with time",
                            phases="arg of forward DFT at k and 2k in radians",
                            method="Stingray waveform at negative phase angle",
                            errors="Poisson variance of linear Fourier reconstruction",
                            scalar_units={
                                "first_bin_center": "s",
                                "dt": "s",
                                "frequency_hz": "Hz",
                                "mean_rate": "ct / s",
                                "first_phase_rad": "rad",
                                "second_phase_rad": "rad",
                                "phase_difference_rad": "rad",
                            },
                        ),
                        units=dict(phase="rad", rate="ct / s", rate_err="ct / s"),
                    )
                    if issue:
                        raise ValueError(issue)
                    stored = stored_result_field(self.state, name)
                return dict(
                    kind="harmonic_waveform",
                    name=name or "",
                    result_id=stored.get("stored_result", {}).get("result_id", ""),
                ), self.create_result(
                    True,
                    data,
                    "Computed harmonic waveform",
                    warnings=data["warnings"],
                    **stored,
                )

            if not request.background:
                return publish(calculate(payload))[1]
            job = manager.submit_analysis_job(
                target="services.harmonic_waveform:calculate",
                payload=payload,
                display_name="Harmonic waveform",
                publish=publish,
            )
            return self.create_result(
                True, {"job_id": job.id}, "Submitted harmonic waveform"
            )
        except Exception as exc:
            return self.handle_error(exc, "Computing harmonic waveform")
