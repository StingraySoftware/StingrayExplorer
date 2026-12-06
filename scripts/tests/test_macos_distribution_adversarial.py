"""Credential-free adversarial tests for the macOS release handoff."""

from hashlib import sha256
import importlib
import json
import os
from pathlib import Path
import plistlib
import struct
import subprocess
import sys
from types import SimpleNamespace

import pytest


SCRIPTS = Path(__file__).resolve().parents[1]
SIGNING_CLI = SCRIPTS / "macos_distribution_signing.py"
TEAM = "ABCDE12345"
IDENTITY = f"Developer ID Application: Fixture ({TEAM})"
P9_AUDIT_SHA256 = "d74aa078ce02186b41f6f13a8b6ef33145369497eec8dfed4812328c4cdc50c7"
SUBMISSION = "bff7c42c-0111-4040-9011-000012345678"
CDHASH = "f" * 40


@pytest.fixture
def modules(monkeypatch):
    monkeypatch.syspath_prepend(str(SCRIPTS))
    return SimpleNamespace(
        baseline=importlib.import_module("macos_distribution_baseline"),
        candidate=importlib.import_module("qualification_candidate"),
        evidence=importlib.import_module("qualification_evidence"),
        notary=importlib.import_module("macos_distribution_notary"),
        release=importlib.import_module("macos_release"),
        signing=importlib.import_module("macos_distribution_signing"),
        validation=importlib.import_module("macos_distribution_validation"),
    )


def write_json(path, data):
    payload = json.dumps(data).encode()
    path.write_bytes(payload)
    return sha256(payload).hexdigest()


@pytest.mark.parametrize(
    ("stage", "authorizations"),
    [
        ("sign", ()),
        ("notarize-submit", ()),
        ("notarize-submit", ("--authorize-credential-use",)),
        ("notarize-submit", ("--authorize-upload",)),
        ("staple", ()),
    ],
)
def test_actions_stop_at_each_required_authorization_before_accessing_inputs(
    tmp_path, stage, authorizations
):
    missing_app = tmp_path / "missing-input.app"
    missing_zip = tmp_path / "missing-input.zip"
    missing_evidence = tmp_path / "missing-notary-receipt.json"
    new_app = tmp_path / "new-output.app"
    new_report = tmp_path / "new-report.json"
    arguments = {
        "sign": [
            "--source-app",
            missing_app,
            "--source-tree-sha256",
            "0" * 64,
            "--output-app",
            new_app,
            "--team-id",
            TEAM,
            "--identity",
            IDENTITY,
            "--report",
            new_report,
        ],
        "notarize-submit": [
            "--app",
            missing_app,
            "--archive",
            missing_zip,
            "--team-id",
            TEAM,
            "--keychain-profile",
            "test-only-profile-not-in-keychain",
            "--receipt",
            new_report,
        ],
        "staple": [
            "--app",
            missing_app,
            "--output-app",
            new_app,
            "--notary-receipt",
            missing_evidence,
            "--team-id",
            TEAM,
            "--report",
            new_report,
        ],
    }[stage]
    result = subprocess.run(
        [sys.executable, "-B", SIGNING_CLI, stage, *arguments, *authorizations],
        cwd=tmp_path,
        capture_output=True,
        text=True,
        timeout=20,
        check=False,
    )

    assert result.returncode != 0
    assert "authoriz" in (result.stdout + result.stderr).lower()
    assert list(tmp_path.iterdir()) == []


def test_passing_lookalike_independent_audit_cannot_replace_anchored_bytes(
    modules, tmp_path
):
    manifest = tmp_path / "qualification-manifest.json"
    manifest_digest = write_json(manifest, {"status": "passed"})
    audit = tmp_path / "audit.json"
    write_json(
        audit,
        {
            "schema": modules.baseline.AUDIT_SCHEMA,
            "status": "passed",
            "qualification_status": "passed",
            "findings": [],
            "preservation": {"every_record_matches": True},
            "manifest": {"path": str(manifest), "sha256": manifest_digest},
        },
    )
    with pytest.raises(ValueError, match="SHA-256|digest|identity"):
        modules.baseline.load_baseline(
            manifest,
            audit,
            expected_manifest_sha256=manifest_digest,
            expected_audit_sha256=P9_AUDIT_SHA256,
        )


