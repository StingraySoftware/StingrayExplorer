"""Independent numerical readback for measured grouped native PSD sampling."""

import argparse
import gzip
from hashlib import sha256
import json
from pathlib import Path
import sys
from zipfile import ZipFile

from astropy import units as u
from astropy.modeling.models import Const1D
from astropy.table import Table
import numpy as np
from scipy.stats import gamma
from stingray import AveragedPowerspectrum
from stingray.modeling import PSDLogLikelihood

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "python-backend"))
from tests.mission_rxte import OBSERVATION, reference_events  # noqa: E402
from services.project_archive import ArrayReader, verify  # noqa: E402


def decode(arrays, value):
    if isinstance(value, dict):
        if set(value) == {"$dict"}:
            return {key: decode(arrays, item) for key, item in value["$dict"].items()}
        if "$array_file" in value:
            return arrays(value)
        return {key: decode(arrays, item) for key, item in value.items()}
    if isinstance(value, list):
        return [decode(arrays, item) for item in value]
    return value


def independent_spectrum():
    events = reference_events()
    dt, segment = 1 / 16, 8
    direct = AveragedPowerspectrum.from_events(
        events, dt=dt, segment_size=segment, norm="leahy", silent=True,
    )
    counts = np.diff(np.searchsorted(events.time, events.gti[0, 0] + np.arange(1537) * dt))
    assert counts.sum() == 3311 and direct.m == 12
    fft = np.fft.rfft(counts.reshape(12, 128), axis=1)[:, 1:-1]
    powers = 2 * np.sum(abs(fft)**2, axis=0) / counts.sum()
    frequencies = np.fft.rfftfreq(128, dt)[1:-1]
    np.testing.assert_array_equal(direct.freq, frequencies)
    np.testing.assert_allclose(direct.power, powers, rtol=2e-13, atol=1e-12)
    np.testing.assert_allclose(direct.power_err, powers / np.sqrt(12), rtol=2e-13, atol=1e-12)
    grouped = direct.rebin_log(0.2)
    sizes = np.asarray(grouped.m / direct.m, dtype=int)
    assert sizes.sum() == len(powers)
    starts = np.cumsum(sizes) - sizes
    grouped_frequency = (starts + (sizes + 1) / 2) / segment
    grouped_power = np.array([powers[start:start + size].mean() for start, size in zip(starts, sizes)])
    grouped_error = np.array([
        np.sqrt(np.sum(powers[start:start + size] ** 2 / 12)) / size
        for start, size in zip(starts, sizes)
    ])
    np.testing.assert_array_equal(grouped.freq, grouped_frequency)
    np.testing.assert_allclose(grouped.power, grouped_power, rtol=2e-13, atol=1e-12)
    np.testing.assert_allclose(grouped.power_err, grouped_error, rtol=2e-13, atol=1e-12)
    return direct, grouped, sizes, grouped_power


