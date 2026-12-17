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
            assert source["dataset_id"] == manifest["event_ids"]["workspace_observation"]
            assert result["norm"] == "leahy"
            np.testing.assert_array_equal(result["freq"], freq)
            np.testing.assert_allclose(result[key], expected, rtol=1e-12, atol=1e-12)
            errors.append(np.max(np.abs(result[key] - expected)))
        print(f"{kind}: {expected.size} powers, maximum absolute error {max(errors):.3g}")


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
    if pairs is None and not handoffs:
        raise ValueError("Run the workflow with --stored-results or --spectrum-handoffs")
    if pairs is not None:
        check_history(directory, pairs)
    if handoffs:
        check_spectra(directory, manifests)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("directory", type=Path)
    main(parser.parse_args().directory)