def test_anchored_audit_refuses_changed_manifest_bytes(modules, tmp_path):
    manifest = tmp_path / "qualification-manifest.json"
    original_digest = write_json(manifest, {"status": "passed", "finding": "original"})
    audit = tmp_path / "audit.json"
    audit_digest = write_json(
        audit,
        {
            "schema": modules.baseline.AUDIT_SCHEMA,
            "status": "passed",
            "qualification_status": "passed",
            "findings": [],
            "preservation": {"every_record_matches": True},
            "manifest": {"path": str(manifest), "sha256": original_digest},
        },
    )
    write_json(manifest, {"status": "passed", "finding": "modified"})
    with pytest.raises(ValueError, match="SHA-256|digest|identity"):
        modules.baseline.load_baseline(
            manifest,
            audit,
            expected_manifest_sha256=original_digest,
            expected_audit_sha256=audit_digest,
        )


@pytest.mark.parametrize(
    "destination_kind", ["original", "nested", "archive_sibling", "symlink"]
)
def test_baseline_copy_cannot_replace_contain_or_alias_preserved_artifacts(
    modules, tmp_path, destination_kind
):
    original = tmp_path / "package9" / "Stingray Explorer.app"
    original.mkdir(parents=True)
    sentinel = original / "preserved.txt"
    sentinel.write_text("immutable Package 9 payload")
    manifest = tmp_path / "evidence" / "qualification-manifest.json"
    manifest.parent.mkdir()
    output = tmp_path / "release-staging"
    output.mkdir()
    shortcut = output / "linked-output.app"
    shortcut.symlink_to(original, target_is_directory=True)
    fake_baseline = SimpleNamespace(
        app=original,
        archive=original.with_name("previous.zip"),
        report={"manifest": {"path": str(manifest)}, "audit": {"path": str(manifest)}},
        protected_roots=(),
    )
    destination = {
        "original": original,
        "nested": original / "new.app",
        "archive_sibling": original.with_name("new.app"),
        "symlink": shortcut,
    }[destination_kind]
    with pytest.raises((FileExistsError, ValueError)):
        modules.baseline.copy_candidate(fake_baseline, destination)
    assert list(original.iterdir()) == [sentinel]
    assert sentinel.read_text() == "immutable Package 9 payload"
    assert shortcut.is_symlink()


@pytest.fixture
def artifact(modules, tmp_path):
    source_root = tmp_path / "checkout"
    source_root.mkdir()
    output = tmp_path / "evidence"
    output.mkdir()
    app = tmp_path / "Stingray Explorer.app"
    backend = app / "Contents" / "Resources" / "python-backend"
    backend.mkdir(parents=True)
    launchers = app / "Contents" / "MacOS"
    launchers.mkdir()
    (launchers / "Stingray Explorer").write_bytes(b"fixture launcher")
    executable = backend / "stingray-backend"
    executable.write_bytes(b"fixture backend executable")
    receipt = backend / "build-receipt.json"
    receipt.write_bytes(b'{"build":"fixture"}')
    archive = tmp_path / "Stingray-Explorer.zip"
    archive.write_bytes(b"fixture ZIP identity for isolated gate checks")
    prior_paths = {
        key: tmp_path / name for key, name in modules.validation.PRIOR_FILES.items()
    }
    for key, path in prior_paths.items():
        path.write_text(f'{{"role":"{key}"}}')
    binding = {
        "mode": "rehearsal",
        "platform": "darwin",
        "architecture": "arm64",
        "app": str(app),
        "archive": str(archive),
        "archive_sha256": modules.evidence.sha256_file(archive),
        "manifest_sha256": modules.candidate.application_manifest(app)["sha256"],
        "signature": {"type": "ad-hoc", "cdhash": CDHASH},
        "notarization": None,
        "backend_executable_sha256": modules.evidence.sha256_file(executable),
        "backend_receipt_sha256": modules.evidence.sha256_file(receipt),
        "prior_pulsar": {
            **{key: str(path) for key, path in prior_paths.items()},
            "identities": {
                key: modules.evidence.file_identity(path)
                for key, path in prior_paths.items()
            },
        },
    }
    run = SimpleNamespace(
        root=source_root,
        output=output,
        workdir=tmp_path,
        metadata={"source": {"sha256": "b" * 64}},
        require_current=lambda: None,
        attempts=lambda gate: (),
    )
    return SimpleNamespace(
        binding=binding, app=app, archive=archive, run=run, prior=prior_paths
    )