def check_native_results(directory, direct, grouped, sizes, power):
    report = json.loads((directory / "native-result-checkpoint.json").read_text())
    assert report["status"] == "native-results-captured"
    source = directory / report["source"]["sample"]
    assert sha256(source.read_bytes()).hexdigest() == sha256(OBSERVATION.read_bytes()).hexdigest() == report["source"]["sha256"]
    original, grouped_view, fit, posterior = (report[key] for key in (
        "originalSpectrum", "groupedSpectrum", "fit", "posterior",
    ))
    assert original["inputs"][0]["dataset_id"] == report["source"]["eventId"]
    assert original["n_segments"] == 12
    assert original["norm"] == grouped_view["norm"] == "leahy"
    for observed, reference in ((original, direct), (grouped_view, grouped)):
        np.testing.assert_array_equal(observed["freq"], reference.freq)
        np.testing.assert_allclose(observed["power"], reference.power, rtol=2e-13, atol=1e-12)
        # Quicklook's bounded projection may omit errors. The authoritative
        # archived spectrum is compared unconditionally in check_project.
        if "power_err" in observed:
            np.testing.assert_allclose(observed["power_err"], reference.power_err, rtol=2e-13, atol=1e-12)
    np.testing.assert_array_equal(grouped_view["n_averaged"], 12 * sizes)
    assert fit["parent"]["result_id"] == grouped_view["result_id"]
    assert fit["settings"]["requested"]["grouped_parent_id"] == original["result_id"]
    assert fit["m"] == posterior["m"] == 12
    assert fit["grouping"] == posterior["grouping"]
    assert fit["grouping"]["first_fourier_bin"] == 1
    assert fit["grouping"]["fourier_resolution"] == 1 / 8
    np.testing.assert_array_equal(fit["grouping"]["bin_counts"], sizes)
    assert posterior["parent_fit"]["result_id"] == fit["result_id"]
    assert posterior["source_spectrum"]["result_id"] == grouped_view["result_id"]
    for record in (fit, posterior):
        np.testing.assert_array_equal(record["freq"], grouped.freq)
        np.testing.assert_allclose(record["power"], power, rtol=2e-13, atol=1e-12)
    shapes = 12 * sizes
    mean = np.average(power, weights=sizes)
    np.testing.assert_allclose(fit["model_power"], mean, rtol=2e-13)
    np.testing.assert_allclose(fit["uncertainty"]["covariance"], [[mean**2 / shapes.sum()]], rtol=2e-12)
    np.testing.assert_allclose(fit["statistics"]["log_likelihood"], gamma.logpdf(power, shapes, scale=mean / shapes).sum(), rtol=2e-13, atol=1e-12)
    assert posterior["priors"] == {"noise": {"kind": "log_uniform", "lower": .1, "upper": 10.0}}
    assert posterior["display"]["original_draws"] == 160
    np.testing.assert_array_equal(posterior["display"]["sample_indices"], np.arange(160))
    values = np.asarray(posterior["posterior_samples"])
    assert values.shape == (160, 1)
    quantiles = np.quantile(values[:, 0], [.025, .16, .5, .84, .975])
    summary = posterior["summaries"][0]
    np.testing.assert_allclose([summary[name] for name in ("q025", "q16", "q50", "q84", "q975")], quantiles, rtol=2e-13)
    prediction = posterior["predictive"]
    rng = np.random.default_rng(prediction["seed"])
    indices = rng.integers(0, len(values), size=32, dtype=np.int64)
    centers = np.broadcast_to(values[indices, 0, None], (32, len(shapes)))
    measurement = centers * rng.gamma(shapes, 1 / shapes, size=centers.shape)
    for key, samples in (("mean_model_quantiles", centers), ("observed_power_quantiles", measurement)):
        np.testing.assert_allclose(prediction[key], np.quantile(samples, prediction["levels"], axis=0), rtol=2e-13)
    for name, expected in (("Observed powers", posterior["power"]), ("Observed-power predictive interval", prediction["observed_power_quantiles"][-1])):
        trace = next(item for item in report["rendered"]["traces"] if item["name"] == name)
        np.testing.assert_array_equal(trace["x"], posterior["freq"])
        np.testing.assert_array_equal(trace["y"], expected)
    assert report["rendered"]["x"] == "Frequency (Hz)"
    assert report["rendered"]["y"] == "Power (leahy)"
    print(f"Verified actual native response and rendered plot: {direct.freq.size} powers, {sizes.size} group centers/means/counts, 160 samples and predictive quantiles")


def check_project(filename, ids, direct, grouped, sizes, power):
    with ZipFile(filename) as archive:
        assert archive.testzip() is None
        root = verify(archive)
        arrays = ArrayReader(archive, root)
        state = root["state"]["$dict"]
        spectra = state["spectrum_data"]["$dict"]
        for name, key, reference in (("group_source", "parent", direct), ("grouped_source", "grouped", grouped)):
            item = decode(arrays, spectra[name]["attributes"])
            assert item["result_identity"]["result_id"] == ids[key]
            for field in ("freq", "power", "power_err", "m"):
                np.testing.assert_allclose(item[field], getattr(reference, field), rtol=2e-13, atol=1e-12)
        results = state["analysis_results"]["$dict"]
        fit = decode(arrays, results["grouped_fit"])
        posterior = decode(arrays, results["grouped_posterior"])
        assert fit["result_id"] == ids["fit"] and fit["parent"]["result_id"] == ids["grouped"]
        assert fit["settings"]["requested"]["grouped_parent_id"] == ids["parent"]
        assert posterior["result_id"] == ids["posterior"]
        assert posterior["parent_fit"]["result_id"] == ids["fit"]
        assert posterior["source_spectrum"]["result_id"] == ids["grouped"]
        assert posterior["m"] == fit["m"] == 12
        assert posterior["grouping"] == fit["grouping"]
        assert posterior["grouping"]["first_fourier_bin"] == 1
        assert posterior["grouping"]["fourier_resolution"] == 1 / 8
        np.testing.assert_array_equal(posterior["grouping"]["bin_counts"], sizes)
        for record in (fit, posterior):
            np.testing.assert_array_equal(record["freq"], grouped.freq)
            np.testing.assert_allclose(record["power"], power, rtol=2e-13, atol=1e-12)
        weighted_noise = np.dot(sizes, power) / sizes.sum()
        np.testing.assert_allclose(fit["model_power"], weighted_noise, rtol=1e-12)
        shapes = 12 * sizes
        fit_density = gamma.logpdf(power, shapes, scale=weighted_noise / shapes).sum()
        np.testing.assert_allclose(fit["statistics"]["log_likelihood"], fit_density, rtol=2e-13, atol=1e-12)
        assert posterior["priors"] == {"noise": {"kind": "log_uniform", "lower": 0.1, "upper": 10.0}}
        chain = posterior["chain"]
        assert chain.shape == (40, 4, 1)
        noise = chain[..., 0]
        likelihood = gamma.logpdf(power, shapes, scale=noise[..., None] / shapes).sum(axis=-1)
        prior = -np.log(noise) - np.log(np.log(100))
        for key, expected in (("log_prior", prior), ("log_likelihood", likelihood), ("log_posterior", likelihood + prior)):
            np.testing.assert_allclose(posterior[key], expected, rtol=2e-13, atol=2e-11)
        # Stingray's averaged PSD statistic has twice the centered log-density
        # difference of the normalized Gamma likelihood used in the app.
        upstream = PSDLogLikelihood(grouped.freq, power, Const1D(weighted_noise), m=shapes)
        reference = upstream.evaluate([weighted_noise])
        upstream_difference = np.array([
            (upstream.evaluate([sample]) - reference) / 2 for sample in noise.ravel()
        ])
        np.testing.assert_allclose(
            posterior["log_likelihood"].ravel() - fit_density, upstream_difference,
            rtol=2e-11, atol=2e-10,
        )
        prediction = posterior["predictive"]
        rng = np.random.default_rng(prediction["seed"])
        indices = rng.integers(0, noise.size, size=32, dtype=np.int64)
        np.testing.assert_array_equal(prediction["draw_indices"], indices)
        model = np.broadcast_to(noise.ravel()[indices, None], (32, len(shapes)))
        simulated_measurement = model * rng.gamma(shapes, 1 / shapes, size=model.shape)
        for key, values in (("mean_model_quantiles", model), ("observed_power_quantiles", simulated_measurement)):
            np.testing.assert_allclose(prediction[key], np.quantile(values, prediction["levels"], axis=0), rtol=2e-13)
        fields = decode(arrays, root["workspace"]["$dict"]["fields"])
        assert fields["Modeling/PSD Posterior:priors"]["noise"]["upper"] == "9"
        return posterior


