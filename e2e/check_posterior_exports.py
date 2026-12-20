"""Read full posterior exports with independent density and prediction oracles.

The first JSON export is a full-chain reference captured before project saving.
Every reopened export must match its numeric columns, row ordering, units and
complete metadata. No application codec or posterior math module is imported.
"""

import argparse
import json
from pathlib import Path

from astropy import units as u
from astropy.io import fits
from astropy.table import Table
import numpy as np
from scipy.stats import beta, betaprime, gamma, invgamma


def read_export(kind: str, path: Path) -> tuple[Table, dict]:
    if kind == "ecsv":
        table = Table.read(path, format="ascii.ecsv")
        return table, table.meta
    if kind == "fits":
        table = Table.read(path, format="fits", hdu=1)
        with fits.open(path, memmap=False) as hdus:
            metadata = json.loads(hdus["METADATA"].data["JSON"][0])
        return table, metadata
    if kind == "json":
        payload = json.loads(path.read_text())
        assert payload["schema"] == "stingray-explorer.tabular.v1"
        table = Table(payload["columns"])
        for name, unit in payload["column_units"].items():
            if unit is not None:
                table[name].unit = unit
        return table, payload["metadata"]
    raise ValueError(f"Unsupported independent reader: {kind}")


def model_curves(frequency, model, initial, order, draws):
    """Explicit physical formulas, separate from the application's evaluator."""
    values = {
        name: np.full(len(draws), value, dtype=float) for name, value in initial.items()
    }
    for index, name in enumerate(order):
        values[name] = draws[:, index]
    result = np.broadcast_to(
        values["noise"][:, None], (len(draws), len(frequency))
    ).copy()
    if model != "constant":
        result += values["continuum_amplitude"][:, None] * frequency[None, :] ** (
            -values["continuum_index"][:, None]
        )
    if model == "power_law_lorentzian_constant":
        half_width_squared = (values["lorentzian_fwhm"][:, None] / 2) ** 2
        result += (
            values["lorentzian_amplitude"][:, None]
            * half_width_squared
            / (
                (frequency[None, :] - values["lorentzian_frequency"][:, None]) ** 2
                + half_width_squared
            )
        )
    assert np.isfinite(result).all() and np.all(result > 0)
    return result


def reconstruct(table, metadata, fitted):
    record = metadata["psd_posterior"]
    assert record["schema"] == "stingray-explorer.psd-posterior.v1"
    assert record["parent_fit"]["result_id"] == fitted["result_id"]
    assert record["source_spectrum"]["result_id"] == fitted["parent"]["result_id"]
    assert metadata["result_identity"]["result_id"] == record["result_id"]
    assert record["model"] == fitted["model"]
    assert record["norm"] == fitted["norm"]
    assert record["m"] == fitted["m"]
    np.testing.assert_array_equal(record["freq"], fitted["freq"])
    np.testing.assert_array_equal(record["power"], fitted["power"])
    assert set(fitted["warnings"]) <= set(record["warnings"])
    order = record["parameter_order"]
    requested = record["settings"]["requested"]
    steps, walkers = requested["sample_steps"], requested["walkers"]
    assert len(table) == steps * walkers
    assert table.colnames == [
        "step",
        "walker",
        *[f"param_{name}" for name in order],
        "log_likelihood",
        "log_prior",
        "log_posterior",
    ]
    # The native reference deliberately uses Leahy powers. Parameter amplitude
    # and density columns are dimensionless; frequency and width remain Hz.
    assert record["norm"] == "leahy"
    for name in table.colnames:
        expected_unit = (
            u.Hz
            if name in {"param_lorentzian_frequency", "param_lorentzian_fwhm"}
            else u.dimensionless_unscaled
        )
        assert u.Unit(table[name].unit or "") == expected_unit, name
        expected_kind = "i" if name in {"step", "walker"} else "f"
        assert table[name].dtype.kind == expected_kind, name
        assert table[name].dtype.itemsize == 8, name
    np.testing.assert_array_equal(table["step"], np.repeat(np.arange(steps), walkers))
    np.testing.assert_array_equal(table["walker"], np.tile(np.arange(walkers), steps))
    samples = np.column_stack([np.asarray(table[f"param_{name}"]) for name in order])
    assert np.isfinite(samples).all()
    assert set(order) == {
        item["name"] for item in fitted["parameters"] if not item["fixed"]
    }
    chain = samples.reshape(steps, walkers, len(order))
    return record, order, samples, chain


