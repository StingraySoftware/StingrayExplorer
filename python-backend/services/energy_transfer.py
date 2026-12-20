"""Energy-resolved transfer functions and delayed predictions from observed counts."""

import numpy as np
from pydantic import BaseModel, ConfigDict, Field

from .analysis_helpers import collect_warnings
from .base_service import BaseService
from .curve_likelihood import observations
from .curve_pairs import _observed_grid
from .lightcurve_service import _result_identity
from .pulsar_products import _snapshot_digest
from .scientific_compatibility import stored_gti
from .spectrum_products import _public_lineage
from .stored_results import output_name_error, publish_record, stored_result_field


class Channel(BaseModel):
    model_config = ConfigDict(strict=True, extra="forbid", allow_inf_nan=False)
    delay_bins: int = Field(ge=0, le=65_535)
    width_bins: int = Field(ge=1, le=65_536)
    intensity: float = Field(gt=0)


class EnergyTransferRequest(BaseModel):
    model_config = ConfigDict(strict=True, extra="forbid", allow_inf_nan=False)
    name: str = Field(min_length=1)
    expected_result_id: str = Field(min_length=1)
    output_name: str | None = None
    background: bool = False
    energy_start: float = Field(ge=0)
    energy_step: float = Field(gt=0)
    channels: list[Channel] = Field(min_length=2, max_length=16)


def _driver(curve, request):
    source = observations(curve, "poisson")
    n, dt = source["n_input"], source["dt"]
    k = len(request.channels)
    if n < k or n * k > 65_536:
        raise ValueError("Choose at least one bin per channel and at most 65,536 cells")
    if any(c.delay_bins + c.width_bins > n for c in request.channels):
        raise ValueError("Each delay plus width must fit inside the observed curve")
    steps, _ = _observed_grid(curve, np.longdouble(curve.time[0]), np.longdouble(dt))
    if (
        len(steps) != n or np.any(np.diff(steps) != 1)
        or (stored_gti(curve) is not None and len(stored_gti(curve)) != 1)
    ):
        raise ValueError("Choose one uninterrupted run of fully observed bins")
    if not 0 < sum(map(int, source["counts"])) < 2**53:
        raise ValueError("Choose detected counts with an exactly representable total")
    edges = request.energy_start + np.arange(k + 1) * request.energy_step
    if not np.isfinite(edges).all() or np.any(np.diff(edges) <= 0):
        raise ValueError("Energy edges cannot be distinguished at this precision")
    source["energy_edges"] = edges
    return source


def calculate(payload, emit=None):
    from stingray.simulator.simulator import Simulator
    from stingray.simulator.transfer import TransferFunction, simple_ir

    request = EnergyTransferRequest.model_validate(payload["request"])
    source = payload["source"]
    n, dt = source["n_input"], source["dt"]
    counts = source["counts"]
    edges = source["energy_edges"]
    warnings = list(payload["warnings"])
    k = len(request.channels)
    weights = np.zeros((k, n))
    predictions, errors = [], []
    cumulative = np.r_[0, np.cumsum(counts, dtype=np.int64)]
    with collect_warnings(warnings):
        simulator = Simulator(dt=dt, N=n, mean=float(np.mean(counts)), rms=0)
        for i, band in enumerate(request.channels):
            if emit:
                emit("progress", (i / k, f"Predicting channel {i + 1} of {k}"))
            delay, width = band.delay_bins, band.width_bins
            # Zero is exact. Only positive delays need the upward rounding
            # guard for Stingray's integer conversion of start / dt.
            start = 0.0 if delay == 0 else np.nextafter(delay * dt, np.inf)
            kernel = simple_ir(
                dt=dt, start=start,
                width=np.nextafter(width * dt, np.inf), intensity=band.intensity,
            )
            if len(kernel) != delay + width or np.count_nonzero(kernel) != width:
                raise ValueError("The requested response cannot be sampled on this grid")
            weights[i, :len(kernel)] = kernel
            # Full mode works for a single tap and leaves the time origin explicit.
            label = f"{edges[i]}–{edges[i + 1]} keV"
            simulator.simulate_channel(label, counts, kernel, "full")
            first = len(kernel) - 1
            predicted = simulator.get_channel(label).counts[first:n]
            # Each eligible output combines width independent Poisson bins.
            live = cumulative[width:n - delay + 1] - cumulative[:n - first]
            uncertainty = np.sqrt(live) * band.intensity
            if (not np.isfinite(predicted).all() or not np.isfinite(uncertainty).all()
                    or len(predicted) != n - first):
                raise ValueError("Channel prediction exceeds working precision")
            predictions.extend([None] * first + predicted.tolist())
            errors.extend([None] * first + uncertainty.tolist())
        if simulator.count_channels() != k:
            raise ValueError("The prediction did not retain every channel")
        # Work in zero-based channel coordinates. Stingray 2.3.2 derives
        # its default stop from the time axis, dropping a row on square grids.
        transfer = TransferFunction(weights, dt=dt, de=1, estart=0)
        transfer.time_response(0, k)
        transfer.energy_response()
    gain = weights.sum(axis=1)
    if not np.isfinite(gain).all() or not np.isfinite(transfer.time).all():
        raise ValueError("Response gain exceeds working precision")
    warnings.extend([
        "Model channel boundaries are labels, not measured energy cuts or detector calibration.",
        "Predictions share driver photons. Errors are pointwise Poisson propagation only. "
        "No photon noise was added. Missing predictions lack complete input history.",
    ])
    return dict(
        lightcurve_name=request.name, lightcurve_id=request.expected_result_id,
        source_digest=_snapshot_digest(source), n=n, dt=dt, n_channels=k,
        first_bin_center=source["origin"],
        channel=np.repeat(np.arange(k), n).tolist(),
        energy_lo=np.repeat(edges[:-1], n).tolist(),
        energy_hi=np.repeat(edges[1:], n).tolist(),
        lag=np.tile(np.arange(n) * dt, k).tolist(),
        time_offset=np.tile(source["offset"], k).tolist(),
        weight=weights.ravel().tolist(),
        time_response=np.tile(transfer.time, k).tolist(),
        energy_response=np.repeat(transfer.energy, n).tolist(),
        gain=np.repeat(gain, n).tolist(),
        prediction=predictions, prediction_err=errors, warnings=warnings,
    )


