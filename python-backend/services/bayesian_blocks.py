"""Poisson Bayesian blocks using measured bin exposures and exact gap boundaries."""

import numpy as np
from astropy.stats import Events, poisson_conf_interval
from pydantic import BaseModel, ConfigDict, Field

from .base_service import BaseService
from .curve_likelihood import observations
from .curve_transforms import observed_runs
from .lightcurve_service import _result_identity
from .spectrum_products import _public_lineage, _decimal
from .scientific_compatibility import stored_gti
from .stored_results import output_name_error, publish_record, stored_result_field


class BlockRequest(BaseModel):
    model_config = ConfigDict(strict=True, extra="forbid", allow_inf_nan=False)
    name: str = Field(min_length=1)
    expected_result_id: str = Field(min_length=1)
    penalty: float = Field(default=4.0, gt=0)
    output_name: str | None = None
    background: bool = False


MAX_CANDIDATES = 20_000_000
UNITS = dict(
    first_bin="",
    stop_bin="",
    start="s",
    stop="s",
    exposure="s",
    counts="ct",
    rate="ct / s",
    rate_low="ct / s",
    rate_high="ct / s",
)


def _windows(curve, observed):
    # A recorded zero exposure removes a bin after the GTI checks. Split
    # there as well as at missing samples and the original GTI boundaries.
    index, edges = observed_runs(curve)
    selected = observed["bin_index"]
    breaks = np.searchsorted(selected, index[edges[:-1]])
    split = np.flatnonzero(np.diff(selected) != 1) + 1
    limits = np.unique(np.r_[0, breaks, split, len(selected)])
    lengths = np.diff(limits)
    if sum(int(n) * (int(n) + 1) // 2 for n in lengths) > MAX_CANDIDATES:
        raise ValueError(
            "Rebin or trim to at most 20 million candidate intervals across all runs"
        )
    return limits


def _partition(counts, exposure, penalty, progress):
    """Maximize independent Poisson block log likelihood minus a cost per block."""
    size = len(counts)
    model = Events(ncp_prior=penalty)
    best = np.empty(size + 1)
    best[0] = 0
    previous = np.empty(size + 1, dtype=int)
    for stop in range(1, size + 1):
        if progress:
            progress(stop)
        # Accumulate backwards so short terminal exposures are not lost
        # through subtraction of large, almost equal prefix sums.
        n = np.cumsum(counts[stop - 1 :: -1])[::-1]
        seconds = np.cumsum(exposure[stop - 1 :: -1])[::-1]
        with np.errstate(over="raise", invalid="raise", divide="raise"):
            scores = best[:stop] + model.fitness(n, seconds) - penalty
        start = int(np.argmax(scores))
        best[stop] = scores[start]
        previous[stop] = start
    boundaries = [size]
    while boundaries[-1]:
        boundaries.append(int(previous[boundaries[-1]]))
    return boundaries[::-1]


def calculate(payload, emit=None):
    request = BlockRequest.model_validate(payload["request"])
    curve = payload["curve"]
    source = observations(curve, "poisson")
    limits = _windows(curve, source)
    counts = source["counts"]
    exposure = source["exposure"]
    if sum(map(int, counts)) > 2**53 - 1:
        raise ValueError("Total counts exceed the exact integer range")
    if emit:
        emit("progress", (0.05, "Selecting observed intervals"))
    step = max(1, len(counts) // 50)

    def progress(done):
        if emit and done % step == 0:
            emit(
                "progress", (0.05 + 0.85 * done / len(counts), "Fitting Poisson blocks")
            )

    rows = []
    for a, b in zip(limits[:-1], limits[1:]):
        edges = _partition(
            counts[a:b],
            exposure[a:b],
            request.penalty,
            (lambda i: progress(int(a) + i)) if emit else None,
        )
        rows.extend((a + i, a + j) for i, j in zip(edges, edges[1:]))
    if emit:
        emit("progress", (0.93, "Measuring count rates and intervals"))
    first, stop = np.asarray(rows, dtype=int).T
    photons = np.add.reduceat(counts, first)
    duration = np.add.reduceat(exposure, first)
    bounds = poisson_conf_interval(
        photons, interval="frequentist-confidence", sigma=1.0
    )
    columns = dict(
        first_bin=source["bin_index"][first],
        stop_bin=source["bin_index"][stop - 1] + 1,
        start=source["offset"][first] - source["dt"] / 2,
        stop=source["offset"][stop - 1] + source["dt"] / 2,
        counts=photons,
        exposure=duration,
        rate=photons / duration,
        rate_low=bounds[0] / duration,
        rate_high=bounds[1] / duration,
    )
    if any(not np.isfinite(values).all() for values in columns.values()) or np.any(
        columns["start"] >= columns["stop"]
    ):
        raise ValueError("The block boundaries or rates cannot be represented")
    warnings = list(payload["warnings"])
    if len(counts) != source["n_input"]:
        warnings.append(
            f"Excluded {source['n_input'] - len(counts)} bins outside complete GTIs or without accepted exposure."
        )
    warnings.append(
        "Independent Poisson counts with fixed exposure. The penalty is not a detection probability. "
        "Garwood intervals assume fixed block boundaries and exclude change-point uncertainty."
    )
    return dict(
        lightcurve_name=request.name,
        lightcurve_id=request.expected_result_id,
        penalty=request.penalty,
        origin=source["origin"],
        dt=source["dt"],
        n_input=source["n_input"],
        n_observed=len(counts),
        n_runs=len(limits) - 1,
        n_blocks=len(first),
        warnings=warnings,
        **{key: values.tolist() for key, values in columns.items()},
    )


class BlockService(BaseService):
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
                        session != self.state.session_id
                        or data["lightcurve_id"] != identity
                        or data["lightcurve_name"] != request.name
                        or data["penalty"] != request.penalty
                    ):
                        raise ValueError(
                            "Block measurements do not match the submitted request"
                        )
                    issue = publish_record(
                        self.state,
                        name,
                        data,
                        operation="bayesian_blocks",
                        input_source=dict(
                            kind="lightcurve",
                            name=request.name,
                            result_id=identity,
                            lineage=_public_lineage(parent),
                            mjdref=_decimal(curve.mjdref),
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
                            dt=data["dt"],
                            origin=data["origin"],
                            fitness="poisson",
                            edges="bin boundaries",
                            interval="Garwood",
                            sigma=1.0,
                        ),
                        units=UNITS,
                    )
                    if issue:
                        raise ValueError(issue)
                    stored = stored_result_field(self.state, name)
                return dict(
                    kind="bayesian_blocks",
                    name=name or "",
                    result_id=stored.get("stored_result", {}).get("result_id", ""),
                ), self.create_result(
                    True,
                    data,
                    "Computed Bayesian blocks",
                    warnings=data["warnings"],
                    **stored,
                )

            if not request.background:
                return publish(calculate(payload))[1]
            job = manager.submit_analysis_job(
                target="services.bayesian_blocks:calculate",
                payload=payload,
                display_name="Bayesian blocks",
                publish=publish,
            )
            return self.create_result(
                True, {"job_id": job.id}, "Bayesian blocks submitted"
            )
        except Exception as exc:
            return self.handle_error(exc, "Computing Bayesian blocks")
