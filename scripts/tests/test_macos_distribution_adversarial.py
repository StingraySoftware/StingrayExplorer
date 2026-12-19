"""Credential-free adversarial tests for the macOS release handoff."""

from hashlib import sha256
import importlib
import json
import os
from pathlib import Path
import shutil
import struct
import subprocess
import sys
from types import SimpleNamespace

from qualification_artifacts import (
    EVIDENCE,
    ROOT,
    current_checkout_copy,
    read_record,
    require_file,
)

import pytest

pytest_plugins = ("qualification_artifacts",)


SCRIPTS = Path(__file__).resolve().parents[1]
SIGNING_CLI = SCRIPTS / "macos_distribution_signing.py"
TEAM = "ABCDE12345"
IDENTITY = f"Developer ID Application: Fixture ({TEAM})"
P9_AUDIT_SHA256 = "d74aa078ce02186b41f6f13a8b6ef33145369497eec8dfed4812328c4cdc50c7"


@pytest.fixture
def modules():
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


def test_passing_lookalike_independent_audit_cannot_replace_anchored_bytes(modules):
    audit = require_file(EVIDENCE / "pulsar-independent-audit-2026-11-16.json")
    manifest = require_file(EVIDENCE / "macos-pulsar-artifacts-2026-11-16.json")
    assert read_record(audit)["status"] == "passed"
    with pytest.raises(ValueError, match="SHA-256|digest|identity"):
        modules.baseline.load_baseline(
            manifest,
            audit,
            expected_manifest_sha256=modules.evidence.sha256_file(manifest),
            expected_audit_sha256=P9_AUDIT_SHA256,
        )


def test_anchored_audit_refuses_changed_manifest_bytes(modules, tmp_path):
    # The complete historical qualification manifest is unavailable. Use the
    # genuine beta record to exercise the exact byte-anchor reader directly.
    original = require_file(EVIDENCE / "macos-pulsar-artifacts-2026-11-16.json")
    digest = modules.evidence.sha256_file(original)
    changed = tmp_path.resolve() / original.name
    shutil.copy2(original, changed)
    modules.baseline._checked_json(changed, expected_sha256=digest)
    changed.write_bytes(changed.read_bytes() + b"\n")
    with pytest.raises(ValueError, match="SHA-256|digest|identity"):
        modules.baseline._checked_json(changed, expected_sha256=digest)


@pytest.mark.parametrize(
    "destination_kind", ["original", "nested", "archive_sibling", "symlink"]
)
def test_baseline_copy_cannot_replace_contain_or_alias_preserved_artifacts(
    modules, beta_package, tmp_path, destination_kind
):
    original, archive, tree, signature, audit, manifest = beta_package
    output = tmp_path.resolve() / "release-staging"
    output.mkdir()
    shortcut = output / "linked-output.app"
    shortcut.symlink_to(original, target_is_directory=True)
    baseline = modules.baseline.Baseline(
        manifest=read_record(manifest),
        audit=read_record(audit),
        app=original,
        archive=archive,
        tree=tree,
        backend_receipt=read_record(
            original / "Contents/Resources/python-backend/build-receipt.json"
        ),
        source_changes=(),
        prior_pulsar=None,
        report={
            "manifest": {"path": str(manifest)},
            "audit": {"path": str(audit)},
            "app": {"signature": signature},
        },
    )
    destination = {
        "original": original,
        "nested": original / "new.app",
        "archive_sibling": archive.with_name("new.app"),
        "symlink": shortcut,
    }[destination_kind]
    with pytest.raises((FileExistsError, ValueError)):
        modules.baseline.copy_candidate(baseline, destination)
    assert modules.candidate.application_manifest(original) == tree
    assert shortcut.is_symlink()


@pytest.mark.parametrize("change", ["archive", "backend", "receipt", "architecture"])
def test_distribution_validation_rejects_artifact_drift_before_gates(
    modules, artifact, change
):
    if change == "architecture":
        artifact.binding["architecture"] = "x64"
    else:
        # Break only the saved identity of a genuine artifact, preserving its bytes.
        field = {
            "archive": "archive_sha256",
            "backend": "backend_executable_sha256",
            "receipt": "backend_receipt_sha256",
        }[change]
        artifact.binding[field] = artifact.binding["manifest_sha256"]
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
        with artifact.prior["project"].open("ab") as stream:
            stream.write(b"changed")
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
    attempt = artifact.run.execute(
        "preflight",
        lambda directory: [
            sys.executable,
            "-B",
            "-m",
            "json.tool",
            ROOT / "package.json",
        ],
        cwd=artifact.run.workdir,
        watch=(artifact.app, artifact.archive),
        timeout=20,
    )
    assert modules.evidence.process_passed(attempt)
    if failure == "absent ZIP":
        del attempt["inputs_before"][str(artifact.archive)]
        del attempt["inputs_after"][str(artifact.archive)]
    elif failure == "stale ZIP":
        attempt["inputs_before"][str(artifact.archive)] = {"sha256": "e" * 64}
        attempt["inputs_after"] = attempt["inputs_before"].copy()
    elif failure == "source drift":
        attempt["source_after"] = "f" * 64
    else:
        attempt["surviving_children"] = [attempt["pid"]]
    with pytest.raises(
        ValueError, match="stale watched input|source snapshot|owned children"
    ):
        modules.validation.verify_attempt_inputs(attempt, artifact.run, watched)


