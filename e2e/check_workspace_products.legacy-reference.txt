"""Independently verify the optional source desktop acceptance products."""

import argparse
from hashlib import sha256
from io import BytesIO
import json
import math
from pathlib import Path
from zipfile import ZipFile

from astropy.io import fits
from astropy.table import Table
import numpy as np


def check_history(directory, pairs):
    """Compare the exported inputs, scientific columns and provenance after reopen."""
    assert len(pairs) == 8
    for kind, (first, last) in pairs.items():
        assert first["id"] != last["id"]
        before, after = [
            Table.read(directory / f"{stage}-{kind}.ecsv", format="ascii.ecsv")
            for stage in ("original", "reopened")
        ]
        assert len(before) == len(after) > 0
        assert before.colnames == after.colnames
        identities = [
            tab.meta.get("result_identity", tab.meta) for tab in (before, after)
        ]
        for identity in identities:
            assert identity["result_id"] == first["id"]
            assert identity["backend_session_id"] == first["session"]
            assert identity["settings"]["requested"]["output_name"] == first["name"]
        assert identities[0] == identities[1], kind
        for name in before.colnames:
            a, b = before[name], after[name]
            assert a.dtype == b.dtype and a.unit == b.unit, (kind, name)
            np.testing.assert_array_equal(np.ma.getmaskarray(a), np.ma.getmaskarray(b))
            np.testing.assert_array_equal(a, b, err_msg=f"{kind} / {name}")
        print(f"{kind}: {len(before)} rows, {len(before.colnames)} columns verified")


def check_simulation(directory, projection):
    """Check all full segments inside the two GTIs, excluding the 4 s tail."""
    table = Table.read(
        directory / "reopened-simulated_observation.ecsv", format="ascii.ecsv"
    )
    source = table.meta["simulated_observation"]
    np.testing.assert_array_equal(source["gti"], [[0, 12], [16, 32]])
    lightcurve = source["native_outputs"]["lightcurve"]
    assert projection["lightcurveId"] == lightcurve["result_id"]
    segments = np.stack([table["counts"][i : i + 128] for i in (0, 256, 384)])
    fft = np.fft.rfft(segments, axis=1)[:, 1:-1]
    expected = 2 * np.mean(abs(fft) ** 2, axis=0) / segments.sum(axis=1).mean()
    freq = np.fft.rfftfreq(128, 0.0625)[1:-1]
    for spectrum in (source["psd"]["data"], projection):
        np.testing.assert_array_equal(spectrum["freq"], freq)
        np.testing.assert_allclose(spectrum["power"], expected, rtol=1e-12, atol=1e-12)
    print(f"Simulated light curve: {freq.size} powers verified across two GTIs")


def check_spectra(directory, manifests):
    """Compute independent Leahy powers from the known 128 s synthetic observation."""
    events = fits.getdata(directory / "workspace_observation.evt", extname="EVENTS")
    selected = (events["PI"] >= 200) & (events["PI"] < 600)
    counts, _ = np.histogram(events["TIME"][selected], np.arange(1025) / 8)
    assert counts.sum() == selected.sum()
    for kind, key, bins in (
        ("Power Spectrum", "power", 1024),
        ("Dynamical Power Spectrum", "dyn_ps", 256),
    ):
        # Common mean across segments. Exclude DC and the Nyquist bin.
        segments = counts.reshape(-1, bins)
        freq = np.fft.rfftfreq(bins, 0.125)[1:-1]
        fft = np.fft.rfft(segments, axis=1)[:, 1:-1]
        expected = 2 * np.abs(fft.T) ** 2 / segments.sum(axis=1).mean()
        if key == "power":
            expected = expected[:, 0]
        errors = []
        for manifest in manifests:
            snapshot = manifest["renderer"]["$dict"][kind]["$dict"]
            result = snapshot["result"]["$dict"]
            source = result["inputs"][0]["$dict"]
            assert source["n_events"] == selected.sum()
            assert (
                source["dataset_id"] == manifest["event_ids"]["workspace_observation"]
            )
            assert result["norm"] == "leahy"
            np.testing.assert_array_equal(result["freq"], freq)
            np.testing.assert_allclose(result[key], expected, rtol=1e-12, atol=1e-12)
            errors.append(np.max(np.abs(result[key] - expected)))
        print(
            f"{kind}: {expected.size} powers, maximum absolute error {max(errors):.3g}"
        )


def check_diagnostics(directory, manifests, ids):
    events = fits.getdata(directory / "workspace_observation.evt", extname="EVENTS")
    selected = (events["PI"] >= 200) & (events["PI"] < 600)
    blocks = np.histogram(events["TIME"][selected], np.arange(1025) / 8)[0].reshape(4, 256)
    fft = np.fft.rfft(blocks, axis=1)[:, 1:-1]
    power = 2 * abs(fft)**2 / blocks.sum(axis=1).mean()
    freq = np.arange(1, 128) / 32
    times = np.arange(16, 128, 32)
    peaks = np.argmax(power[:, 79:112], axis=1) + 79
    grouped = [power[i:i+2, j:j+3].mean() for i in [0, 2] for j in range(0, 126, 3)]
    shifted = np.mean([row[k-2:k+3] for row, k in zip(power, peaks)], axis=0)
    # Half of each boundary bin and all 31 interior bins. Convert to fractional density.
    band = power[:, 80:111].sum(axis=1) + 0.5 * (power[:, 79] + power[:, 111])
    variance = band / blocks.sum(axis=1).mean() - 0.0001
    expected = {
        "rebin": {"time": np.repeat([32, 96], 42), "power": grouped, "freq": np.tile(freq[1:126:3], 2)},
        "ridge": {"time": times, "freq": freq[peaks], "power": power[np.arange(4), peaks]},
        "shift_add": {"frequency_offset": np.arange(-2, 3) / 32, "power": shifted},
        "band_rms": {"time": times, "rms": np.sqrt(variance), "variance": variance},
    }
    for manifest in manifests:
        saved = manifest["renderer"]["$dict"]["Dynamical diagnostic"]["$dict"]
        assert saved["resultInputs"]["$dict"]["freq_max"] == 3.5
        assert manifest["workspace"]["$dict"]["fields"]["$dict"]["QuickLook/DynamicalDiagnostics:maximum"] == "3.25"
        for method, columns in expected.items():
            stored = manifest["state"]["$dict"]["analysis_results"]["$dict"]["native_" + method]["$dict"]
            assert stored["provenance"]["$dict"]["result_id"] == ids[method]
            assert stored["parent_result_id"] == ids["parent"]
            for key, values in columns.items():
                np.testing.assert_allclose(stored[key], values, rtol=1e-12, atol=1e-12)
                if method == "band_rms":
                    np.testing.assert_array_equal(saved["result"]["$dict"][key], stored[key])
    print("Verified 84 grouped powers, ridge, shifted average and fractional rms in three archives")


def check_cross_products(directory, archive, manifest, products):
    from scipy.integrate import quad
    from scipy.stats import gamma, laplace

    events = fits.getdata(directory / "workspace_observation.evt", extname="EVENTS")
    for item, bins in zip(products, (1024, 32), strict=True):
        prefix = item["prefix"]
        state = manifest["state"]["$dict"]
        spectrum = state["spectrum_data"]["$dict"][prefix + "_fractional"]["attributes"]["$dict"]
        identity = spectrum["result_identity"]["$dict"]
        assert identity["result_id"] == item["copy"]
        assert identity["provenance"]["$dict"]["parent_result"]["$dict"]["result_id"] == item["source"]
        curves = []
        for lo in (200, 400):
            times = events["TIME"][(events["PI"] >= lo) & (events["PI"] < lo + 200)]
            curves.append(np.histogram(times, np.arange(1025) / 8)[0].reshape(-1, bins))
        x, y = [np.fft.rfft(curve, axis=1)[:, 1:-1] for curve in curves]
        raw = np.mean(x.conj() * y, axis=0)
        counts = np.prod([curve.sum(axis=1).mean() for curve in curves])
        np.testing.assert_allclose(_array(archive, spectrum["power"]), 2 * bins / 8 * raw / counts,
                                   atol=1e-13, rtol=1e-12)
        real = 2 * raw.real / np.sqrt(counts)
        record = state["analysis_results"]["$dict"][prefix + "_probabilities"]["$dict"]
        assert record["parent_result_id"] == item["source"]
        assert record["provenance"]["$dict"]["result_id"] == item["peaks"]
        assert record["alpha"] == 0.01
        if bins == 1024:
            p = laplace.sf(real)
        else:
            distribution = gamma(32)
            p = np.array([quad(lambda y: distribution.pdf(y) * distribution.sf(y + 32 * c),
                               0, 256, points=[32], epsabs=0, epsrel=1e-12)[0] for c in real])
        np.testing.assert_allclose(record["cospectrum"], real, atol=1e-12, rtol=1e-12)
        np.testing.assert_allclose(record["log10_p_local"], np.log10(p), atol=1e-11, rtol=1e-11)
        np.testing.assert_allclose(record["log10_p_bonferroni"], np.log10(np.minimum(1, p*len(p))), atol=1e-11)
        np.testing.assert_array_equal(record["significant"], p*len(p) <= 0.01)
        if "covariance" in item:
            cov = state["analysis_results"]["$dict"][prefix + "_covariance"]["$dict"]
            assert cov["parent_result_id"] == item["source"]
            assert cov["provenance"]["$dict"]["result_id"] == item["covariance"]
            duration = bins / 8
            noise = 2 * curves[1].sum(axis=1).mean() / duration
            ref = 2 * np.mean(abs(y)**2, axis=0) / duration
            valid = ref > noise
            assert cov["reference_noise"] == noise
            np.testing.assert_allclose(cov["reference_power"], ref, rtol=1e-12)
            np.testing.assert_array_equal(cov["defined"], valid)
            expected = 2 * raw[valid] / duration / np.sqrt(duration * (ref[valid] - noise))
            for field, part in (("covariance_real", expected.real), ("covariance_imag", expected.imag)):
                observed = np.asarray(cov[field], float)
                assert np.isnan(observed[~valid]).all()
                np.testing.assert_allclose(observed[valid], part, rtol=1e-11, atol=1e-11)



def check_delay_fit(manifests, receipt, freq, expected):
    """Minimize stacked Cartesian residuals from independently binned photons."""
    from scipy.optimize import least_squares

    def residual(pair):
        amplitude, delay = pair
        angle = 2 * np.pi * freq * delay
        return np.r_[expected.real - amplitude * np.cos(angle),
                     expected.imag - amplitude * np.sin(angle)]

    def seed(delay):
        basis = np.r_[np.cos(2 * np.pi * freq * delay), np.sin(2 * np.pi * freq * delay)]
        a = np.linalg.lstsq(basis[:, None], np.r_[expected.real, expected.imag], rcond=None)[0]
        return max(0, a[0]), delay

    grid = (seed(d) for d in np.linspace(-0.85, 0.85, 2001))
    start = min(grid, key=lambda pair: np.linalg.norm(residual(pair)))
    fit = least_squares(residual, start, bounds=([0, -0.85], [np.inf, 0.85]),
                        jac="3-point", ftol=None, xtol=1e-13, gtol=1e-12)
    assert fit.success
    ratio = fit.fun @ fit.fun / np.vdot(expected, expected).real
    model = expected - (fit.fun[:len(freq)] + 1j * fit.fun[len(freq):])
    for manifest in manifests:
        saved = manifest["state"]["$dict"]["analysis_results"]["$dict"][receipt["name"]]["$dict"]
        provenance = saved["provenance"]["$dict"]
        assert provenance["result_id"] == receipt["id"]
        assert provenance["input_source"]["$dict"]["result_id"] == receipt["source"]
        assert provenance["parameters"]["$dict"]["maximum_delay"] == 0.85
        np.testing.assert_array_equal(saved["freq"], freq)
        np.testing.assert_allclose([saved["amplitude"], saved["delay"]], fit.x, atol=1e-7, rtol=1e-7)
        np.testing.assert_allclose(saved["relative_residual_power"], ratio, atol=1e-12, rtol=1e-12)
        for key, values in (("cross", expected), ("model", model), ("residual", expected-model)):
            actual = np.asarray(saved[key+"_real"]) + 1j * np.asarray(saved[key+"_imag"])
            np.testing.assert_allclose(actual, values, atol=1e-6, rtol=1e-6)
    print(f"Checked {len(freq)} complex bins, delay {fit.x[1]:.9g} s, amplitude {fit.x[0]:.9g}")


def check_cross_spectra(directory, manifests, *, edited_pair=False, curve_pair=None, delays=None):
    """Reconstruct complex cross powers from the two recorded PI selections."""
    events = fits.getdata(directory / "workspace_observation.evt", extname="EVENTS")
    bands = []
    for low, high in ((200, 400), (400, 600)):
        selected = (events["PI"] >= low) & (events["PI"] < high)
        counts, _ = np.histogram(events["TIME"][selected], np.arange(1025) / 8)
        bands.append(counts)
    for kind, bins in (("Cross Spectrum", 1024), ("Averaged Cross Spectrum", 32)):
        subject, reference = (counts.reshape(-1, bins) for counts in bands)
        first, second = (
            np.fft.rfft(values, axis=1)[:, 1:-1] for values in (subject, reference)
        )
        photons = np.sqrt(subject.sum(axis=1).mean() * reference.sum(axis=1).mean())
        expected = 2 * np.mean(np.conj(first) * second, axis=0) / photons
        freq = np.fft.rfftfreq(bins, 0.125)[1:-1]
        if delays:
            check_delay_fit(manifests, delays[int(bins == 32)], freq, expected)
        errors = []
        for manifest in manifests:
            snapshot = manifest["renderer"]["$dict"][kind]["$dict"]
            result = snapshot["result"]["$dict"]
            assert result["norm"] == "leahy"
            if curve_pair:
                names = ["curve_soft", "curve_hard"]
                assert [manifest["lightcurve_ids"][name] for name in names] == curve_pair
                if bins == 32 and "Dynamical cross spectrum" in manifest["renderer"]["$dict"]:
                    saved = manifest["renderer"]["$dict"]["Dynamical cross spectrum"]["$dict"]
                    product = manifest["state"]["$dict"]["analysis_results"]["$dict"]["dynamic_pair"]["$dict"]
                    provenance = product["provenance"]["$dict"]
                    assert provenance["result_id"] == saved["resultIdentity"]["$dict"]["resultId"]
                    assert provenance["input_source"]["$dict"]["result_ids"] == curve_pair
                    assert saved["resultInputs"]["$dict"]["output_name"] == "dynamic_pair"
                    assert saved["resultInputs"]["$dict"]["expected_lightcurve_ids"] == curve_pair
                    expected_cells = 2 * first.conj() * second / photons
                    np.testing.assert_array_equal(product["time"], np.repeat(np.arange(2, 128, 4), 15))
                    np.testing.assert_array_equal(product["freq"], np.tile(freq, 32))
                    cells = np.array(product["power_real"]) + 1j * np.asarray(product["power_imag"])
                    np.testing.assert_allclose(cells, expected_cells.ravel(), rtol=1e-12, atol=1e-12)
                    phase = np.asarray(product["phase"], float)
                    valid = abs(expected_cells.ravel()) > 0
                    np.testing.assert_allclose(np.exp(1j * phase[valid]), np.exp(1j * np.angle(expected_cells.ravel()[valid])),
                                               rtol=1e-12, atol=1e-12)
                    assert np.isnan(phase[~valid]).all()
                labels = [kind] if bins == 1024 else [kind, "Time Lags", "Coherence"]
                for label in labels:
                    saved = manifest["renderer"]["$dict"][label]["$dict"]
                    request = saved["resultInputs"]["$dict"]
                    assert request["lightcurve_names"] == names
                    assert request["expected_lightcurve_ids"] == curve_pair
                    output = saved["result"]["$dict"]
                    if label == kind:
                        sources = output["inputs"]
                    else:
                        pair = output["provenance"]["$dict"]["input_source"]["$dict"]
                        assert pair["kind"] == "lightcurve_pair"
                        assert pair["result_ids"] == curve_pair
                        sources = pair["inputs"]
                    for source, name, identity in zip(sources, names, curve_pair, strict=True):
                        assert source["$dict"]["kind"] == "lightcurve"
                        assert source["$dict"]["name"] == name
                        assert source["$dict"]["result_id"] == identity
                        assert source["$dict"]["dt"] == 0.125
            else:
                observation = manifest["event_ids"]["workspace_observation"]
                request = snapshot["resultInputs"]["$dict"]
                assert request["expected_dataset_ids"] == [observation, observation]
                page = "CrossSpectrum" if bins == 1024 else "AvgCrossSpectrum"
                fields = manifest["workspace"]["$dict"]["fields"]["$dict"]
                assert fields[f"QuickLook/{page}:sourceIds"] == [observation, ""]
                for source, counts in zip(result["inputs"], bands, strict=True):
                    assert source["$dict"]["n_events"] == counts.sum()
                    assert (
                        source["$dict"]["dataset_id"]
                        == manifest["event_ids"]["workspace_observation"]
                    )
            np.testing.assert_array_equal(result["freq"], freq)
            actual = result["power"] * np.exp(1j * np.asarray(result["power_phase"]))
            np.testing.assert_allclose(actual, expected, rtol=1e-12, atol=1e-12)
            if kind == "Averaged Cross Spectrum":
                if edited_pair:
                    names = ["workspace_observation", "batch_a"]
                    pair = [manifest["event_ids"][name] for name in names]
                    assert pair[0] != pair[1]
                    fields = manifest["workspace"]["$dict"]["fields"]["$dict"]
                    for label in ("Time Lags", "Coherence"):
                        page = label.replace(" ", "")
                        assert fields[f"QuickLook/{page}:sourceIds"] == pair
                        saved = manifest["renderer"]["$dict"][label]["$dict"]
                        request = saved["resultInputs"]["$dict"]
                        assert request["expected_dataset_ids"] == pair
                        assert [request[f"event_list_{i}_name"] for i in (1, 2)] == names
                        assert request["selection_1"]["$dict"]["pi_range"] == [200, 400]
                        assert request["selection_2"]["$dict"]["pi_range"] == [400, 600]
                # The last lag calculation in the workflow uses 32 segments.
                lag = manifest["renderer"]["$dict"]["Time Lags"]["$dict"]["result"][
                    "$dict"
                ]
                assert lag["n_segments"] == len(subject)
                np.testing.assert_array_equal(lag["freq"], freq)
                phase = np.angle(np.mean(np.conj(first) * second, axis=0))
                np.testing.assert_allclose(
                    lag["phase_lags"], phase, rtol=1e-12, atol=1e-12
                )
                np.testing.assert_allclose(
                    lag["time_lags"], phase / (2 * np.pi * freq), rtol=1e-12, atol=1e-12
                )
                # In Leahy units the Poisson level is 2 for both bands.
                # This observation has 32 averages, below the 500-average
                # cutoff for the noise correction.
                coherence = manifest["renderer"]["$dict"]["Coherence"]["$dict"][
                    "result"
                ]["$dict"]
                m = len(subject)
                assert coherence["n_segments"] == m
                np.testing.assert_array_equal(coherence["freq"], freq)
                p1 = 2 * np.mean(abs(first) ** 2, axis=0) / subject.sum(axis=1).mean()
                p2 = 2 * np.mean(abs(second) ** 2, axis=0) / reference.sum(axis=1).mean()
                bias = (2 * p1 + 2 * p2 - 4) / m
                raw = np.maximum(abs(expected) ** 2 - bias, 0) / (p1 * p2)
                error = np.maximum(np.sqrt(2 * raw / m) * (1 - raw), 1 / m)
                np.testing.assert_allclose(
                    coherence["coherence"], raw, rtol=1e-12, atol=1e-12
                )
                np.testing.assert_allclose(
                    coherence["coherence_err"], error, rtol=1e-12, atol=1e-12
                )
            errors.append(np.max(np.abs(actual - expected)))
        print(
            f"{kind}: {freq.size} complex powers, maximum absolute error {max(errors):.3g}"
        )


