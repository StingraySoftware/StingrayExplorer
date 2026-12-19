"""Stingray Fourier multitaper spectra on a single measured light curve."""

from copy import copy
from typing import Literal

import numpy as np
from pydantic import BaseModel, ConfigDict, Field

from .analysis_helpers import collect_warnings
from .base_service import BaseService
from .curve_pairs import _observed_grid
from .lightcurve_service import _result_identity
from .scientific_compatibility import stored_gti
from .spectrum_products import _decimal, _public_lineage
from .stored_results import output_name_error, publish_record, stored_result_field

MAX_SAMPLES = 65_536
POWER_UNITS = {"none": "ct2", "leahy": "", "frac": "1 / Hz", "abs": "ct2 / (Hz s2)"}


class MultitaperRequest(BaseModel):
    model_config = ConfigDict(strict=True, extra="forbid", allow_inf_nan=False)
    name: str = Field(min_length=1)
    expected_result_id: str = Field(min_length=1)
    norm: Literal["leahy", "frac", "abs", "none"] = "leahy"
    nw: int = Field(default=4, ge=3, le=6)
    adaptive: bool = False
    output_name: str | None = None
    background: bool = False


def calculate(payload, emit=None):
    from stingray.multitaper import Multitaper

    request = MultitaperRequest.model_validate(payload["request"])
    # Accessing Lightcurve.gti can cache an inferred interval. Keep the
    # submitted snapshot pristine for the publication check.
    curve = copy(payload["curve"])
    if curve.time is None or not 16 <= len(curve.time) <= MAX_SAMPLES:
        raise ValueError("Select 16 to 65,536 measured bins for multitaper analysis")
    if np.ndim(curve.dt) or not np.isfinite(curve.dt) or curve.dt <= 0:
        raise ValueError("Choose a positive scalar bin width")
    if emit:
        emit("progress", (0.1, "Checking sampling and exposure"))
    n = len(curve.time)
    dt = np.longdouble(curve.dt)
    gti = stored_gti(curve)
    positions, counts = _observed_grid(curve, np.longdouble(curve.time[0]), dt)
    if (
        (gti is not None and len(gti) != 1)
        or len(positions) != n
        or np.any(np.diff(positions) != 1)
    ):
        raise ValueError("Trim to one continuous, fully observed interval without gaps")
    if np.all(counts == counts[0]):
        raise ValueError("A constant light curve cannot give a log-power variance")
    warnings = list(payload["warnings"])
    if emit:
        emit("progress", (0.25, "Computing tapers and leave-one-out spectra"))
    with collect_warnings(warnings):
        spectrum = Multitaper(
            curve,
            norm=request.norm,
            NW=request.nw,
            low_bias=True,
            jackknife=True,
            adaptive=request.adaptive,
        )
    if emit:
        emit("progress", (0.9, "Verifying spectral estimates"))
    if spectrum.n != n or not np.isclose(spectrum.dt, dt, rtol=1e-12, atol=0):
        raise ValueError("Stingray changed the selected time grid")
    columns = dict(
        freq=spectrum.freq,
        power=spectrum.power,
        power_err=spectrum.power_err,
        log_power_variance=spectrum.jk_var_deg_freedom,
    )
    expected = np.fft.rfftfreq(n, float(dt))[1:-1]
    if any(
        np.shape(column) != expected.shape
        or not np.isfinite(column).all()
        or np.any(column < 0)
        for column in columns.values()
    ) or not np.allclose(columns["freq"], expected, rtol=1e-12, atol=0):
        raise ValueError(
            "Stingray returned an invalid multitaper grid, power or variance"
        )
    if len(spectrum.eigvals) < 3 or not np.isfinite(spectrum.eigvals).all():
        raise ValueError("Insufficient well-concentrated tapers")
    warnings.append(
        "Stingray multitaper normalization includes a one-sided factor before power normalization. "
        "Do not assume the ordinary Leahy noise level of two. Power error is the Stingray single-spectrum field. "
        "Jackknife variance is for natural log power."
    )
    if n % 2:
        warnings.append(
            "Stingray omits the highest positive Fourier bin even for an odd sample count."
        )
    return dict(
        lightcurve_name=request.name,
        lightcurve_id=request.expected_result_id,
        norm=request.norm,
        nw=request.nw,
        adaptive=request.adaptive,
        n=n,
        dt=float(dt),
        first_bin_center=_decimal(curve.time[0]),
        df=float(spectrum.df),
        half_bandwidth_hz=float(request.nw / (n * dt)),
        eigvals=np.asarray(spectrum.eigvals, dtype=float).tolist(),
        warnings=warnings,
        **{
            key: np.asarray(column, dtype=float).tolist()
            for key, column in columns.items()
        },
    )