def main(directory, archives_only=False, native_results_only=False):
    direct, grouped, sizes, power = independent_spectrum()
    if (directory / "native-result-checkpoint.json").is_file():
        check_native_results(directory, direct, grouped, sizes, power)
    elif native_results_only:
        raise ValueError("Missing native result checkpoint")
    if native_results_only:
        return
    report_path = "archive-result.json" if archives_only else "result.json"
    report = json.loads((directory / report_path).read_text())
    assert report["status"] == "passed"
    source = directory / report["source"]["sample"]
    assert sha256(source.read_bytes()).hexdigest() == sha256(OBSERVATION.read_bytes()).hexdigest() == report["source"]["sha256"]
    selected = report["source"].get("selectedSample", report["source"]["sample"])
    if selected != report["source"]["sample"]:
        assert sha256((directory / selected).read_bytes()).hexdigest() == report["source"]["decodedSha256"]
        assert (directory / selected).read_bytes() == gzip.decompress(source.read_bytes())
    records = [check_project(directory / filename, report["group"], direct, grouped, sizes, power)
               for filename in ("grouped.srproj", "reopened.srproj")]
    for key in ("chain", "log_prior", "log_likelihood", "log_posterior", "freq", "power"):
        np.testing.assert_array_equal(records[0][key], records[1][key])
    for filename in ("grouped.srproj", "reopened.srproj"):
        assert (directory / filename).stat().st_mode & 0o777 == 0o600
    if archives_only:
        print(f"Verified {direct.freq.size} original powers/errors, {sizes.size} group means/counts, 160 samples and predictive quantiles, two project archives")
        return
    exports = [Table.read(directory / filename, format="ascii.ecsv") for filename in ("reopened-first.ecsv", "reopened-second.ecsv")]
    for table in exports:
        record = table.meta["psd_posterior"]
        assert record["result_id"] == report["group"]["posterior"]
        assert record["parent_fit"]["result_id"] == report["group"]["fit"]
        assert record["source_spectrum"]["result_id"] == report["group"]["grouped"]
        assert record["grouping"] == records[0]["grouping"]
        np.testing.assert_array_equal(record["freq"], records[0]["freq"])
        np.testing.assert_array_equal(record["power"], records[0]["power"])
        assert len(table) == 160
        np.testing.assert_array_equal(table["step"], np.repeat(np.arange(40), 4))
        np.testing.assert_array_equal(table["walker"], np.tile(np.arange(4), 40))
        np.testing.assert_array_equal(table["param_noise"], records[0]["chain"].ravel())
        for key in ("log_prior", "log_likelihood", "log_posterior"):
            np.testing.assert_array_equal(table[key], records[0][key].ravel())
        assert all(u.Unit(table[name].unit or "") == u.dimensionless_unscaled for name in table.colnames)
    assert exports[0].meta == exports[1].meta
    for name in exports[0].colnames:
        assert exports[0][name].dtype == exports[1][name].dtype
        np.testing.assert_array_equal(exports[0][name], exports[1][name])
    for filename in ("reopened-first.ecsv", "reopened-second.ecsv"):
        assert (directory / filename).stat().st_mode & 0o777 == 0o600
    print(f"Verified {direct.freq.size} original powers/errors, {sizes.size} group means/counts, 160 samples and predictive quantiles, two project archives and two ECSV exports")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("directory", type=Path)
    parser.add_argument("--archives-only", action="store_true")
    parser.add_argument("--native-results-only", action="store_true")
    arguments = parser.parse_args()
    main(arguments.directory, arguments.archives_only, arguments.native_results_only)