def check_colour_handoffs(directory, manifests, identities):
    """Reconstruct the intensity curve and power bands directly from the photons."""
    events = fits.getdata(directory / "workspace_observation.evt", extname="EVENTS")
    inside = (events["PI"] >= 50) & (events["PI"] < 1000)
    intensity_counts = np.histogram(events["TIME"][inside], np.arange(9) * 16)[0]
    dt = 1 / 16
    counts = np.histogram(events["TIME"], np.arange(2049) * dt)[0].reshape(8, 256)
    freq = np.fft.rfftfreq(256, dt)[1:-1]
    fft = np.fft.rfft(counts, axis=1)[:, 1:-1]
    density = 2 * dt * abs(fft) ** 2 / (256 * counts.mean() ** 2)
    noise = 2 * dt * counts.mean(axis=1) / counts.mean() ** 2
    for manifest in manifests:
        renderer = manifest["renderer"]["$dict"]
        source = manifest["event_ids"]["workspace_observation"]
        assert identities["id"] == source
        diagram = renderer["Colour Diagrams"]["$dict"]["result"]["$dict"]
        assert diagram["source_dataset_id"] == source
        np.testing.assert_array_equal(diagram["intensity"], intensity_counts / 16)
        for label in ("Light Curve", "Power Colors"):
            record = renderer[label]["$dict"]
            assert record["resultInputs"]["$dict"]["expected_dataset_id"] == source
        curve = renderer["Light Curve"]["$dict"]["result"]["$dict"]
        assert curve["result_id"] == identities["curveId"]
        assert curve["inputs"][0]["$dict"]["dataset_id"] == source
        np.testing.assert_array_equal(curve["counts"], intensity_counts)
        power = renderer["Power Colors"]["$dict"]["result"]["$dict"]
        provenance = power["provenance"]["$dict"]
        assert provenance["result_id"] == identities["powerId"]
        assert provenance["input_source"]["$dict"]["dataset_id"] == source
        np.testing.assert_array_equal(power["time"], diagram["time"])
        edges = [0.0625, 0.5, 1, 2, 4]
        for i, label in enumerate("ABCD"):
            widths = np.maximum(0, np.minimum(freq + 1/32, edges[i+1]) - np.maximum(freq - 1/32, edges[i]))
            expected = (density - noise[:, None]) @ widths
            errors = np.sqrt(np.sum((density * widths) ** 2, axis=1))
            for key, values in (("power_colors", expected), ("band_variance_errors", errors)):
                np.testing.assert_allclose(power[key]["$dict"][label], values, rtol=1e-12, atol=1e-14)
    print("Colour handoffs retained the source ID, eight intensity bins, 32 variances and errors")


def check_excess_variance(events, result):
    """Rebuild fractional variability from counts and central Poisson limits."""
    from scipy.special import chdtri, ndtr

    edges = np.linspace(0.5, 10, 6)
    energy = events["PI"] * 0.01
    expected, errors = [], []
    for low, high in zip(edges[:-1], edges[1:]):
        photons = events["TIME"][(energy >= low) & (energy < high)]
        counts = np.histogram(photons, np.arange(2049) / 16)[0]
        lower = np.where(counts > 0, chdtri(2 * counts, ndtr(1)) / 2, 0)
        upper = chdtri(2 * (counts + 1), ndtr(-1)) / 2
        noise = np.mean(((upper - lower) / 2) ** 2)
        excess = counts.var() - noise
        if excess <= 0:
            expected.append(np.nan)
            errors.append(np.nan)
            continue
        expected.append(np.sqrt(excess) / counts.mean())
        errors.append(np.sqrt(noise * (1 + noise / (2 * excess)) / len(counts)) / counts.mean())
    assert result["normalization"] == "fvar"
    np.testing.assert_allclose(result["energy"], (edges[1:] + edges[:-1]) / 2)
    for key, values in (("spectrum", expected), ("spectrum_error", errors)):
        actual = np.asarray(result[key], dtype=float)
        np.testing.assert_allclose(actual, values, rtol=1e-12, atol=1e-12, equal_nan=True)


def check_event_jobs(directory, manifests, identities, correlations_only=False):
    """Check all worker identities, and rebuild correlations and colours from FITS."""
    events = fits.getdata(directory / "workspace_observation.evt", extname="EVENTS")
    time = events["TIME"]
    pi = events["PI"]
    assert len(identities) == (2 if correlations_only else 9)

    def counts(low, high, width):
        selected = (pi >= low) & (pi < high)
        return np.histogram(time[selected], np.arange(0, 128 + width, width))[0]

    for manifest in manifests:
        renderer = manifest["renderer"]["$dict"]
        for page, identity in identities.items():
            snapshot = renderer[page]["$dict"]
            assert snapshot["resultIdentity"]["$dict"]["resultId"] == identity
            if "Spectrum" in page or "Correlation" in page:
                dataset_id = manifest["event_ids"]["workspace_observation"]
                pair = page == "Cross Correlation"
                key = "dataset_ids" if pair else "dataset_id"
                expected_id = [dataset_id, dataset_id] if pair else dataset_id
                assert snapshot["resultInputs"]["$dict"]["expected_" + key] == expected_id
                stored = manifest["state"]["$dict"]["analysis_results"]["$dict"]
                provenance = next(
                    row["$dict"]["provenance"]["$dict"] for row in stored.values()
                    if row["$dict"]["provenance"]["$dict"]["result_id"] == identity
                )
                assert provenance["input_source"]["$dict"][key] == expected_id
        for page, bands in [
            ("Auto Correlation", [(100, 900), (100, 900)]),
            ("Cross Correlation", [(200, 400), (400, 600)]),
        ]:
            result = renderer[page]["$dict"]["result"]["$dict"]
            first, second = (counts(low, high, 1 / 16) for low, high in bands)
            assert result["mode"] == "same" and result["norm"] == "none"
            expected = np.correlate(first - first.mean(), second - second.mean(), "same")
            np.testing.assert_array_equal(result["time_lags"], np.arange(-1024, 1024) / 16)
            np.testing.assert_allclose(result["corr"], expected, rtol=1e-12, atol=1e-10)
        if correlations_only:
            continue
        check_excess_variance(events, renderer["Excess Variance Spectrum"]["$dict"]["result"]["$dict"])
        colours = renderer["Colour Diagrams"]["$dict"]["result"]["$dict"]
        # The synthetic NICER fixture maps each PI channel to 0.01 keV.
        for key, expected in {
            "color1": counts(200, 400, 16) / counts(50, 200, 16),
            "color2": counts(600, 1000, 16) / counts(400, 600, 16),
            "intensity": counts(50, 1000, 16) / 16,
        }.items():
            np.testing.assert_allclose(colours[key], expected, rtol=1e-12, atol=1e-12)
    print(f"{len(identities)} worker identities and 4096 correlations verified")
    if not correlations_only:
        print("Five excess-variance bands and eight colour segments verified")


def check_bispectrum(directory, archive, manifest, identity):
    """Rebuild the unbiased lag grid and uniform-window complex spectrum."""
    events = fits.getdata(directory / "workspace_observation.evt", extname="EVENTS")
    counts = np.histogram(events["TIME"], np.arange(1025) / 8)[0]
    signal = counts - counts.mean()
    lags = np.arange(-5, 6)
    third = np.empty((11, 11))
    for i, a in enumerate(lags):
        for j, b in enumerate(lags):
            valid = np.arange(-min(0, a, b), len(signal) - max(0, a, b))
            third[i, j] = np.mean(signal[valid] * signal[valid + a] * signal[valid + b])
    windowed = third * (np.abs(np.add.outer(lags, lags)) < 5)
    expected = np.fft.fftshift(np.fft.fft2(np.fft.ifftshift(windowed)))
    source = manifest["event_ids"]["workspace_observation"]
    assert source == identity["source"]
    snapshot = manifest["renderer"]["$dict"]["Bispectrum"]["$dict"]
    assert snapshot["resultInputs"]["$dict"]["expected_dataset_id"] == source
    result = snapshot["result"]["$dict"]
    assert result["scale"] == "unbiased" and result["window"] == "uniform"
    stored = manifest["state"]["$dict"]["analysis_results"]["$dict"]["native_bispectrum"]["attributes"]["$dict"]
    provenance = stored["provenance"]["$dict"]
    assert provenance["result_id"] == snapshot["resultIdentity"]["$dict"]["resultId"] == identity["id"]
    assert provenance["input_source"]["$dict"]["dataset_id"] == source
    np.testing.assert_array_equal(result["lags"], lags / 8)
    np.testing.assert_allclose(_array(archive, stored["cum3"]), third, rtol=1e-12, atol=1e-12)
    actual = result["bispec_mag"] * np.exp(1j * np.asarray(result["bispec_phase"]))
    np.testing.assert_allclose(actual, expected, rtol=1e-12, atol=1e-12)
    np.testing.assert_allclose(_array(archive, stored["bispec"]), expected, rtol=1e-12, atol=1e-12)