@pytest.mark.parametrize("change", ["archive", "backend", "receipt", "architecture"])
def test_distribution_validation_rejects_artifact_drift_before_gates(
    modules, artifact, change
):
    if change == "architecture":
        artifact.binding["architecture"] = "x64"
    else:
        backend = artifact.app / "Contents" / "Resources" / "python-backend"
        path = {
            "archive": artifact.archive,
            "backend": backend / "stingray-backend",
            "receipt": backend / "build-receipt.json",
        }[change]
        with path.open("ab") as stream:
            stream.write(b"changed")
    with pytest.raises(ValueError, match="changed|platform or architecture"):
        modules.validation.verify_artifact_inputs(artifact.run, artifact.binding)


@pytest.mark.parametrize("change", ["swapped", "linked", "modified"])
def test_prior_project_reopen_requires_exact_project_summary_and_draft(
    modules, artifact, change
):
    prior = artifact.binding["prior_pulsar"]
    if change == "swapped":
        prior["summary"], prior["draft"] = prior["draft"], prior["summary"]
    elif change == "linked":
        redirects = artifact.prior["project"].parent / "redirects"
        redirects.mkdir()
        shortcut = redirects / artifact.prior["project"].name
        shortcut.symlink_to(artifact.prior["project"])
        prior["project"] = str(shortcut)
    else:
        artifact.prior["project"].write_text('{"role":"changed"}')
    with pytest.raises(ValueError, match="differs|canonical|filename"):
        modules.validation.prior_project_inputs(artifact.binding)


@pytest.mark.parametrize(
    "failure", ["absent ZIP", "stale ZIP", "source drift", "unclean exit"]
)
def test_gate_requires_current_source_exact_app_zip_and_clean_exit(
    modules, artifact, failure
):
    watched = {
        str(path): modules.evidence.path_identity(path)
        for path in (artifact.app, artifact.archive)
    }
    source_digest = artifact.run.metadata["source"]["sha256"]
    attempt = {
        "exit_code": 0,
        "pid": 2,
        "timed_out": False,
        "interrupted": False,
        "leaked_children": [],
        "surviving_children": [],
        "observed_children": [],
        "source_before": source_digest,
        "source_after": source_digest,
        "inputs_before": watched.copy(),
        "inputs_after": watched.copy(),
    }
    if failure == "absent ZIP":
        del attempt["inputs_before"][str(artifact.archive)]
        del attempt["inputs_after"][str(artifact.archive)]
    elif failure == "stale ZIP":
        attempt["inputs_before"][str(artifact.archive)] = {"sha256": "e" * 64}
        attempt["inputs_after"] = attempt["inputs_before"].copy()
    elif failure == "source drift":
        attempt["source_after"] = "f" * 64
    else:
        attempt["surviving_children"] = [3]
    with pytest.raises(
        ValueError, match="stale watched input|source snapshot|owned children"
    ):
        modules.validation.verify_attempt_inputs(attempt, artifact.run, watched)


def test_rehearsal_without_portable_and_previous_project_receipts_cannot_pass(
    modules, artifact, monkeypatch
):
    # The collector under test must reject missing execution receipts even
    # after the signature check is satisfied for this synthetic artifact.
    monkeypatch.setattr(
        modules.validation, "codesign", lambda *_: artifact.binding["signature"]
    )
    report = modules.validation.collect_validation(
        artifact.run, binding=artifact.binding
    )
    assert report["mode"] == "rehearsal"
    assert report["status"] == "failed"
    assert report["accepted_gates"] == {}
    assert report["publication"] == "pending"
    for gate in (
        modules.validation.PORTABLE_GATE,
        modules.validation.PREVIOUS_PROJECT_GATE,
    ):
        assert gate in report["required_gates"]
        assert any(finding.startswith(gate + ":") for finding in report["findings"])