class EnergyTransferService(BaseService):
    def run(self, request, manager=None):
        try:
            session = self.state.session_id
            identity, name = request.expected_result_id, request.output_name
            issue = output_name_error(self.state, name)
            if issue:
                return self.create_result(False, message=issue)
            curve = self.state.copy_lightcurve_data(
                request.name, max_points=32_768, expected_result_id=identity
            )
            if curve is None:
                raise ValueError("The selected light curve was deleted")
            parent = _result_identity(curve, identity, session)
            source = _driver(curve, request)
            digest = _snapshot_digest(source)
            payload = dict(request=request.model_dump(), source=source,
                           warnings=parent.get("warnings") or [])

            def publish(data):
                with self.state.guard_lightcurve_source(request.name, identity, snapshot=curve):
                    if (
                        self.state.session_id != session
                        or data["source_digest"] != digest
                        or data["lightcurve_id"] != identity
                        or data["lightcurve_name"] != request.name
                        or data["n_channels"] != len(request.channels)
                        or data["n"] != source["n_input"]
                        or len(data["prediction"]) != data["n"] * data["n_channels"]
                    ):
                        raise ValueError("Transfer does not match the submitted driver")
                    issue = publish_record(
                        self.state, name, data, operation="energy_transfer",
                        input_source=dict(
                            kind="lightcurve", name=request.name, result_id=identity,
                            source_digest=digest, lineage=_public_lineage(parent),
                            mjdref=source["mjdref"],
                            gti=None if stored_gti(curve) is None
                            else np.asarray(stored_gti(curve)).astype(str).tolist(),
                            **{key: getattr(curve, key, None) for key in
                               ("mission", "instr", "timesys", "timeref", "ephem")},
                        ),
                        parameters=dict(
                            **request.model_dump(exclude={"background"}),
                            dt=source["dt"], n=source["n_input"],
                            first_bin_center=source["origin"],
                            layout="channel-major, zero-based channels, half-open keV bands",
                            method="full causal convolution with complete histories",
                            energy_response="mean weight over all input lags, including zeros",
                            time_response="mean weight across output channels at each lag",
                            scalar_units={"first_bin_center": "s", "dt": "s",
                                          "energy_start": "keV", "energy_step": "keV"},
                        ),
                        units=dict(energy_lo="keV", energy_hi="keV", lag="s",
                                   time_offset="s", prediction="ct", prediction_err="ct"),
                    )
                    if issue:
                        raise ValueError(issue)
                    stored = stored_result_field(self.state, name)
                return dict(
                    kind="energy_transfer", name=name or "",
                    result_id=stored.get("stored_result", {}).get("result_id", ""),
                ), self.create_result(
                    True, data, "Computed channel predictions", warnings=data["warnings"], **stored
                )

            if not request.background:
                return publish(calculate(payload))[1]
            job = manager.submit_analysis_job(
                target="services.energy_transfer:calculate", payload=payload,
                display_name="Energy transfer", publish=publish,
            )
            return self.create_result(True, {"job_id": job.id}, "Submitted energy transfer")
        except Exception as exc:
            return self.handle_error(exc, "Computing energy transfer")
