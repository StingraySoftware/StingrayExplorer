"""Independently verify the real native Linux Power Spectrum project archives."""

import argparse
from hashlib import sha256
import json
import os
import secrets
from pathlib import Path

import numpy as np
from stingray import Powerspectrum

from services.project_service import ProjectService
from services.state_manager import StateManager
from tests.mission_rxte import SHA256, reference_events
from services.utility_helpers import FILE_GRANT_SECRET_ENV, issue_file_grant


def verify(evidence_path, archive_dir=None):
    report = json.loads(evidence_path.read_text())
    assert report["source_sha256"] == SHA256
    expected_events = reference_events()
    assert set(report["projects"]) == {"a", "b"}
    for key, dt in (("a", .125), ("b", .25)):
        project = report["projects"][key]
        path = Path(project["path"])
        if archive_dir is not None:
            path = archive_dir / path.name
        assert sha256(path.read_bytes()).hexdigest() == project["sha256"]
        state = StateManager()
        selection = issue_file_grant(str(path), access="read")
        reopened = ProjectService(state).reopen(str(path), selection.grant)
        assert reopened["success"], reopened["message"]
        response = project["result"]
        displayed = reopened["data"]["renderer"]["Power Spectrum"]
        assert displayed["resultIdentity"]["resultId"] == response["result_id"]
        assert displayed["result"]["power"] == response["power"]
        assert displayed["result"]["freq"] == response["freq"]
        workspace = reopened["data"]["workspace"]
        assert workspace["path"] == "/quicklook/power-spectrum"
        assert workspace["fields"]["QuickLook/PowerSpectrum/index.tsx:dt:2"] == project["draft"]
        events = state.get_event_data("example")
        for field in ("time", "pi", "gti"):
            np.testing.assert_array_equal(getattr(events, field), getattr(expected_events, field))
        assert events.mjdref == expected_events.mjdref
        result = state.get_spectrum_data(f"measured_{key}")
        assert result.result_identity["result_id"] == response["result_id"]
        assert state.get_event_identity("example") == response["inputs"][0]["dataset_id"]
        np.testing.assert_array_equal(np.asarray(result.freq, dtype=np.float64), response["freq"])
        np.testing.assert_array_equal(np.asarray(result.power, dtype=np.float64), response["power"])
        start = events.gti[0, 0]
        stop = start + 99
        assert stop <= events.gti[0, 1]
        edges = start + np.arange(round(99 / dt) + 1) * dt
        counts = np.diff(np.searchsorted(events.time, edges))
        assert counts.sum() == 3415
        power = 2 * np.abs(np.fft.rfft(counts)[1:-1]) ** 2 / counts.sum()
        direct = Powerspectrum.from_events(
            expected_events, dt=dt, norm="leahy", gti=np.array([[start, stop]])
        )
        np.testing.assert_allclose(result.freq, direct.freq, rtol=2e-15, atol=1e-14)
        np.testing.assert_allclose(result.power, direct.power, rtol=2e-13, atol=1e-12)
        np.testing.assert_allclose(result.power, power, rtol=2e-13, atol=1e-12)
        print(f"Verified native project {key}: {len(counts)} actual bins, {counts.sum()} measured photons, {len(power)} positive Fourier values, exact stored identity and unsent draft")


def verify_panel(evidence_path, archive_dir=None):
    report = json.loads(evidence_path.read_text())
    assert report["source_sha256"] == SHA256
    original = report["originalProject"]
    expected_events = reference_events()
    blocked = Path(report["coalesced"]["path"]).with_name("occupied-after-selection.srproj")
    if archive_dir is not None:
        blocked = archive_dir / blocked.name
    assert sha256(blocked.read_bytes()).hexdigest() == original["sha256"]
    baseline = StateManager()
    source = issue_file_grant(str(blocked), access="read")
    baseline_open = ProjectService(baseline).reopen(str(blocked), source.grant)
    assert baseline_open["success"], baseline_open["message"]
    original_record = baseline_open["data"]["renderer"]["Power Spectrum"]
    for key in ("coalesced", "panelSave", "continued"):
        project = report[key]
        path = Path(project["path"])
        if archive_dir is not None:
            path = archive_dir / path.name
        assert sha256(path.read_bytes()).hexdigest() == project["sha256"]
        state = StateManager()
        selection = issue_file_grant(str(path), access="read")
        reopened = ProjectService(state).reopen(str(path), selection.grant)
        assert reopened["success"], reopened["message"]
        response = project["result"]
        assert response["result_id"] == original["identity"]
        displayed = reopened["data"]["renderer"]["Power Spectrum"]
        assert displayed["resultIdentity"]["resultId"] == response["result_id"]
        for field in ("resultIdentity", "resultInputs", "warnings"):
            assert displayed[field] == original_record[field]
        assert displayed["result"]["power"] == response["power"]
        assert displayed["result"]["freq"] == response["freq"]
        workspace = reopened["data"]["workspace"]
        assert workspace["fields"]["QuickLook/PowerSpectrum/index.tsx:dt:2"] == project["draft"]
        events = state.get_event_data("example")
        for field in ("time", "pi", "gti"):
            np.testing.assert_array_equal(getattr(events, field), getattr(expected_events, field))
        assert events.mjdref == expected_events.mjdref
        result = state.get_spectrum_data("measured_a")
        assert result.result_identity["result_id"] == original["identity"]
        assert state.get_event_identity("example") == response["inputs"][0]["dataset_id"]
        np.testing.assert_array_equal(np.asarray(result.freq, dtype=np.float64), response["freq"])
        np.testing.assert_array_equal(np.asarray(result.power, dtype=np.float64), response["power"])
        print(f"Verified native {key}: original measured arrays/identity and exact archived draft {project['draft']!r}")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("evidence", type=Path)
    parser.add_argument("--archive-dir", type=Path, help="Relocated directory containing the original project archives")
    parser.add_argument("--panel-evidence", action="store_true", help="Verify native project panel, coalescence and save-and-continue checkpoints")
    args = parser.parse_args()
    # Disposable checker authority only; no inherited credential is read.
    os.environ[FILE_GRANT_SECRET_ENV] = secrets.token_hex(32)
    (verify_panel if args.panel_evidence else verify)(args.evidence, args.archive_dir)
