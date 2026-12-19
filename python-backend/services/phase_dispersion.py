"""Stellingwerf phase dispersion on the observed bins of an identified curve."""

import numpy as np
from pydantic import BaseModel, ConfigDict, Field

from .base_service import BaseService
from .curve_exposure import scaled_fractions
from .curve_transforms import observed_runs
from .lightcurve_service import _result_identity
from .spectrum_products import _decimal, _public_lineage
from .stored_results import output_name_error, publish_record, stored_result_field


class DispersionRequest(BaseModel):
    model_config = ConfigDict(strict=True, extra="forbid", allow_inf_nan=False)
    name: str = Field(min_length=1)
    expected_result_id: str = Field(min_length=1)
    frequency_min: float = Field(gt=0)
    frequency_max: float = Field(gt=0)
    frequency_count: int = Field(ge=2, le=8192)
    nbin: int = Field(ge=2, le=256)
    output_name: str | None = None
    background: bool = False


def _grid(request, curve):
    if (
        curve.time is None
        or len(curve.time) > 1_000_000
        or len(curve.time) * request.frequency_count > 20_000_000
    ):
        raise ValueError(
            "Select up to one million bins and 20 million sample-frequency pairs"
        )
    if (
        np.ndim(curve.dt)
        or not np.isfinite(curve.dt)
        or curve.dt <= 0
        or request.frequency_max > 0.5 / curve.dt
    ):
        raise ValueError(
            "A positive bin width and frequencies at or below Nyquist are required"
        )
    grid = np.linspace(
        request.frequency_min, request.frequency_max, request.frequency_count
    )
    if not np.all(np.diff(grid) > 0):
        raise ValueError("The frequency grid must be strictly increasing")
    return grid


def _groups(time, offsets, freq, nbin):
    from .pulsar_math import _rational

    scaled = offsets * freq * nbin
    if not np.isfinite(scaled).all() or scaled[-1] * np.finfo(offsets.dtype).eps > 1e-5:
        raise ValueError("The time span exceeds the phase precision budget")
    labels = (np.floor(scaled) % nbin).astype(int)
    # Resolve exact boundaries against the native times before narrowing.
    near = np.abs(scaled - np.rint(scaled)) <= 16 * np.finfo(
        offsets.dtype
    ).eps * np.maximum(1, scaled)
    origin = _rational(time[0])
    factor = _rational(freq) * nbin
    for i in np.flatnonzero(near)[1:]:
        labels[i] = int((_rational(time[i]) - origin) * factor) % nbin
    return labels


