"""Descriptive comparison of two identified fits on identical observations."""

import math

import numpy as np
from pydantic import BaseModel, ConfigDict, Field, model_validator

from . import psd_components as builder
from . import psd_groups
from .base_service import BaseService
from .fit_products import validate_psd_fit
from .posterior_service import PosteriorService
from .stored_results import output_name_error, publish_record, stored_result_field


class CompareRequest(BaseModel):
    model_config = ConfigDict(strict=True, extra="forbid")
    fit_names: list[str] = Field(min_length=2, max_length=2)
    expected_fit_ids: list[str] = Field(min_length=2, max_length=2)
    output_name: str | None = None
    background: bool = False

    @model_validator(mode="after")
    def distinct(self):
        for pair in (self.fit_names, self.expected_fit_ids):
            if len(set(pair)) != 2 or not all(
                item.strip() and len(item) <= 256 for item in pair
            ):
                raise ValueError("Choose two distinct saved fits with their identities")
        return self


def likelihood_gain(power, left, right, m):
    """Cancel the common Gamma terms before summing the log density difference."""
    psd_groups.require_unmasked(power, left, right, m)
    y, a, b = (np.asarray(v, dtype=float) for v in (power, left, right))
    with np.errstate(over="ignore", invalid="ignore", divide="ignore"):
        d = (b - a) / a
        gain = np.log(a) - np.log(b) + y / a - y / b
        near = np.abs(d) < 0.125
        x = d[near]
        # d - log(1+d) starts at second order. Direct subtraction erases
        # small changes when the fitted and observed powers nearly coincide.
        series = np.zeros_like(x)
        for k in range(24, 1, -1):
            series = (-1) ** k / k + x * series
        gain[near] = x * ((y[near] - b[near]) / b[near] + x * series)
        weighted = m * gain
    if not np.all(np.isfinite(weighted)):
        raise ValueError("Cannot represent this likelihood difference")
    return math.fsum(weighted)


def _contains(row, lower, upper):
    if row["fixed"]:
        return lower == upper == row["value"]
    return row["lower"] <= lower and upper <= row["upper"]


def _structure(model):
    presets = {
        "constant": ("flat", ()),
        "power_law_constant": ("power", ()),
        "power_law_lorentzian_constant": ("power", ("lorentzian",)),
    }
    return presets.get(model) or builder.MODELS[model]


def nested_extension(first, second):
    """Sufficient conditions for nesting with the same component labels."""
    family, peaks = _structure(first["model"])
    other, extended = _structure(second["model"])
    if (
        len(extended) < len(peaks)
        or first["statistics"]["n_free"] >= second["statistics"]["n_free"]
    ):
        return False
    rows = {r["name"]: r for r in second["parameters"]}
    zeros = [peak + "_amplitude" for peak in extended[len(peaks) :]]
    if family != other:
        if family == "flat" and other != "flat":
            zeros.append("continuum_amplitude")
        elif family == "power" and other == "bend":
            zeros.append("steepening")
        else:
            return False
    for row in first["parameters"]:
        lo, hi = (
            (row["value"], row["value"])
            if row["fixed"]
            else (row["lower"], row["upper"])
        )
        if not _contains(rows[row["name"]], lo, hi):
            return False
    return all(_contains(rows[name], 0, 0) for name in zeros)


def calculate(payload, emit=None):
    if emit:
        emit("progress", (0.1, "Checking both fit records"))
    left, right = (validate_psd_fit(fit) for fit in payload["fits"])
    if (
        left["parent"] != right["parent"]
        or left["norm"] != right["norm"]
        or left["m"] != right["m"]
        or left.get("grouping") != right.get("grouping")
        or left.get("power_evaluation_encoding") != right.get("power_evaluation_encoding")
        or left["settings"]["requested"].get("grouped_parent_id")
        != right["settings"]["requested"].get("grouped_parent_id")
        or not np.array_equal(
            left["input_snapshot"]["frequency_indices"],
            right["input_snapshot"]["frequency_indices"],
        )
        or any(not np.array_equal(left[key], right[key]) for key in ("freq", "power"))
    ):
        raise ValueError("Choose fits on identical bins of the same original spectrum")
    if emit:
        emit("progress", (0.65, "Comparing likelihoods on identical bins"))
    gain = likelihood_gain(
        left["power"],
        left["model_power"],
        right["model_power"],
        psd_groups.effective_averages(left),
    )
    n = len(left["freq"])
    columns = {
        key: [fit["statistics"][key] for fit in (left, right)]
        for key in ("n_free", "log_likelihood", "aic", "bic")
    }
    dk = columns["n_free"][1] - columns["n_free"][0]
    nested = nested_extension(left, right)
    warnings = list(dict.fromkeys([*left["warnings"], *right["warnings"]]))
    warnings.append(
        "Descriptive comparison only. Boundary parameters and unidentified peaks can invalidate regular information-criterion and likelihood-ratio approximations. No detection probability is inferred."
    )
    if nested and gain < -1e-8:
        warnings.append(
            "The nested extension has a lower likelihood. Check convergence, bounds and starting values."
        )
    return dict(
        fit_index=[1, 2],
        **columns,
        delta_log_likelihood=[0.0, gain],
        delta_aic=[0.0, 2 * (dk - gain)],
        delta_bic=[0.0, math.log(n) * dk - 2 * gain],
        nested=nested,
        n_bins=n,
        norm=left["norm"],
        m=left["m"],
        **(
            {
                "grouping": left["grouping"],
                "original_result_id": left["settings"]["requested"][
                    "grouped_parent_id"
                ],
            }
            if "grouping" in left
            else {}
        ),
        min_freq=float(left["freq"][0]),
        max_freq=float(left["freq"][-1]),
        spectrum=left["parent"],
        fits={
            str(i): {
                key: fit[key]
                for key in (
                    "name",
                    "model",
                    "result_id",
                    "backend_session_id",
                    "created_at",
                    "parameters",
                    "parameter_convention",
                )
            } | (
                {"power_evaluation_encoding": fit["power_evaluation_encoding"]}
                if "power_evaluation_encoding" in fit else {}
            )
            for i, fit in enumerate((left, right), 1)
        },
        warnings=warnings,
    )


