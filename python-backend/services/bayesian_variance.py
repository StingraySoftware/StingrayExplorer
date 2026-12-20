"""Log-rate scatter under Stingray's Poisson Bexvar model."""

import numpy as np
from pydantic import BaseModel, ConfigDict, Field
from scipy.integrate import cumulative_trapezoid
from scipy.special import logsumexp

from .base_service import BaseService
from .curve_exposure import require_unmasked_columns
from .curve_likelihood import observations
from .lightcurve_service import _result_identity
from .pulsar_products import _snapshot_digest
from .scientific_compatibility import stored_gti
from .spectrum_products import _decimal, _public_lineage
from .stored_results import output_name_error, publish_record, stored_result_field


class VarianceRequest(BaseModel):
    model_config = ConfigDict(strict=True, extra="forbid", allow_inf_nan=False)
    name: str = Field(min_length=1)
    expected_result_id: str = Field(min_length=1)
    output_name: str | None = None
    background: bool = False


LOG_SIGMA = np.linspace(-2, 2, 257)
MAX_COMBINATIONS = 96
MAX_WORK = 2_000_000_000
MAX_CDF_CHANGE = 0.005


def _inputs(curve):
    src = observations(curve, "poisson")
    # Apply Stingray's strict cut to the original fractions, avoiding a
    # floating-point round trip through live seconds at the 10% boundary.
    fractions = getattr(curve, "input_frac_exp", None)
    if fractions is None:
        fractions = getattr(curve, "frac_exp", None)
    selection = (
        np.ones(len(src["bin_index"]), dtype=bool)
        if fractions is None
        else np.asarray(fractions)[src["bin_index"]] > 0.1
    )
    idx = src["bin_index"][selection]
    if len(idx) < 2:
        raise ValueError("Select at least two observed bins above 10% exposure")
    counts = src["counts"][selection]
    time = np.asarray(curve.time, dtype=np.longdouble)[idx]
    exposure = src["exposure"][selection]
    bg = getattr(curve, "bg_counts", None)
    ratio = getattr(curve, "bg_ratio", None)
    supplied = bg is not None or ratio is not None
    if supplied:
        require_unmasked_columns(curve, idx, "bg_counts", "bg_ratio")
        for column in (bg, ratio):
            if (
                np.shape(column) != curve.time.shape
                or np.asarray(column).dtype.kind not in "iuf"
            ):
                raise ValueError(
                    "Provide both background counts and source/background area ratios per bin"
                )
        bg, ratio = (np.asarray(column)[idx] for column in (bg, ratio))
        if (
            not np.isfinite(bg).all()
            or np.any(bg < 0)
            or np.any(bg > 2**53 - 1)
            or np.any(bg % 1)
            or not np.isfinite(ratio).all()
            or np.any(ratio <= 0)
        ):
            raise ValueError(
                "Use integer background counts and positive finite area ratios"
            )
    else:
        # Match the public bexvar defaults, including its background prior.
        bg, ratio = np.zeros_like(counts), np.ones_like(exposure)
    rows, repeats = np.unique(
        np.column_stack((counts, bg, ratio, exposure)).astype(float),
        axis=0,
        return_counts=True,
    )
    if not np.isfinite(rows).all() or np.any(rows[:, 2:] <= 0):
        raise ValueError("Exposure or area ratio exceeds floating point precision")
    if len(rows) > MAX_COMBINATIONS:
        raise ValueError(
            "Trim to at most 96 distinct count, background and exposure combinations"
        )
    return dict(
        rows=rows,
        repeats=repeats,
        supplied=supplied,
        retained=idx,
        n_input=src["n_input"],
        dt=src["dt"],
        origin=_decimal(time[0]),
        mjdref=src["mjdref"],
        offsets=np.asarray(time - time[0], dtype=float),
    )


def _cumulative(log_density, grid):
    # The shifted density peaks at one. Underflow in its remote tails
    # or their trapezoid areas is negligible on this fixed log grid.
    with np.errstate(under="ignore"):
        cumulative = cumulative_trapezoid(
            np.exp(log_density - log_density.max()), grid, initial=0
        )
    if not np.isfinite(cumulative[-1]) or cumulative[-1] <= 0:
        raise ValueError("The posterior cannot be normalized")
    return cumulative / cumulative[-1]


