"""Independently read and replay complete PSD assessment exports.

No application codec, optimizer, likelihood or assessment module is imported.
The first JSON export is a pre-save reference. Subsequent files must preserve
every physical trial column and the complete numerical/provenance metadata.
"""

import argparse
from decimal import Decimal, localcontext
import json
from pathlib import Path

from astropy import units as u
from astropy.io import fits
from astropy.table import Table
import numpy as np
from scipy.stats import beta, gamma


NULL_NAMES = ("noise", "continuum_amplitude", "continuum_index")
ALTERNATIVE_NAMES = (
    *NULL_NAMES,
    "lorentzian_amplitude",
    "lorentzian_frequency",
    "lorentzian_fwhm",
)
SCALARS = (
    "null_log_likelihood",
    "alternative_log_likelihood",
    "lrt",
    "highest_outlier",
    "highest_outlier_frequency",
)
PARAMETER_COLUMNS = (
    ("null_parameters", "null_param", NULL_NAMES),
    ("alternative_parameters", "alternative_param", ALTERNATIVE_NAMES),
    ("simulated_parameters", "simulated_param", NULL_NAMES),
)


def read_export(kind, path):
    path = Path(path)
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


def model_curve(frequency, names, parameters):
    """Physical component equations independent of the application's evaluator."""
    values = dict(zip(names, parameters))
    result = np.full(frequency.shape, values["noise"], dtype=float)
    if values["continuum_amplitude"] != 0:
        result += values["continuum_amplitude"] * frequency ** (
            -values["continuum_index"]
        )
    if "lorentzian_amplitude" in values:
        half_width_squared = (values["lorentzian_fwhm"] / 2) ** 2
        result += (
            values["lorentzian_amplitude"]
            * half_width_squared
            / ((frequency - values["lorentzian_frequency"]) ** 2 + half_width_squared)
        )
    assert np.isfinite(result).all() and np.all(result > 0)
    return result


def likelihood_improvement(power, null_mean, alternative_mean, averages):
    """Direct 60-digit Gamma log-density difference, with constants cancelled.

    The production evaluator uses a stable floating-point series. Decimal
    logarithms and reciprocal differences provide a separate cancellation-free
    reference for the nearly identical means at the zero-amplitude boundary.
    """
    with localcontext() as context:
        context.prec = 60
        total = Decimal(0)
        one = Decimal(1)
        for observed, null, alternative in zip(power, null_mean, alternative_mean):
            p, n, a = map(Decimal.from_float, map(float, (observed, null, alternative)))
            total += (n / a).ln() + p * (one / n - one / a)
        result = float(2 * Decimal.from_float(float(averages)) * total)
    assert result >= -1e-7, "An alternative fit fell below its exact nested null"
    return max(0.0, result)


def fitted_values(fitted, names):
    values = {row["name"]: row["value"] for row in fitted["parameters"]}
    return np.asarray([values[name] for name in names], dtype=float)


def assert_parameters(values, rows):
    for column, row in enumerate(rows):
        selected = values[:, column]
        assert np.all(selected >= row["lower"]), row["name"]
        assert np.all(selected <= row["upper"]), row["name"]
        if row["fixed"]:
            np.testing.assert_array_equal(selected, np.full(len(values), row["value"]))


def check_analytic_null_mle(power, values, rows):
    """The zero-continuum scalar-noise Gamma MLE is the bounded sample mean."""
    by_name = {row["name"]: row for row in rows}
    noise = by_name["noise"]
    amplitude = by_name["continuum_amplitude"]
    if amplitude["fixed"] and amplitude["value"] == 0 and not noise["fixed"]:
        expected = float(np.clip(np.mean(power), noise["lower"], noise["upper"]))
        np.testing.assert_allclose(values[0], expected, rtol=1e-6, atol=1e-8)
        return 1
    return 0


def check_tail(summary, observed, statistics, success):
    count = len(success)
    successful = int(np.count_nonzero(success))
    failed = count - successful
    exceedances = int(np.count_nonzero(success & (statistics >= observed)))
    confidence = summary["confidence"]
    assert confidence == 0.95
    alpha = (1 - confidence) / 2
    lower = (
        0.0
        if exceedances == 0
        else beta.ppf(alpha, exceedances, count - exceedances + 1)
    )
    upper_count = exceedances + failed
    upper = (
        1.0
        if upper_count == count
        else beta.ppf(1 - alpha, upper_count + 1, count - upper_count)
    )
    assert summary["observed"] == observed
    assert summary["exceedances"] == exceedances
    assert summary["successful_trials"] == successful
    assert summary["failed_trials"] == failed
    assert summary["total_trials"] == count
    assert summary["estimate"] == (None if failed else exceedances / count)
    assert summary["status"] == ("incomplete" if failed else "complete")
    assert summary["method"] == "clopper_pearson_with_unknown_failures"
    assert summary["resolution"] == 1 / count
    assert summary["zero_exceedances"] == (exceedances == 0)
    np.testing.assert_allclose(
        summary["interval"], [lower, upper], rtol=1e-12, atol=1e-14
    )
    if exceedances == 0:
        assert summary["interval"][1] > 0
    return {
        "exceedances": exceedances,
        "trials": count,
        "failed": failed,
        "interval": list(map(float, (lower, upper))),
    }