@pytest.mark.parametrize("kind", ["in_checkout", "protected_ancestor", "output_link"])
def test_stage_destination_refuses_checkout_overlap_and_symlink_alias(
    modules, tmp_path, kind
):
    checkout = tmp_path / "checkout"
    checkout.mkdir()
    protected = tmp_path / "preserved" / "artifact"
    protected.mkdir(parents=True)
    output_link = tmp_path / "output-link"
    output_link.symlink_to(protected, target_is_directory=True)
    requested = {
        "in_checkout": checkout / "stage",
        "protected_ancestor": protected.parent / ".." / "preserved",
        "output_link": output_link / "stage",
    }[kind]
    with pytest.raises(ValueError, match="overlap|exists|symlink|redirect"):
        modules.release.fresh_output(requested, (protected,), checkout=checkout)
    assert not (protected / "stage").exists()


@pytest.mark.parametrize("mode", ["rehearsal", "distribution", "foreign_notarization"])
def test_stage_labels_cannot_turn_ad_hoc_into_public_acceptance(
    modules, artifact, monkeypatch, mode
):
    if mode == "rehearsal":
        with pytest.raises(ValueError, match="Rehearsal cannot declare"):
            modules.release.artifact_signature(artifact.app, mode=mode, team_id=TEAM)
    elif mode == "foreign_notarization":
        artifact.binding["notarization"] = {"status": "accepted-and-stapled"}
        with pytest.raises(ValueError, match="ad-hoc rehearsal cannot carry"):
            modules.validation.verify_artifact_inputs(artifact.run, artifact.binding)
    else:
        artifact.binding["mode"] = mode

        def must_not_verify_developer_id(*_):
            pytest.fail("An ad-hoc artifact was sent to the Developer ID branch")

        monkeypatch.setattr(
            modules.signing, "verify_developer_signature", must_not_verify_developer_id
        )
        with pytest.raises(ValueError, match="requires an actual Developer ID"):
            modules.validation.verify_artifact_inputs(artifact.run, artifact.binding)


def make_macho(
    path, payload, signature_length=16, *, cpu=0x0100000C, signature_offset_shift=0
):
    """Build the exact minimal header regions the signing normalizer inspects."""
    command_size = 72 + 16
    data_start = 32 + command_size + len(payload)
    signature = bytes.fromhex("fade0cc0") + b"\0" * (signature_length - 4)
    header = struct.pack("<8I", 0xFEEDFACF, cpu, 0, 2, 2, command_size, 0, 0)
    linkedit = struct.pack(
        "<II16sQQQQIIII",
        0x19,
        72,
        b"__LINKEDIT",
        0x100000000,
        4096 + signature_length,
        32 + command_size,
        len(payload) + signature_length,
        1,
        1,
        0,
        0,
    )
    signature_command = struct.pack(
        "<4I",
        0x1D,
        16,
        data_start + signature_offset_shift,
        signature_length,
    )
    path.write_bytes(header + linkedit + signature_command + payload + signature)


def test_macho_payload_measurement_detects_changed_scientific_bytes(modules, tmp_path):
    original = tmp_path / "native"
    resigned = tmp_path / "native-resigned"
    modified = tmp_path / "native-modified"
    make_macho(original, b"science-A")
    make_macho(resigned, b"science-A", signature_length=48)
    make_macho(modified, b"science-B", signature_length=48)
    measure = modules.signing.unsigned_content_sha256
    assert measure(original) == measure(resigned)
    assert measure(original) != measure(modified)


@pytest.mark.parametrize(
    "kind", ["foreign_architecture", "hidden_trailing_data", "wrong_signature_offset"]
)
def test_macho_identity_rejects_foreign_architecture_and_unmeasured_bytes(
    modules, tmp_path, kind
):
    path = tmp_path / "native"
    cpu = 0x01000007 if kind == "foreign_architecture" else 0x0100000C
    make_macho(
        path,
        b"code",
        cpu=cpu,
        signature_offset_shift=int(kind == "wrong_signature_offset"),
    )
    if kind == "hidden_trailing_data":
        with path.open("ab") as stream:
            stream.write(b"unmeasured payload")
    with pytest.raises(ValueError, match="Unsupported ARM64|terminal LinkEdit"):
        modules.signing.unsigned_content_sha256(path)