def _integrate(grid, pdfs, repeats, emit):
    # The priors are uniform in mean log10(rate) and log10(scatter).
    # Identical bins need only one likelihood evaluation, with multiplicity
    # applied to the log likelihood. Keep just one scatter slice in memory.
    means = np.linspace(grid[0], grid[-1], 2 * len(grid) + 1)
    distance = (means[:, None] - grid[None, :]) ** 2
    fine = np.empty_like(LOG_SIGMA)
    coarse = np.empty_like(LOG_SIGMA)
    for i, sigma in enumerate(10**LOG_SIGMA):
        if emit and i % 16 == 0:
            emit(
                "progress",
                (0.4 + 0.55 * i / len(LOG_SIGMA), "Integrating over mean rate"),
            )
        # With scatter bounded below by 0.01 dex, underflow in the
        # Gaussian tails is far below the likelihood floor of 1e-100.
        with np.errstate(under="ignore"):
            kernel = np.exp(-0.5 * distance / sigma**2) / (np.sqrt(2 * np.pi) * sigma)
        probability = np.einsum("ij,kj->ik", kernel, pdfs) / len(grid)
        loglike = np.log(probability + 1e-100) @ repeats
        loglike[[0, -1]] -= np.log(2)
        # Stable log-summation can also exponentiate negligible tails.
        with np.errstate(under="ignore"):
            fine[i] = logsumexp(loglike)
            coarse[i] = logsumexp(loglike[::2])
    cdf = _cumulative(fine, LOG_SIGMA)
    change = max(
        np.max(abs(cdf - _cumulative(coarse, LOG_SIGMA))),
        np.max(abs(cdf[::2] - _cumulative(fine[::2], LOG_SIGMA[::2]))),
    )
    if change > MAX_CDF_CHANGE:
        raise ValueError(
            "The posterior is too narrow for the integration grid. Try a shorter interval."
        )
    return cdf, float(change)


def calculate(payload, emit=None):
    from stingray import bexvar

    if not all(
        hasattr(bexvar, key)
        for key in ("_lscg_gen", "_estimate_source_cr_marginalised")
    ):
        raise ValueError(
            "This Stingray release lacks the Bexvar rate likelihood helpers"
        )
    src = payload["source"]
    counts, bg, ratio, live = src["rows"].T
    with np.errstate(divide="raise", invalid="raise", over="raise"):
        area = 1.0 / ratio
        try:
            grid = bexvar._lscg_gen(counts, bg, area, live, 100)
        except (ValueError, FloatingPointError, OverflowError) as exc:
            raise ValueError(
                "Cannot resolve this count rate on the Stingray Bexvar grid"
            ) from exc
    if len(grid) < 3 or not np.isfinite(grid).all() or np.any(np.diff(grid) <= 0):
        raise ValueError("The count rate is outside the Stingray Bexvar grid")
    work = len(grid) * (2 * len(grid) + 1) * len(counts) * len(LOG_SIGMA)
    if len(grid) > 512 or work > MAX_WORK:
        raise ValueError(
            "The Bexvar grid exceeds the work limit. Trim the curve before fitting."
        )
    pdfs = []
    for i, args in enumerate(zip(counts, bg, area, live, strict=True)):
        if emit:
            emit(
                "progress",
                (0.4 * i / len(counts), "Marginalizing over background counts"),
            )
        pdf = bexvar._estimate_source_cr_marginalised(grid, *args)
        if (
            not np.isfinite(pdf).all()
            or np.any(pdf < 0)
            or not np.isclose(pdf.sum(), 1)
        ):
            raise ValueError(
                "Cannot normalize the Stingray count-rate likelihood for this curve"
            )
        pdfs.append(pdf)
    cdf, change = _integrate(grid, np.asarray(pdfs), src["repeats"], emit)
    low, median, high = 10 ** np.interp([0.1, 0.5, 0.9], cdf, LOG_SIGMA)
    warnings = list(payload["warnings"])
    warnings.append(
        "Bins are independent draws from a log-normal rate distribution. Time ordering and gap durations do not enter this model."
    )
    if not counts.any():
        warnings.append(
            "No photons in the retained bins. The scatter is poorly constrained and depends on the priors."
        )
    if not src["supplied"]:
        warnings.append(
            "No background columns. Stingray assumes zero measured background counts and equal extraction areas, retaining background uncertainty."
        )
    if cdf[1] > 0.01 or cdf[-2] < 0.99:
        warnings.append(
            "Posterior probability reaches a scatter prior boundary. Interpret the interval with care."
        )
    return dict(
        lightcurve_name=payload["request"]["name"],
        lightcurve_id=payload["request"]["expected_result_id"],
        source_digest=_snapshot_digest(src),
        scatter_dex=(10**LOG_SIGMA).tolist(),
        cdf=cdf.tolist(),
        p10_dex=float(low),
        median_dex=float(median),
        p90_dex=float(high),
        n_input=src["n_input"],
        n_observed=len(src["retained"]),
        n_unique=len(counts),
        background_supplied=src["supplied"],
        log_rate_min=float(grid[0]),
        log_rate_max=float(grid[-1]),
        rate_grid_size=len(grid),
        cdf_change=change,
        warnings=warnings,
    )


