"""Derived tables computed on identified, full-resolution dynamical powers."""

import numpy as np
from pydantic import BaseModel, ConfigDict, Field, model_validator
from typing import Literal

from .base_service import BaseService
from .spectrum_products import dynamical_spectrum_geometry, spectrum_identity
from .stored_results import output_name_error, publish_record, stored_result_field

MAX_ROWS = 65_536
POWER_UNITS = {"frac": "1 / Hz", "leahy": "", "abs": "ct2 / (s2 Hz)", "none": "ct2"}


class DiagnosticRequest(BaseModel):
    model_config = ConfigDict(strict=True, extra="forbid", allow_inf_nan=False)
    spectrum_name: str = Field(min_length=1)
    expected_result_id: str = Field(min_length=1)
    method: Literal["rebin", "ridge", "shift_add", "band_rms"]
    time_factor: int = Field(default=1, ge=1, le=2**31 - 1)
    frequency_factor: int = Field(default=1, ge=1, le=2**31 - 1)
    freq_min: float | None = Field(default=None, ge=0)
    freq_max: float | None = Field(default=None, gt=0)
    half_width: int | None = Field(default=None, ge=1, le=8192)
    noise_density: float = Field(default=0, ge=0)
    background: bool = False
    output_name: str | None = None

    @model_validator(mode="after")
    def options(self):
        if self.method == "rebin":
            if self.freq_min is not None or self.freq_max is not None:
                raise ValueError("Rebinning operates on the full grid")
        else:
            if self.time_factor != 1 or self.frequency_factor != 1:
                raise ValueError("Grouping factors apply only to rebinning")
            if (
                self.freq_min is None
                or self.freq_max is None
                or self.freq_min >= self.freq_max
            ):
                raise ValueError("Use an increasing frequency interval")
        if (self.method == "shift_add") != (self.half_width is not None):
            raise ValueError("Set the half width for shift-and-add only")
        if self.method != "band_rms" and self.noise_density:
            raise ValueError("Noise density applies only to band rms")
        return self


def _check_rows(size):
    if not 1 <= size <= MAX_ROWS:
        raise ValueError(
            "Choose grouping or an observation giving 1–65,536 diagnostic rows"
        )


def _rebin(freq, time, power, contiguous, request, warnings):
    tf, ff = request.time_factor, request.frequency_factor
    nfreq = len(freq) // ff
    boundaries = np.r_[0, np.flatnonzero(~contiguous) + 1, len(time)]
    groups = np.diff(boundaries) // tf
    ntime = int(groups.sum())
    _check_rows(ntime * nfreq)
    times = np.empty(ntime)
    values = np.empty((ntime, nfreq))
    offset = 0
    for start, count in zip(boundaries[:-1], groups):
        if not count:
            continue
        indices = slice(start, start + count * tf)
        times[offset : offset + count] = time[indices].reshape(count, tf).mean(axis=1)
        block = power[: nfreq * ff, indices]
        values[offset : offset + count] = (
            block.reshape(nfreq, ff, count, tf).mean(axis=(1, 3)).T
        )
        offset += count
    frequencies = freq[: nfreq * ff].reshape(nfreq, ff).mean(axis=1)
    dropped = len(time) - ntime * tf
    if dropped or len(freq) % ff:
        warnings.append(
            f"Omitted incomplete groups at run ends ({dropped} time columns) "
            f"and at the high-frequency edge ({len(freq) % ff} frequency rows)."
        )
    return {
        "time": np.repeat(times, nfreq),
        "freq": np.tile(frequencies, ntime),
        "power": values.ravel(),
        "n_freq": nfreq,
        "n_time": ntime,
    }


def _band(freq, power, df, request):
    low, high = request.freq_min, request.freq_max
    if low < freq[0] - df / 2 or high > freq[-1] + df / 2:
        raise ValueError(
            "Choose a band entirely within the sampled frequency bin edges"
        )
    if request.method == "band_rms":
        widths = np.maximum(
            0, np.minimum(high, freq + df / 2) - np.maximum(low, freq - df / 2)
        )
        if not np.isclose(widths.sum(), high - low, rtol=1e-10, atol=0):
            raise ValueError("Cannot resolve the requested integration band")
        return widths
    start, stop = np.searchsorted(freq, low), np.searchsorted(freq, high, side="right")
    if start == stop:
        raise ValueError("The search interval contains no frequency centres")
    return start + np.argmax(power[start:stop], axis=0)