def verify_summary(summary, record, table):
    assert summary["schema"] == "stingray-explorer.psd-assessment-view.v1"
    for key in (
        "result_id",
        "name",
        "backend_session_id",
        "created_at",
        "null_fit",
        "alternative_fit",
        "null_posterior",
        "source_spectrum",
        "m",
        "norm",
        "status",
        "tail",
        "settings",
        "warnings",
    ):
        assert summary[key] == record[key], key
    display = summary["display"]
    assert display["export_full_trials_available"] is True
    assert display["full_calibration_verified"] is True
    assert display["original_bins"] == len(record["freq"])
    assert display["original_trials"] == len(table)
    indices = np.asarray(display["frequency_indices"], dtype=int)
    np.testing.assert_array_equal(summary["freq"], np.asarray(record["freq"])[indices])
    np.testing.assert_array_equal(
        summary["power"], np.asarray(record["power"])[indices]
    )
    trials = np.asarray(display["trial_indices"], dtype=int)
    for name in ("index", "posterior_draw_index", "success", *SCALARS):
        np.testing.assert_array_equal(
            summary["trials"][name], np.asarray(table[name])[trials]
        )
    for field, prefix, names in PARAMETER_COLUMNS:
        values = np.column_stack([table[f"{prefix}_{name}"] for name in names])
        np.testing.assert_array_equal(summary["trials"][field], values[trials])
    for name in ("null_fit", "alternative_fit"):
        np.testing.assert_array_equal(
            summary["observed"][name]["model_power"],
            np.asarray(record["observed"][name]["model_power"])[indices],
        )


