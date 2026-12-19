"""RXTE PCA M82 desktop posterior and QPO assessment replay."""

import argparse
import json
from pathlib import Path
import sys
import zipfile

from astropy.modeling.models import Const1D, Lorentz1D
import numpy as np
from scipy.stats import betaprime, gamma, invgamma
import stingray
from stingray.modeling import PSDLogLikelihood, PSDParEst

from services.fit_products import psd_fit_projection
from services.modeling_service import ModelingService
from services.project_archive import ArrayReader, verify
from services.project_service import ProjectService, decode
from services.spectrum_service import SpectrumService
from services.state_manager import StateManager
from tests.mission_rxte import SHA256, load_observation, reference_events
from tests.mission_session import _start_session, grant


def assessment_fits():
    state = StateManager()
    load_observation(state, "events")
    created = SpectrumService(state).create_averaged_power_spectrum(
        "events", dt=0.125, segment_size=8, norm="leahy", output_name="spectrum"
    )
    assert created["success"], created
    source = state.get_spectrum_data("spectrum")
    assert any("resolution" in msg for msg in source.result_identity["warnings"])
    common = {
        "noise": {"value": 2.0, "lower": 0.01, "upper": 100.0, "fixed": False},
        "continuum_amplitude": {
            "value": 0.0,
            "lower": 0.0,
            "upper": 0.0,
            "fixed": True,
        },
        "continuum_index": {
            "value": 1.0,
            "lower": 1.0,
            "upper": 1.0,
            "fixed": True,
        },
    }
    request = {
        "name": "spectrum",
        "expected_result_id": source.result_identity["result_id"],
        "output_name": "null_fit",
        "model": "power_law_constant",
        "parameters": common,
        "min_freq": 0.25,
        "max_freq": 3.0,
        "max_iterations": 1000,
        "starts": 3,
        "background": False,
    }
    fitted = ModelingService(state).fit(request)
    assert fitted["success"], fitted
    alternative = ModelingService(state).fit(
        {
            **request,
            "output_name": "alternative_fit",
            "model": "power_law_lorentzian_constant",
            "parameters": {
                **common,
                "lorentzian_amplitude": {
                    "value": 0.5,
                    "lower": 0.0,
                    "upper": 10.0,
                    "fixed": False,
                },
                "lorentzian_frequency": {
                    "value": 1.5,
                    "lower": 0.5,
                    "upper": 2.75,
                    "fixed": False,
                },
                "lorentzian_fwhm": {
                    "value": 0.5,
                    "lower": 0.25,
                    "upper": 2.0,
                    "fixed": False,
                },
            },
        }
    )
    assert alternative["success"], alternative
    return state


def prepare(path):
    _start_session()
    state = assessment_fits()
    result = ProjectService(state).save(str(path), grant(path, "write"), {})
    assert result["success"], result["message"]


def check_source(raw, source, fit):
    direct = stingray.AveragedPowerspectrum.from_events(
        raw, dt=0.125, segment_size=8.0, norm="leahy", silent=True
    )
    for key in ("freq", "power", "power_err", "gti"):
        np.testing.assert_array_equal(getattr(source, key), getattr(direct, key))
    assert source.m == direct.m == 12
    select = (direct.freq >= 0.25) & (direct.freq <= 3.0)
    freq, power = direct.freq[select], direct.power[select]
    np.testing.assert_array_equal(fit["freq"], freq)
    np.testing.assert_array_equal(fit["power"], power)
    edges = raw.gti[0, 0] + np.arange(769) / 8
    counts = np.diff(np.searchsorted(raw.time, edges)).reshape(12, 64)
    assert counts.sum() == 3311
    amplitudes = counts @ np.exp(-2j * np.pi * np.outer(np.arange(64) / 8, freq))
    leahy = 2 * np.sum(abs(amplitudes) ** 2, axis=0) / counts.sum()
    np.testing.assert_allclose(power, leahy, atol=1e-12, rtol=0)
    np.testing.assert_allclose(
        direct.power_err[select], leahy / np.sqrt(12), atol=1e-12, rtol=0
    )
    return direct, PSDLogLikelihood(
        freq, power, Const1D(bounds={"amplitude": (0.01, 100.0)}), m=12
    )