def calculate(payload, emit=None):
    request = DiagnosticRequest.model_validate(payload["request"])
    freq, time, power = payload["freq"], payload["time"], payload["power"]
    norm = payload["norm"]
    df = payload["df"]
    if not np.isfinite(df) or df <= 0:
        raise ValueError("Invalid frequency spacing")
    duration = 1 / df
    # Compare in seconds using the representable precision of the mission
    # epoch. A relative tolerance on absolute timestamps can swallow real gaps.
    epoch = float(np.max(np.abs(time)))
    tolerance = max(4 * np.spacing(epoch), duration * 1e-10)
    if tolerance >= duration / 4:
        raise ValueError("Insufficient timestamp precision to separate FFT windows")
    deltas = np.diff(time.astype(np.longdouble))
    contiguous = np.abs(deltas - duration) <= tolerance
    if (
        np.iscomplexobj(power)
        or not np.isfinite(power).all()
        or np.any(power < 0)
        or np.any(freq <= 0)
        or not np.allclose(np.diff(freq), df, rtol=1e-10, atol=0)
        or np.any(deltas < duration - tolerance)
    ):
        raise ValueError(
            "Expected finite nonnegative powers on a uniform frequency grid and nonoverlapping windows"
        )
    if emit:
        emit("progress", (0.25, "Verified full-resolution grid"))
    warnings = list(payload["warnings"])
    if request.method == "rebin":
        result = _rebin(freq, time, power, contiguous, request, warnings)
    else:
        if request.method != "shift_add":
            _check_rows(len(time))
        band = _band(freq, power, df, request)
        if request.method == "band_rms":
            if norm == "frac":
                scale = 1
            else:
                rate = payload["meanrate"]
                if rate is None or not np.isfinite(rate) or rate <= 0:
                    raise ValueError(
                        "Fractional rms requires the original common count rate"
                    )
                scale = {
                    "abs": 1 / rate**2,
                    "leahy": 1 / rate,
                    "none": 2 * df / rate**2,
                }[norm]
            variance = (band @ power) * scale - request.noise_density * band.sum()
            result = {
                "time": time,
                "variance": variance,
                "rms": [float(np.sqrt(v)) if v >= 0 else None for v in variance],
            }
            if np.any(variance < 0):
                warnings.append(
                    "Negative excess variance is retained with undefined rms."
                )
            warnings.append(
                "Fractional rms uses the common mean. Only the specified flat fractional noise density is subtracted."
            )
        else:
            warnings.append(
                "Ridge selection favours large noise fluctuations. No detection significance is implied."
            )
            if request.method == "ridge":
                result = {
                    "time": time,
                    "freq": freq[band],
                    "power": power[band, np.arange(len(time))],
                }
            else:
                width = request.half_width
                if band.min() < width or band.max() + width >= len(freq):
                    raise ValueError(
                        "Reduce the half width so every ridge has complete coverage on both sides"
                    )
                offsets = np.arange(-width, width + 1)
                # Reduce one offset at a time rather than making another full matrix.
                indices = np.arange(len(time))
                result = {
                    "frequency_offset": offsets * df,
                    "power": np.array(
                        [power[band + i, indices].mean() for i in offsets]
                    ),
                    "n_segments": len(time),
                }
    if emit:
        emit("progress", (0.9, "Checking derived columns"))
    for key, values in result.items():
        if isinstance(values, np.ndarray):
            values = np.asarray(values, dtype=float)
            if not np.isfinite(values).all():
                raise ValueError(
                    "The requested diagnostic is outside the finite output range"
                )
            result[key] = values.tolist()
    return dict(
        result,
        method=request.method,
        norm=norm,
        df=df * request.frequency_factor,
        window_duration=duration * request.time_factor,
        warnings=warnings,
        spectrum_name=request.spectrum_name,
        parent_result_id=request.expected_result_id,
    )


class DiagnosticService(BaseService):
    def run(self, request, manager=None):
        try:
            name = request.output_name
            problem = output_name_error(self.state, name)
            if problem:
                raise ValueError(problem)
            session = self.state.session_id
            source, expected = request.spectrum_name, request.expected_result_id
            spectrum = self.state.copy_spectrum_for_analysis(source, expected)
            if spectrum is None:
                raise ValueError("The original spectrum is missing")
            parent = spectrum_identity(spectrum)
            freq, time, power = dynamical_spectrum_geometry(spectrum)
            payload = dict(
                request=request.model_dump(),
                freq=freq,
                time=time,
                power=power,
                norm=spectrum.norm,
                df=float(spectrum.df),
                warnings=parent.get("warnings", []),
                meanrate=getattr(spectrum, "meanrate", None),
            )

            def publish(data):
                with self.state._lock:
                    current = self.state.get_spectrum_data(source)
                    if (
                        self.state.session_id != session
                        or getattr(current, "result_identity", {}).get("result_id")
                        != expected
                        or data["parent_result_id"] != expected
                        or data["spectrum_name"] != source
                        or data["method"] != request.method
                        or data["norm"] != spectrum.norm
                    ):
                        raise ValueError(
                            "Dynamical spectrum deleted or replaced during analysis"
                        )
                    units = {
                        "time": "s",
                        "freq": "Hz",
                        "frequency_offset": "Hz",
                        "power": POWER_UNITS[spectrum.norm],
                        "variance": "",
                        "rms": "",
                    }
                    error = publish_record(
                        self.state,
                        name,
                        data,
                        operation="dynamical_diagnostic",
                        input_source={
                            "kind": "dynamical_power_spectrum",
                            "name": source,
                            "result_id": expected,
                            "lineage": parent,
                        },
                        parameters={
                            **request.model_dump(exclude={"background"}),
                            "source_df": payload["df"],
                            "df": data["df"],
                            "window_duration": data["window_duration"],
                            "common_mean_rate": float(payload["meanrate"])
                            if payload["meanrate"] is not None
                            else None,
                        },
                        units={k: v for k, v in units.items() if k in data},
                    )
                    if error:
                        raise ValueError(error)
                    stored = stored_result_field(self.state, name)
                return {
                    "kind": "dynamical_diagnostic",
                    "name": name or "",
                    "result_id": stored.get("stored_result", {}).get("result_id", ""),
                }, self.create_result(
                    True,
                    data,
                    "Dynamical diagnostic computed",
                    warnings=data["warnings"],
                    **stored,
                )

            if not request.background:
                return publish(calculate(payload))[1]
            job = manager.submit_analysis_job(
                target="services.dynamical_diagnostics:calculate",
                payload=payload,
                display_name="Dynamical spectrum diagnostic",
                publish=publish,
            )
            return self.create_result(
                True, {"job_id": job.id}, "Dynamical diagnostic submitted"
            )
        except Exception as exc:
            return self.handle_error(exc, "Analysing dynamical spectrum")