class VarianceService(BaseService):
    def run(self, request, manager=None):
        try:
            session = self.state.session_id
            identity = request.expected_result_id
            name = request.output_name
            issue = output_name_error(self.state, name)
            if issue:
                return self.create_result(False, message=issue)
            curve = self.state.copy_lightcurve_data(
                request.name, max_points=100_000, expected_result_id=identity
            )
            if curve is None:
                raise ValueError("The selected light curve was deleted")
            parent = _result_identity(curve, identity, session)
            source = _inputs(curve)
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
                        session != self.state.session_id
                        or data["lightcurve_id"] != identity
                        or data["lightcurve_name"] != request.name
                        or data["source_digest"] != digest
                    ):
                        raise ValueError(
                            "Bexvar result does not match the submitted light curve"
                        )
                    issue = publish_record(
                        self.state,
                        name,
                        data,
                        operation="bayesian_excess_variance",
                        input_source=dict(
                            kind="lightcurve",
                            name=request.name,
                            result_id=identity,
                            lineage=_public_lineage(parent),
                            mjdref=source["mjdref"],
                            source_digest=digest,
                            gti=None
                            if stored_gti(curve) is None
                            else np.asarray(stored_gti(curve)).astype(str).tolist(),
                            **{
                                key: getattr(curve, key, None)
                                for key in (
                                    "timesys",
                                    "timeref",
                                    "ephem",
                                    "mission",
                                    "instr",
                                )
                            },
                        ),
                        parameters=dict(
                            **request.model_dump(exclude={"background"}),
                            dt=source["dt"],
                            origin=source["origin"],
                            exposure_fraction_above=0.1,
                            model="Stingray Bexvar",
                            integration="trapezoid",
                            mean_prior="uniform on log10 rate grid range",
                            scatter_prior="uniform in log10(sigma/dex) from -2 to 2",
                            mean_nodes=2 * data["rate_grid_size"] + 1,
                            scatter_nodes=len(LOG_SIGMA),
                            rate_grid_density=100,
                        ),
                        units=dict(scatter_dex="dex", cdf=""),
                    )
                    if issue:
                        raise ValueError(issue)
                    stored = stored_result_field(self.state, name)
                return dict(
                    kind="bayesian_excess_variance",
                    name=name or "",
                    result_id=stored.get("stored_result", {}).get("result_id", ""),
                ), self.create_result(
                    True,
                    data,
                    "Computed Bayesian excess variance",
                    warnings=data["warnings"],
                    **stored,
                )

            if not request.background:
                return publish(calculate(payload))[1]
            job = manager.submit_analysis_job(
                target="services.bayesian_variance:calculate",
                payload=payload,
                display_name="Bayesian excess variance",
                publish=publish,
            )
            return self.create_result(
                True, {"job_id": job.id}, "Submitted Bayesian excess variance"
            )
        except Exception as exc:
            return self.handle_error(exc, "Computing Bayesian excess variance")