def test_rehearsal_without_portable_and_previous_project_receipts_cannot_pass(
    modules, artifact
):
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
    checkout = current_checkout_copy(tmp_path / "checkout").resolve()
    protected = tmp_path.resolve() / "preserved" / "artifact"
    protected.mkdir(parents=True)
    shutil.copy2(ROOT / "package.json", protected / "package.json")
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
    modules, artifact, mode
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

        with pytest.raises(ValueError, match="requires an actual Developer ID"):
            modules.validation.verify_artifact_inputs(artifact.run, artifact.binding)


def _copy_native(beta_package, destination):
    source = beta_package[0] / "Contents/MacOS/Stingray Explorer"
    return Path(shutil.copy2(source, destination))


def _macho_offsets(path):
    with path.open("rb") as stream:
        _, _, _, _, count, size, _, _ = struct.unpack("<8I", stream.read(32))
        commands = stream.read(size)
    offset = 0
    for _ in range(count):
        command, length = struct.unpack_from("<II", commands, offset)
        if command == 0x1D:
            signature_start, signature_size = struct.unpack_from(
                "<II", commands, offset + 8
            )
            signature_command = 32 + offset
        elif (
            command == 0x19
            and commands[offset + 8 : offset + 24].rstrip(b"\0") == b"__LINKEDIT"
        ):
            linkedit_command = 32 + offset
        offset += length
    return (
        signature_command,
        signature_start,
        signature_size,
        linkedit_command,
        32 + size,
    )


def test_macho_payload_measurement_detects_changed_scientific_bytes(
    modules, beta_package, tmp_path
):
    original = _copy_native(beta_package, tmp_path / "native")
    resigned = _copy_native(beta_package, tmp_path / "native-resigned")
    modified = _copy_native(beta_package, tmp_path / "native-modified")
    signature, start, length, linkedit, payload_offset = _macho_offsets(original)
    # Deliberately change only terminal signature bookkeeping in the copy.
    # No signing operation or fabricated Mach-O is performed.
    with resigned.open("r+b") as stream:
        stream.seek(0, os.SEEK_END)
        stream.write(b"changed-signature-data")
        extra = stream.tell() - (start + length)
        stream.seek(signature + 12)
        stream.write(struct.pack("<I", length + extra))
        stream.seek(linkedit + 48)
        segment_size = struct.unpack("<Q", stream.read(8))[0]
        stream.seek(linkedit + 48)
        stream.write(struct.pack("<Q", segment_size + extra))
    with modified.open("r+b") as stream:
        stream.seek(payload_offset)
        value = stream.read(1)
        stream.seek(payload_offset)
        stream.write(bytes([value[0] ^ 1]))
    measure = modules.signing.unsigned_content_sha256
    assert measure(original) == measure(resigned)
    assert measure(original) != measure(modified)


@pytest.mark.parametrize(
    "kind", ["foreign_architecture", "hidden_trailing_data", "wrong_signature_offset"]
)
def test_macho_identity_rejects_foreign_architecture_and_unmeasured_bytes(
    modules, beta_package, tmp_path, kind
):
    path = _copy_native(beta_package, tmp_path / "native")
    signature, start, _, _, _ = _macho_offsets(path)
    with path.open("r+b") as stream:
        if kind == "foreign_architecture":
            stream.seek(4)
            stream.write(struct.pack("<I", 0x01000007))
        elif kind == "wrong_signature_offset":
            stream.seek(signature + 8)
            stream.write(struct.pack("<I", start + 1))
        else:
            stream.seek(0, os.SEEK_END)
            stream.write(b"unmeasured payload")
    with pytest.raises(ValueError, match="Unsupported ARM64|terminal LinkEdit"):
        modules.signing.unsigned_content_sha256(path)


