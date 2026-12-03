"""Check the public evidence boundary without access to release credentials."""

import importlib
import json
from pathlib import Path

import pytest


@pytest.fixture
def artifacts(monkeypatch):
    monkeypatch.syspath_prepend(str(Path(__file__).resolve().parents[1]))
    summary = importlib.import_module("macos_distribution_summary")
    private_path = "/local-release-work/candidate/Stingray Explorer.app"
    stage = {
        "mode": "rehearsal",
        "baseline": {
            "manifest": private_path,
            "manifest_sha256": "a" * 64,
            "audit_sha256": "b" * 64,
            "archive_sha256": "c" * 64,
        },
        "binding": {
            "mode": "rehearsal",
            "platform": "darwin",
            "architecture": "arm64",
            "version": "2.0.0",
            "app": private_path,
            "archive_sha256": "d" * 64,
            "manifest_sha256": "e" * 64,
            "backend_receipt_sha256": "f" * 64,
            "backend_executable_sha256": "0" * 64,
            "size": 512,
        },
    }
    qualification = {
        "mode": "rehearsal",
        "schema": summary.QUALIFICATION_SCHEMA,
        "status": "passed",
        "source_sha256": "1" * 64,
        "findings": [],
        "required_gates": list(summary.VALIDATION_GATES),
        "accepted_gates": {
            gate: {"private_report": private_path} for gate in summary.VALIDATION_GATES
        },
        "artifact": {
            "archive_sha256": "d" * 64,
            "application_manifest_sha256": "e" * 64,
            "backend_receipt_sha256": "f" * 64,
            "backend_executable_sha256": "0" * 64,
            "archive_size": 512,
        },
        "attempt_history": {"private_logs": private_path},
        "publication": "passed",
    }
    return summary, stage, qualification, private_path


@pytest.mark.parametrize(
    ("mode", "signature_type", "requires_signing"),
    [
        ("rehearsal", "ad-hoc", True),
        ("distribution", "developer-id-application", False),
    ],
)
def test_only_public_fields_survive_summary(
    artifacts, mode, signature_type, requires_signing
):
    summary, stage, qualification, private_path = artifacts
    stage["mode"] = stage["binding"]["mode"] = qualification["mode"] = mode
    public = summary.public_summary(stage, qualification)
    rendered = json.dumps(public)

    assert private_path not in rendered and "attempt_history" not in rendered
    assert public["artifact"]["archive_sha256"] == "d" * 64
    assert public["signature_type"] == signature_type
    assert public["ready_to_publish"] is False
    assert "publication" in public["separate_release_gates"]
    assert (
        "developer_id_signing" in public["separate_release_gates"]
    ) is requires_signing


@pytest.mark.parametrize(
    "error_condition", ["mode", "archive", "missing-gate", "version"]
)
def test_mismatched_or_incomplete_evidence_is_rejected(artifacts, error_condition):
    summary, stage, qualification, private_path = artifacts
    if error_condition == "mode":
        qualification["mode"] = "distribution"
    elif error_condition == "archive":
        qualification["artifact"]["archive_sha256"] = "2" * 64
    elif error_condition == "missing-gate":
        qualification["accepted_gates"].pop(summary.VALIDATION_GATES[-1])
    else:
        stage["binding"]["version"] = "2.0.0-" + private_path

    with pytest.raises(ValueError):
        summary.public_summary(stage, qualification)