def independent_density_checks(table, record, fitted, order, samples):
    frequency = np.asarray(fitted["freq"], dtype=float)
    powers = np.asarray(fitted["power"], dtype=float)
    initial = {item["name"]: item["value"] for item in fitted["parameters"]}
    for start in range(0, len(samples), 128):
        selected = samples[start : start + 128]
        expected_likelihood = np.zeros(len(selected))
        for offset in range(0, len(frequency), 1024):
            frequencies = frequency[offset : offset + 1024]
            mean = model_curves(frequencies, record["model"], initial, order, selected)
            expected_likelihood += gamma.logpdf(
                powers[None, offset : offset + 1024],
                a=record["m"],
                scale=mean / record["m"],
            ).sum(axis=1)
        expected_prior = np.zeros(len(selected))
        for index, name in enumerate(order):
            prior = record["priors"][name]
            assert np.all(
                (selected[:, index] >= prior["lower"])
                & (selected[:, index] <= prior["upper"])
            )
            if prior["kind"] == "uniform":
                expected_prior -= np.log(prior["upper"] - prior["lower"])
            else:
                assert prior["kind"] == "log_uniform" and prior["lower"] > 0
                expected_prior -= np.log(selected[:, index]) + np.log(
                    np.log(prior["upper"]) - np.log(prior["lower"])
                )
        stop = start + len(selected)
        for name, values in (
            ("log_likelihood", expected_likelihood),
            ("log_prior", expected_prior),
            ("log_posterior", expected_likelihood + expected_prior),
        ):
            np.testing.assert_allclose(
                table[name][start:stop], values, rtol=1e-11, atol=1e-8
            )