class MultitaperService(BaseService):
    def run(self, request, manager=None):
        try:
            session = self.state.session_id
            name, identity = request.output_name, request.expected_result_id
            issue = output_name_error(self.state, name)
            if issue:
                raise ValueError(issue)
            curve = self.state.copy_lightcurve_data(
                request.name, max_points=MAX_SAMPLES, expected_result_id=identity
            )
            if curve is None:
                raise ValueError("The selected light curve was deleted")
            parent = _result_identity(curve, identity, session)
            lineage = _public_lineage(
                {
                    key: parent.get(key)
                    for key in ("operation", "inputs", "parameters", "warnings")
                }
            )
            source = dict(
                kind="lightcurve",
                name=request.name,
                result_id=identity,
                lineage=lineage,
                mjdref=_decimal(curve.mjdref),
                gti=None
                if stored_gti(curve) is None
                else np.asarray(stored_gti(curve)).astype(str).tolist(),
                **{
                    k: getattr(curve, k, None)
                    for k in ("mission", "instr", "timesys", "timeref", "ephem")
                },
            )
            payload = dict(
                request=request.model_dump(),
                curve=curve,
                warnings=lineage.get("warnings") or [],
            )

            def publish(data):
                with self.state.guard_lightcurve_source(
                    request.name, identity, snapshot=curve
                ):
                    if (
                        self.state.session_id != session
                        or data["lightcurve_id"] != identity
                        or data["lightcurve_name"] != request.name
                        or data["n"] != len(curve.time)
                        or any(
                            data[k] != getattr(request, k)
                            for k in ("norm", "nw", "adaptive")
                        )
                    ):
                        raise ValueError("The selected multitaper input changed")
                    unit = POWER_UNITS[request.norm]
                    problem = publish_record(
                        self.state,
                        name,
                        data,
                        operation="multitaper",
                        input_source=source,
                        parameters=dict(
                            **request.model_dump(exclude={"background"}),
                            dt=data["dt"],
                            n=data["n"],
                            first_bin_center=data["first_bin_center"],
                            low_bias=True,
                            jackknife=True,
                            lombscargle=False,
                            taper_count=len(data["eigvals"]),
                            scalar_units={
                                "dt": "s",
                                "first_bin_center": "s",
                                "df": "Hz",
                                "half_bandwidth_hz": "Hz",
                            },
                        ),
                        units=dict(
                            freq="Hz", power=unit, power_err=unit, log_power_variance=""
                        ),
                        non_column_fields=("eigvals",),
                    )
                    if problem:
                        raise ValueError(problem)
                    stored = stored_result_field(self.state, name)
                return dict(
                    kind="multitaper",
                    name=name or "",
                    result_id=stored.get("stored_result", {}).get("result_id", ""),
                ), self.create_result(
                    True,
                    data,
                    "Multitaper spectrum computed",
                    warnings=data["warnings"],
                    **stored,
                )

            if not request.background:
                return publish(calculate(payload))[1]
            job = manager.submit_analysis_job(
                target="services.multitaper:calculate",
                payload=payload,
                display_name="Multitaper spectrum",
                publish=publish,
            )
            return self.create_result(
                True, {"job_id": job.id}, "Multitaper spectrum submitted"
            )
        except Exception as exc:
            return self.handle_error(exc, "Computing multitaper spectrum")