def renewal_noise(model):
    """Use shifted Erlang waiting times to integrate the expected pair counts."""
    from scipy.special import gammainc
    from scipy.interpolate import interp1d

    dt = model["dt"]
    dead = model["dead_time"]
    rate = model["rate"] + model["background_rate"]
    tau = 1 / rate - dead
    freq = np.asarray(model["freq"])
    size = int(max(max(freq), 10)) * 2
    terms = min(size, model["limit_k"])
    # Integrated renewal function E[(t - arrival_n)_+], in bin units.
    order = np.arange(1, int(terms * dt / dead) + 1)
    elapsed = np.maximum(0, dt * np.arange(terms + 1)[:, None] - order * dead)
    argument = elapsed / tau
    integral = np.sum(elapsed * gammainc(order, argument)
                      - order * tau * gammainc(order + 1, argument), axis=1) / dt
    constant = 2 * (1 + 2 * integral[1] - rate * dt)
    coefficients = 4 * (np.diff(integral, n=2) - rate * dt)
    offsets = np.arange(1, terms)
    grid = np.arange(size // 2) / size
    powers = constant + np.cos(2 * np.pi * grid[:, None] * offsets) @ ((1 - offsets / size) * coefficients)
    diluted = 2 + (powers - 2) * model["rate"] / rate
    return interp1d(grid / dt, diluted, fill_value="extrapolate")(freq)


def check_deadtime_jobs(directory, manifests, identities):
    """Check independent counters and recover the uncorrected Leahy powers."""
    first, second = (
        fits.getdata(directory / f"counter_{i}.evt", extname="EVENTS")["TIME"]
        for i in (1, 2)
    )
    assert not np.array_equal(first, second)
    for events in (first, second):
        assert np.min(np.diff(events)) >= 0.0025
    counts, _ = np.histogram(first, np.arange(128001) / 1000)
    segments = counts.reshape(16, 8000)
    fft = np.fft.rfft(segments, axis=1)[:, 1:-1]
    expected = 2 * np.mean(abs(fft) ** 2, axis=0) / segments.sum(axis=1).mean()
    for manifest in manifests:
        renderer = manifest["renderer"]["$dict"]
        ids = [manifest["event_ids"][name] for name in ("counter_1", "counter_2")]
        assert ids[0] != ids[1]
        stored = manifest["state"]["$dict"]["analysis_results"]["$dict"]
        for page, identity in identities.items():
            snapshot = renderer[page]["$dict"]
            assert snapshot["resultIdentity"]["$dict"]["resultId"] == identity
            pair = page == "FAD Correction"
            name = "queued_fad-correction" if pair else "queued_pds-correction"
            key = "dataset_ids" if pair else "dataset_id"
            source = ids if pair else ids[0]
            assert snapshot["resultInputs"]["$dict"]["expected_" + key] == source
            provenance = stored[name]["$dict"]["provenance"]["$dict"]
            assert provenance["result_id"] == identity
            assert provenance["input_source"]["$dict"][key] == source
        model = renderer["Dead-time PDS Correction"]["$dict"]["result"]["$dict"]
        assert model["n_segments"] == 16
        np.testing.assert_allclose(
            model["power_uncorrected"], expected, rtol=1e-12, atol=1e-12
        )
        if "power_model" in model:
            predicted = renewal_noise(model)
            np.testing.assert_allclose(model["power_model"], predicted, rtol=1e-9, atol=1e-10)
            np.testing.assert_allclose(model["power_corrected"], 2 * expected / predicted, rtol=1e-9, atol=1e-10)
            np.testing.assert_array_equal(stored["queued_pds-correction"]["$dict"]["power_model"], model["power_model"])
        fad = renderer["FAD Correction"]["$dict"]["result"]["$dict"]
        assert fad["n_segments"] == 64
    print(f"Two detector identities and {expected.size} uncorrected powers verified")


def check_dispersion(directory, manifests, result_id):
    events = fits.getdata(directory / "workspace_observation.evt", extname="EVENTS")
    selected = (events["PI"] >= 200) & (events["PI"] < 600)
    counts = np.histogram(events["TIME"][selected], np.arange(2049) / 16)[0]
    freq = np.linspace(4.875, 5.125, 65)
    expected, occupancy = [], []
    for trial in freq:
        phases = np.floor(np.arange(len(counts)) * trial % 16)
        parts = [counts[phases == index] for index in np.unique(phases)]
        sse = sum(np.dot(p-p.mean(), p-p.mean()) for p in parts)
        expected.append(sse / (len(counts) - len(parts)) / counts.var(ddof=1))
        occupancy.append(len(parts))
    assert freq[np.argmin(expected)] == 5
    for manifest in manifests:
        saved = manifest["renderer"]["$dict"]["Phase dispersion minimization"]["$dict"]
        stored = manifest["state"]["$dict"]["analysis_results"]["$dict"]["fold_variance"]["$dict"]
        assert stored["provenance"]["$dict"]["result_id"] == saved["resultIdentity"]["$dict"]["resultId"] == result_id
        for data in (stored, saved["result"]["$dict"]):
            assert data["lightcurve_id"] == manifest["lightcurve_ids"]["workflow_lc"]
            np.testing.assert_array_equal(data["freq"], freq)
            np.testing.assert_array_equal(data["occupied_bins"], occupancy)
            np.testing.assert_allclose(data["theta"], expected, rtol=1e-12)
        assert manifest["workspace"]["$dict"]["fields"]["$dict"]["Pulsar/Dispersion:samples"] == "135"
    print("Verified 65 phase dispersion values and occupancies for 2048 bins in three projects")


def check_pulsar_scan(directory, manifests, ids):
    times = fits.getdata(directory / "pulsar_observation.evt", extname="EVENTS")["TIME"] - 300000000
    frequencies = np.linspace(7.12, 7.13, 5)
    starts = [*range(0, 96, 16), *range(112, 256, 16)]
    def score(x, f, a):
        cycles = f * (x - (a / 599584916) * x**2)
        return sum(2 * abs(np.exp(2j*np.pi*k*cycles).sum())**2 / len(x) for k in (1, 2))
    transient, counts = [], []
    for left in starts:
        take = times[(times >= left) & (times < left + 16)] - left
        counts.append(len(take))
        transient.extend(score(take, f, 0) for f in frequencies)
    acc = np.linspace(6,54,5)
    drift = [score(times - 1e-9, f, a) for a in acc for f in frequencies]
    for manifest in manifests:
        saved = manifest["state"]["$dict"]["analysis_results"]["$dict"]
        source = manifest["event_ids"]["pulsar_observation"]
        for k, (name, expected) in enumerate([("local_pulses",transient), ("pulse_drift",drift)]):
            product = saved[name]["$dict"]
            assert product["provenance"]["$dict"]["result_id"] == ids[k]
            assert product["dataset_id"] == source
            np.testing.assert_allclose(product["statistic"], expected, rtol=2e-10, atol=1e-8)
            assert product["best_index"] == np.argmax(expected)
            if k == 0:
                np.testing.assert_array_equal(product["photons"][::5], counts)
                np.testing.assert_array_equal(np.array(product["windows"],float)-300000000,
                                              [[i,i+16] for i in starts])
        ui = manifest["workspace"]["$dict"]["fields"]["$dict"]
        assert ui["Pulsar/Scan:count"] == "7"
        draft = ui["Pulsar/Folding:draft"]["$dict"]
        assert json.loads(draft["selectedSource"]) == ["pulsar_observation",source]
        assert draft["referenceTime"] == "300000000.000000001"
        i,j = divmod(int(np.argmax(drift)),5)
        assert float(draft["frequency"]) == frequencies[j]
        assert math.isclose(float(draft["fdot"]), -frequencies[j]*acc[i]/299792458, rel_tol=1e-15)
    print("verified 75 transient and 25 acceleration scores, original windows and fold candidate in three archives")


def check_pulse_bands(directory, manifests, result_id):
    from scipy.optimize import brentq
    from scipy.stats import binom

    events = fits.getdata(directory / "pulsar_observation.evt", extname="EVENTS")
    phase = (events["TIME"] - 300000000) * 7.125 % 1
    counts = np.histogram2d(events["PI"], phase, bins=([100, 300, 600, 900], np.arange(17)/16))[0]
    assert counts.sum() == 47792
    # Both observing intervals contain integer cycles. Every bin gets 15 s.
    fractions, bounds = [], []
    for row in counts:
        n = row.sum()
        fractions.append((row.max() - row.min())/(row.max() + row.min()))
        tail = .05 / (2 * counts.size)
        low = brentq(lambda p: binom.sf(row.min()-1, n, p)-tail, 0, 1, xtol=1e-15)
        high = brentq(lambda p: binom.cdf(row.max(), n, p)-tail, 0, 1, xtol=1e-15)
        bounds.append((high-low)/(high+low))
    for manifest in manifests:
        saved = manifest["renderer"]["$dict"]["Pulsed fractions by band"]["$dict"]
        stored = manifest["state"]["$dict"]["analysis_results"]["$dict"]["pi_pulses"]["$dict"]
        assert stored["provenance"]["$dict"]["result_id"] == saved["resultIdentity"]["$dict"]["resultId"] == result_id
        for data in (stored, saved["result"]["$dict"]):
            assert data["dataset_id"] == manifest["event_ids"]["pulsar_observation"]
            np.testing.assert_array_equal(data["profiles"], counts)
            np.testing.assert_allclose(data["exposure"], [15]*16, atol=1e-12, rtol=0)
            np.testing.assert_allclose(data["pulsed_fraction"], fractions, atol=1e-13, rtol=0)
            np.testing.assert_allclose(data["upper_bound"], bounds, atol=1e-11, rtol=0)
        assert manifest["workspace"]["$dict"]["fields"]["$dict"]["Pulsar/Bands:pi"] == "100, 250, 600, 900"
    print("verified 48 energy-channel counts, exposure, fractions and binomial limits across three projects")


def check_arrival_times(directory, manifests, result_id):
    time = fits.getdata(directory / "pulsar_observation.evt", extname="EVENTS")["TIME"] - 300000000
    hist = np.histogram2d(time, time*7.125 % 1, bins=(np.arange(17)*16, np.arange(33)/32))[0]
    def phase(profile):
        return (-np.angle(np.fft.rfft(profile)[1]) / (2*np.pi) + 1/64) % 1
    for manifest in manifests:
        saved = manifest["renderer"]["$dict"]["Pulsar Phaseogram"]["$dict"]["result"]["$dict"]
        assert saved["result_id"] == result_id
        for i, (profile, encoded) in enumerate(zip(hist, saved["arrival_times"], strict=True)):
            row = encoded["$dict"]
            if i == 6:
                assert row == {"status": "no_exposure"} and profile.sum() == 0
                continue
            assert row["status"] == "measured"
            peak = phase(profile)
            gradient = [(phase(profile+step)-phase(profile-step))/.02 for step in np.eye(32)*.01]
            error = np.sqrt(np.dot(profile, np.square(gradient)))
            np.testing.assert_allclose(row["phase"], peak, atol=1e-13, rtol=0)
            np.testing.assert_allclose(row["time_offset"], (round((16*i+8)*7.125-peak)+peak)/7.125, atol=1e-12, rtol=0)
            np.testing.assert_allclose(row["time_error"], error/7.125, rtol=1e-8)
    print("Verified 15 pulse times, finite-difference errors and the 16 second gap in three projects")


def check_null_search(directory, manifests, result_id):
    time = fits.getdata(directory / "pulsar_observation.evt", extname="EVENTS")["TIME"] - 300000000
    refined = "refinement" in manifests[0]["renderer"]["$dict"]["Pulsar Period Search"]["$dict"]["result"]["$dict"]
    adaptive = "selected_harmonics" in manifests[0]["renderer"]["$dict"]["Pulsar Period Search"]["$dict"]["result"]["$dict"]["arrays"]["$dict"]
    frequencies = np.linspace(7.12, 7.13, 9 if refined else 5)
    def adaptive_scores(t, f):
        powers = [2*abs(np.exp(2j*np.pi*f*k*t).sum())**2/len(t) for k in range(1,5)]
        return np.cumsum(powers) - 4*np.arange(4)
    def statistics(t):
        values = []
        for f in frequencies:
            if adaptive:
                values.append(max(adaptive_scores(t, f)))
                continue
            if refined:
                values.append(2*abs(np.exp(2j*np.pi*f*t).sum())**2/len(t))
                continue
            profile = np.bincount(np.floor((t * f % 1) * 32).astype(int), minlength=32)
            values.append(np.sum((profile - profile.mean())**2 / profile.mean()))
        return values
    observed = statistics(time)
    rng = np.random.default_rng(186)
    expected = []
    for _ in range(99):
        exposure = rng.uniform(0, 240, len(time))
        expected.append(max(statistics(exposure + 16 * (exposure >= 96))))
    assert max(expected) < max(observed)
    for manifest in manifests:
        saved = manifest["renderer"]["$dict"]["Pulsar Period Search"]["$dict"]["result"]["$dict"]
        assert saved["result_id"] == result_id
        np.testing.assert_allclose(saved["arrays"]["$dict"]["statistics"], observed, rtol=1e-12, atol=1e-9 if refined or adaptive else 0)
        if adaptive:
            orders = [1+np.argmax(adaptive_scores(time, f)) for f in frequencies]
            np.testing.assert_array_equal(saved["arrays"]["$dict"]["selected_harmonics"], orders)
        if refined:
            from scipy.optimize import minimize_scalar
            def objective(df):
                return -2*abs(np.exp(2j*np.pi*(7.125+df)*time).sum())**2/len(time)
            opt = minimize_scalar(objective, bounds=(-.00125, .00125), method="bounded", options={"xatol":1e-14})
            fit = saved["refinement"]["$dict"]
            assert fit["status"] == "fitted"
            np.testing.assert_allclose(fit["frequency"], opt.x+7.125, rtol=0, atol=1e-10)
            np.testing.assert_allclose(fit["statistic"], -opt.fun, rtol=1e-11)
            assert abs(fit["frequency"]-7.125) < 4*fit["frequency_error"]
            fold = manifest["workspace"]["$dict"]["fields"]["$dict"]["Pulsar/Folding:draft"]["$dict"]
            assert float(fold["frequency"]) == fit["frequency"]
        inference = saved["inference"]["$dict"]
        assert inference["global_p_value"] == .01
        null = inference["calibration"]["$dict"]
        assert null["seed"] == 186 and null["exceedances"] == 0
        np.testing.assert_allclose(null["maxima"], expected, rtol=1e-12, atol=1e-9 if refined or adaptive else 0)
        draft = manifest["workspace"]["$dict"]["fields"]["$dict"]["Pulsar/Search:draft"]["$dict"]
        assert draft["seed"] == "42"
    print(f"Verified {len(frequencies)} frequencies and all 99 simulated maxima for {len(time)} events in three projects")


def check_candidate(directory, manifests, candidate):
    """Independently fold the full photon list at the frequency handed off."""
    time = fits.getdata(directory / "workspace_observation.evt", extname="EVENTS")["TIME"]
    counts, _ = np.histogram(time, np.arange(2049) / 16)
    powers = 2 * abs(np.fft.rfft(counts)[1:-1]) ** 2 / len(time)
    frequencies = np.fft.rfftfreq(2048, 1 / 16)[1:-1]
    assert frequencies[np.argmax(powers)] == 5
    frequency = candidate["frequency"]
    offset = time - float(candidate["epoch"])
    fdot, fddot = candidate.get("fdot", 0), candidate.get("fddot", 0)
    phase = np.remainder(offset * (frequency + offset * (fdot / 2 + offset * fddot / 6)), 1)
    ids = candidate["ids"]
    predicted = None
    if fdot or fddot:
        from scipy.optimize import brentq
        def polynomial(x):
            return frequency*x + fdot*x**2/2 + fddot*x**3/6
        predicted = np.zeros((32, 32))
        for row in range(32):
            start, end = 4*row, 4*(row+1)
            crossings = range(math.floor(polynomial(start)*32)+1, math.ceil(polynomial(end)*32))
            edges = [start, *[brentq(lambda x: polynomial(x)-i/32, start, end, xtol=1e-14)
                               for i in crossings], end]
            mid = (np.array(edges[1:]) + edges[:-1])/2
            np.add.at(predicted[row], np.floor(32*polynomial(mid)).astype(int) % 32, np.diff(edges))
    for manifest in manifests:
        assert manifest["event_ids"]["workspace_observation"] == candidate["eventId"]
        renderer = manifest["renderer"]["$dict"]

        def product(label, kind):
            snapshot = renderer[label]["$dict"]
            assert snapshot["resultIdentity"]["$dict"]["resultId"] == ids[kind]
            return snapshot["result"]["$dict"]

        fit = product("PSD Fitting", "fit")
        assert fit["parent"]["$dict"]["result_id"] == ids["spectrum"]
        np.testing.assert_array_equal(fit["freq"], frequencies)
        np.testing.assert_allclose(fit["power"], powers, rtol=1e-12, atol=1e-12)
        search = product("Pulsar Period Search", "search")["arrays"]["$dict"]
        assert search["frequencies"][50] == 5
        assert search["frequencies"][np.argmax(search["statistics"])] == frequency
        fold = product("Pulsar Phase Folding", "fold")["arrays"]["$dict"]
        matrix = product("Pulsar Phaseogram", "phaseogram")["arrays"]["$dict"]
        expected, _, _ = np.histogram2d(
            time, phase, bins=(matrix["time_edges"], fold["phase_edges"])
        )
        assert expected.sum() == len(time)
        np.testing.assert_array_equal(matrix["counts_matrix"], expected)
        np.testing.assert_array_equal(fold["counts"], expected.sum(axis=0))
        if predicted is not None:
            np.testing.assert_allclose(matrix["exposure_matrix"], predicted, rtol=0, atol=1e-12)
            np.testing.assert_allclose(fold["exposure"], predicted.sum(axis=0), rtol=0, atol=3e-12)
    print(f"Candidate at {frequency} Hz: {len(time)} events and {expected.size} cells verified")


def _array(archive, reference):
    return np.load(BytesIO(archive.read(reference["$array_file"])), allow_pickle=False)


def check_gti_power(directory, manifest, ids):
    events = fits.getdata(directory / "workspace_observation.evt", extname="EVENTS")
    in_band = (events["PI"] >= 200) & (events["PI"] < 600)
    counts = np.histogram(events["TIME"][in_band], np.arange(2049) / 16)[0][:127 * 16]
    n = len(counts)
    index = np.arange(n)
    valid = (index < 37 * 16) | (index >= 50 * 16)
    mean = counts[valid].mean()
    filled = np.where(valid, counts, mean)
    power = 2 * abs(np.fft.rfft(filled)[1:-1]) ** 2 / counts[valid].sum()
    window = 2 * abs(np.fft.rfft(valid * mean / valid.mean())[1:-1]) ** 2 / (n * mean)
    threshold = -2 * math.log(math.erfc(2.5 / math.sqrt(2)) / 2)
    saved = manifest["renderer"]["$dict"]["GTI-corrected periodogram"]["$dict"]
    stored = manifest["state"]["$dict"]["analysis_results"]["$dict"]["window_corrected"]["$dict"]
    provenance = stored["provenance"]["$dict"]
    assert provenance["result_id"] == saved["resultIdentity"]["$dict"]["resultId"] == ids["id"]
    assert provenance["input_source"]["$dict"]["result_id"] == ids["curve"] == manifest["lightcurve_ids"]["gti_joined"]
    assert saved["resultInputs"]["$dict"]["sigma"] == 2.5
    assert manifest["workspace"]["$dict"]["fields"]["$dict"]["QuickLook/PowerSpectrum/gti:sigma"] == "4"
    for record in (stored, saved["result"]["$dict"]):
        assert record["n_observed"] == valid.sum() and record["n_grid"] == n
        np.testing.assert_allclose(record["freq"], np.fft.rfftfreq(n, 1 / 16)[1:-1], rtol=1e-12)
        for key in ("power", "power_err"):
            np.testing.assert_allclose(record[key], power, rtol=1e-12, atol=1e-12)
        np.testing.assert_allclose(record["window_leahy"], window, rtol=1e-12, atol=1e-12)
        np.testing.assert_allclose(record["threshold"], threshold, rtol=1e-12)
        np.testing.assert_array_equal(record["retained"], window <= threshold)


def check_lomb_scargle(directory, manifest, ids):
    from astropy.timeseries import LombScargle

    events = fits.getdata(directory / "workspace_observation.evt", extname="EVENTS")
    keep = (events["PI"] >= 200) & (events["PI"] < 600)
    counts = np.histogram(events["TIME"][keep], np.arange(2049) / 16)[0]
    freq = np.linspace(0.01, 1, 257)
    expected = LombScargle(
        (np.arange(2048) + 0.5) / 16, counts, normalization="standard", fit_mean=True
    ).power(freq, method="chi2")
    saved = manifest["renderer"]["$dict"]["Lomb–Scargle"]["$dict"]
    data = saved["result"]["$dict"]
    stored = manifest["state"]["$dict"]["analysis_results"]["$dict"]["irregular_power"]["$dict"]
    provenance = stored["provenance"]["$dict"]
    assert provenance["result_id"] == saved["resultIdentity"]["$dict"]["resultId"] == ids["id"]
    assert provenance["input_source"]["$dict"]["result_id"] == ids["curve"]
    assert saved["resultInputs"]["$dict"]["expected_lightcurve_id"] == ids["curve"]
    assert saved["resultInputs"]["$dict"]["n_freq"] == 257
    assert manifest["workspace"]["$dict"]["fields"]["$dict"]["QuickLook/LombScargle:nFreq"] == "123"
    for record in (data, stored):
        assert record["n_samples"] == len(counts) and not record["weighted"]
        np.testing.assert_array_equal(record["freq"], freq)
        np.testing.assert_allclose(record["power"], expected, rtol=1e-12, atol=1e-12)
        assert record["peak_frequency"] == freq[np.argmax(expected)]


def check_segments(directory, manifest, ids):
    events = fits.getdata(directory / "workspace_observation.evt", extname="EVENTS")
    selected = (events["PI"] >= 200) & (events["PI"] < 600)
    bins = np.histogram(events["TIME"][selected], np.arange(2049) / 16)[0].reshape(16, 128)
    rates = bins * 16.0
    mean = rates.sum(axis=1) / 128
    variance = ((rates - mean[:, None]) ** 2).sum(axis=1) / 127
    noise = mean * 16
    excess = variance - noise
    stored = manifest["state"]["$dict"]["analysis_results"]["$dict"]["native_variability"]["$dict"]
    saved = manifest["renderer"]["$dict"]["Light curve segment variability"]["$dict"]
    assert stored["provenance"]["$dict"]["result_id"] == saved["resultIdentity"]["$dict"]["resultId"] == ids["id"]
    assert stored["lightcurve_id"] == manifest["lightcurve_ids"]["workflow_lc"] == ids["source"]
    assert saved["resultInputs"]["$dict"]["segment_size"] == 8
    assert manifest["workspace"]["$dict"]["fields"]["$dict"]["QuickLook/LightCurve/segments:length"] == "4"
    for record in (stored, saved["result"]["$dict"]):
        assert record["n_segments"] == 16 and record["samples_per_segment"] == 128
        for key, values in {
            "time": np.arange(4,128,8), "mean_rate": mean, "mean_rate_error": np.sqrt(noise / 128),
            "sample_rms": np.sqrt(variance), "noise_variance": noise, "excess_variance": excess,
        }.items():
            np.testing.assert_allclose(record[key], values, rtol=1e-12, atol=1e-12)
        for key, scale in (("intrinsic_rms", np.ones(16)), ("fractional_variability", mean)):
            for value, actual, divisor in zip(excess, record[key], scale, strict=True):
                if value < 0:
                    assert actual is None
                else:
                    np.testing.assert_allclose(actual, np.sqrt(value) / divisor, rtol=1e-12, atol=1e-12)


def check_calibration(directory, archive, manifest, result):
    events = fits.getdata(directory / "workspace_observation.evt", extname="EVENTS")
    ids = manifest["event_ids"]
    assert ids["workspace_observation"] == result["source"]
    assert ids["rmf_calibrated"] == result["derived"]
    data = manifest["state"]["$dict"]["event_data"]["$dict"]
    curve = data["rmf_calibrated"]["attributes"]["$dict"]
    source = data["workspace_observation"]["attributes"]["$dict"]
    assert source["energy_origin"] == "reader_derived"
    assert curve["energy_origin"] == "rmf"
    np.testing.assert_array_equal(_array(archive, curve["_time"]), events["TIME"])
    np.testing.assert_array_equal(_array(archive, curve["pi"]), events["PI"])
    np.testing.assert_allclose(_array(archive, source["energy"]), events["PI"] / 100)
    np.testing.assert_array_equal(_array(archive, curve["energy"]), (events["PI"] + .5) / 8)
    channels = np.arange(901, dtype="<i8")
    digest = sha256(
        b"stingray-explorer.ebounds.keV.v1\0" + channels.tobytes()
        + (channels / 8).astype("<f8").tobytes() + ((channels + 1) / 8).astype("<f8").tobytes()
    ).hexdigest()
    provenance = curve["rmf_conversion_provenance"]["$dict"]
    assert digest == result["digest"] == provenance["parameters"]["$dict"]["ebounds_sha256"]
    assert provenance["input_source"]["$dict"]["dataset_id"] == result["source"]


def check_weighted(directory, archive, manifest, result_id):
    events = fits.getdata(directory / "workspace_observation.evt", extname="EVENTS")
    keep = (events["PI"] >= 200) & (events["PI"] < 600)
    times, weights = events["TIME"][keep], events["WEIGHT"][keep]
    edges = np.arange(2049) / 16
    expected = np.histogram(times, edges, weights=weights)[0]
    variance = np.histogram(times, edges, weights=weights**2)[0]
    curves = manifest["state"]["$dict"]["lightcurve_data"]["$dict"]
    data = curves["weighted_signal"]["attributes"]["$dict"]
    identity = data["result_identity"]["$dict"]
    assert identity["result_id"] == result_id
    original = curves["workflow_lc"]["attributes"]["$dict"]
    parent = original["result_identity"]["$dict"]["inputs"][0]["$dict"]
    assert identity["inputs"][0]["$dict"]["dataset_id"] == parent["dataset_id"]
    params = identity["parameters"]["$dict"]
    assert params["weight_column"] == "weight"
    assert params["contributing_events"] == len(times)
    assert params["weight_sha256_float64_le"] == sha256(weights.astype("<f8").tobytes()).hexdigest()
    np.testing.assert_array_equal(_array(archive, data["_time"]), edges[:-1] + 1 / 32)
    np.testing.assert_array_equal(_array(archive, data["_counts"]), expected)
    np.testing.assert_allclose(_array(archive, data["_counts_err"]), np.sqrt(variance))
    np.testing.assert_array_equal(_array(archive, original["_counts"]), np.histogram(times, edges)[0])


def check_rxte_correction_inputs(directory, archive, manifest, ids):
    """Count accepted photons from the original mission, independently of bin generation."""
    from stingray.io import lcurve_from_fits

    path = Path(__file__).resolve().parents[1] / "files/data" / RXTE_SAMPLE
    assert sha256(path.read_bytes()).hexdigest() == RXTE_SHA256
    with fits.open(path) as hdus:
        for hdu in hdus:
            assert hdu.verify_checksum() == hdu.verify_datasum() == 1
        raw = hdus["XTE_SE"]
        assert raw.header["TIMEPIXR"] == 0 and raw.header["TIMEDEL"] == 2**-20
        assert raw.header["TIMESYS"] == "TDB" and raw.header["TIMEZERO"] == 0
        stamps = raw.data["TIME"] + 2**-21
        pha = raw.data["PHA"].copy()
        intervals = [h.data[0] for h in hdus if h.name == "GTI"]
        assert len(intervals) == 2
        days = np.ceil(max(g["START"] for g in intervals) * 4096 / 86400) / 4096
        origin = days * 86400
        assert origin + 32 <= min(g["STOP"] for g in intervals)
        epoch = raw.header["MJDREFI"] + raw.header["MJDREFF"] + days
    fractions = np.ones(32)
    fractions[[0, 7, 15]] = [15/16, 13/16, 1/2]
    valid = fractions >= 0.75
    curves = manifest["state"]["$dict"]["lightcurve_data"]["$dict"]
    for name, selected, total in (("raw_signal", pha < 64, 521), ("raw_sky", pha >= 64, 536)):
        measured = np.array([
            np.count_nonzero(selected & (stamps >= origin+i) & (stamps < origin+i+fraction))
            for i, fraction in enumerate(fractions)
        ])
        assert measured.sum() == total
        filename = directory / f"{name}.fits"
        with fits.open(filename) as hdus:
            for hdu in hdus:
                assert hdu.verify_checksum() == hdu.verify_datasum() == 1
            table = hdus["RATE"]
            assert table.header["SRCSHA"] == RXTE_SHA256
            assert table.header["PHACUT"] == ("PHA < 64" if name == "raw_signal" else "PHA >= 64")
            assert table.columns["TIME"].unit == "s"
            assert table.columns["RATE"].unit == table.columns["RATE_ERR"].unit == "count/s"
            np.testing.assert_array_equal(table.data["RATE"], measured)
            np.testing.assert_array_equal(table.data["RATE_ERR"], np.sqrt(measured))
            np.testing.assert_array_equal(table.data["FRACEXP"], fractions)
            # Stingray reads ERROR, not RATE_ERR. Change only that label in
            # memory so its uncertainty path sees the same measurements.
            table.columns.change_name("RATE_ERR", "ERROR")
            stream = BytesIO()
            hdus.writeto(stream, checksum=True)
        stream.seek(0)
        direct = lcurve_from_fits(stream, ratehdu=1, ratecolumn="RATE", gtistring="GTI", fracexp_limit=0.75)
        assert direct["mjdref"] == epoch and direct["dt"] == 1
        curve = curves[name]["attributes"]["$dict"]
        identity = curve["result_identity"]["$dict"]
        assert identity["result_id"] == ids[name] == manifest["lightcurve_ids"][name]
        record = identity["inputs"][0]["$dict"]
        assert record["sha256"] == sha256(filename.read_bytes()).hexdigest()
        assert record["fracexp_limit"] == 0.75 and record["error_column"] == "RATE_ERR"
        assert record["excluded_bins"] == 1 and record["reader"] == "stingray.io.lcurve_from_fits"
        np.testing.assert_array_equal(_array(archive, curve["exposure_accepted"]), valid)
        np.testing.assert_array_equal(_array(archive, curve["input_frac_exp"]), fractions)
        for key, values in (("time", np.arange(32) + 0.5), ("gti", [[0, 32]]),
                            ("counts", np.where(valid, measured / fractions, 0))):
            np.testing.assert_array_equal(direct[key], values)
            np.testing.assert_array_equal(_array(archive, curve["_" + key]), values)
        # Rejected errors are zero placeholders in Explorer. Stingray
        # leaves those slots unscaled. Compare the usable samples only.
        errors = _array(archive, curve["_counts_err"])
        np.testing.assert_array_equal(errors[valid], direct["err"][valid].astype(float))
        np.testing.assert_array_equal(errors, np.where(valid, np.sqrt(measured) / fractions, 0))
    names = ("raw_signal", "raw_sky", "clean", "net", "residual")
    assert len({ids[name] for name in names}) == len(names)
    for name in names:
        obj = curves[name]["attributes"]["$dict"]
        reference = obj["mjdref"]
        if isinstance(reference, dict):
            assert reference["scalar"] is True
            reference = _array(archive, reference).item()
        assert reference == epoch and obj["dt"] == 1 and obj["err_dist"] == "gauss"
        assert (obj["timesys"], obj["timeref"], obj["ephem"]) == ("TDB", "SOLARSYSTEM", "JPL-DE430")
        assert (obj["mission"], obj["instr"]) == ("XTE", "PCA")
        params = obj["result_identity"]["$dict"]["parameters"]["$dict"]
        assert params["output_name"] == name
        if name == "clean":
            assert params["min_exposure"] == 0.8
        if name == "net":
            assert params["background_scale"] == 0.25 and params["second_result_id"] == ids["raw_sky"]
        if name == "residual":
            assert params["smoothing"] == 250 and params["asymmetry"] == 0.04


def check_corrections(directory, archive, manifest, ids, *, require_rxte=False):
    rxte = fits.getheader(directory / "raw_signal.fits", "RATE").get("SRCSHA") is not None
    if require_rxte or rxte:
        check_rxte_correction_inputs(directory, archive, manifest, ids)
    source, sky = [
        fits.getdata(directory / f"{name}.fits", extname="RATE")
        for name in ("raw_signal", "raw_sky")
    ]
    keep = source["FRACEXP"] >= 0.8
    assert np.count_nonzero(keep) == 31

    def scaled(table, key):
        return table[key][keep] / table["FRACEXP"][keep]

    counts, error = scaled(source, "RATE"), scaled(source, "RATE_ERR")
    background, sky_error = scaled(sky, "RATE") / 4, scaled(sky, "RATE_ERR") / 4
    net = counts - background
    combined = np.hypot(error, sky_error)
    fitted = []
    for values in (net[:15], net[15:]):
        second = np.diff(np.eye(len(values)), n=2, axis=0)
        weights = np.ones(len(values))
        for _ in range(6):
            baseline = np.linalg.solve(
                np.diag(weights) + 250 * (second.T @ second), weights * values
            )
            weights = np.where(values > baseline, 0.04, np.where(values < baseline, 0.96, 0))
        fitted.append(baseline)
    baseline = np.concatenate(fitted)
    if require_rxte or rxte:
        from stingray.utils import baseline_als

        times = source["TIME"][keep]
        native = np.concatenate([
            baseline_als(times[run], net[run], lam=250, p=0.04, niter=6,
                         return_baseline=True, offset_correction=False)[1]
            for run in (slice(0, 15), slice(15, None))
        ])
        np.testing.assert_allclose(native, baseline, atol=1e-9, rtol=1e-10)
        residual = manifest["state"]["$dict"]["lightcurve_data"]["$dict"]["residual"]["attributes"]["$dict"]
        stored = _array(archive, residual["baseline_counts"])
        np.testing.assert_allclose(stored, native, atol=1e-9, rtol=1e-10)
        print("Maximum baseline differences (counts)", np.max(abs(stored-native)), np.max(abs(stored-baseline)))
    for name, parents, data, uncertainty in (
        ("clean", ["raw_signal"], counts, error),
        ("net", ["clean", "raw_sky"], net, combined),
        ("residual", ["net"], net - baseline, combined),
    ):
        curve = manifest["state"]["$dict"]["lightcurve_data"]["$dict"][name]["attributes"]["$dict"]
        identity = curve["result_identity"]["$dict"]
        assert identity["result_id"] == manifest["lightcurve_ids"][name] == ids[name]
        assert [item["$dict"]["result_id"] for item in identity["inputs"]] == [ids[p] for p in parents]
        expected = {
            "_time": source["TIME"][keep], "_gti": [[0, 15], [16, 32]],
            "_counts": data, "_counts_err": uncertainty,
            "input_frac_exp": source["FRACEXP"][keep],
        }
        if name != "clean":
            expected.update(background_estimate=background, background_error=sky_error)
        if name == "residual":
            expected.update(baseline_counts=baseline)
            assert identity["parameters"]["$dict"]["iterations"] == 6
        for key, wanted in expected.items():
            np.testing.assert_allclose(_array(archive, curve[key]), wanted, atol=1e-9, rtol=1e-10)
    saved = manifest["renderer"]["$dict"]["Light curve transformation"]["$dict"]
    assert saved["resultInputs"]["$dict"]["iterations"] == 6
    assert manifest["workspace"]["$dict"]["fields"]["$dict"]["QuickLook/LightCurve/transform:iterations"] == "8"


def check_rxte_segments(directory, manifest):
    """Compare the source preview and signed sample variances on either side of the gap."""
    from stingray import Lightcurve
    from stingray.utils import excess_variance

    renderer = manifest["renderer"]["$dict"]
    data = manifest["state"]["$dict"]["analysis_results"]["$dict"]["rxte_runs"]["$dict"]
    saved = renderer["Light curve segment variability"]["$dict"]
    receipt = data["provenance"]["$dict"]
    assert receipt["result_id"] == saved["resultIdentity"]["$dict"]["resultId"]
    assert receipt["parameters"]["$dict"]["variance_ddof"] == 1
    assert data["metadata"]["$dict"]["units"]["$dict"] == {
        "start": "s", "stop": "s", "time": "s", "mean_rate": "ct / s",
        "mean_rate_error": "ct / s", "sample_rms": "ct / s", "intrinsic_rms": "ct / s",
        "noise_variance": "ct2 / s2", "excess_variance": "ct2 / s2",
        "fractional_variability": "",
    }
    source = fits.getdata(directory / "raw_signal.fits", extname="RATE")
    accepted = source["FRACEXP"] >= 0.75
    rates = source["RATE"] / source["FRACEXP"]
    errors = source["RATE_ERR"] / source["FRACEXP"]
    curve = renderer["Light Curve"]["$dict"]["result"]["$dict"]
    assert curve["name"] == "raw_signal" and curve["n_accepted"] == 31
    np.testing.assert_array_equal(curve["plot_exposure_accepted"], accepted)
    np.testing.assert_array_equal(curve["counts"], np.where(accepted, rates, 0))
    assert curve["count_rate_mean"] == math.fsum(rates[accepted]) / 31

    starts = np.array([0, 16, 24])
    samples = starts[:, None] + np.arange(8)
    mean = np.array([math.fsum(row) / 8 for row in rates[samples]])
    noise = np.array([math.fsum(x*x for x in row) / 8 for row in errors[samples]])
    sums = np.array([math.fsum((x-m)**2 for x in row) for row, m in zip(rates[samples], mean)])
    variance = sums / 7
    excess = variance - noise
    population = []
    for group in samples:
        lc = Lightcurve(
            # The older Numba time-order check requires native byte order.
            source["TIME"][group].astype(float), rates[group], err=errors[group], err_dist="gauss",
            gti=[[group[0], group[-1]+1]], dt=1, mjdref=55183.994348917826,
        )
        with np.errstate(invalid="ignore"):
            population.append(excess_variance(lc, normalization="none")[0])
    # Stingray uses divisor N for count variance. The desktop segment
    # estimator uses N-1 for the *signal only*, with identical noise.
    np.testing.assert_allclose(population, sums / 8 - noise, rtol=1e-13, atol=1e-13)
    np.testing.assert_allclose(np.asarray(population) + sums / 56, excess, rtol=1e-13, atol=1e-13)
    for result in (data, saved["result"]["$dict"]):
        assert result["lightcurve_id"] == manifest["lightcurve_ids"]["raw_signal"]
        assert result["error_model"] == "gauss" and result["excluded_bins"] == 1
        assert result["discarded_tail_bins"] == 7 and result["n_segments"] == 3
        assert result["samples_per_segment"] == result["segment_size"] == 8
        for key, values in (("start", starts), ("stop", starts+8), ("time", starts+4)):
            np.testing.assert_array_equal(result[key], values)
        for key, values in (
            ("mean_rate", mean), ("mean_rate_error", np.sqrt(noise / 8)),
            ("sample_rms", np.sqrt(variance)), ("noise_variance", noise),
            ("excess_variance", excess), ("intrinsic_rms", np.sqrt(excess[:2])),
            ("fractional_variability", np.sqrt(excess[:2]) / mean[:2]),
        ):
            assert len(result[key]) == 3
            np.testing.assert_allclose(result[key][:len(values)], values, rtol=1e-13, atol=1e-13)
        assert excess[2] < 0 and result["intrinsic_rms"][2] is result["fractional_variability"][2] is None
    print("Signed excess, population and sample", np.asarray(population), excess)


def check_observation_average(directory, archive, manifest, ids):
    events = fits.getdata(directory / "workspace_observation.evt", extname="EVENTS")
    keep = (events["PI"] >= 200) & (events["PI"] < 600)
    counts = np.histogram(events["TIME"][keep], np.arange(2049) / 16)[0]
    blocks = np.r_[counts[:32 * 16], counts[50 * 16:122 * 16]].reshape(13, 128)
    power = 2 * np.mean(abs(np.fft.rfft(blocks, axis=1)[:, 1:-1]) ** 2, axis=0) / blocks.sum(axis=1).mean()
    data = manifest["state"]["$dict"]["spectrum_data"]["$dict"]["obs_pool"]["attributes"]["$dict"]
    identity = data["result_identity"]["$dict"]
    assert identity["result_id"] == ids["pool"]
    assert identity["provenance"]["$dict"]["input_source"]["$dict"]["kind"] == "lightcurve_collection"
    assert identity["parameters"]["$dict"]["exposure_s"] == 104
    for row, name, segments in zip(identity["inputs"], ("obs_later", "obs_early"), (9, 4), strict=True):
        source = row["$dict"]
        assert source["result_id"] == ids[name] == manifest["lightcurve_ids"][name]
        assert source["n_segments"] == segments and source["dropped_tail_bins"] == 80
    np.testing.assert_array_equal(_array(archive, data["freq"]), np.arange(1, 64) / 8)
    np.testing.assert_array_equal(_array(archive, data["gti"]), [[0, 32], [50, 122]])
    np.testing.assert_allclose(_array(archive, data["power"]), power, rtol=1e-12, atol=1e-12)
    np.testing.assert_allclose(_array(archive, data["power_err"]), power / np.sqrt(13), rtol=1e-12, atol=1e-12)


def check_transforms(directory, archive, manifest, ids):
    events = fits.getdata(directory / "workspace_observation.evt", extname="EVENTS")
    keep = (events["PI"] >= 200) & (events["PI"] < 600)
    counts = np.histogram(events["TIME"][keep], np.arange(2049) / 16)[0]
    time = (np.arange(2048) + 0.5) / 16
    expected = {
        "early": (counts[160:416], time[160:416], [[10, 26]]),
        "new_epoch": (counts, time - 86400, [[-86400, -86272]]),
        "later": (counts, time + 200, [[200, 328]]),
        "joined_runs": (np.tile(counts, 2), np.r_[time, time + 200], [[0, 128], [200, 328]]),
        "run_01": (counts, time, [[0, 128]]),
        "run_02": (counts, time + 200, [[200, 328]]),
    }
    for name, (values, centres, gti) in expected.items():
        curve = manifest["state"]["$dict"]["lightcurve_data"]["$dict"][name]["attributes"]["$dict"]
        identity = curve["result_identity"]["$dict"]
        assert identity["result_id"] == manifest["lightcurve_ids"][name] == ids[name]
        parents = [ids["joined_runs"] if name.startswith("run_") else ids["workflow_lc"]]
        if name == "joined_runs":
            parents.append(ids["later"])
        assert [item["$dict"]["result_id"] for item in identity["inputs"]] == parents
        assert float(identity["parameters"]["$dict"]["effective_mjdref"]) == (58001 if name == "new_epoch" else 58000)
        for key, wanted in (("_counts", values), ("_time", centres), ("_gti", gti)):
            np.testing.assert_array_equal(_array(archive, curve[key]), wanted)
    saved = manifest["renderer"]["$dict"]["Light curve transformation"]["$dict"]
    assert saved["resultInputs"]["$dict"]["output_name"] == "run"
    assert manifest["workspace"]["$dict"]["fields"]["$dict"]["QuickLook/LightCurve/transform:output"] == "unsubmitted_split"


def restored_fractional_powers(directory, manifests, identity):
    for manifest in manifests:
        saved = manifest["state"]["$dict"]["spectrum_data"]["$dict"]["workflow_current"]["attributes"]["$dict"]
        assert saved["result_identity"]["$dict"]["result_id"] == identity
    events = fits.getdata(directory / "workspace_observation.evt", extname="EVENTS")
    selected = (events["PI"] >= 200) & (events["PI"] < 600)
    counts = np.histogram(events["TIME"][selected], np.arange(2049) / 16)[0].reshape(8, 256)
    fft = np.fft.rfft(counts, axis=1)[:, 1:-1]
    expected = 2 * np.mean(abs(fft) ** 2, axis=0) / (16 * 256 * counts.mean() ** 2)
    return expected


def curve_model_reference(directory):
    from scipy.linalg import cho_solve, cholesky, solve_triangular
    from scipy.stats import poisson

    events = fits.getdata(directory / "workspace_observation.evt", extname="EVENTS")
    keep = (events["PI"] >= 200) & (events["PI"] < 600)
    times, weights = events["TIME"][keep], events["WEIGHT"][keep]
    edges = np.arange(2049) / 16
    counts = np.histogram(times, edges)[0]
    means = counts.mean()
    density = poisson.logpmf(counts, means)
    residual = np.sign(counts-means)*np.sqrt(2*(poisson.logpmf(counts,counts)-density))
    rate = np.histogram(times, edges, weights=weights)[0]*16
    variance = np.histogram(times, edges, weights=weights**2)[0]*256
    matrix = 35.**2*np.exp(-np.abs(edges[None,:-1]-edges[:-1,None])/0.4)+np.diag(variance)
    lower = cholesky(matrix, lower=True)
    scores = cho_solve((lower,True),np.ones(2048))
    mean = (scores @ rate)/scores.sum()
    innovations = solve_triangular(lower,rate-mean,lower=True)
    gaussian = -0.5*(innovations**2+np.log(2*np.pi))-np.log(lower.diagonal())
    return {
        "poisson": ("workflow_lc", means*16, np.sqrt(len(times))/128, residual, density),
        "ou": ("weighted_signal", mean, scores.sum()**-0.5, innovations, gaussian),
    }


def check_curve_models(manifest, ids, references):
    stored = manifest["state"]["$dict"]["analysis_results"]["$dict"]
    for method, (name, mean, error, residual, density) in references.items():
        fit = stored["fit_"+method]["$dict"]
        assert fit["provenance"]["$dict"]["result_id"] == ids[method]
        assert fit["lightcurve_id"] == manifest["lightcurve_ids"][name]
        np.testing.assert_allclose(fit["mean_rate"],mean,rtol=1e-12)
        np.testing.assert_allclose(fit["mean_error"],error,rtol=1e-12)
        np.testing.assert_allclose(fit["residual"],residual,atol=2e-10,rtol=1e-11)
        np.testing.assert_allclose(fit["log_density"],density,atol=2e-11,rtol=1e-11)
        np.testing.assert_allclose(fit["log_likelihood"],density.sum(),rtol=1e-12)
    fields = manifest["workspace"]["$dict"]["fields"]["$dict"]
    assert fields["Modeling/LightCurve:scale"] == "0.85"
    assert fit["provenance"]["$dict"]["parameters"]["$dict"]["correlation_time"] == 0.4
    print("verified two mean rates, uncertainties and 4,096 residuals and log densities")


def check_grouped_fit(directory, archive, manifest, ids):
    from scipy.stats import gamma

    times = fits.getdata(directory / "workspace_observation.evt", extname="EVENTS")["TIME"]
    counts = np.histogram(times, np.arange(2049) / 16)[0]
    powers = 2 * abs(np.fft.rfft(counts)[1:-1])**2 / counts.sum()
    state = manifest["state"]["$dict"]
    for name,key in (("group_source","parent"),("grouped_source","grouped")):
        saved = state["spectrum_data"]["$dict"][name]["attributes"]["$dict"]
        assert saved["result_identity"]["$dict"]["result_id"] == ids[key]
    fit = state["analysis_results"]["$dict"]["grouped_fit"]["$dict"]
    assert fit["result_id"] == ids["fit"]
    assert fit["parent"]["$dict"]["result_id"] == ids["grouped"]
    assert fit["settings"]["$dict"]["requested"]["$dict"]["grouped_parent_id"] == ids["parent"]
    group = fit["grouping"]["$dict"]
    sizes = np.asarray(group["bin_counts"])
    assert group["first_fourier_bin"] == 1 and group["fourier_resolution"] == 1/128
    assert sizes.sum() == len(powers)
    starts = np.cumsum(sizes)-sizes
    means = np.array([powers[a:a+n].mean() for a,n in zip(starts,sizes)])
    np.testing.assert_array_equal(_array(archive,fit["freq"]), (starts+(sizes+1)/2)/128)
    np.testing.assert_allclose(_array(archive,fit["power"]), means, rtol=2e-12)
    np.testing.assert_allclose(_array(archive,fit["model_power"]), powers.mean(), rtol=1e-12)
    reference = gamma.logpdf(means,sizes,scale=powers.mean()/sizes).sum()
    np.testing.assert_allclose(fit["statistics"]["$dict"]["log_likelihood"],reference,rtol=1e-11)
    assert manifest["workspace"]["$dict"]["fields"]["$dict"]["Modeling/PSD Fitting:groupedLikelihood"] == ""
    print(f"verified {len(powers)} Fourier powers, {len(sizes)} group means, weighted MLE and likelihood")


def check_prior_fit(directory, archive, manifest, ids):
    from scipy.stats import cauchy, gamma

    powers = restored_fractional_powers(directory, [manifest], ids["parent"])
    results = manifest["state"]["$dict"]["analysis_results"]["$dict"]
    fit = results["prior_fit"]["$dict"]
    assert fit["result_id"] == ids["fit"]
    np.testing.assert_allclose(_array(archive, fit["model_power"]), powers.mean(), rtol=2e-12)
    record = results["cauchy_posterior"]["$dict"]
    assert record["parent_fit"]["$dict"]["result_id"] == ids["fit"]
    assert record["result_id"] == ids["posterior"]
    assert record["priors"]["$dict"]["noise"]["$dict"] == dict(
        kind="truncated_cauchy", lower=0.00001, upper=1., location=0.005, scale=0.01)
    chain = _array(archive, record["chain"])
    assert chain.shape == (40, 8, 1)
    law = cauchy(loc=0.005, scale=0.01)
    prior = law.logpdf(chain[..., 0]) - np.log(law.cdf(1.)-law.cdf(0.00001))
    likelihood = gamma.logpdf(powers, 8, scale=chain/8).sum(axis=-1)
    for key, values in (("log_prior",prior), ("log_likelihood",likelihood), ("log_posterior",prior+likelihood)):
        np.testing.assert_allclose(_array(archive, record[key]), values, rtol=1e-12, atol=1e-11)
    fields = manifest["workspace"]["$dict"]["fields"]["$dict"]
    assert fields["Modeling/PSD Posterior:priors"]["$dict"]["noise"]["$dict"]["scale"] == "0.06"
    print("verified 320 retained samples with Cauchy prior, Gamma likelihood and unsent scale change")


def check_component_fits(directory, archive, manifest, ids):
    from scipy.optimize import brentq
    from scipy.stats import gamma

    powers = restored_fractional_powers(directory, [manifest], ids["parent"])
    frequency = np.arange(1, 128) / 16
    analysis = manifest["state"]["$dict"]["analysis_results"]["$dict"]
    base = 0.0002 * frequency**-0.35 * (2.4 / (frequency + 1.4))**1.25
    first = 0.0005 * 0.2**2 / ((frequency - 2.5)**2 + 0.2**2)
    second = 0.02 * 0.125**2 / ((frequency - 5)**2 + 0.125**2)
    fixed = base + first + second
    def score(noise):
        return np.sum((powers - noise - fixed) / (noise + fixed)**2)
    fitted = brentq(score, 1e-12, 1.0, xtol=1e-16)
    likelihoods = []
    for name, key, noise in (("flat_noise", "simple", powers.mean()), ("two_peaks", "built", fitted)):
        record = analysis[name]["$dict"]
        assert record["result_id"] == ids[key]
        assert record["parent"]["$dict"]["result_id"] == ids["parent"]
        assert record["m"] == 8
        np.testing.assert_array_equal(_array(archive, record["freq"]), frequency)
        np.testing.assert_allclose(_array(archive, record["power"]), powers, rtol=2e-12)
        expected = {"noise": np.full_like(frequency, noise)}
        if name == "two_peaks":
            expected.update(continuum=base, lorentzian=first, lorentzian_2=second)
        curves = record["components"]["$dict"]
        assert set(expected) == set(curves)
        for component, values in expected.items():
            np.testing.assert_allclose(_array(archive, curves[component]), values, rtol=1e-6 if component == "noise" else 2e-14)
        mean = sum(expected.values())
        np.testing.assert_allclose(_array(archive, record["model_power"]), mean, rtol=1e-6)
        reference = gamma.logpdf(powers, 8, scale=mean/8).sum()
        likelihoods.append(reference)
        np.testing.assert_allclose(record["statistics"]["$dict"]["log_likelihood"], reference, rtol=1e-11)
    fields = manifest["workspace"]["$dict"]["fields"]["$dict"]
    assert fields["Modeling/PSD Fitting:peakCount"] == 3
    assert fields["Modeling/PSD Fitting:builderParameters"]["$dict"]["lorentzian_3_frequency"]["$dict"]["value"] == "6.5"
    comparison = analysis["fit_comparison"]["$dict"]
    assert fields["Modeling/FitComparison:output"] == "next_comparison"
    assert comparison["provenance"]["$dict"]["result_id"] == ids["comparison"]
    parents = comparison["fits"]["$dict"]
    assert parents["1"]["$dict"]["result_id"] == ids["simple"]
    assert parents["2"]["$dict"]["result_id"] == ids["built"]
    delta = likelihoods[1] - likelihoods[0]
    for key, expected in (("delta_aic", -2*delta), ("delta_bic", -2*delta), ("delta_log_likelihood", delta)):
        np.testing.assert_allclose(comparison[key], [0, expected], rtol=1e-10)
    print("verified two 127-bin PSD fits, four components, likelihoods, comparison and drafts")


def check_event_exchange(directory, manifests, receipt):
    from stingray import EventList, Lightcurve

    original = fits.getdata(directory / "workspace_observation.evt", extname="EVENTS")
    for manifest in manifests:
        saved = manifest["state"]["$dict"]["lightcurve_data"]["$dict"]["workflow_lc"]["attributes"]["$dict"]
        assert saved["result_identity"]["$dict"]["result_id"] == receipt["curve"]
    ids = []
    for stem, key in (("photons", "source"), ("photons_again", "copy")):
        ids.append(receipt[key])
        path = directory / (stem + ".ecsv")
        table = Table.read(path, format="ascii.ecsv")
        assert [item["result_id"] for item in table.meta["event_export_history"]] == ids
        events = EventList.read(str(path), fmt="ascii.ecsv")
        np.testing.assert_array_equal(events.time, original["TIME"])
        np.testing.assert_array_equal(events.pi, original["PI"])
        np.testing.assert_array_equal(events.gti, [[0., 128.]])
        assert events.timesys.lower() == "tt" and events.timeref.lower() == "local"
    path = directory / "timed_curve.ecsv"
    table = Table.read(path, format="ascii.ecsv")
    assert table.meta["result_identity"]["result_id"] == receipt["curve"]
    assert table.meta["timesys"].lower() == "tt" and table.meta["timeref"].lower() == "local"
    selected = (original["PI"] >= 200) & (original["PI"] < 600)
    expected = np.histogram(original["TIME"][selected], np.arange(2049) / 16)[0]
    curve = Lightcurve.read(str(path), fmt="ascii.ecsv", skip_checks=True)
    np.testing.assert_array_equal(curve.time, (np.arange(2048) + 0.5) / 16)
    np.testing.assert_array_equal(curve.counts, expected)
    np.testing.assert_array_equal(curve.gti, [[0., 128.]])
    assert curve.mjdref == 58000 and curve.dt == 0.0625
    print(f"Verified {len(original)} photon times and PI, both IDs, GTIs and 2048 counts via Stingray ECSV readers")


def check_presto(directory, manifests, receipt):
    import struct

    assert not (directory / "abandoned.zip").exists()
    for manifest in manifests:
        saved = manifest["state"]["$dict"]["lightcurve_data"]["$dict"]["workflow_lc"]["attributes"]["$dict"]
        assert saved["result_identity"]["$dict"]["result_id"] == receipt["id"]
    events = fits.getdata(directory / "workspace_observation.evt", extname="EVENTS")
    selected = (events["PI"] >= 200) & (events["PI"] < 600)
    expected = np.histogram(events["TIME"][selected], np.arange(2049) / 16)[0]
    with ZipFile(directory / "selected-curve.zip") as bundle:
        raw = bundle.read("source.json")
        assert sha256(raw).hexdigest() == receipt["digest"]
        table = json.loads(raw)
        assert table["metadata"]["result_identity"]["result_id"] == receipt["id"]
        assert table["metadata"]["timesys"].upper() == "TT"
        np.testing.assert_array_equal(expected, table["columns"]["counts"])
        np.testing.assert_array_equal(struct.unpack("<2048f", bundle.read("curve.dat")), expected)
        info = bundle.read("curve.inf").decode("ascii").splitlines()
        assert all(line[40] == "=" for line in info[:17])
        values = [line[41:].strip() for line in info[:17]]
        assert values[3:6] == ["Synthetic B", "13:01:30.000000", "-00:15:00.000000"]
        assert values[7] == "58000.0000000000000000"
        assert values[8:13] == ["0", "2048", "0.0625", "0", "X-ray"]
        assert list(map(float, values[13:16])) == [100, 4, 4]
    print("Verified 2048 PRESTO counts, TT epoch, coordinates, band and original curve identity")


def check_xspec(directory, manifests, receipt):
    expected = restored_fractional_powers(directory, manifests, receipt["id"])
    with ZipFile(directory / "selected-power.zip") as bundle:
        assert set(bundle.namelist()) == {"power.pha", "power.txt", "unity.rsp", "README.txt", "source.json"}
        raw = bundle.read("source.json")
        assert sha256(raw).hexdigest() == receipt["digest"]
        table = json.loads(raw)
        assert table["metadata"]["result_identity"]["result_id"] == receipt["id"]
        assert table["column_units"]["power"] == "1 / Hz"
        np.testing.assert_allclose(table["columns"]["power"], expected, rtol=1e-12, atol=1e-12)
        edges = (np.arange(128) + 0.5) / 16
        vectors = np.loadtxt(BytesIO(bundle.read("power.txt")))
        np.testing.assert_allclose(vectors, np.column_stack((
            edges[:-1], edges[1:], expected / 16, expected / (16 * np.sqrt(8)),
        )), rtol=1e-12, atol=1e-12)
        pha = bundle.read("power.pha")
        with fits.open(BytesIO(pha)) as hdus:
            header = hdus["SPECTRUM"].header
            assert header["RESPFILE"] == "unity.rsp" and header["POISSERR"] is False
            assert header["NAXIS1"] == 14 and header["NAXIS2"] == 127
            offset = hdus["SPECTRUM"].fileinfo()["datLoc"]
        # Decode each binary rate row directly, independently of FITS column access.
        rows = np.frombuffer(pha, dtype=">i4,>f4,>f4,>i2", count=127, offset=offset)
        np.testing.assert_array_equal(rows["f0"], np.arange(1, 128))
        np.testing.assert_allclose(rows["f1"] * 16, expected, rtol=1e-7, atol=0)
        np.testing.assert_allclose(rows["f2"] * 16, expected / np.sqrt(8), rtol=1e-7, atol=0)
        assert not rows["f3"].any()
        with fits.open(BytesIO(bundle.read(header["RESPFILE"]))) as hdus:
            matrix, bounds = hdus["MATRIX"].data, hdus["EBOUNDS"].data
            np.testing.assert_array_equal(matrix["F_CHAN"], rows["f0"])
            np.testing.assert_array_equal(bounds["CHANNEL"], rows["f0"])
            for key, bound, edge in (("ENERG_LO", "E_MIN", edges[:-1]), ("ENERG_HI", "E_MAX", edges[1:])):
                np.testing.assert_array_equal(matrix[key], edge)
                np.testing.assert_array_equal(bounds[bound], edge)
            assert all(np.all(matrix[k] == 1) for k in ("MATRIX", "N_GRP", "N_CHAN"))
    print("Verified 127 binary rates, errors, diagonal channels, text and JSON against a fresh FFT")


def check_qdp(directory, manifests, identity):
    from base64 import b64decode

    lines = (directory / "selected-power.qdp").read_text(encoding="ascii").splitlines()
    assert [line for line in lines if line.startswith("READ")] == ["READ SERR 1 2"]
    meta = json.loads(b64decode("".join(line[9:] for line in lines if line.startswith("! META64 "))))
    assert meta["metadata"]["result_identity"]["result_id"] == identity
    assert meta["qdp_columns"] == ["freq", "half_width", "power", "power_err"]
    assert meta["column_units"]["freq"] == "Hz" and meta["column_units"]["power"] == "1 / Hz"
    expected = restored_fractional_powers(directory, manifests, identity)
    x, dx, y, dy = np.loadtxt([line for line in lines if not line.startswith(("!", "READ"))], unpack=True)
    np.testing.assert_array_equal(x, np.fft.rfftfreq(256, 1 / 16)[1:-1])
    np.testing.assert_array_equal(dx, np.full(127, 1 / 32))
    np.testing.assert_allclose(y, expected, rtol=1e-12, atol=1e-12)
    np.testing.assert_allclose(dy, expected / np.sqrt(8), rtol=1e-12, atol=1e-12)
    print("Verified 127 QDP frequencies, half widths, powers, errors and matching saved IDs")


def check_verified_table(directory, manifest, ids):
    source = (directory / "selected-power.json").read_bytes()
    assert sha256(source).hexdigest() == ids["digest"]
    assert (directory / "recovered-power.json").read_bytes() == source
    table = json.loads(source)
    assert table["metadata"]["result_identity"]["result_id"] == ids["source"]
    assert table["column_units"]["freq"] == "Hz" and table["column_units"]["power"] == "1 / Hz"
    exported = directory / "explorer_tables.py"
    if exported.exists():
        # Never execute code from an acceptance directory. Read the trusted
        # checkout module and require byte-for-byte equality with the export.
        from importlib.util import module_from_spec, spec_from_file_location

        original = Path(__file__).resolve().parents[1] / "python-backend/services/explorer_tables.py"
        assert exported.read_bytes() == original.read_bytes()
        spec = spec_from_file_location("explorer_tables", original)
        adapter = module_from_spec(spec)
        spec.loader.exec_module(adapter)
        frame = adapter.to_pandas(adapter.read(directory / "recovered-power.json", ids["digest"]))
        assert adapter.from_pandas(frame) == table
        print("Verified the exported Python module and a pandas round trip of 127 bins")
    stored = manifest["state"]["$dict"]["analysis_results"]["$dict"]["verified_power"]["$dict"]
    assert stored["document"].encode("utf-8") == source
    assert stored["provenance"]["$dict"]["result_id"] == ids["id"] != ids["source"]
    assert stored["provenance"]["$dict"]["input_source"]["$dict"]["sha256"] == ids["digest"]
    fields = manifest["workspace"]["$dict"]["fields"]["$dict"]
    assert fields["GeneralIO/importTable:name"] == "next_table"
    events = fits.getdata(directory / "workspace_observation.evt", extname="EVENTS")
    keep = (events["PI"] >= 200) & (events["PI"] < 600)
    counts = np.histogram(events["TIME"][keep], np.arange(2049) / 16)[0].reshape(8, 256)
    fft = np.fft.rfft(counts, axis=1)[:, 1:-1]
    expected = 2 * np.mean(abs(fft) ** 2, axis=0) / (16 * 256 * counts.mean() ** 2)
    np.testing.assert_array_equal(table["columns"]["freq"], np.fft.rfftfreq(256, 1 / 16)[1:-1])
    for key, values in (("power", expected), ("power_err", expected / np.sqrt(8))):
        np.testing.assert_allclose(table["columns"][key], values, rtol=1e-12, atol=1e-12)


def check_curve_selection(directory, archive, manifest, selection):
    events = fits.getdata(directory / "workspace_observation.evt", extname="EVENTS")
    keep = (events["PI"] >= 200) & (events["PI"] < 600)
    counts = np.histogram(events["TIME"][keep], np.arange(2049) / 16)[0]
    state = manifest["state"]["$dict"]
    curve = state["lightcurve_data"]["$dict"]["workflow_lc"]["attributes"]["$dict"]
    assert curve["result_identity"]["$dict"]["result_id"] == selection["curve"]
    np.testing.assert_array_equal(_array(archive, curve["_counts"]), counts)
    for name, bins in (("manual_curve_periodogram", 2048), ("workflow_original", 256)):
        data = state["spectrum_data"]["$dict"][name]["attributes"]["$dict"]
        identity = data["result_identity"]["$dict"]
        assert identity["provenance"]["$dict"]["input_source"]["$dict"]["kind"] == "lightcurve"
        if bins == 2048:
            assert identity["result_id"] == selection["single"]
        assert identity["inputs"][0]["$dict"]["result_id"] == selection["curve"]
        blocks = counts.reshape(-1, bins)
        assert data["norm"] == "leahy"
        fourier = np.fft.rfft(blocks, axis=1)[:, 1:-1]
        power = 2 * np.mean(abs(fourier) ** 2, axis=0) / blocks.sum(axis=1).mean()
        np.testing.assert_array_equal(_array(archive, data["freq"]), np.fft.rfftfreq(bins, 1 / 16)[1:-1])
        for key, values in (("power", power), ("power_err", power / np.sqrt(len(blocks)))):
            np.testing.assert_allclose(_array(archive, data[key]), values, rtol=1e-12, atol=1e-12)


def check_streamed(directory, archive, manifest, result_id):
    events = fits.getdata(directory / "workspace_observation.evt", extname="EVENTS")
    selected = (events["PI"] >= 200) & (events["PI"] < 600)
    counts, _ = np.histogram(events["TIME"][selected], np.arange(1025) / 8)
    segments = counts.reshape(4, 256)
    fft = np.fft.rfft(segments, axis=1)[:, 1:-1]
    expected = 2 * np.mean(abs(fft) ** 2, axis=0) / segments.sum(axis=1).mean()
    catalog = manifest["state"]["$dict"]["spectrum_data"]["$dict"]
    data = catalog["worker_averaged_power_spectrum"]["attributes"]["$dict"]
    identity = data["result_identity"]["$dict"]
    assert identity["result_id"] == result_id
    assert identity["parameters"]["$dict"]["stream_segments"] is True
    assert data["m"] == 4 and data["norm"] == "leahy"
    source = identity["inputs"][0]["$dict"]
    assert source["dataset_id"] == manifest["event_ids"]["workspace_observation"]
    assert source["selection"]["$dict"]["pi_range"] == [200, 600]
    np.testing.assert_array_equal(_array(archive, data["freq"]), np.fft.rfftfreq(256, 0.125)[1:-1])
    for key, values in (("power", expected), ("power_err", expected / 2)):
        np.testing.assert_allclose(_array(archive, data[key]), values, rtol=1e-12, atol=1e-12)


def check_spin_ephemeris(archive, manifest, identities):
    from fractions import Fraction

    events = manifest["state"]["$dict"]["event_data"]["$dict"]["emission_tdb"]["attributes"]["$dict"]
    times = _array(archive, events["_time"])
    gtis = _array(archive, events["_gti"])
    epoch = Fraction(86400, 10**15)
    phase = []
    for time in times:
        x = Fraction(*time.as_integer_ratio()) - epoch
        cycles = Fraction(7, 4)*x - Fraction(4e-6)*x*x/2 + Fraction(1.7e-10)*x**3/6
        phase.append(int((cycles % 1)*32))
    scale = np.linspace(gtis[0, 0], gtis[-1, 1], 33)
    histogram = np.histogram2d(times, phase, bins=(scale, np.arange(33)))[0]
    assert histogram.sum() == len(times)
    model = "UNITS TDB\nTIMEREF SOURCE\nEPHEM ERFA-EPV00\nPEPOCH 58000.125000000000001\nF0 1.75\nF1 -4D-6\nF2 1.7e-10"
    for index, label in enumerate(["Pulsar Phase Folding", "Pulsar Phaseogram"]):
        view = manifest["renderer"]["$dict"][label]["$dict"]["result"]["$dict"]
        assert view["result_id"] == identities[index]
        assert view["source_event_list"]["$dict"]["result_id"] == manifest["event_ids"]["emission_tdb"]
        requested = view["settings"]["$dict"]["requested"]["$dict"]
        assert requested["spin_ephemeris"] == model
        assert Fraction(requested["reference_time"]) == epoch
        arrays = view["arrays"]["$dict"]
        np.testing.assert_array_equal(arrays["counts"], histogram.sum(axis=0))
        if index:
            np.testing.assert_array_equal(arrays["counts_matrix"], histogram)
    fields = manifest["workspace"]["$dict"]["fields"]["$dict"]
    draft = fields["Pulsar/Phaseogram:draft"]["$dict"]
    assert draft["frequency"] == "1.77" and not draft["spinEphemeris"]
    print("verified exact spin epoch, full fold, 1024 phaseogram bins and separate manual edit")


def spacecraft_reference(directory):
    from astropy import units as u
    from astropy.coordinates import get_body_barycentric_posvel, SkyCoord
    from astropy.constants import c
    from astropy.time import Time, TimeDelta

    events = fits.getdata(directory / "workspace_observation.evt", extname="EVENTS")
    raw = np.r_[events["TIME"],0,128]
    samples = np.loadtxt(directory / "gcrs_observer.csv", skiprows=1, delimiter=",")
    xyz = np.array([np.interp(raw,samples[:,1],column) for column in samples[:,2:].T])*u.km
    tt = Time(58000,format="mjd",scale="tt") + TimeDelta(raw,format="sec")
    earth, velocity = get_body_barycentric_posvel("earth",tt,ephemeris="builtin")
    direction = SkyCoord(84.3*u.deg,-27.8*u.deg).cartesian.xyz
    propagation = direction @ (earth.xyz+xyz)/c
    clock = (xyz*velocity.xyz).sum(axis=0)/c**2
    expected = (tt.tdb+propagation+clock-Time(58000,format="mjd",scale="tdb")).sec
    return expected, events["PI"]


def check_spacecraft(directory, archive, manifest, ids, reference):
    original, corrected, digest = ids
    assert manifest["event_ids"]["workspace_observation"] == original
    assert manifest["event_ids"]["spacecraft_tdb"] == corrected != original
    assert "gcrs_observer.csv" not in json.dumps(manifest)
    assert sha256((directory / "gcrs_observer.csv").read_bytes()).hexdigest() == digest
    events = manifest["state"]["$dict"]["event_data"]["$dict"]["spacecraft_tdb"]["attributes"]["$dict"]
    lineage = events["event_lineage"]["$dict"]
    assert lineage["parents"][0]["$dict"]["dataset_id"] == original
    params = lineage["parameters"]["$dict"]
    assert params["orbit_summary"]["$dict"]["sha256"] == digest
    assert "orbit" not in params["request"]["$dict"]
    assert events["timeref"] == "solarsystem" and events["timesys"] == "tdb"
    expected, pi = reference
    actual = np.r_[_array(archive,events["_time"]),_array(archive,events["_gti"]).ravel()]
    np.testing.assert_array_equal(_array(archive,events["pi"]),pi)
    np.testing.assert_allclose(actual, expected, rtol=0, atol=2e-9)
    print(f"verified {len(pi)} spacecraft photons and GTI, maximum error {np.max(abs(actual-expected)):.3g} s")


def check_timing_corrections(directory, archive, manifest, identities):
    from astropy import units as u
    from astropy.coordinates import EarthLocation, SkyCoord
    from astropy.time import Time, TimeDelta
    from astropy.utils import iers
    from scipy.optimize import brentq

    events = fits.getdata(directory / "geocentric_input.evt", extname="EVENTS")
    gti = fits.getdata(directory / "geocentric_input.evt", extname="GTI")
    source = np.r_[events["TIME"], np.column_stack((gti["START"], gti["STOP"])).ravel()]
    with iers.conf.set_temp("auto_download", False):
        moment = Time(58000.125, format="mjd", scale="tt") + TimeDelta(source, format="sec")
        solar = moment.tdb + moment.light_travel_time(
            SkyCoord(84.3 * u.deg, -27.8 * u.deg),
            location=EarthLocation.from_geocentric(0, 0, 0, unit=u.m),
            ephemeris="builtin",
        )
        expected = (solar - Time(58000.125, format="mjd", scale="tdb")).sec
    names = ["geocentric_input", "solar_tdb", "emission_tdb"]
    fields = manifest["workspace"]["$dict"]["fields"]["$dict"]
    assert fields["Pulsar/Corrections:output"] == "unsubmitted"
    assert json.loads(fields["Pulsar/Search:draft"]["$dict"]["selectedSource"]) == [names[2], identities[2]]
    assert len(set(identities)) == 3
    assert [manifest["event_ids"][name] for name in names] == identities
    rows = manifest["state"]["$dict"]["event_data"]["$dict"]
    clocks = []
    for index, name in enumerate(names):
        item = rows[name]["attributes"]["$dict"]
        np.testing.assert_array_equal(_array(archive, item["pi"]), events["PI"])
        clocks.append(np.r_[_array(archive, item["_time"]), _array(archive, item["_gti"]).ravel()])
        if index:
            lineage = item["event_lineage"]["$dict"]
            assert lineage["parents"][0]["$dict"]["dataset_id"] == identities[index - 1]
            assert item["timesys"].lower() == "tdb"
            assert item["timeref"].lower() == ("solarsystem" if index == 1 else "source")
            if index == 2:
                params = lineage["parameters"]["$dict"]["request"]["$dict"]
                assert params["periastron_s"] == "24.12345678901234567"
    np.testing.assert_array_equal(clocks[0], source)
    np.testing.assert_allclose(clocks[1], expected, atol=1e-8, rtol=0)
    # Forward-project emission to arrival using a separate Kepler solver.
    mean = (clocks[2] - 24.12345678901234567) * (2 * np.pi / 670)
    anomaly = np.array([
        brentq(lambda x: x - 0.42 * np.sin(x) - m, m - 1, m + 1, xtol=1e-14)
        for m in mean
    ])
    delay = 2.5 / np.sqrt(2) * (
        np.cos(anomaly) - 0.42 + np.sqrt(1 - 0.42**2) * np.sin(anomaly)
    )
    np.testing.assert_allclose(clocks[2] + delay, clocks[1], atol=2e-12, rtol=0)
    print("verified two timing corrections, 1000 photons, 4 GTI boundaries and parent IDs")


def check_event_splits(directory, archive, manifest, summary):
    events = fits.getdata(directory / "workspace_observation.evt", extname="EVENTS")
    ids = manifest["event_ids"]
    assert ids["workspace_observation"] == summary["source"]
    children = summary["products"]
    assert len(children) == 4
    rows = manifest["state"]["$dict"]["event_data"]["$dict"]
    for index, name in enumerate([*(child["name"] for child in children), "native_rejoined"]):
        joined = name == "native_rejoined"
        start, stop = (0, 64) if joined else (index * 32, (index + 1) * 32)
        selected = (events["TIME"] >= start) & (events["TIME"] < stop)
        item = rows[name]["attributes"]["$dict"]
        np.testing.assert_array_equal(_array(archive, item["_time"]), events["TIME"][selected])
        np.testing.assert_array_equal(_array(archive, item["pi"]), events["PI"][selected])
        np.testing.assert_array_equal(_array(archive, item["_gti"]), [[start, stop]])
        lineage = item["event_lineage"]["$dict"]
        parents = [parent["$dict"]["dataset_id"] for parent in lineage["parents"]]
        if joined:
            assert ids[name] == summary["joined"]
            assert parents == [children[1]["dataset_id"], children[0]["dataset_id"]]
        else:
            assert ids[name] == children[index]["dataset_id"]
            assert parents == [summary["source"]]
            assert selected.sum() == children[index]["n_events"]
            assert lineage["operation"] == "split_time"


def check_gti_table(directory, manifest, summary):
    events = fits.getdata(directory / "workspace_observation.evt", extname="EVENTS")
    selected = (events["PI"] >= 200) & (events["PI"] < 600)
    counts = np.histogram(events["TIME"][selected], np.arange(2049) / 16)[0]
    # Scalar run scan, with one final nonmatching bin to flush the last run.
    expected = []
    first = None
    for index, n in enumerate([*counts, 0]):
        if 480 <= n * 16 < 784:
            if first is None:
                first = index
        elif first is not None:
            start, stop = first / 16 + 1 / 64, index / 16
            if stop - start >= 7 / 64:
                expected.append([start, stop])
            first = None
    assert len(expected) == summary["count"]
    for path in ("windows.csv", "windows-reopened.csv"):
        raw = (directory / path).read_bytes()
        assert sha256(raw).hexdigest() == summary["sha"]
        np.testing.assert_array_equal(np.loadtxt(BytesIO(raw), delimiter=",", skiprows=2), expected)
    assert manifest["lightcurve_ids"]["workflow_lc"] == summary["curveId"]
    table = manifest["renderer"]["$dict"]["GTI table"]["$dict"]["result"]["$dict"]
    metadata = table["metadata"]["$dict"]
    assert float(metadata["mjdref"]) == 58000
    assert metadata["condition"]["$dict"]["expected_result_id"] == summary["curveId"]
    assert table["provenance"]["$dict"]["input_source"]["$dict"]["sha256"] == summary["sha"]
    rows = [row["$dict"] for row in table["intervals"]]
    np.testing.assert_array_equal([[r["start"], r["stop"]] for r in rows], expected)
    assert manifest["workspace"]["$dict"]["fields"]["$dict"]["Utilities/GTI/Table:minimum"] == "900"


def check_gti_mask(directory, archive, manifest, summary):
    path = directory / "workspace_observation.evt"
    events = fits.getdata(path, extname="EVENTS")
    limits = [[8, 24], [64, 96]]
    # Stingray includes full bins with an endpoint tolerance of 0.001 dt.
    margin = (0.5 - 0.001) * fits.getheader(path, extname="EVENTS")["TIMEDEL"]
    selected = np.logical_or.reduce([
        (events["TIME"] >= a + margin) & (events["TIME"] <= b - margin) for a, b in limits
    ])
    assert selected.sum() == summary["count"]
    assert manifest["event_ids"]["native_mask"] == summary["child"]
    assert manifest["event_ids"]["workspace_observation"] == summary["source"]
    stored = manifest["state"]["$dict"]["event_data"]["$dict"]["native_mask"]["attributes"]["$dict"]
    np.testing.assert_array_equal(_array(archive, stored["_time"]), events["TIME"][selected])
    np.testing.assert_array_equal(_array(archive, stored["pi"]), events["PI"][selected])
    np.testing.assert_array_equal(_array(archive, stored["_gti"]), limits)
    lineage = stored["event_lineage"]["$dict"]
    assert lineage["operation"] == "gti.save_masked"
    assert lineage["parents"][0]["$dict"]["dataset_id"] == summary["source"]


def check_crab_selections(directory, archive, manifest):
    """Compare native time cuts with individual photons, never infer exposure."""
    original = directory / "no_gti.evt"
    digest = sha256(original.read_bytes()).hexdigest()
    assert digest == "c8b71a5caf767852d31cadec887d6cc70d63344d6fcf598ba7fd7d77553d9fe4"
    with fits.open(original) as hdus, fits.open(directory / "endpoints.evt") as reversed_hdus:
        assert hdus[0].header["OBS_ID"] == "C07_014T01_9000005314"
        assert hdus[0].header["TIMESYS"] == "UTC"
        assert hdus[1].columns["Energy"].unit == "keV"
        for hdu in reversed_hdus:
            assert hdu.verify_checksum() == hdu.verify_datasum() == 1
            assert "TSTART" not in hdu.header and "TSTOP" not in hdu.header
        rows = hdus[1].data
        for column in rows.names:
            np.testing.assert_array_equal(reversed_hdus[1].data[column], rows[column][::-1])
        times = rows["TIME"]
        assert len(times) == 1000 and times[987] == times[988]
        start = times.min()
        stop = times[91]
        cut = rows[(times >= start) & (times < stop)]
        assert len(cut) == 91
        assert manifest["event_ids"]["no_gti"] != manifest["event_ids"]["endpoints"]
        for name, photons, end in (
            ("no_gti", cut, stop),
            ("endpoints", rows[::-1], np.nextafter(times.max(), np.inf)),
        ):
            stored = manifest["state"]["$dict"]["event_data"]["$dict"][name]["attributes"]["$dict"]
            warnings = stored["_import_gti_warnings"]
            assert "assumes continuous exposure" in warnings
            assert ("Missing TSTART" in warnings) == (name == "endpoints")
            assert stored["mission"] == "astrosat" and stored["instr"] == "LAXPC3"
            assert stored["timesys"] == "utc" and _array(archive, stored["mjdref"]) == 55197
            assert _array(archive, stored["dt"]) == hdus[1].header["TIMEDEL"]
            assert stored["pi"] is None and stored["energy_origin"] == "file_energy"
            for key, column in (("_time", "TIME"), ("energy", "Energy"), ("detector_id", "LAXPC_No.")):
                np.testing.assert_array_equal(_array(archive, stored[key]), photons[column])
            np.testing.assert_array_equal(_array(archive, stored["_gti"]), [[start, end]])
    return {"crabSha256": digest, "noGtiCount": len(cut), "endpointCount": len(times)}


def check_ingestion(directory, archive, manifest, summary):
    state = manifest["state"]["$dict"]
    events = fits.getdata(directory / "workspace_observation.evt", extname="EVENTS")
    within = (events["TIME"] >= 16) & (events["TIME"] < 32)
    manual_id = summary.get("manualId")
    if manual_id is not None:
        manual_path = directory / "epoch_second.fits"
        manual = fits.getdata(manual_path, extname="RATE")
        stored = state["lightcurve_data"]["$dict"]["custom_rate"]["attributes"]["$dict"]
        identity = stored["result_identity"]["$dict"]
        assert identity["result_id"] == manual_id
        provenance = identity["inputs"][0]["$dict"]
        assert provenance["sha256"] == sha256(manual_path.read_bytes()).hexdigest()
        assert provenance["source_name"] == manual_path.name
        assert provenance["hdu"]["$dict"] == {"index": 1, "name": "RATE"}
        assert stored["mjdref"] == provenance["mjdref"] == 59002.5
        assert provenance["mjdref_source"] == "request"
        np.testing.assert_array_equal(_array(archive, stored["_time"]), manual["TIME"])
        np.testing.assert_array_equal(_array(archive, stored["_counts"]), manual["RATE"])
    expected = {"whole": len(events), "inRange": int(within.sum()), "count": 1234}
    if "offsetCount" in summary:
        expected["offsetCount"] = int(within.sum())
        adjusted = state["event_data"]["$dict"]["by_offset"]["attributes"]["$dict"]
        np.testing.assert_array_equal(_array(archive, adjusted["_time"]), events["TIME"][within] + 12345.25)
        np.testing.assert_array_equal(_array(archive, adjusted["pi"]), events["PI"][within])
        np.testing.assert_array_equal(_array(archive, adjusted["_gti"]), [[12361.25, 12377.25]])
    if "independentCount" in summary:
        with fits.open(directory / "by_independent.evt") as hdus:
            photons = hdus["EVENTS"].data
            absolute = photons["TIME"] + hdus["EVENTS"].header["TIMEZERO"]
            gtis = hdus["GTI"]
            bounds = np.array([gtis.data["START"][0], gtis.data["STOP"][0]]) + gtis.header["TIMEZERO"]
            mask = (absolute >= bounds[0]) & (absolute < bounds[1])
            expected["independentCount"] = int(mask.sum())
            stored = state["event_data"]["$dict"]["by_independent"]["attributes"]["$dict"]
            np.testing.assert_array_equal(_array(archive, stored["_time"]), absolute[mask])
            np.testing.assert_array_equal(_array(archive, stored["pi"]), photons["PI"][mask])
            np.testing.assert_array_equal(_array(archive, stored["_gti"]), bounds[None, :])
            assert manifest["event_ids"]["by_independent"] != manifest["event_ids"]["by_offset"]
    if "unitCount" in summary:
        photons = fits.getdata(directory / "by_units.evt", extname="EVENTS")
        mask = (photons["TIME"] >= 16_000_000) & (photons["TIME"] < 32_000_000)
        expected["unitCount"] = int(mask.sum())
        absolute = photons["TIME"][mask].astype(np.longdouble) / 1_000_000 + 12345.25
        stored = state["event_data"]["$dict"]["by_units"]["attributes"]["$dict"]
        np.testing.assert_array_equal(_array(archive, stored["_time"]), absolute)
        np.testing.assert_array_equal(_array(archive, stored["pi"]), photons["PI"][mask])
        np.testing.assert_array_equal(_array(archive, stored["_gti"]), [[12361.25, 12377.25]])
        assert manifest["event_ids"]["by_units"] != manifest["event_ids"]["by_independent"]
    if "crabSha256" in summary:
        expected.update(check_crab_selections(directory, archive, manifest))
    elif "noGtiCount" in summary:
        with fits.open(directory / "no_gti.evt") as hdus:
            assert "GTI" not in hdus and "STDGTI" not in hdus
            start = hdus["EVENTS"].header["TSTART"]
            photons = hdus["EVENTS"].data
            mask = (photons["TIME"] >= start) & (photons["TIME"] < start + 100)
            expected["noGtiCount"] = int(mask.sum())
            stored = state["event_data"]["$dict"]["no_gti"]["attributes"]["$dict"]
            assert "assumes continuous exposure" in stored["_import_gti_warnings"]
            for name in ("_time", "pi", "energy"):
                column = name.lstrip("_").upper()
                np.testing.assert_array_equal(_array(archive, stored[name]), photons[column][mask])
            np.testing.assert_array_equal(_array(archive, stored["_gti"]), [[start, start + 100]])
    if "endpointCount" in summary and "crabSha256" not in summary:
        photons = fits.getdata(directory / "endpoints.evt", extname="EVENTS")
        expected["endpointCount"] = len(photons)
        stored = state["event_data"]["$dict"]["endpoints"]["attributes"]["$dict"]
        np.testing.assert_array_equal(_array(archive, stored["_time"]), photons["TIME"])
        np.testing.assert_array_equal(_array(archive, stored["pi"]), photons["PI"])
    if "eventId" in summary:
        expected["eventId"] = manifest["event_ids"]["by_index"]
        exported = Table.read(directory / "by_index.ecsv", format="ascii.ecsv")
        for field in ("time", "pi"):
            np.testing.assert_array_equal(exported[field], events[field.upper()][37:1271])
    if manual_id is not None:
        expected["manualId"] = manual_id
        if "bandId" in summary:
            bands = fits.getdata(manual_path, extname="RATE_ALT")
            stored = state["lightcurve_data"]["$dict"]["band_rate"]["attributes"]["$dict"]
            identity = stored["result_identity"]["$dict"]
            expected["bandId"] = identity["result_id"]
            source = identity["inputs"][0]["$dict"]
            assert source["sha256"] == provenance["sha256"]
            assert source["hdu"]["$dict"] == {"index": 2, "name": "RATE_ALT"}
            assert stored["mjdref"] == source["mjdref"] == 59123
            assert source["rate_column"] == "RATE1" and source["band"] == 2
            np.testing.assert_array_equal(_array(archive, stored["_time"]), bands["TIME"])
            np.testing.assert_array_equal(_array(archive, stored["_counts"]), bands["RATE1"][:, 2])
            np.testing.assert_array_equal(_array(archive, stored["_counts_err"]), bands["ERROR1"][:, 2])
    assert summary == expected
    inputs = {
        "batch_a": events, "batch_b": events, "by_time": events[within],
        "by_index": events[37:1271],
    }
    assert len({manifest["event_ids"][name] for name in inputs}) == len(inputs)
    for name, reference in inputs.items():
        data = state["event_data"]["$dict"][name]["attributes"]["$dict"]
        np.testing.assert_array_equal(_array(archive, data["_time"]), reference["TIME"])
        np.testing.assert_array_equal(_array(archive, data["pi"]), reference["PI"])
    rates_path = directory / "selected_rate.fits"
    rates = fits.getdata(rates_path, extname="RATE")
    curve = state["lightcurve_data"]["$dict"]["selected_rate"]["attributes"]["$dict"]
    source = curve["result_identity"]["$dict"]["inputs"][0]["$dict"]
    assert source["sha256"] == sha256(rates_path.read_bytes()).hexdigest()
    assert source["source_name"] == rates_path.name
    assert curve["dt"] == 1
    np.testing.assert_array_equal(_array(archive, curve["_time"]), rates["TIME"])
    np.testing.assert_array_equal(_array(archive, curve["_counts"]), rates["RATE"])


RXTE_SAMPLE = "xte_gx_test.evt.gz"
RXTE_SHA256 = "34fe9cbfe71bf89b5bec24e93adc113557c3a09349e90f51476beb8a24bfbf6d"


def check_bundled_example(directory, archive, manifest, example):
    """Check the native RXTE import, complete bins, errors and exported axes."""
    if "sample" not in example and "sha256" not in example:
        # Keep older acceptance reports readable without using them as RXTE evidence.
        return check_historical_example(directory, archive, manifest, example)
    from astropy import units as u

    assert example["sample"] == RXTE_SAMPLE
    path = directory / RXTE_SAMPLE
    assert sha256(path.read_bytes()).hexdigest() == example["sha256"] == RXTE_SHA256
    state = manifest["state"]["$dict"]
    events = state["event_data"]["$dict"]["example"]["attributes"]["$dict"]
    assert manifest["event_ids"]["example"] == example["eventId"]
    with fits.open(path) as hdus:
        for hdu in hdus:
            assert hdu.verify_checksum() == hdu.verify_datasum() == 1
        table = hdus["XTE_SE"]
        assert table.header["TIMEPIXR"] == 0 and table.header["TIMEDEL"] == 2**-20
        assert table.header["TIMESYS"] == "TDB"
        times = table.data["TIME"] + 2**-21
        assert len(times) == 3518
        for key, raw in (("_time", times), ("pi", table.data["PHA"]),
                         ("detector_id", table.data["PCUID"])):
            np.testing.assert_array_equal(_array(archive, events[key]), raw)
        intervals = [hdu for hdu in hdus if hdu.name == "GTI"]
        assert len(intervals) == 2
        assert all(h.header["TIMEZERO"] == 0 and len(h.data) == 1 for h in intervals)
        start = max(h.data["START"][0] for h in intervals)
        stop = min(h.data["STOP"][0] for h in intervals)
    np.testing.assert_array_equal(_array(archive, events["_gti"]), [[start, stop]])
    assert np.count_nonzero((times < start) | (times >= stop)) == 103
    dt = 0.125
    edges = start + np.arange(int((stop - start) / dt) + 1) * dt
    counts = np.diff(np.searchsorted(times, edges, side="left"))
    assert len(counts) == 792 and counts.sum() == 3415
    curve = state["lightcurve_data"]["$dict"]["demo"]["attributes"]["$dict"]
    spectrum = state["spectrum_data"]["$dict"]["demo_power"]["attributes"]["$dict"]
    assert curve["result_identity"]["$dict"]["result_id"] == example["curveId"]
    assert spectrum["result_identity"]["$dict"]["result_id"] == example["powerId"]
    np.testing.assert_array_equal(_array(archive, curve["_time"]), edges[:-1] + dt / 2)
    np.testing.assert_array_equal(_array(archive, curve["_counts"]), counts)
    np.testing.assert_array_equal(_array(archive, curve["_gti"]), [[start, edges[-1]]])
    exported = Table.read(directory / "demo_power.ecsv", format="ascii.ecsv")
    assert len(exported) == 395 and spectrum["n"] == 792
    assert exported.meta["result_id"] == example["powerId"]
    assert exported.meta["inputs"][0]["dataset_id"] == example["eventId"]
    assert exported.meta["norm"] == spectrum["norm"] == "leahy"
    # One periodogram. Both DC and Nyquist are omitted for an even bin count.
    frequencies = np.fft.rfftfreq(len(counts), dt)[1:-1]
    powers = 2 * abs(np.fft.rfft(counts)[1:-1]) ** 2 / counts.sum()
    for key, expected, unit in (("freq", frequencies, u.Hz), ("df", 1 / 99, u.Hz),
                                ("power", powers, u.one), ("power_err", powers, u.one)):
        stored = _array(archive, spectrum[key])
        assert stored.shape == np.shape(expected)
        np.testing.assert_allclose(stored, expected, rtol=1e-12, atol=1e-12)
        np.testing.assert_array_equal(exported[key], np.broadcast_to(stored, (395,)))
        assert exported[key].unit == unit


def check_rxte_snapshots(directory, projects):
    """Check a manual desktop run without the broader workspace harness."""
    example = None
    for project in projects:
        with ZipFile(project) as archive:
            assert archive.testzip() is None
            manifest = json.loads(archive.read("manifest.json"))
            if example is None:
                state = manifest["state"]["$dict"]
                curve = state["lightcurve_data"]["$dict"]["demo"]["attributes"]["$dict"]
                spectrum = state["spectrum_data"]["$dict"]["demo_power"]["attributes"]["$dict"]
                example = {
                    "sample": RXTE_SAMPLE, "sha256": RXTE_SHA256,
                    "eventId": manifest["event_ids"]["example"],
                    "curveId": curve["result_identity"]["$dict"]["result_id"],
                    "powerId": spectrum["result_identity"]["$dict"]["result_id"],
                }
            check_bundled_example(directory, archive, manifest, example)
        print(f"{project.name}: RXTE event rows, 792 bins and 395 Leahy powers verified")


def check_historical_example(directory, archive, manifest, example):
    """Derive bin edges, photon counts, frequencies and Leahy powers from FITS."""
    path = directory / "monol_testA.evt"
    events = fits.getdata(path, extname="EVENTS")
    gti = fits.getdata(path, extname="GTI")
    assert len(gti) == 1
    edges = np.arange(gti["START"][0], gti["STOP"][0] + 1)
    counts = np.histogram(events["TIME"], edges)[0]
    assert len(counts) == 1025 and counts.sum() == len(events) == 1000
    frequencies = np.fft.rfftfreq(len(counts))[1:]
    powers = 2 * abs(np.fft.rfft(counts)[1:]) ** 2 / counts.sum()
    assert manifest["event_ids"]["example"] == example["eventId"]
    state = manifest["state"]["$dict"]
    curve = state["lightcurve_data"]["$dict"]["demo"]["attributes"]["$dict"]
    spectrum = state["spectrum_data"]["$dict"]["demo_power"]["attributes"]["$dict"]
    assert curve["result_identity"]["$dict"]["result_id"] == example["curveId"]
    assert spectrum["result_identity"]["$dict"]["result_id"] == example["powerId"]
    np.testing.assert_array_equal(_array(archive, curve["_time"]), edges[:-1] + 0.5)
    np.testing.assert_array_equal(_array(archive, curve["_counts"]), counts)
    exported = Table.read(directory / "demo_power.ecsv", format="ascii.ecsv")
    assert exported.meta["result_id"] == example["powerId"]
    assert exported.meta["inputs"][0]["dataset_id"] == example["eventId"]
    assert exported.meta["norm"] == spectrum["norm"] == "leahy"
    for key, expected in (("freq", frequencies), ("power", powers)):
        stored = _array(archive, spectrum[key])
        np.testing.assert_allclose(stored, expected, rtol=1e-12, atol=1e-12)
        np.testing.assert_array_equal(exported[key], stored)


def check_legacy(directory, legacy):
    """Compare every original state value, including the bytes behind array references."""
    source = directory / "prior.srproj"
    assert sha256(source.read_bytes()).hexdigest() == legacy["original"]
    with ZipFile(source) as before, ZipFile(directory / "prior-resaved.srproj") as after:
        assert before.testzip() is None and after.testzip() is None
        old, new = (json.loads(archive.read("manifest.json")) for archive in (before, after))
        for key in ("schema", "event_ids", "lightcurve_ids"):
            assert old[key] == new[key]

        def verify(a, b, path):
            if isinstance(a, dict):
                assert isinstance(b, dict), path
                if path.startswith("state") and "/dps/attributes/" not in path:
                    assert set(a) == set(b), path
                for key, value in a.items():
                    if key == "$array_file":
                        assert before.read(value) == after.read(b[key]), path
                    else:
                        verify(value, b[key], f"{path}/{key}")
            elif isinstance(a, list):
                assert isinstance(b, list) and len(a) == len(b), path
                for index, (left, right) in enumerate(zip(a, b)):
                    verify(left, right, f"{path}/{index}")
            else:
                assert a == b, path

        verify(old["state"], new["state"], "state")
        verify(old["renderer"], new["renderer"], "renderer")
        record = new["renderer"]["$dict"]["Power Spectrum"]["$dict"]
        assert record["stale"] is True
        ps = old["state"]["$dict"]["spectrum_data"]["$dict"]["ps"]["attributes"]["$dict"]
        table = Table.read(directory / "prior-ps.ecsv", format="ascii.ecsv")
        assert table.meta["result_id"] == legacy["id"] == record["result"]["$dict"]["result_id"]
        for column in ("freq", "power"):
            np.testing.assert_array_equal(table[column], _array(before, ps[column]))
        print(f"Prior project retained its state, {len(old['arrays'])} arrays and {len(table)} exported bins")


def check_dashboard(directory, manifests, identity):
    report = json.loads((directory / "dashboard-report.json").read_text())
    assert report == json.loads((directory / "dashboard-reopened.json").read_text())
    assert report["result_id"] == identity and report["failures"] == 0
    assert report["config"] == json.loads((directory / "dashboard.json").read_text())
    for manifest in manifests:
        saved = manifest["renderer"]["$dict"]["QuickLook dashboard"]["$dict"]["result"]
        assert json.loads(json.dumps(saved), object_hook=lambda obj: obj.get("$dict", obj)) == report
        assert manifest["workspace"]["$dict"]["fields"]["$dict"]["QuickLook/Dashboard:dt"] == "0.375"
    for row in report["observations"]:
        name = row["name"]
        assert name in ("workspace_observation", "dashboard_counter")
        assert all(m["event_ids"][name] == row["dataset_id"] for m in manifests)
        times = fits.getdata(directory / (name + ".evt"), extname="EVENTS")["TIME"]
        counts, _ = np.histogram(times, np.arange(1025) / 8)
        panels = row["panels"]
        curve = panels["lightcurve"]["data"]
        np.testing.assert_array_equal(curve["time"], (np.arange(1024) + 0.5) / 8)
        np.testing.assert_array_equal(curve["counts"], counts)
        for key, bins in (("power", 1024), ("averaged_power", 64)):
            data = panels[key]["data"]
            segments = counts.reshape(-1, bins)
            fft = np.fft.rfft(segments, axis=1)[:, 1:-1]
            expected = 2 * np.mean(abs(fft) ** 2, axis=0) / segments.sum(axis=1).mean()
            np.testing.assert_array_equal(data["freq"], np.fft.rfftfreq(bins, 0.125)[1:-1])
            np.testing.assert_allclose(data["power"], expected, rtol=1e-12, atol=1e-12)
    print("Dashboard matched two independent FITS histograms and 1084 powers across three archives")


def main(directory: Path):
    report = json.loads((directory / "result.json").read_text())
    assert report["status"] == "passed"
    legacy = next((row["legacy"] for row in report["checks"] if "legacy" in row), None)
    if legacy:
        check_legacy(directory, legacy)
    streamed = next((row["streamedId"] for row in report["checks"] if "streamedId" in row), None)
    calibration = next((row["calibration"] for row in report["checks"] if "calibration" in row), None)
    weighted = next((row["weighted"] for row in report["checks"] if "weighted" in row), None)
    corrections = next((row["corrections"] for row in report["checks"] if "corrections" in row), None)
    curve_fits = next((row["curveFits"] for row in report["checks"] if "curveFits" in row), None)
    if curve_fits:
        rate_reference = curve_model_reference(directory)
    psd_groups = next((row["psdGroups"] for row in report["checks"] if "psdGroups" in row), None)
    psd_prior = next((row["psdPrior"] for row in report["checks"] if "psdPrior" in row), None)
    psd_components = next((row["psdComponents"] for row in report["checks"] if "psdComponents" in row), None)
    spacecraft = next((row["spacecraft"] for row in report["checks"] if "spacecraft" in row), None)
    if spacecraft:
        reference = spacecraft_reference(directory)
    spin_model = next((row["spinEphemeris"] for row in report["checks"] if "spinEphemeris" in row), None)
    timing = next((row["timingCorrections"] for row in report["checks"] if "timingCorrections" in row), None)
    splits = next((row["partitions"] for row in report["checks"] if "partitions" in row), None)
    table = next((row["gtiTable"] for row in report["checks"] if "gtiTable" in row), None)
    mask = next((row["gtiMask"] for row in report["checks"] if "gtiMask" in row), None)
    ingestion = next((row["ingestion"] for row in report["checks"] if "ingestion" in row), None)
    example = next((row["example"] for row in report["checks"] if "example" in row), None)
    segments = next((row["segments"] for row in report["checks"] if "segments" in row), None)
    products = next((row["crossProducts"] for row in report["checks"] if "crossProducts" in row), None)
    observations = next((row["observations"] for row in report["checks"] if "observations" in row), None)
    transformed = next((row["transformed"] for row in report["checks"] if "transformed" in row), None)
    selection = next((row["curveSelection"] for row in report["checks"] if "curveSelection" in row), None)
    bispectrum = next((row["bispectrum"] for row in report["checks"] if "bispectrum" in row), None)
    exchange = next((row["eventExchange"] for row in report["checks"] if "eventExchange" in row), None)
    presto = next((row["presto"] for row in report["checks"] if "presto" in row), None)
    xspec = next((row["xspec"] for row in report["checks"] if "xspec" in row), None)
    qdp = next((row["qdp"] for row in report["checks"] if "qdp" in row), None)
    verified = next((row["verifiedTable"] for row in report["checks"] if "verifiedTable" in row), None)
    gti_power = next((row["gtiPower"] for row in report["checks"] if "gtiPower" in row), None)
    lomb = next((row["lomb"] for row in report["checks"] if "lomb" in row), None)
    manifests = []
    for key in ("project", "projectCopy", "protectedProject"):
        with ZipFile(directory / Path(report["artifacts"][key]).name) as archive:
            assert archive.testzip() is None
            manifests.append(json.loads(archive.read("manifest.json")))
            if verified:
                check_verified_table(directory, manifests[-1], verified)
            if gti_power:
                check_gti_power(directory, manifests[-1], gti_power)
            if lomb:
                check_lomb_scargle(directory, manifests[-1], lomb)
            if bispectrum:
                check_bispectrum(directory, archive, manifests[-1], bispectrum)
            if segments:
                check_segments(directory, manifests[-1], segments)
            if calibration:
                check_calibration(directory, archive, manifests[-1], calibration)
            if weighted:
                check_weighted(directory, archive, manifests[-1], weighted)
            if corrections:
                check_corrections(directory, archive, manifests[-1], corrections)
            if products:
                check_cross_products(directory, archive, manifests[-1], products)
            if observations:
                check_observation_average(directory, archive, manifests[-1], observations)
            if transformed:
                check_transforms(directory, archive, manifests[-1], transformed)
            if selection:
                check_curve_selection(directory, archive, manifests[-1], selection)
            if streamed:
                check_streamed(directory, archive, manifests[-1], streamed)
            if curve_fits:
                check_curve_models(manifests[-1], curve_fits, rate_reference)
            if psd_groups:
                check_grouped_fit(directory, archive, manifests[-1], psd_groups)
            if psd_prior:
                check_prior_fit(directory, archive, manifests[-1], psd_prior)
            if psd_components:
                check_component_fits(directory, archive, manifests[-1], psd_components)
            if spacecraft:
                check_spacecraft(directory, archive, manifests[-1], spacecraft, reference)
            if spin_model:
                check_spin_ephemeris(archive, manifests[-1], spin_model)
            if timing:
                check_timing_corrections(directory, archive, manifests[-1], timing)
            if splits:
                check_event_splits(directory, archive, manifests[-1], splits)
            if table:
                check_gti_table(directory, manifests[-1], table)
            if mask:
                check_gti_mask(directory, archive, manifests[-1], mask)
            if ingestion:
                check_ingestion(directory, archive, manifests[-1], ingestion)
            if example:
                check_bundled_example(directory, archive, manifests[-1], example)
    if exchange:
        check_event_exchange(directory, manifests, exchange)
    if presto:
        check_presto(directory, manifests, presto)
    if xspec:
        check_xspec(directory, manifests, xspec)
    if qdp:
        check_qdp(directory, manifests, qdp)
    if verified:
        print("Verified byte-identical JSON, source ID, import ID, 127 powers and errors in all three projects")
    if gti_power:
        print("Verified 1,015 corrected powers, errors and window flags in all three projects")
    if lomb:
        print("Lomb–Scargle matched 257 Astropy powers and the peak in all three projects")
    dashboard = next((row["dashboard"] for row in report["checks"] if "dashboard" in row), None)
    if dashboard:
        check_dashboard(directory, manifests, dashboard)
    if segments:
        print("Verified 16 rates, errors, variance, rms and fractional variability in all three projects")
    if transformed:
        print("Six transformed curves, identities, clocks and GTIs verified across all projects")
    if selection:
        print("Selected light curve: 2048 bins, 1023 single and 127 averaged powers and errors verified")
    if bispectrum:
        print("Bispectrum source, 121 third moments and 121 complex cells verified across three archives")
    if example:
        kind = "RXTE" if "sample" in example else "Historical simulated"
        print(f"{kind} example matches the FITS histogram and independent FFT in all projects and ECSV")
    if streamed:
        print("Streamed spectrum: 127 Leahy powers and errors verified across three archives")
    if ingestion:
        print("Both batch files, time and index slices and the OGIP rate table match the FITS inputs")
        for check in report["checks"]:
            if "reopenedEventId" in check:
                assert check["reopenedEventId"] == ingestion["eventId"]
                original = Table.read(directory / "by_index.ecsv", format="ascii.ecsv")
                reopened = Table.read(directory / "reopened-events.ecsv", format="ascii.ecsv")
                assert original.colnames == reopened.colnames
                for field in original.colnames:
                    np.testing.assert_array_equal(original[field], reopened[field])
                print("All exported event columns match after reopening the project")
    pairs = next((row["pairs"] for row in report["checks"] if "pairs" in row), None)
    handoffs = any("datasetId" in row for row in report["checks"])
    curve_pair = next((row["curvePair"] for row in report["checks"] if "curvePair" in row), None)
    cross = any("transfers" in row for row in report["checks"])
    events = next((row["eventJobs"] for row in report["checks"] if "eventJobs" in row), None)
    colours = next((row["colours"] for row in report["checks"] if "colours" in row), None)
    if colours:
        check_colour_handoffs(directory, manifests, colours)
    if events:
        correlations_only = any(row.get("correlationsOnly") for row in report["checks"])
        check_event_jobs(directory, manifests, events, correlations_only)
    deadtime = next(
        (row["deadtimeJobs"] for row in report["checks"] if "deadtimeJobs" in row), None
    )
    if deadtime:
        check_deadtime_jobs(directory, manifests, deadtime)
    candidate = next(
        (row["candidate"] for row in report["checks"] if "candidate" in row), None
    )
    dispersion = next((row["dispersion"] for row in report["checks"] if "dispersion" in row), None)
    if dispersion:
        check_dispersion(directory, manifests, dispersion)
    scan = next((row["pulsarScan"] for row in report["checks"] if "pulsarScan" in row), None)
    if scan:
        check_pulsar_scan(directory, manifests, scan)
    pulse_bands = next((row["pulseBands"] for row in report["checks"] if "pulseBands" in row), None)
    if pulse_bands:
        check_pulse_bands(directory, manifests, pulse_bands)
    arrivals = next((row["arrivalTimes"] for row in report["checks"] if "arrivalTimes" in row), None)
    if arrivals:
        check_arrival_times(directory, manifests, arrivals)
    null_id = next((row["searchCalibration"] for row in report["checks"] if "searchCalibration" in row), None)
    if null_id:
        check_null_search(directory, manifests, null_id)
    if candidate:
        check_candidate(directory, manifests, candidate)
    if mask:
        print(f"Verified {mask['count']} masked times and channels, GTIs and parent IDs in three projects")
    if table:
        print(f"Verified {table['count']} GTIs in each CSV and all three saved workspaces")
    if splits:
        print("Verified four event partitions and the rejoined photons in all three projects")
    if corrections:
        print("Verified exposure, scaled background, baseline, uncertainty and gap in all three projects")
    if weighted:
        print("Verified 2,048 weighted sums, errors and ordinary counts in all three projects")
    if calibration:
        print("Verified original and response-calibrated energies, channel data and provenance in all three projects")
    if observations:
        print("Checked 63 pooled Leahy powers, errors, 13 segments, exposure and parent IDs in three projects")
    if not any((curve_fits, psd_groups, psd_prior, psd_components, spacecraft, scan, pulse_bands, timing, products, streamed, dispersion, arrivals, null_id, exchange, presto, xspec, qdp, verified, gti_power, observations, calibration, weighted, corrections, splits, table, mask, pairs, handoffs, cross, curve_pair, events, deadtime, candidate, ingestion, example, legacy, colours, selection, transformed, segments, bispectrum, dashboard, lomb)):
        raise ValueError("Run the workflow with a stored result or handoff option")
    if pairs is not None:
        check_history(directory, pairs)
    for row in report["checks"]:
        if "simulatedPSD" in row:
            check_simulation(directory, row["simulatedPSD"])
    diagnostics = next((row["diagnostics"] for row in report["checks"] if "diagnostics" in row), None)
    if diagnostics:
        check_diagnostics(directory, manifests, diagnostics)
    if handoffs:
        check_spectra(directory, manifests)
    if products:
        print("Checked 526 complex conversions and Laplace / gamma tail probabilities in three projects")
    if cross or curve_pair:
        edited = any(row.get("editedTimingPair") for row in report["checks"])
        delays = next((row["delays"] for row in report["checks"] if "delays" in row), None)
        check_cross_spectra(directory, manifests, edited_pair=edited and not curve_pair,
                            curve_pair=curve_pair, delays=delays)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("directory", type=Path)
    group = parser.add_mutually_exclusive_group()
    group.add_argument("--rxte-project", type=Path, action="append",
                       help="Check only a manual first-run snapshot. Repeat for later saves.")
    group.add_argument("--crab-project", type=Path, help="Check only the two AstroSat time selections.")
    group.add_argument("--correction-project", type=Path, action="append",
                       help="Check measured RXTE exposure, background and baseline corrections.")
    group.add_argument("--segment-project", type=Path,
                       help="Check the correction project after measuring eight-second segments.")
    args = parser.parse_args()
    if args.segment_project:
        with ZipFile(args.segment_project) as archive:
            assert archive.testzip() is None
            manifest = json.loads(archive.read("manifest.json"))
            check_corrections(args.directory, archive, manifest, manifest["lightcurve_ids"], require_rxte=True)
            check_rxte_segments(args.directory, manifest)
    elif args.rxte_project:
        check_rxte_snapshots(args.directory, args.rxte_project)
    elif args.correction_project:
        first_ids = None
        for project in args.correction_project:
            with ZipFile(project) as archive:
                assert archive.testzip() is None
                manifest = json.loads(archive.read("manifest.json"))
                if first_ids is None:
                    first_ids = manifest["lightcurve_ids"]
                check_corrections(args.directory, archive, manifest, first_ids, require_rxte=True)
                print(project.name, "RXTE inputs, corrections, uncertainties, provenance and draft verified")
    elif args.crab_project:
        with ZipFile(args.crab_project) as archive:
            assert archive.testzip() is None
            print(check_crab_selections(args.directory, archive, json.loads(archive.read("manifest.json"))))
    else:
        main(args.directory)