@pytest.mark.parametrize("hazard", ["external_symlink", "hardlink", "restricted_file"])
def test_signing_plan_refuses_paths_that_could_change_or_disclose_external_inputs(
    modules, beta_package, tmp_path, hazard
):
    app = tmp_path.resolve() / "Stingray Explorer.app"
    launcher = app / "Contents/MacOS/Stingray Explorer"
    backend = app / "Contents/Resources/python-backend/stingray-backend"
    launcher.parent.mkdir(parents=True)
    backend.parent.mkdir(parents=True)
    _copy_native(beta_package, launcher)
    shutil.copy2(beta_package[0] / "Contents/Info.plist", app / "Contents/Info.plist")
    external = _copy_native(beta_package, tmp_path.resolve() / "protected-external")
    identity = modules.evidence.sha256_file(external)
    if hazard == "external_symlink":
        backend.symlink_to("../../../../protected-external")
    elif hazard == "hardlink":
        os.link(external, backend)
    else:
        _copy_native(beta_package, backend)
        # A restricted empty pathname is deliberately introduced but never read.
        (backend.parent / ".env").mkdir()
    with pytest.raises(ValueError, match="symlink escapes|hardlinked|restricted entry"):
        modules.signing.signing_plan(app)
    assert modules.evidence.sha256_file(external) == identity


@pytest.mark.parametrize(
    "mismatch", ["submission", "archive", "cdhash", "architecture", "issue", "rejected"]
)
def test_notary_log_binds_accepted_result_to_exact_archive_submission_and_app(
    modules, accepted_apple_evidence, mismatch
):
    record, log = accepted_apple_evidence
    if mismatch == "submission":
        log["jobId"] = "0" * 36
    elif mismatch == "archive":
        log["sha256"] = "e" * 64
    elif mismatch in {"cdhash", "architecture"}:
        app_tickets = [
            ticket
            for ticket in log["ticketContents"]
            if Path(ticket["path"]).name == "Stingray Explorer.app"
            and ticket["cdhash"] == record["cdhash"]
        ]
        assert app_tickets
        for ticket in app_tickets:
            if mismatch == "cdhash":
                ticket["cdhash"] = "c" * 40
            else:
                ticket["arch"] = "x86_64"
    elif mismatch == "issue":
        log["issues"] = [
            {"severity": "error", "message": "deliberate receipt mutation"}
        ]
    else:
        log["status"] = "Invalid"
    with pytest.raises(ValueError, match="exact submission|accepted issue-free"):
        modules.notary._read_apple_log(
            json.dumps(log).encode(), record, "Stingray Explorer.app"
        )


def test_notary_log_records_hash_and_typed_facts_without_raw_response(
    modules, accepted_apple_evidence
):
    record, log = accepted_apple_evidence
    log["accountDetail"] = "untrusted generated narrative"
    content = json.dumps(log).encode()
    modules.notary._read_apple_log(content, record, "Stingray Explorer.app")
    assert record["notary_log"]["sha256"] == sha256(content).hexdigest()
    assert record["notary_log"]["ticket_cdhash"] == record["cdhash"]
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
    modules, tmp_path, accepted_apple_evidence, field, wrong_value
):
    record, _ = accepted_apple_evidence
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
def test_stapling_validation_accepts_only_added_ticket_in_ordinary_app(
    modules, stapled_apple_evidence, change
):
    before, after = stapled_apple_evidence
    ticket = next(
        entry
        for entry in after["entries"]
        if entry["path"] == modules.notary.TICKET_PATH
    )
    if change == "additional_file":
        extra = next(entry for entry in before["entries"] if entry["kind"] == "file")
        after["entries"].append({**extra, "path": "Contents/extra.dat"})
    elif change == "changed_payload":
        next(
            entry
            for entry in after["entries"]
            if entry["kind"] == "file" and entry is not ticket
        )["sha256"] = "d" * 64
    else:
        ticket["kind"] = "symlink"
    with pytest.raises(ValueError, match="beyond adding the expected ticket"):
        modules.notary._verify_staple_change(before, after)


@pytest.mark.parametrize("with_keychain", [False, True])
def test_notarization_reads_the_profile_only_from_a_named_keychain(
    modules, with_keychain
):
    mode = "explicit-keychain" if with_keychain else "default-keychain"
    receipt_path = (
        EVIDENCE
        / "verified-distribution-evidence/distribution/receipts"
        / f"public-notary-command-receipt-{mode}.json"
    )
    if not receipt_path.is_file():
        pytest.skip(
            f"Real authorized Apple notarytool submit/wait/log command evidence for {mode} is unavailable"
        )
    record = read_record(receipt_path)
    commands = record["commands"]
    assert [command[2] for command in commands] == ["submit", "wait", "log"]
    for command in commands:
        assert command[command.index("--keychain-profile") + 1] == record["profile"]
        if with_keychain:
            assert command[command.index("--keychain") + 1] == record["named_keychain"]
        else:
            assert "--keychain" not in command


def test_notarization_refuses_a_keychain_option_that_is_not_a_keychain(
    modules, tmp_path
):
    if sys.platform != "darwin":
        pytest.skip("Native macOS authorization prerequisite")
    looks_like_key = tmp_path / "package.json"
    shutil.copy2(ROOT / "package.json", looks_like_key)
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