def calculate(payload, emit=None):
    from stingray.pulse.pulsar import pdm_profile_stat

    request = DispersionRequest.model_validate(payload["request"])
    curve = payload["curve"]
    grid = _grid(request, curve)
    indices, _ = observed_runs(curve)
    n = len(indices)
    if n <= request.nbin:
        raise ValueError("Use more observed samples than phase bins")
    raw = getattr(curve, "frac_exp", None)
    if raw is not None and (
        np.shape(raw) != np.shape(curve.time)
        or not np.all(np.asarray(raw)[indices] == 1)
    ):
        raise ValueError(
            "Apply fractional exposure correction before the dispersion search"
        )
    scaled_fractions(curve, indices)
    time = np.asarray(curve.time)[indices]
    offsets = time.astype(np.longdouble) - np.longdouble(time[0])
    y = np.asarray(curve.counts, dtype=np.longdouble)[indices]
    y = np.asarray(y - y.mean(), dtype=float)
    variance = y.var(ddof=1)
    if not np.isfinite(variance) or variance <= 0:
        raise ValueError("The observed curve needs positive finite sample variance")
    theta, occupied, singletons = [], [], []
    for i, freq in enumerate(grid):
        if emit and i % max(1, len(grid) // 100) == 0:
            emit("progress", (i / len(grid), "Comparing within-phase dispersion"))
        groups = _groups(time, offsets, freq, request.nbin)
        sizes = np.bincount(groups, minlength=request.nbin)
        means = np.bincount(groups, weights=y, minlength=request.nbin) / np.maximum(
            1, sizes
        )
        scatter = np.bincount(
            groups, weights=(y - means[groups]) ** 2, minlength=request.nbin
        )
        # Each populated group costs one fitted mean, including singletons.
        value = float(pdm_profile_stat(scatter[sizes > 0], variance, n))
        if not np.isfinite(value) or value < 0:
            raise ValueError("Nonfinite phase dispersion")
        theta.append(value)
        occupied.append(int(np.count_nonzero(sizes)))
        singletons.append(int(np.count_nonzero(sizes == 1)))
    usable = np.flatnonzero(np.asarray(occupied) > 1)
    if not len(usable):
        raise ValueError("All trials place the observed samples in one phase bin")
    best = int(usable[np.argmin(np.asarray(theta)[usable])])
    warnings = list(payload["warnings"])
    warnings.append(
        "Unweighted sample dispersion. Lower values indicate repeatability. Aliases, unequal exposure and sparse phase coverage can create minima. No detection probability is implied."
    )
    if n < len(curve.time):
        warnings.append(
            f"Excluded {len(curve.time) - n} bins outside complete good times or rejected by exposure checks."
        )
    if min(occupied) < request.nbin:
        warnings.append(
            "Empty phase bins are omitted from the fitted mean count. Single-group trials are excluded from ranking."
        )
    return dict(
        lightcurve_name=request.name,
        lightcurve_id=request.expected_result_id,
        dt=float(curve.dt),
        mjdref=_decimal(curve.mjdref),
        origin=_decimal(time[0]),
        n_observed=n,
        nbin=request.nbin,
        freq=grid.tolist(),
        theta=theta,
        occupied_bins=occupied,
        singleton_bins=singletons,
        best_index=best,
        best_frequency=float(grid[best]),
        warnings=warnings,
    )


class DispersionService(BaseService):
    def run(self, request, manager=None):
        try:
            session = self.state.session_id
            issue = output_name_error(self.state, request.output_name)
            if issue:
                raise ValueError(issue)
            identity = request.expected_result_id
            with self.state.guard_lightcurve_source(request.name, identity):
                # Apply the existing grid and sample limits before allocating a snapshot.
                grid = _grid(request, self.state.get_lightcurve_data(request.name))
                curve = self.state.copy_lightcurve_data(
                    request.name, expected_result_id=identity
                )
            parent = _result_identity(curve, identity, session)
            payload = dict(
                request=request.model_dump(),
                curve=curve,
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
                        or data["nbin"] != request.nbin
                        or not np.array_equal(data["freq"], grid)
                    ):
                        raise ValueError(
                            "Dispersion result does not match the selected curve and grid"
                        )
                    error = publish_record(
                        self.state,
                        request.output_name,
                        data,
                        operation="phase_dispersion",
                        input_source=dict(
                            kind="lightcurve",
                            name=request.name,
                            result_id=identity,
                            lineage=_public_lineage(parent),
                        ),
                        parameters={
                            **request.model_dump(exclude={"background"}),
                            "origin": data["origin"],
                            "dt": data["dt"],
                            "variance_ddof": 1,
                        },
                        units={"freq": "Hz", "theta": ""},
                    )
                    if error:
                        raise ValueError(error)
                    stored = stored_result_field(self.state, request.output_name)
                return dict(
                    kind="phase_dispersion",
                    name=request.output_name or "",
                    result_id=stored.get("stored_result", {}).get("result_id", ""),
                ), self.create_result(
                    True,
                    data,
                    "Phase dispersion computed",
                    warnings=data["warnings"],
                    **stored,
                )

            if not request.background:
                return publish(calculate(payload))[1]
            job = manager.submit_analysis_job(
                target="services.phase_dispersion:calculate",
                payload=payload,
                display_name="Phase dispersion minimization",
                publish=publish,
            )
            return self.create_result(
                True, {"job_id": job.id}, "Dispersion search submitted"
            )
        except Exception as exc:
            return self.handle_error(exc, "Computing phase dispersion")