def verify_numerics(table, metadata, null_fit, alternative_fit, posterior_path=None):
    record = metadata["psd_assessment"]
    assert record["schema"] == "stingray-explorer.psd-assessment.v1"
    assert metadata["result_identity"]["result_id"] == record["result_id"]
    for key, fitted in (("null_fit", null_fit), ("alternative_fit", alternative_fit)):
        assert record[key] == {
            name: fitted[name] for name in ("name", "result_id", "backend_session_id")
        }
        assert record["source_spectrum"] == fitted["parent"]
        assert record["input_snapshot"][key] == fitted
        np.testing.assert_array_equal(record["freq"], fitted["freq"])
        np.testing.assert_array_equal(record["power"], fitted["power"])
        assert record["norm"] == fitted["norm"]
        assert record["m"] == fitted["m"]
        assert set(fitted["warnings"]) <= set(record["warnings"])
    frequency = np.asarray(record["freq"], dtype=float)
    powers = np.asarray(record["power"], dtype=float)
    averages = record["m"]
    assert null_fit["model"] == "power_law_constant"
    assert alternative_fit["model"] == "power_law_lorentzian_constant"
    expected_columns = ["index", "posterior_draw_index", "success", *SCALARS]
    for _, prefix, names in PARAMETER_COLUMNS:
        expected_columns.extend(f"{prefix}_{name}" for name in names)
    assert table.colnames == expected_columns
    count = record["settings"]["requested"]["simulations"]
    assert len(table) == count
    np.testing.assert_array_equal(table["index"], np.arange(count))
    # All current native/frozen references deliberately use Leahy powers.
    assert record["norm"] == "leahy"
    for name in table.colnames:
        frequency_column = name == "highest_outlier_frequency" or name.endswith(
            ("_lorentzian_frequency", "_lorentzian_fwhm")
        )
        expected_unit = u.Hz if frequency_column else u.dimensionless_unscaled
        assert u.Unit(table[name].unit or "") == expected_unit, name
        expected_kind = (
            "b"
            if name == "success"
            else "i"
            if name in {"index", "posterior_draw_index"}
            else "f"
        )
        assert table[name].dtype.kind == expected_kind, name
        if expected_kind != "b":
            assert table[name].dtype.itemsize == 8, name
        assert np.isfinite(np.asarray(table[name])).all(), name
    success = np.asarray(table["success"], dtype=bool)
    matrices = {
        field: np.column_stack(
            [np.asarray(table[f"{prefix}_{name}"]) for name in names]
        )
        for field, prefix, names in PARAMETER_COLUMNS
    }
    snapshot = record["input_snapshot"]["null_posterior"]
    assert snapshot["diagnostics"]["status"] == "adequate"
    assert snapshot["diagnostics"]["reliable"] is True
    assert_parameters(matrices["null_parameters"][success], null_fit["parameters"])
    assert_parameters(
        matrices["alternative_parameters"][success], alternative_fit["parameters"]
    )
    for column, name in enumerate(NULL_NAMES):
        row = next(row for row in null_fit["parameters"] if row["name"] == name)
        values = matrices["simulated_parameters"][:, column]
        if row["fixed"]:
            np.testing.assert_array_equal(values, np.full(count, row["value"]))
        else:
            prior = snapshot["priors"][name]
            assert np.all((values >= prior["lower"]) & (values <= prior["upper"]))
    if posterior_path is not None:
        posterior_table, posterior_meta = read_export("json", posterior_path)
        posterior = posterior_meta["psd_posterior"]
        assert posterior["result_id"] == record["null_posterior"]["result_id"]
        assert posterior["parent_fit"] == record["null_fit"]
        for column, name in enumerate(NULL_NAMES):
            if name in posterior["parameter_order"]:
                expected = np.asarray(posterior_table[f"param_{name}"])[
                    np.asarray(table["posterior_draw_index"], dtype=int)
                ]
            else:
                expected = np.full(
                    count,
                    next(
                        row["value"]
                        for row in posterior["parameters"]
                        if row["name"] == name
                    ),
                )
            np.testing.assert_array_equal(
                matrices["simulated_parameters"][:, column], expected
            )
    random = record["rng"]
    assert random["bit_generator"] == "PCG64"
    assert random["seed"] == record["settings"]["requested"]["seed"]
    children = np.random.SeedSequence(random["seed"]).spawn(2)
    selection_rng = np.random.Generator(np.random.PCG64(children[0]))
    power_rng = np.random.Generator(np.random.PCG64(children[1]))
    assert selection_rng.bit_generator.state == random["selection_initial_state"]
    assert power_rng.bit_generator.state == random["power_initial_state"]
    expected_selection = selection_rng.integers(
        0, int(np.prod(snapshot["chain_shape"][:2])), size=count, dtype=np.int64
    )
    np.testing.assert_array_equal(table["posterior_draw_index"], expected_selection)
    assert selection_rng.bit_generator.state == random["selection_final_state"]
    observed = record["observed"]
    observed_models = {}
    analytic_mle_checks = 0
    for key, names in (
        ("null_fit", NULL_NAMES),
        ("alternative_fit", ALTERNATIVE_NAMES),
    ):
        fitted = observed[key]
        assert fitted["convergence"]["success"] is True
        mean = model_curve(frequency, names, fitted_values(fitted, names))
        observed_models[key] = mean
        np.testing.assert_allclose(fitted["model_power"], mean, rtol=1e-12, atol=1e-12)
        expected = gamma.logpdf(powers, a=averages, scale=mean / averages).sum()
        np.testing.assert_allclose(
            fitted["statistics"]["log_likelihood"], expected, rtol=1e-11, atol=1e-8
        )
        if key == "null_fit":
            analytic_mle_checks += check_analytic_null_mle(
                powers, fitted_values(fitted, names), null_fit["parameters"]
            )
    expected_observed_lrt = likelihood_improvement(
        powers,
        observed_models["null_fit"],
        observed_models["alternative_fit"],
        averages,
    )
    np.testing.assert_allclose(
        observed["lrt"], expected_observed_lrt, rtol=1e-8, atol=1e-8
    )
    ratio = 2 * averages * powers / observed_models["null_fit"]
    peak = int(np.argmax(ratio))
    np.testing.assert_allclose(observed["highest_outlier"], ratio[peak], rtol=1e-12)
    assert observed["highest_outlier_index"] == peak
    assert observed["highest_outlier_frequency"] == frequency[peak]
    failed_indices = []
    assert len(record["fit_diagnostics"]) == count
    for index in range(count):
        diagnostics = record["fit_diagnostics"][index]
        assert diagnostics["index"] == index
        generated = model_curve(
            frequency, NULL_NAMES, matrices["simulated_parameters"][index]
        )
        replicated = power_rng.gamma(
            shape=averages, scale=generated / averages, size=frequency.shape
        )
        assert np.isfinite(replicated).all() and np.all(replicated > 0)
        if not success[index]:
            failed_indices.append(index)
            for name in SCALARS:
                assert table[name][index] == 0, name
            assert not np.any(matrices["null_parameters"][index])
            assert not np.any(matrices["alternative_parameters"][index])
            continue
        assert diagnostics["null"]["success"] is True
        assert diagnostics["alternative"]["success"] is True
        null_mean = model_curve(
            frequency, NULL_NAMES, matrices["null_parameters"][index]
        )
        analytic_mle_checks += check_analytic_null_mle(
            replicated, matrices["null_parameters"][index], null_fit["parameters"]
        )
        alternate_mean = model_curve(
            frequency, ALTERNATIVE_NAMES, matrices["alternative_parameters"][index]
        )
        for field, mean in (
            ("null_log_likelihood", null_mean),
            ("alternative_log_likelihood", alternate_mean),
        ):
            expected = gamma.logpdf(replicated, a=averages, scale=mean / averages).sum()
            np.testing.assert_allclose(
                table[field][index], expected, rtol=1e-11, atol=1e-8
            )
        expected_lrt = likelihood_improvement(
            replicated, null_mean, alternate_mean, averages
        )
        np.testing.assert_allclose(
            table["lrt"][index], expected_lrt, rtol=1e-8, atol=1e-8
        )
        ratios = 2 * averages * replicated / null_mean
        peak = int(np.argmax(ratios))
        np.testing.assert_allclose(
            table["highest_outlier"][index], ratios[peak], rtol=1e-12
        )
        assert table["highest_outlier_frequency"][index] == frequency[peak]
    assert power_rng.bit_generator.state == random["power_final_state"]
    assert sorted(item["index"] for item in record["failures"]) == failed_indices
    for failure in record["failures"]:
        assert isinstance(failure["stage"], str) and failure["stage"].strip()
        assert isinstance(failure["message"], str) and failure["message"].strip()
    tails = {
        name: check_tail(
            record["tail"][name], observed[name], np.asarray(table[name]), success
        )
        for name in ("lrt", "highest_outlier")
    }
    assert record["status"] == ("incomplete" if failed_indices else "complete")
    return record, {
        "trials": count,
        "successful_trials": int(success.sum()),
        "failed_trials": len(failed_indices),
        "gamma_replay_rows_checked": count,
        "physical_density_rows_checked": int(success.sum()),
        "analytic_null_mle_rows_checked": analytic_mle_checks,
        "parent_posterior_draws_checked": count if posterior_path else 0,
        "tail_checks": tails,
    }


