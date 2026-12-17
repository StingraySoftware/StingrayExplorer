"""Independently verify the optional source desktop acceptance products."""

import argparse
import json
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


def check_cross_spectra(directory, manifests):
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
        errors = []
        for manifest in manifests:
            snapshot = manifest["renderer"]["$dict"][kind]["$dict"]
            result = snapshot["result"]["$dict"]
            assert result["norm"] == "leahy"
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


def main(directory: Path):
    report = json.loads((directory / "result.json").read_text())
    assert report["status"] == "passed"
    manifests = []
    for key in ("project", "projectCopy", "protectedProject"):
        with ZipFile(directory / Path(report["artifacts"][key]).name) as archive:
            assert archive.testzip() is None
            manifests.append(json.loads(archive.read("manifest.json")))
    pairs = next((row["pairs"] for row in report["checks"] if "pairs" in row), None)
    handoffs = any("datasetId" in row for row in report["checks"])
    cross = any("transfers" in row for row in report["checks"])
    if pairs is None and not handoffs and not cross:
        raise ValueError("Run the workflow with a stored result or handoff option")
    if pairs is not None:
        check_history(directory, pairs)
    for row in report["checks"]:
        if "simulatedPSD" in row:
            check_simulation(directory, row["simulatedPSD"])
    if handoffs:
        check_spectra(directory, manifests)
    if cross:
        check_cross_spectra(directory, manifests)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("directory", type=Path)
    main(parser.parse_args().directory)
