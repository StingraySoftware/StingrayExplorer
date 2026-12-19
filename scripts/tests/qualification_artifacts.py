"""Read-only historical package evidence and isolated copies for tooling tests.

The November Pulsar beta ZIP and its independent audit are actual package
records. They do not establish current release or Developer ID qualification.
"""

import json
from pathlib import Path
import shutil
import subprocess
import sys

import pytest

SCRIPTS = Path(__file__).resolve().parents[1]
ROOT = SCRIPTS.parent
EVIDENCE = Path("/Volumes/data/StingrayExplorer/validation-evidence")
ARCHIVE_NAME = "Stingray-Explorer-2.0.0-macos-arm64-pulsar-beta.zip"

if str(SCRIPTS) not in sys.path:
    sys.path.insert(0, str(SCRIPTS))


def require_file(path):
    if not path.is_file():
        pytest.skip(f"Required preserved real evidence unavailable: {path.name}")
    return path


def read_record(path):
    return json.loads(require_file(path).read_text())


def current_checkout_copy(directory):
    directory.mkdir()
    (directory / "src").mkdir()
    shutil.copy2(ROOT / "package.json", directory / "package.json")
    shutil.copy2(ROOT / "src" / "App.tsx", directory / "src" / "App.tsx")
    return directory


@pytest.fixture(scope="session")
def beta_package(tmp_path_factory):
    """Extract the anchored real beta once. Never modify the preserved ZIP."""
    from qualification_candidate import application_manifest, codesign
    from qualification_evidence import sha256_file

    if sys.platform != "darwin":
        pytest.skip(
            "Preserved beta requires native macOS extraction and signature verification"
        )
    archive = require_file(ROOT / "release" / ARCHIVE_NAME)
    audit_path = require_file(EVIDENCE / "pulsar-independent-audit-2026-11-16.json")
    receipt_path = require_file(EVIDENCE / "macos-pulsar-artifacts-2026-11-16.json")
    audit, receipt = read_record(audit_path), read_record(receipt_path)
    assert audit["status"] == receipt["status"] == "passed"
    assert sha256_file(receipt_path) == audit["artifact_receipt"]["sha256"]
    assert (
        sha256_file(archive)
        == audit["archive"]["sha256"]
        == receipt["archive"]["sha256"]
    )
    assert archive.stat().st_size == audit["archive"]["bytes"]
    extraction = tmp_path_factory.mktemp("actual-beta").resolve()
    try:
        subprocess.run(
            ["/usr/bin/ditto", "-x", "-k", archive, extraction], check=True, timeout=180
        )
        app = extraction / "Stingray Explorer.app"
        manifest = application_manifest(app)
        signature = codesign(app, extraction)
        assert signature["type"] == "ad-hoc"
        yield app, archive, manifest, signature, audit_path, receipt_path
        assert sha256_file(archive) == audit["archive"]["sha256"]
    finally:
        shutil.rmtree(extraction)


@pytest.fixture
def artifact(beta_package, tmp_path):
    import macos_distribution_validation as validation
    import qualification_evidence as evidence
    from types import SimpleNamespace

    app, archive, manifest, signature, _, _ = beta_package
    run = evidence.QualificationRun(
        current_checkout_copy(tmp_path / "checkout"),
        tmp_path / "evidence",
        tmp_path / "work",
    )
    backend = app / "Contents/Resources/python-backend"
    native = EVIDENCE / "nicer-native-fa1e127-2026-12-19"
    # The old Pulsar project/summary/draft files are unavailable. Exercise
    # the opaque identity gate using three preserved real native records.
    prior_sources = {
        "project": native / "nicer-native.srproj",
        "summary": native / "qualification.json",
        "draft": native / "reopened-fixed-evidence.json",
    }
    prior_paths = {
        key: tmp_path.resolve() / name for key, name in validation.PRIOR_FILES.items()
    }
    for key, path in prior_paths.items():
        shutil.copy2(require_file(prior_sources[key]), path)
    binding = {
        "mode": "rehearsal",
        "platform": "darwin",
        "architecture": "arm64",
        "app": str(app),
        "archive": str(archive),
        "archive_sha256": evidence.sha256_file(archive),
        "manifest_sha256": manifest["sha256"],
        "signature": signature,
        "notarization": None,
        "backend_executable_sha256": evidence.sha256_file(backend / "stingray-backend"),
        "backend_receipt_sha256": evidence.sha256_file(backend / "build-receipt.json"),
        "prior_pulsar": {
            **{key: str(path) for key, path in prior_paths.items()},
            "identities": {
                key: evidence.file_identity(path) for key, path in prior_paths.items()
            },
        },
    }
    return SimpleNamespace(
        binding=binding, app=app, archive=archive, run=run, prior=prior_paths
    )


@pytest.fixture(scope="session")
def prior_stage():
    """Use a genuine verified distribution stage if one is preserved locally."""
    from macos_release import verify_qualification, verify_stage

    def load(mode):
        directory = EVIDENCE / "verified-distribution-evidence" / mode
        if not (directory / "stage.json").is_file():
            pytest.skip(
                f"Complete real {mode} stage and sealed qualification are unavailable"
            )
        return verify_stage(directory), verify_qualification(directory)

    return load


@pytest.fixture
def accepted_apple_evidence():
    # Only public, sanitized evidence may be provided by a separately authorized
    # signing qualification. Never read credentials or call Apple's service.
    directory = EVIDENCE / "verified-distribution-evidence" / "distribution"
    receipt = directory / "receipts" / "notary.json"
    apple_log = directory / "receipts" / "public-notary-log.json"
    if not receipt.is_file() or not apple_log.is_file():
        pytest.skip(
            "Accepted Apple notarization receipt and public issue-free submission log are unavailable; signing/upload unauthorized"
        )
    from macos_distribution_notary import accepted_notary_receipt, _read_apple_log

    record = accepted_notary_receipt(receipt)
    content = apple_log.read_bytes()
    _read_apple_log(content, dict(record), "Stingray Explorer.app")
    return record, json.loads(content)


@pytest.fixture
def stapled_apple_evidence():
    directory = EVIDENCE / "verified-distribution-evidence" / "distribution"
    before = directory / "receipts" / "unstapled-app-manifest.json"
    after = directory / "receipts" / "stapled-app-manifest.json"
    if not before.is_file() or not after.is_file():
        pytest.skip(
            "Genuine before/after Developer ID stapled application manifests are unavailable; stapling unauthorized"
        )
    from macos_distribution_notary import _verify_staple_change

    manifests = read_record(before), read_record(after)
    _verify_staple_change(*manifests)
    return manifests
