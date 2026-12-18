"""Mean-filled periodogram with an explicit observing-window rejection mask."""

from typing import Literal

import numpy as np
from pydantic import BaseModel, ConfigDict, Field
from scipy.special import log_ndtr
from stingray import Lightcurve, Powerspectrum

from .analysis_helpers import collect_warnings
from .base_service import BaseService
from .curve_pairs import _observed_grid
from .scientific_compatibility import stored_gti
from .spectrum_products import _decimal, _public_lineage
from .stored_results import output_name_error, publish_record, stored_result_field


class GtiPeriodogramRequest(BaseModel):
    model_config = ConfigDict(strict=True, extra="forbid", allow_inf_nan=False)
    name: str = Field(min_length=1)
    expected_result_id: str = Field(min_length=1)
    norm: Literal["leahy", "frac", "abs", "none"] = "leahy"
    sigma: float = Field(default=3.0, gt=0, le=12)
    probe_frequency: float | None = Field(
        default=None, gt=0, exclude_if=lambda value: value is None
    )
    output_name: str | None = None
    background: bool = False


def _sampling_response(frequency, observed, n, dt):
    """Power response of a unit complex tone to mean subtraction and gap filling."""
    cycles = np.longdouble(frequency) * dt
    if not 0 < cycles < 0.5:
        raise ValueError("Choose a probe strictly below the Nyquist frequency")
    # Relative phases avoid loss of precision for large mission epochs. Subtract
    # one analytically before centering to resolve nearly constant tones.
    phase = np.remainder(np.arange(n, dtype=np.longdouble) * cycles, 1)
    tone = np.expm1(2j * np.pi * phase.astype(float))
    if not np.any(tone):
        raise ValueError("The chosen probe is below numeric resolution")
    residual = np.zeros(n, dtype=complex)
    residual[observed] = tone[observed] - tone[observed].mean()

    def response(signal, count):
        amplitude = np.fft.fft(signal)[1 : (n + 1) // 2] / count
        return (np.abs(amplitude) ** 2).tolist()

    return dict(
        probe_frequency=frequency,
        sampled_response=response(residual, len(observed)),
        continuous_response=response(tone - tone.mean(), n),
    )


def calculate(payload, emit=None):
    request = GtiPeriodogramRequest.model_validate(payload["request"])
    curve = payload["curve"]
    if (
        curve.time is None
        or not len(curve.time)
        or np.ndim(curve.dt)
        or not np.isfinite(curve.dt)
        or curve.dt <= 0
    ):
        raise ValueError("A nonempty light curve with a positive bin width is required")
    dt = np.longdouble(curve.dt)
    origin = np.longdouble(curve.time[0])
    if emit:
        emit("progress", (0.1, "Checking the observed time grid"))
    positions, counts = _observed_grid(curve, origin, dt)
    if len(positions) < 3 or not np.any(counts > 0):
        raise ValueError(
            "At least three fully observed bins and a positive mean are required"
        )
    n = int(positions[-1] - positions[0]) + 1
    if n > 131_072:
        raise ValueError("Select or rebin to at most 131,072 grid bins including gaps")
    origin += positions[0] * dt
    observed = positions - positions[0]
    mean = float(np.mean(counts, dtype=float))
    fill = np.full(n, mean, dtype=float)
    fill[observed] = counts
    fraction = len(counts) / n
    # Match the visibility light curve in GtiCorrPowerspectrum.clean_gti_features:
    # the filled photon count divided by exposure, then converted to counts/bin.
    window = np.zeros(n)
    window[observed] = mean / fraction
    time = (np.arange(n) + 0.5) * float(dt)

    def spectrum(values, norm):
        lc = Lightcurve(
            time, values, dt=float(dt), gti=[[0, float(n * dt)]], skip_checks=True
        )
        return Powerspectrum(lc, norm=norm)

    warnings = list(payload["warnings"])
    with collect_warnings(warnings):
        if emit:
            emit("progress", (0.3, "Computing mean-filled periodogram"))
        raw = spectrum(fill, request.norm)
        if emit:
            emit("progress", (0.65, "Testing observing-window features"))
        visibility = spectrum(window, "leahy")
    if len(raw.freq) != (n - 1) // 2 or not np.array_equal(raw.freq, visibility.freq):
        raise ValueError("Could not retain the complete observing grid")
    corrected = raw.power / fraction
    errors = raw.power_err / fraction
    if not all(
        np.isfinite(v).all() for v in (raw.freq, corrected, errors, visibility.power)
    ):
        raise ValueError("Invalid power on the filled grid")
    threshold = float(-2 * log_ndtr(-request.sigma))
    keep = visibility.power <= threshold
    rejected = int(np.count_nonzero(~keep))
    if fraction < 1:
        warnings.append(
            f"Filled {n - len(counts)} internal missing bins with the observed mean. "
            f"The window threshold flags {rejected} frequencies. Gaps can correlate Fourier bins and alter signal amplitudes."
        )
    else:
        warnings.append("Continuous exposure. No missing bins were filled.")
    warnings.append(
        "The window threshold is a diagnostic, not a significance test for source variability. Single-spectrum errors are approximate."
    )
    if not keep.any():
        warnings.append(
            "All frequencies were flagged. Inspect the window before interpreting the spectrum."
        )
    diagnostics = {}
    if request.probe_frequency is not None:
        if emit:
            emit("progress", (0.85, "Comparing sampled and uninterrupted responses"))
        diagnostics = _sampling_response(request.probe_frequency, observed, n, dt)
    return dict(
        **diagnostics,
        lightcurve_name=request.name,
        lightcurve_id=request.expected_result_id,
        dt=float(dt),
        origin=_decimal(origin),
        mjdref=_decimal(getattr(curve, "mjdref", None)),
        n_observed=len(counts),
        n_grid=n,
        fill_counts=mean,
        exposure_fraction=fraction,
        freq=raw.freq.tolist(),
        power=corrected.tolist(),
        power_err=errors.tolist(),
        window_leahy=visibility.power.tolist(),
        retained=keep.tolist(),
        norm=request.norm,
        sigma=request.sigma,
        threshold=threshold,
        n_flagged=rejected,
        warnings=warnings,
    )


def _same_input(curve, live):
    """Compare the analysis inputs while the source lock is held, without inferring GTIs."""
    if live is None:
        return False

    def equal(a, b):
        if a is None or b is None:
            return a is b
        left, right = np.asarray(a), np.asarray(b)
        if left.dtype != right.dtype:
            return False
        return np.array_equal(left, right, equal_nan=left.dtype.kind == "f")

    fields = (
        "time",
        "counts",
        "dt",
        "err_dist",
        "mjdref",
        "timesys",
        "timeref",
        "ephem",
        "exposure_accepted",
        "frac_exp",
        "input_frac_exp",
    )
    return equal(stored_gti(curve), stored_gti(live)) and all(
        equal(getattr(curve, key, None), getattr(live, key, None)) for key in fields
    )


class GtiPeriodogramService(BaseService):
    def run(self, request, manager=None):
        try:
            session = self.state.session_id
            name = request.output_name
            issue = output_name_error(self.state, name)
            if issue:
                raise ValueError(issue)
            # The read-only wrapper shares counts with the live curve. Freeze the
            # submitted samples before a worker can observe any subsequent edits.
            identity = request.expected_result_id
            curve = self.state.copy_lightcurve_data(
                request.name, max_points=4_000_000, expected_result_id=identity
            )
            if curve is None:
                raise ValueError("The chosen light curve was deleted")
            parent = getattr(curve, "result_identity", None) or {}
            lineage = _public_lineage(
                {
                    key: parent.get(key)
                    for key in ("operation", "inputs", "parameters", "warnings")
                }
            )
            payload = dict(
                request=request.model_dump(),
                curve=curve,
                warnings=lineage.get("warnings") or [],
            )

            def publish(data):
                with self.state.guard_lightcurve_source(request.name, identity):
                    if (
                        self.state.session_id != session
                        or data["lightcurve_id"] != identity
                        or data["lightcurve_name"] != request.name
                        or data["norm"] != request.norm
                        or data["sigma"] != request.sigma
                        or data.get("probe_frequency") != request.probe_frequency
                        or not _same_input(
                            curve, self.state.get_lightcurve_data(request.name)
                        )
                    ):
                        raise ValueError("The selected periodogram input changed")
                    unit = {
                        "leahy": "",
                        "frac": "1 / Hz",
                        "abs": "ct2 / (Hz s2)",
                        "none": "ct2",
                    }[request.norm]
                    error = publish_record(
                        self.state,
                        name,
                        data,
                        operation="gti_periodogram",
                        input_source={
                            "kind": "lightcurve",
                            "name": request.name,
                            "result_id": identity,
                            "lineage": lineage,
                        },
                        parameters={
                            **request.model_dump(exclude={"background"}),
                            "fill": "observed_mean",
                            "threshold": data["threshold"],
                            "exposure_fraction": data["exposure_fraction"],
                            "dt": data["dt"],
                            **(
                                {
                                    "response_method": "mean_centered_unit_complex_tone",
                                    "probe_frequency_unit": "Hz",
                                }
                                if request.probe_frequency is not None
                                else {}
                            ),
                        },
                        units={
                            "freq": "Hz",
                            "power": unit,
                            "power_err": unit,
                            "window_leahy": "",
                            **(
                                {"sampled_response": "", "continuous_response": ""}
                                if request.probe_frequency is not None
                                else {}
                            ),
                        },
                    )
                    if error:
                        raise ValueError(error)
                    stored = stored_result_field(self.state, name)
                return {
                    "kind": "gti_periodogram",
                    "name": name or "",
                    "result_id": stored.get("stored_result", {}).get("result_id", ""),
                }, self.create_result(
                    True,
                    data,
                    "GTI periodogram computed",
                    warnings=data["warnings"],
                    **stored,
                )

            if not request.background:
                return publish(calculate(payload))[1]
            job = manager.submit_analysis_job(
                target="services.gti_periodogram:calculate",
                payload=payload,
                display_name="GTI-corrected periodogram",
                publish=publish,
            )
            return self.create_result(True, {"job_id": job.id}, "Periodogram submitted")
        except Exception as exc:
            return self.handle_error(exc, "Computing GTI-corrected periodogram")
