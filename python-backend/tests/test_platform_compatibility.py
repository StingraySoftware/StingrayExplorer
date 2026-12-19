"""Platform boundary regressions that retain numerical and identity assertions."""

import ast
import os
import secrets
import shutil
from hashlib import sha256
from pathlib import Path
import platform
import re
import subprocess
import sys

import numpy as np
import pytest

from services import gti_service
from services.gti_service import GTIService
from services.project_compatibility import SUPPORTED
from services.state_manager import StateManager
from services.utility_helpers import verify_file_grant
from tests.file_grants import sign_grant
from tests.mission_rxte import OBSERVATION, SHA256, local_epoch_events, observed_window
from tests.mission_session import grant_session as grant_session
from services.utility_helpers import FILE_GRANT_SECRET_ENV
from packaging.version import Version

ROOT = Path(__file__).resolve().parents[2]


def test_manual_gti_upstream_precision_is_independent_of_native_longdouble():
    original = gti_service.split_gtis_by_exposure
    observed = []

    def observe(frame, event, result):
        if event == "call" and frame.f_code is original.__code__:
            observed.append(next(value.dtype for value in frame.f_locals.values()
                                 if isinstance(value, np.ndarray)))

    recorded = local_epoch_events().gti[0]
    start = int(np.ceil(recorded[0]))
    assert start + 96 <= recorded[1]
    event = observed_window(intervals=((start, start + 96),))
    source = np.asarray(event.gti, dtype=np.longdouble)
    before = source.copy()
    previous = sys.getprofile()
    try:
        sys.setprofile(observe)
        result = GTIService(StateManager()).split_by_exposure(source, 16)
    finally:
        sys.setprofile(previous)
    assert result["success"], result
    assert result["data"]["chunk_count"] == 6
    assert result["data"]["source_exposure_s"] == pytest.approx(
        result["data"]["output_exposure_s"]
    )
    assert observed == [np.dtype("float64")]
    np.testing.assert_array_equal(source, before)


def _native_unicode_grant(directory):
    # This child owns the fresh test-only grant signing authority. The parent
    # process's credentials are never read or changed.
    secret = secrets.token_hex(32)
    os.environ[FILE_GRANT_SECRET_ENV] = secret
    path = directory / "observation Ω with spaces.evt.gz"
    shutil.copyfile(OBSERVATION, path)
    assert sha256(path.read_bytes()).hexdigest() == SHA256
    token = sign_grant(secret, path, "read")
    assert verify_file_grant(str(path), token, access="read", must_exist=True) == path.resolve()
    assert sha256(path.read_bytes()).hexdigest() == SHA256


def test_independent_native_grant_signer_roundtrips_unicode_and_spaces(tmp_path, grant_session):
    grant_session.submit(_native_unicode_grant, tmp_path).result(timeout=60)


def test_full_suite_ci_matrix_matches_every_supported_stingray_release():
    workflow = (ROOT / ".github/workflows/cross-platform.yml").read_text(
        encoding="utf-8"
    )
    versions = ast.literal_eval(
        re.search(r"^        stingray: (\[.*\])$", workflow, re.M)[1]
    )
    assert {Version(value) for value in versions} == SUPPORTED
    assert len(versions) == len(SUPPORTED)
    assert '["ubuntu-24.04", "windows-2025"]' in workflow
    assert "inputs.include_windows" in workflow
    assert "default: false" in workflow
    assert "scripts/scientific_compatibility.py" in workflow
    assert "scripts/project_platform_fixture.py read" in workflow
    assert workflow.count("matrix.stingray == '2.2.10' || matrix.os == 'macos-15'") == 2
    exchange = workflow.split("  project-interchange:", 1)[1]
    assert "--require-systems Darwin Linux" in exchange
    assert '["ubuntu-24.04", "macos-15"]' in exchange
    assert '["ubuntu-24.04", "macos-15", "windows-2025"]' in exchange


def test_platform_gate_cannot_certify_the_wrong_operating_system():
    wrong = "Windows" if platform.system() != "Windows" else "Linux"
    result = subprocess.run(
        [sys.executable, str(ROOT / "scripts/check_platform.py"), "--expected", wrong],
        capture_output=True,
        text=True,
    )
    assert result.returncode != 0
    assert f"Expected a native {wrong} runtime" in result.stderr


def test_project_interchange_tool_preserves_saved_arrays_and_complete_identities(
    tmp_path,
):
    script = ROOT / "scripts/project_platform_fixture.py"
    for mode in ("write", "read"):
        result = subprocess.run(
            [
                sys.executable, str(script), mode, str(tmp_path),
                *(["--require-systems", platform.system()] if mode == "read" else []),
            ],
            capture_output=True,
            text=True,
        )
        assert result.returncode == 0, result.stdout + result.stderr
        assert "PASS" in result.stdout
        if mode == "read":
            assert "PASS reopened portable AstroSat observation" in result.stdout
            assert "PASS reopened unchanged" in result.stdout

    # A previous interrupted exchange can leave only an identity file.
    # Refuse it before writing a project or array bundle alongside it.
    partial = tmp_path / "partial"
    partial.mkdir()
    identity = next(tmp_path.glob("*.srproj.json"))
    original = identity.read_bytes()
    retained = partial / identity.name
    retained.write_bytes(original)
    refused = subprocess.run(
        [sys.executable, str(script), "write", str(partial)],
        capture_output=True,
        text=True,
    )
    assert refused.returncode != 0 and "already exists" in refused.stderr
    assert list(partial.iterdir()) == [retained]
    assert retained.read_bytes() == original


def test_project_interchange_tool_rejects_missing_fixtures(tmp_path):
    result = subprocess.run(
        [
            sys.executable,
            str(ROOT / "scripts/project_platform_fixture.py"),
            "read",
            str(tmp_path),
        ],
        capture_output=True,
        text=True,
    )
    assert result.returncode != 0
    assert "No project fixtures found" in result.stderr