def check_comparison(table, fits, likelihood):
    np.testing.assert_array_equal(table["fit_index"], [1, 2])
    np.testing.assert_array_equal(table["n_free"], [1, 4])
    k = np.array([1, 4])
    ll = np.array(
        [
            gamma.logpdf(f["power"], 12, scale=np.array(f["model_power"]) / 12).sum()
            for f in fits
        ]
    )
    for key, expected in (
        ("log_likelihood", ll),
        ("aic", 2 * k - 2 * ll),
        ("bic", np.log(23) * k - 2 * ll),
    ):
        np.testing.assert_allclose(table[key], expected, rtol=1e-12, atol=1e-12)
        np.testing.assert_allclose(
            table["delta_" + key], expected - expected[0], rtol=1e-12, atol=1e-12
        )
    model = Const1D() + Lorentz1D()
    params = {p["name"]: p["value"] for p in fits[1]["parameters"]}
    values = [
        params[k]
        for k in (
            "noise",
            "lorentzian_amplitude",
            "lorentzian_frequency",
            "lorentzian_fwhm",
        )
    ]
    alternative = PSDLogLikelihood(likelihood.x, likelihood.y, model, m=12)
    gain = alternative(values) - likelihood([fits[0]["model_power"][0]])
    np.testing.assert_allclose(gain, 2 * (ll[1] - ll[0]), atol=1e-11, rtol=1e-12)
    print("Gamma log likelihoods", ll, "gain", ll[1] - ll[0], "Stingray gain", gain)


def check_distribution(record, chain):
    # With the continuum amplitude fixed at zero, a log-uniform noise
    # prior gives a truncated inverse-Gamma posterior.
    assert record["priors"]["noise"] == {
        "kind": "log_uniform",
        "lower": 0.1,
        "upper": 10.0,
    }
    assert record["parameter_order"] == ["noise"]
    amplitude = next(
        p for p in record["parameters"] if p["name"] == "continuum_amplitude"
    )
    assert amplitude["fixed"] and amplitude["value"] == 0
    m = record["m"]
    shape, scale = len(record["power"]) * m, sum(record["power"]) * m
    noise = invgamma(a=shape, scale=scale)
    lower, upper = noise.cdf([0.1, 10.0])
    assert upper - lower > 1 - 1e-12
    errors = []
    for q in (0.025, 0.16, 0.5, 0.84, 0.975):
        below = chain[..., 0] <= noise.ppf(lower + q * (upper - lower))
        batches = below.reshape(20, -1).mean(axis=1)
        mcse = batches.std(ddof=1) / np.sqrt(len(batches))
        errors.append(abs(below.mean() - q))
        assert errors[-1] < 6 * mcse + 1 / below.size
    prediction = record["predictive"]
    mixture = betaprime(a=m, b=shape, scale=scale / m)
    bands = np.array(prediction["observed_power_quantiles"])
    means = np.array(prediction["mean_model_quantiles"])
    levels = np.array(prediction["levels"])
    residual = abs(np.median(mixture.cdf(bands), axis=1) - levels)
    assert np.all(
        residual < 5 * np.sqrt(levels * (1 - levels) / prediction["draws"]) + 0.015
    )
    width = np.median(bands[-1] - bands[0]) / np.median(means[-1] - means[0])
    theoretical = np.diff(mixture.ppf([0.025, 0.975])) / np.diff(
        noise.ppf([0.025, 0.975])
    )
    assert width > 1
    print(
        "Maximum posterior and predictive CDF errors",
        max(errors),
        max(residual),
        "width ratio measured and analytic",
        width,
        theoretical[0],
    )