class CompareService(BaseService):
    def _capture(self, name, identity):
        fit = self.state.copy_psd_fit(name, identity)
        if fit is None:
            raise ValueError("The chosen PSD fit was deleted")
        if "grouping" not in fit:
            PosteriorService(self.state)._validate_fit_source(fit)
            return fit
        validate_psd_fit(fit)
        parent = fit["parent"]
        spectrum = self.state.copy_spectrum_for_analysis(
            parent["name"], parent["result_id"]
        )
        if (
            spectrum is None
            or spectrum.result_identity["backend_session_id"]
            != parent["backend_session_id"]
            or not fit["convergence"]["success"]
        ):
            raise ValueError("Choose a converged fit on the original grouped spectrum")
        self.state._check_fit_bins(spectrum, fit)
        return fit

    def prepare(self, request):
        with self.state._lock:
            issue = output_name_error(self.state, request.output_name)
            if issue:
                raise ValueError(issue)
            fits = [
                self._capture(name, identity)
                for name, identity in zip(request.fit_names, request.expected_fit_ids)
            ]
            return dict(session=self.state.session_id, fits=fits)

    def publish(self, request, payload, data):
        with self.state._lock:
            current = self.prepare(request)
            for original, live in zip(payload["fits"], current["fits"]):
                if (
                    current["session"] != payload["session"]
                    or any(
                        original[key] != live[key]
                        for key in (
                            "model",
                            "parent",
                            "parameters",
                            "statistics",
                            "warnings",
                        )
                    )
                    or any(
                        not np.array_equal(original[key], live[key])
                        for key in ("freq", "power", "model_power")
                    )
                ):
                    raise ValueError("Fit inputs changed during comparison")
            if [
                data["fits"][str(i)]["result_id"] for i in (1, 2)
            ] != request.expected_fit_ids:
                raise ValueError("The comparison does not match the captured fits")
            name = request.output_name
            issue = publish_record(
                self.state,
                name,
                data,
                operation="psd_comparison",
                non_column_fields=("fits", "spectrum", "grouping"),
                input_source=dict(
                    kind="psd_fits", spectrum=data["spectrum"], fits=data["fits"]
                ),
                parameters=dict(
                    reference_index=1,
                    delta="second minus first",
                    likelihood="grouped_gamma"
                    if "grouping" in data
                    else "normalized_gamma",
                    n_bins=data["n_bins"],
                    norm=data["norm"],
                    m=data["m"],
                    min_freq=data["min_freq"],
                    max_freq=data["max_freq"],
                ),
                units={
                    key: ""
                    for key in (
                        "log_likelihood",
                        "aic",
                        "bic",
                        "delta_aic",
                        "delta_bic",
                        "delta_log_likelihood",
                    )
                },
            )
            if issue:
                raise ValueError(issue)
            stored = stored_result_field(self.state, name)
        return dict(
            kind="psd_comparison",
            name=name or "",
            result_id=stored.get("stored_result", {}).get("result_id", ""),
        ), self.create_result(
            True, data, "Compared PSD fits", warnings=data["warnings"], **stored
        )

    def run(self, request, manager=None):
        try:
            payload = self.prepare(request)
            if not request.background:
                return self.publish(request, payload, calculate(payload))[1]
            job = manager.submit_analysis_job(
                target="services.fit_comparison:calculate",
                payload=payload,
                display_name="Compare PSD fits",
                publish=lambda result: self.publish(request, payload, result),
            )
            return self.create_result(True, dict(job_id=job.id), "Comparing PSD fits")
        except Exception as error:
            return self.handle_error(error, "Comparing PSD fits")