@pytest.mark.parametrize("hazard", ["external_symlink", "hardlink", "restricted_file"])
def test_signing_plan_refuses_paths_that_could_change_or_disclose_external_inputs(
    modules, tmp_path, hazard
):
    app = tmp_path / "Stingray Explorer.app"
    launcher = app / "Contents" / "MacOS" / "Launcher"
    backend = app / "Contents" / "Resources" / "python-backend" / "stingray-backend"
    launcher.parent.mkdir(parents=True)
    backend.parent.mkdir(parents=True)
    make_macho(launcher, b"launcher")
    with (app / "Contents" / "Info.plist").open("wb") as stream:
        plistlib.dump(
            {
                "CFBundleExecutable": launcher.name,
                "CFBundleIdentifier": "com.stingray.explorer",
                "CFBundleShortVersionString": "2.0.0",
                "LSMinimumSystemVersion": "13.0",
            },
            stream,
        )
    external = tmp_path / "protected-external"
    make_macho(external, b"external payload")
    if hazard == "external_symlink":
        backend.symlink_to("../../../../protected-external")
    elif hazard == "hardlink":
        os.link(external, backend)
    else:
        make_macho(backend, b"backend")
        (backend.parent / ".env").touch()
    with pytest.raises(ValueError, match="symlink escapes|hardlinked|restricted entry"):
        modules.signing.signing_plan(app)
    assert external.read_bytes().endswith(bytes.fromhex("fade0cc0") + b"\0" * 12)


def apple_log():
    return {
        "jobId": SUBMISSION,
        "sha256": "a" * 64,
        "status": "Accepted",
        "statusCode": 0,
        "issues": None,
        "ticketContents": [
            {
                "path": "Fixture.zip/Stingray Explorer.app",
                "arch": "arm64",
                "digestAlgorithm": "SHA-256",
                "cdhash": CDHASH,
            }
        ],
    }


@pytest.mark.parametrize(
    "mismatch", ["submission", "archive", "cdhash", "architecture", "issue", "rejected"]
)
def test_notary_log_binds_accepted_result_to_exact_archive_submission_and_app(
    modules, mismatch
):
    record = {"submission_id": SUBMISSION, "archive_sha256": "a" * 64, "cdhash": CDHASH}
    log = apple_log()
    if mismatch == "submission":
        log["jobId"] = "0" * 36
    elif mismatch == "archive":
        log["sha256"] = "e" * 64
    elif mismatch == "cdhash":
        log["ticketContents"][0]["cdhash"] = "c" * 40
    elif mismatch == "architecture":
        log["ticketContents"][0]["arch"] = "x86_64"
    elif mismatch == "issue":
        log["issues"] = [{"severity": "error", "message": "fixture only"}]
    else:
        log["status"] = "Invalid"
    with pytest.raises(ValueError, match="exact submission|accepted issue-free"):
        modules.notary._read_apple_log(
            json.dumps(log).encode(), record, "Stingray Explorer.app"
        )


def test_notary_log_records_hash_and_typed_facts_without_raw_response(modules):
    record = {"submission_id": SUBMISSION, "archive_sha256": "a" * 64, "cdhash": CDHASH}
    log = apple_log()
    log["accountDetail"] = "untrusted generated narrative"
    content = json.dumps(log).encode()
    modules.notary._read_apple_log(content, record, "Stingray Explorer.app")
    assert record["notary_log"]["sha256"] == sha256(content).hexdigest()
    assert record["notary_log"]["ticket_cdhash"] == CDHASH
    assert "untrusted generated narrative" not in json.dumps(record)


@pytest.mark.parametrize(
    ("field", "wrong_value"),
    [
        ("submit_exit_code", "0"),
        ("wait_exit_code", 1),
        ("log_exit_code", False),
        ("app_tree_sha256", "wrong"),
    ],
)
def test_accepted_notary_receipt_requires_typed_process_exit_and_exact_bindings(
    modules, tmp_path, field, wrong_value
):
    record = {
        "schema": modules.notary.NOTARY_SCHEMA,
        "status": "accepted",
        "submission_id": SUBMISSION,
        "team_id": TEAM,
        "cdhash": CDHASH,
        "archive_sha256": "a" * 64,
        "archive_bytes": 123,
        "app_tree_sha256": "b" * 64,
        "submit_exit_code": 0,
        "wait_exit_code": 0,
        "log_exit_code": 0,
    }
    modules.notary._read_apple_log(
        json.dumps(apple_log()).encode(), record, "Stingray Explorer.app"
    )
    receipt = tmp_path / "notary.json"
    write_json(receipt, record)
    assert modules.notary.accepted_notary_receipt(receipt) == record
    record[field] = wrong_value
    write_json(receipt, record)
    with pytest.raises(ValueError, match="complete accepted Apple"):
        modules.notary.accepted_notary_receipt(receipt)


