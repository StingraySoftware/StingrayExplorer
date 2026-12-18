"""One-sided cospectral peaks for an independent white Poisson noise null."""

import numpy as np
from pydantic import Field, model_validator
from scipy.special import gammaln, logsumexp, xlogy

from .base_service import BaseService
from .cross_products import CrossSource, convert, cross_source
from .spectrum_binning import rebin_history
from .stored_results import output_name_error, publish_record, stored_result_field


class CospectralRequest(CrossSource):
    independent_noise: bool
    alpha: float = Field(default=0.01, gt=0, lt=1)
    background: bool = False

    @model_validator(mode="after")
    def check_noise(self):
        if not self.independent_noise:
            raise ValueError(
                "Confirm independent white Poisson noise in the two channels"
            )
        return self


def log_survival(powers, m, emit=None):
    """Log P(mean of m unit Laplace draws >= power), including negative powers.

    The sum is X-Y for independent Gamma(m,1) variables. For x >= 0,
    integrate the finite Erlang tail P(X >= m*x+Y) against Y's density.
    Each term exp(-m*x) (m*x)^i / i! has coefficient
    sum_{j=0}^{m-1-i} binom(m+j-1,j) / 2^(m+j).
    """
    values = np.asarray(powers, dtype=float)
    if (
        values.ndim != 1
        or not 1 <= values.size <= 65_536
        or not np.isfinite(values).all()
        or not 1 <= m <= 8192
        or int(m) != m
        or m * values.size > 20_000_000
    ):
        raise ValueError(
            "Use 1–65,536 finite powers, at most 8,192 segments and 20 million bin-segment pairs"
        )
    i = np.arange(m, dtype=float)
    terms = gammaln(m + i) - gammaln(m) - gammaln(i + 1) - (m + i) * np.log(2)
    coefficients = np.logaddexp.accumulate(terms)[::-1] - gammaln(i + 1)
    size = max(1, 131_072 // m)
    logs = np.empty_like(values)
    for start in range(0, len(values), size):
        if emit:
            emit(
                "progress",
                (0.1 + 0.8 * start / len(values), "Checking cospectral tails"),
            )
        sample = values[start : start + size]
        x = m * np.abs(sample[:, None])
        positive = logsumexp(xlogy(i, x) + coefficients - x, axis=1)
        logs[start : start + size] = np.where(
            sample < 0, np.log1p(-np.exp(positive)), positive
        )
    logs[values == 0] = -np.log(2)
    if not np.isfinite(logs).all() or np.any(logs > 0):
        raise ValueError("Cospectral probability outside the finite range")
    return logs


def _events(row):
    if row.get("dataset_id"):
        yield row
    for parent in (row.get("lineage") or {}).get("inputs") or []:
        if isinstance(parent, dict):
            yield from _events(parent)


def _disjoint(first, second):
    a, b = [item.get("selection") or {} for item in (first, second)]
    for key in ("pi_range", "energy_range_kev"):
        if a.get(key) and b.get(key):
            if a[key][1] <= b[key][0] or b[key][1] <= a[key][0]:
                return True
    left, right = a.get("detector_ids"), b.get("detector_ids")
    return bool(left and right and set(left).isdisjoint(right))


def check_channels(parent):
    first, second = parent["inputs"]
    for a in _events(first):
        for b in _events(second):
            if a["dataset_id"] == b["dataset_id"] and not _disjoint(a, b):
                raise ValueError(
                    "Select disjoint detector or energy bands to avoid shared photons"
                )


def calculate(payload, emit=None):
    freq, power, count = payload["freq"], payload["power"], payload["m"]
    logs = log_survival(power, count, emit)
    trials = len(freq)
    adjusted = np.minimum(logs + np.log(trials), 0)
    warnings = list(payload["warnings"])
    warnings.append(
        "One-sided positive cospectral peaks under independent white Poisson noise. "
        "Shared photons, dead time, red noise or nonstationary rates invalidate this null. "
        "Bonferroni correction covers the frequency bins in this spectrum only."
    )
    return dict(
        freq=freq.tolist(),
        cospectrum=power.tolist(),
        log10_p_local=(logs / np.log(10)).tolist(),
        log10_p_bonferroni=(adjusted / np.log(10)).tolist(),
        significant=(adjusted <= np.log(payload["alpha"])).tolist(),
        alpha=payload["alpha"],
        n_trials=trials,
        n_segments=count,
        warnings=warnings,
        norm="leahy",
        parent_result_id=payload["id"],
        spectrum_name=payload["name"],
    )


class CospectralService(BaseService):
    def run(self, request, manager=None):
        try:
            session = self.state.session_id
            name = request.output_name
            issue = output_name_error(self.state, name)
            if issue:
                raise ValueError(issue)
            spectrum, parent = cross_source(self.state, request)
            check_channels(parent)
            if (
                rebin_history(spectrum)
                or np.ndim(spectrum.m)
                or int(spectrum.m) != spectrum.m
            ):
                raise ValueError(
                    "Use original Fourier bins without frequency rebinning"
                )
            n = int(spectrum.n)
            if (
                n != spectrum.n
                or len(spectrum.freq) != (n - 1) // 2
                or not np.allclose(
                    spectrum.freq,
                    np.arange(1, len(spectrum.freq) + 1) / (n * spectrum.dt),
                    atol=0,
                    rtol=1e-10,
                )
            ):
                raise ValueError(
                    "The complete positive Fourier grid below Nyquist is required"
                )
            leahy = spectrum if spectrum.norm == "leahy" else convert(spectrum, "leahy")
            payload = dict(
                freq=np.array(leahy.freq, dtype=float),
                power=np.array(leahy.power.real, dtype=float),
                m=int(spectrum.m),
                alpha=request.alpha,
                name=request.name,
                id=request.expected_result_id,
                warnings=parent.get("warnings", []),
            )

            def publish(data):
                with self.state.guard_spectrum_source(
                    request.name, request.expected_result_id
                ):
                    if (
                        session != self.state.session_id
                        or data["parent_result_id"] != request.expected_result_id
                        or data["spectrum_name"] != request.name
                        or data["alpha"] != request.alpha
                    ):
                        raise ValueError("The selected spectrum changed")
                    error = publish_record(
                        self.state,
                        name,
                        data,
                        operation="cospectral_significance",
                        input_source={
                            "kind": "cross_spectrum",
                            "name": request.name,
                            "result_id": request.expected_result_id,
                            "lineage": parent,
                        },
                        parameters={
                            **request.model_dump(exclude={"background"}),
                            "normalization": "leahy",
                            "tail": "upper",
                            "correction": "bonferroni",
                            "n_trials": data["n_trials"],
                        },
                        units={
                            "freq": "Hz",
                            "cospectrum": "",
                            "log10_p_local": "",
                            "log10_p_bonferroni": "",
                        },
                    )
                    if error:
                        raise ValueError(error)
                    stored = stored_result_field(self.state, name)
                return {
                    "kind": "cospectral_significance",
                    "name": name or "",
                    "result_id": stored.get("stored_result", {}).get("result_id", ""),
                }, self.create_result(
                    True,
                    data,
                    "Cospectral probabilities computed",
                    warnings=data["warnings"],
                    **stored,
                )

            if not request.background:
                return publish(calculate(payload))[1]
            job = manager.submit_analysis_job(
                target="services.cospectral_significance:calculate",
                payload=payload,
                display_name="Cospectral significance",
                publish=publish,
            )
            return self.create_result(
                True, {"job_id": job.id}, "Cospectral analysis submitted"
            )
        except Exception as exc:
            return self.handle_error(exc, "Checking cospectral significance")