def check(project, catalog=None):
    sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "e2e"))
    import check_assessment_exports as calibration
    import check_posterior_exports as sampling

    with zipfile.ZipFile(project) as archive:
        manifest = verify(archive, allocating=True)
        reader = ArrayReader(archive, manifest)
        state = decode(manifest["state"], arrays=reader)
        views = decode(manifest["renderer"], arrays=reader)
    print("Desktop", manifest["stingray_version"], "direct", stingray.__version__)
    raw = reference_events()
    for attr in (
        "time",
        "gti",
        "energy",
        "pi",
        "detector_id",
        "mjdref",
        "timesys",
        "timeref",
        "dt",
    ):
        np.testing.assert_array_equal(
            getattr(state["event_data"]["events"], attr), getattr(raw, attr)
        )
    results = state["analysis_results"]
    fits = [
        psd_fit_projection(results[name]) for name in ("null_fit", "alternative_fit")
    ]
    direct, likelihood = check_source(raw, state["spectrum_data"]["spectrum"], fits[0])
    directory = project.parent
    comparison, _ = calibration.read_export("json", directory / "m82_comparison.json")
    check_comparison(comparison, fits, likelihood)
    for key in comparison.colnames:
        np.testing.assert_array_equal(comparison[key], results["m82_comparison"][key])

    draws = directory / "psd_posterior.json"
    table, metadata = sampling.read_export("json", draws)
    record, order, samples, chain = sampling.reconstruct(table, metadata, fits[0])
    assert chain.shape == (2000, 8, 1)
    posterior = results["psd_posterior"]
    assert record["result_id"] == posterior["result_id"]
    assert record["settings"]["requested"] == posterior["settings"]["requested"]
    assert {
        "walkers": 8,
        "warmup_steps": 200,
        "sample_steps": 2000,
        "predictive_draws": 32,
        "seed": 123,
    }.items() <= record["settings"]["requested"].items()
    np.testing.assert_array_equal(chain, posterior["chain"])
    for key in ("log_likelihood", "log_prior", "log_posterior"):
        np.testing.assert_array_equal(table[key], posterior[key].ravel())
    sampling.independent_density_checks(table, record, fits[0], order, samples)
    sampling.independent_predictive_checks(record, fits[0], order, samples)
    sampling.independent_summary_checks(record, order, samples)
    sampling.validate_view(
        views["PSD Posterior"]["result"], record, order, samples, chain
    )
    check_distribution(record, chain)
    # Compare the same physical means. The independent Gamma check above
    # verifies the absolute normalization and physical prior for every draw.
    direct_ll = np.array([likelihood(row) for row in samples])
    exported_ll = np.array(table["log_likelihood"])
    residual = (direct_ll - direct_ll[0]) / 2 - (exported_ll - exported_ll[0])
    np.testing.assert_allclose(residual, 0, atol=1e-11)
    print("Maximum centered log likelihood error", max(abs(residual)))

    trials, metadata = calibration.read_export(
        "json", directory / "psd_assessment.json"
    )
    report, evidence = calibration.verify_numerics(
        trials, metadata, *fits, posterior_path=draws
    )
    calibration.verify_summary(views["PSD Assessment"]["result"], report, trials)
    assessment = results["psd_assessment"]
    assert report["result_id"] == assessment["result_id"]
    assert report["settings"]["requested"] == assessment["settings"]["requested"]
    assert {
        "simulations": 32,
        "seed": 200,
        "max_iterations": 500,
        "starts": 3,
    }.items() <= report["settings"]["requested"].items()
    for key in ("index", "posterior_draw_index", "success", *calibration.SCALARS):
        np.testing.assert_array_equal(trials[key], assessment["trials"][key])
    for field, prefix, names in calibration.PARAMETER_COLUMNS:
        values = np.column_stack([trials[f"{prefix}_{name}"] for name in names])
        np.testing.assert_array_equal(values, assessment["trials"][field])
    print("Assessment", evidence)
    # Stingray perturbs the initial parameter through NumPy's legacy RNG.
    previous = np.random.get_state()
    try:
        np.random.seed(123)
        ref = PSDParEst(direct, fitmethod="L-BFGS-B", max_post=False).fit(
            likelihood, [2.0]
        )
    finally:
        np.random.set_state(previous)
    observed = report["observed"]
    np.testing.assert_allclose(ref.p_opt[0], np.mean(likelihood.y), rtol=1e-6)
    np.testing.assert_allclose(ref.maxpow * 12, observed["highest_outlier"], rtol=1e-6)
    np.testing.assert_array_equal(ref.maxfreq, observed["highest_outlier_frequency"])
    print("Highest outlier", ref.maxfreq, ref.maxpow, observed["highest_outlier"])
    if catalog:
        snapshot = {
            "sha256": SHA256,
            "assessment": views["PSD Assessment"],
            "comparison": dict(
                delta_log_likelihood=comparison["delta_log_likelihood"].tolist()
            ),
        }
        encoded = json.dumps(
            snapshot, allow_nan=False, ensure_ascii=False, separators=(",", ":")
        )
        assert not any(
            path in encoded for path in ("/Users/", "/Volumes/", "/tmp/", "file://")
        )
        with catalog.open("x") as stream:
            stream.write(encoded + "\n")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("project", type=Path)
    parser.add_argument("--prepare", action="store_true")
    parser.add_argument("--catalog", type=Path)
    args = parser.parse_args()
    if args.prepare:
        prepare(args.project)
    else:
        check(args.project, args.catalog)