@pytest.mark.parametrize(
    "change", ["additional_file", "changed_payload", "symlink_ticket"]
)
def test_stapling_validation_accepts_only_added_ticket_in_ordinary_app(modules, change):
    payload = {
        "path": "Contents/Resources/app.asar",
        "kind": "file",
        "sha256": "a" * 64,
    }
    ticket = {
        "path": modules.notary.TICKET_PATH,
        "kind": "file",
        "size": 128,
        "sha256": "c" * 64,
    }
    before = {"entries": [payload]}
    after = {"entries": [dict(payload), ticket]}
    if change == "additional_file":
        after["entries"].append({"path": "Contents/extra.dat", "kind": "file"})
    elif change == "changed_payload":
        after["entries"][0]["sha256"] = "d" * 64
    else:
        ticket["kind"] = "symlink"
    with pytest.raises(ValueError, match="beyond adding the expected ticket"):
        modules.notary._verify_staple_change(before, after)


@pytest.mark.parametrize("with_keychain", [False, True])
def test_notarization_reads_the_profile_only_from_a_named_keychain(
    modules, tmp_path, monkeypatch, with_keychain
):
    notary = modules.notary
    app = tmp_path / "Stingray Explorer.app"
    app.mkdir()
    archive = tmp_path / "submission.zip"
    archive.write_bytes(b"zip")
    keychain = tmp_path / "signing.keychain-db"
    keychain.write_bytes(b"keychain")
    manifest = {"sha256": "a" * 64, "entries": []}
    signature = {"cdhash": CDHASH}
    identity = {"sha256": "b" * 64, "bytes": 3}
    commands = []

    def execute(command, *, cwd, timeout, record=None, phase=None):
        commands.append(command)
        output = {
            "submit": json.dumps({"id": SUBMISSION}),
            "wait": json.dumps({"id": SUBMISSION, "status": "Accepted"}),
            "log": "{}",
        }[phase]
        return SimpleNamespace(returncode=0, stdout=output.encode())

    monkeypatch.setattr(notary, "native_platform", lambda: ("darwin", "arm64"))
    monkeypatch.setattr(notary, "_verified_app", lambda path, team: (signature, manifest))
    monkeypatch.setattr(
        notary,
        "_verified_submission_zip",
        lambda *arguments: (archive, identity),
    )
    monkeypatch.setattr(notary, "_execute", execute)
    monkeypatch.setattr(notary, "_read_apple_log", lambda raw, record, name: None)
    monkeypatch.setattr(notary, "file_identity", lambda path: identity)
    monkeypatch.setattr(notary, "application_manifest", lambda path: manifest)
    receipt = tmp_path / "notary.json"
    args = SimpleNamespace(
        authorize_credential_use=True,
        authorize_upload=True,
        team_id=TEAM,
        keychain_profile="stingray-explorer-ci",
        keychain=keychain if with_keychain else None,
        app=app,
        archive=archive,
        receipt=receipt,
    )

    notary._notarize(args)

    assert json.loads(receipt.read_text())["status"] == "accepted"
    assert [command[2] for command in commands] == ["submit", "wait", "log"]
    for command in commands:
        assert command[command.index("--keychain-profile") + 1] == "stingray-explorer-ci"
        if with_keychain:
            assert command[command.index("--keychain") + 1] == keychain.resolve()
        else:
            assert "--keychain" not in command


def test_notarization_refuses_a_keychain_option_that_is_not_a_keychain(
    modules, tmp_path, monkeypatch
):
    monkeypatch.setattr(modules.notary, "native_platform", lambda: ("darwin", "arm64"))
    looks_like_key = tmp_path / "notary-api.p8"
    looks_like_key.write_text("not a keychain")
    args = SimpleNamespace(
        authorize_credential_use=True,
        authorize_upload=True,
        team_id=TEAM,
        keychain_profile="stingray-explorer-ci",
        keychain=looks_like_key,
        app=tmp_path / "missing.app",
        archive=tmp_path / "missing.zip",
        receipt=tmp_path / "notary.json",
    )
    with pytest.raises(ValueError, match="keychain-db"):
        modules.notary._notarize(args)
    assert not (tmp_path / "notary.json").exists()