def validate_exports(
    baseline_path,
    null_fit_path,
    alternative_fit_path,
    summary_path,
    paths,
    posterior_path=None,
):
    reference, reference_metadata = read_export("json", baseline_path)
    null_fit = json.loads(Path(null_fit_path).read_text())
    alternative_fit = json.loads(Path(alternative_fit_path).read_text())
    record, scientific = verify_numerics(
        reference, reference_metadata, null_fit, alternative_fit, posterior_path
    )
    if summary_path is not None:
        verify_summary(json.loads(Path(summary_path).read_text()), record, reference)
    reports = []
    for kind, path in paths.items() if isinstance(paths, dict) else paths:
        table, metadata = read_export(kind, path)
        assert table.colnames == reference.colnames
        assert len(table) == len(reference)
        for name in table.colnames:
            np.testing.assert_array_equal(table[name], reference[name])
            assert u.Unit(table[name].unit or "") == u.Unit(reference[name].unit or "")
            assert table[name].dtype.kind == reference[name].dtype.kind
            assert table[name].dtype.itemsize == reference[name].dtype.itemsize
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
        "source_result_id": record["source_spectrum"]["result_id"],
        **scientific,
        "exports": reports,
    }


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--baseline", required=True, type=Path)
    parser.add_argument("--null-fit", required=True, type=Path)
    parser.add_argument("--alternative-fit", required=True, type=Path)
    parser.add_argument("--summary", type=Path)
    parser.add_argument("--posterior", type=Path)
    parser.add_argument("--export", action="append", required=True)
    arguments = parser.parse_args()
    paths = [
        (kind, Path(path))
        for kind, path in (value.split("=", 1) for value in arguments.export)
    ]
    print(
        json.dumps(
            validate_exports(
                arguments.baseline,
                arguments.null_fit,
                arguments.alternative_fit,
                arguments.summary,
                paths,
                arguments.posterior,
            )
        )
    )