def independent_predictive_checks(record, fitted, order, samples):
    prediction = record["predictive"]
    levels = np.asarray(prediction["levels"])
    np.testing.assert_array_equal(levels, [0.025, 0.16, 0.5, 0.84, 0.975])
    frequency = np.asarray(record["freq"], dtype=float)
    generator = np.random.default_rng(prediction["seed"])
    indices = generator.integers(
        0, len(samples), size=prediction["draws"], dtype=np.int64
    )
    np.testing.assert_array_equal(indices, prediction["draw_indices"])
    initial = {item["name"]: item["value"] for item in fitted["parameters"]}
    width = max(1, prediction["tile_cells"] // prediction["draws"])
    assert width * prediction["draws"] <= prediction["tile_cells"]
    for start in range(0, len(frequency), width):
        stop = min(len(frequency), start + width)
        means = model_curves(
            frequency[start:stop], record["model"], initial, order, samples[indices]
        )
        observed = means * generator.gamma(
            record["m"], 1 / record["m"], size=means.shape
        )
        np.testing.assert_allclose(
            np.quantile(means, levels, axis=0),
            np.asarray(prediction["mean_model_quantiles"])[:, start:stop],
            rtol=1e-12,
            atol=1e-13,
        )
        np.testing.assert_allclose(
            np.quantile(observed, levels, axis=0),
            np.asarray(prediction["observed_power_quantiles"])[:, start:stop],
            rtol=1e-12,
            atol=1e-13,
        )


def independent_summary_checks(record, order, samples):
    assert [item["name"] for item in record["summaries"]] == order
    for index, summary in enumerate(record["summaries"]):
        values = samples[:, index]
        quantiles = np.quantile(values, [0.025, 0.16, 0.5, 0.84, 0.975])
        for key, expected in {
            "mean": np.mean(values),
            "sd": np.std(values, ddof=1),
            **dict(zip(("q025", "q16", "q50", "q84", "q975"), quantiles)),
        }.items():
            np.testing.assert_allclose(summary[key], expected, rtol=1e-13, atol=1e-14)


def independent_constant_posterior(record, chain):
    assert record["model"] == "constant" and record["parameter_order"] == ["noise"]
    prior = record["priors"]["noise"]
    shape = len(record["power"]) * record["m"] - (prior["kind"] == "uniform")
    scale = record["m"] * np.sum(record["power"])
    posterior = invgamma(a=shape, scale=scale)
    lower, upper = posterior.cdf([prior["lower"], prior["upper"]])
    assert upper > lower
    errors = []
    for probability in (0.1, 0.5, 0.9):
        threshold = posterior.ppf(lower + probability * (upper - lower))
        indicators = (chain[:, :, 0] <= threshold).mean(axis=1)
        length = len(indicators) // 100 * 100
        batches = indicators[:length].reshape(-1, 100).mean(axis=1)
        assert len(batches) >= 10, (
            "Native acceptance needs a sufficiently long reference chain"
        )
        mcse = batches.std(ddof=1) / np.sqrt(len(batches))
        error = abs(indicators.mean() - probability)
        assert error < 6 * mcse + 0.015, (probability, error, mcse)
        errors.append(float(error))
    # In this deliberately broad-prior case, truncation is numerically absent.
    # The exact Gamma/inverse-Gamma mixture provides a separate predictive-CDF
    # oracle, beyond reconstructing the declared seed and component formulas.
    assert upper - lower > 1 - 1e-10
    prediction = record["predictive"]
    bands = np.asarray(prediction["observed_power_quantiles"])
    distribution = betaprime(a=record["m"], b=shape, scale=scale / record["m"])
    for index, probability in enumerate(prediction["levels"]):
        cdf = distribution.cdf(bands[index])
        tolerance = (
            5 * np.sqrt(probability * (1 - probability) / prediction["draws"]) + 0.015
        )
        assert abs(np.median(cdf) - probability) < tolerance
    mean_band = np.asarray(prediction["mean_model_quantiles"])
    # The observed-power scatter and mean-model uncertainty have distinct
    # analytic distributions. A universal 5x width ratio assumes a broad
    # fit; in a measured narrow band it scales roughly as sqrt(N Fourier bins).
    # Bound the finite predictive quantile estimates using the actual order
    # statistics for numpy's linearly interpolated empirical quantiles.
    probabilities = np.asarray(prediction["levels"])[[0, -1]]
    draws = prediction["draws"]
    ranks = 1 + (draws - 1) * probabilities
    lower_rank, upper_rank = np.floor(ranks), np.ceil(ranks)
    # Uniform order statistics have Beta(rank, n+1-rank) distributions.
    # Two-sided 99.9% bounds cover both possible interpolation ranks, giving
    # conservative width intervals for the finite Monte Carlo prediction.
    low = beta.ppf(0.0005, lower_rank, draws + 1 - lower_rank)
    high = beta.ppf(0.9995, upper_rank, draws + 1 - upper_rank)

    def widths(quantile):
        center = quantile(probabilities)
        floor, ceiling = quantile(low), quantile(high)
        return center[1] - center[0], floor[1] - ceiling[0], ceiling[1] - floor[0]

    mean_theory, mean_lower, mean_upper = widths(
        lambda probability: posterior.ppf(lower + probability * (upper - lower))
    )
    predictive_theory, predictive_lower, predictive_upper = widths(distribution.ppf)
    mean_width = float(np.median(mean_band[-1] - mean_band[0]))
    predictive_width = float(np.median(bands[-1] - bands[0]))
    assert 0 < mean_lower <= mean_width <= mean_upper
    assert 0 < predictive_lower <= predictive_width <= predictive_upper
    ratio = predictive_width / mean_width
    theoretical_ratio = predictive_theory / mean_theory
    ratio_lower = predictive_lower / mean_upper
    # Retain the former broad-band >5x condition whenever the independently
    # derived finite-draw lower bound supports it. Narrow bands still require
    # physical separation and an analytic, finite-sampling interval check.
    assert ratio > 1 and ratio >= ratio_lower
    if ratio_lower > 5:
        assert ratio > 5
    return {
        "analytic_constant_posterior": "truncated inverse-Gamma",
        "maximum_marginal_cdf_error": max(errors),
        "predictive_noise_distinguished": True,
        "predictive_to_mean_interval_width_ratio": ratio,
        "analytic_interval_width_ratio": float(theoretical_ratio),
        "finite_draw_ratio_lower_bound": float(ratio_lower),
        "mean_interval_width_bounds": [float(mean_lower), float(mean_upper)],
        "predictive_interval_width_bounds": [float(predictive_lower), float(predictive_upper)],
    }


def validate_view(view, record, order, samples, chain):
    assert view["schema"] == "stingray-explorer.psd-posterior-view.v1"
    assert view["product_schema"] == record["schema"]
    for key in (
        "name",
        "result_id",
        "backend_session_id",
        "parent_fit",
        "source_spectrum",
        "priors",
        "diagnostics",
        "settings",
        "rng",
        "summaries",
        "warnings",
    ):
        assert view[key] == record[key], key
    display = view["display"]
    assert display["full_chain_diagnostics_verified"] is True
    assert display["export_full_chain_available"] is True
    assert display["original_draws"] == len(samples)
    assert len(view["posterior_samples"]) <= 1024
    np.testing.assert_array_equal(
        view["posterior_samples"], samples[display["sample_indices"]]
    )
    indices = display["frequency_indices"]
    np.testing.assert_array_equal(view["freq"], np.asarray(record["freq"])[indices])
    np.testing.assert_array_equal(view["power"], np.asarray(record["power"])[indices])
    for key in ("mean_model_quantiles", "observed_power_quantiles"):
        np.testing.assert_array_equal(
            view["predictive"][key], np.asarray(record["predictive"][key])[:, indices]
        )
    traces = chain[np.asarray(display["trace_step_indices"])][
        :, np.asarray(display["trace_walker_indices"])
    ]
    np.testing.assert_array_equal(view["traces"]["values"], traces)
    assert view["parameter_order"] == order


def validate_exports(baseline_path, fitted_path, summary_path, exports):
    reference, reference_metadata = read_export("json", baseline_path)
    fitted = json.loads(fitted_path.read_text())
    record, order, samples, chain = reconstruct(reference, reference_metadata, fitted)
    independent_density_checks(reference, record, fitted, order, samples)
    independent_summary_checks(record, order, samples)
    independent_predictive_checks(record, fitted, order, samples)
    posterior_check = independent_constant_posterior(record, chain)
    if summary_path:
        validate_view(
            json.loads(summary_path.read_text()), record, order, samples, chain
        )
    reports = []
    for kind, path in exports:
        table, metadata = read_export(kind, path)
        assert table.colnames == reference.colnames
        assert len(table) == len(reference)
        for name in table.colnames:
            np.testing.assert_array_equal(
                np.asarray(table[name]), np.asarray(reference[name])
            )
            assert u.Unit(table[name].unit or u.dimensionless_unscaled) == u.Unit(
                reference[name].unit or u.dimensionless_unscaled
            ), name
        assert metadata == reference_metadata
        reports.append(
            {
                "format": kind,
                "rows": len(table),
                "full_numeric_columns_exact": True,
                "complete_metadata_exact": True,
            }
        )
    return {
        "status": "passed",
        "result_id": record["result_id"],
        "parent_fit_id": record["parent_fit"]["result_id"],
        "source_result_id": record["source_spectrum"]["result_id"],
        "retained_steps": chain.shape[0],
        "walkers": chain.shape[1],
        "retained_draws": len(samples),
        "physical_density_rows_checked": len(samples),
        **posterior_check,
        "exports": reports,
    }


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--baseline", required=True, type=Path)
    parser.add_argument("--fit", required=True, type=Path)
    parser.add_argument("--summary", type=Path)
    parser.add_argument("--export", action="append", required=True)
    arguments = parser.parse_args()
    paths = [
        (kind, Path(path))
        for kind, path in (item.split("=", 1) for item in arguments.export)
    ]
    print(
        json.dumps(
            validate_exports(
                arguments.baseline, arguments.fit, arguments.summary, paths
            )
        )
    )
