#!/usr/bin/env python3
"""Prepare and qualify a macOS arm64 ZIP derived from an audited candidate."""

from __future__ import annotations

import argparse
from dataclasses import dataclass
import os
from pathlib import Path
import platform
import shutil
import subprocess
import sys
import xml.etree.ElementTree as ET

from qualification_candidate import (
    app_paths,
    application_manifest,
    codesign,
    object_digest,
    verify_archive_members,
)
from qualification_evidence import (
    QualificationRun,
    clean_environment,
    file_identity,
    load_json,
    resolve_executable,
    save_json,
    sha256_file,
)


ROOT = Path(__file__).resolve().parents[1]
STAGE_SCHEMA = "stingray-explorer.macos-zip-stage.v1"
STAGE_NAME = "stage.json"
QUALIFICATION_NAME = "distribution-qualification.json"
APP_NAME = "Stingray Explorer.app"
RELEASE_MODES = ("rehearsal", "distribution")


@dataclass(frozen=True)
class BaselineInput:
    manifest: Path
    audit: Path
    manifest_sha256: str
    audit_sha256: str
    historical_source_root: Path | None = None


def require(condition, message):
    if not condition:
        raise ValueError(message)


def public_file(path, suffix):
    path = Path(path)
    require(
        path.suffix == suffix
        and not path.name.lower().startswith((".env", "credentials", "secrets"))
        and path.is_file()
        and not path.is_symlink(),
        f"Expected a regular {suffix} file: {path}",
    )
    return path.resolve(strict=True)


def checked_baseline(inputs):
    from macos_distribution_baseline import load_baseline

    return load_baseline(
        inputs.manifest,
        inputs.audit,
        source_root=ROOT,
        historical_source_root=inputs.historical_source_root,
        expected_manifest_sha256=inputs.manifest_sha256,
        expected_audit_sha256=inputs.audit_sha256,
    )


def fresh_output(path, protected, *, checkout=ROOT):
    """Reject an existing output or any output under protected directories."""
    requested = Path(path).absolute()
    require(not os.path.lexists(requested), f"Stage output already exists: {requested}")
    target = requested.resolve()
    for boundary in (checkout, *protected):
        boundary = Path(boundary).resolve()
        require(
            not target.is_relative_to(boundary) and not boundary.is_relative_to(target),
            f"Stage output overlaps protected input {boundary}",
        )
    return target


def owned_path(stage, relative):
    location = stage / relative
    require(
        location.resolve(strict=True) == location and location.is_relative_to(stage),
        f"Stage artifact is missing, redirected or unowned: {relative}",
    )
    return location


def apple_tool(command, *, cwd, log=None):
    if log is None:
        return subprocess.run(
            command,
            cwd=cwd,
            env=clean_environment(),
            check=True,
            text=True,
            stdout=subprocess.PIPE,
            stderr=subprocess.STDOUT,
        ).stdout
    with log.open("x", encoding="utf-8") as output:
        subprocess.run(
            command,
            cwd=cwd,
            env=clean_environment(),
            check=True,
            text=True,
            stdout=output,
            stderr=subprocess.STDOUT,
        )
    return None


def bundle_info(app):
    import plistlib

    info = app / "Contents/Info.plist"
    require(info.is_file() and not info.is_symlink(), "Missing application Info.plist")
    with info.open("rb") as stream:
        plist = plistlib.load(stream)
    result = {
        "identifier": plist["CFBundleIdentifier"],
        "version": plist["CFBundleShortVersionString"],
        "build": plist["CFBundleVersion"],
        "declared_macos_minimum": plist["LSMinimumSystemVersion"],
    }
    require(
        result["identifier"] == "com.stingray.explorer",
        "Unexpected application identifier",
    )
    for name in ("version", "build"):
        require(
            result[name]
            and all(
                part.isascii() and part.isdecimal() for part in result[name].split(".")
            ),
            f"Invalid bundle {name}",
        )
    launcher, asar, backend = app_paths(app, "darwin")
    frozen = backend / "stingray-backend"
    for executable in (launcher, frozen):
        require(
            executable.is_file() and os.access(executable, os.X_OK),
            f"Non-executable {executable}",
        )
        arch = apple_tool(
            ["/usr/bin/lipo", "-archs", executable], cwd=app.parent
        ).split()
        require(arch == ["arm64"], f"Expected a native arm64 executable: {executable}")
    return result, {
        "launcher_sha256": sha256_file(launcher),
        "asar_sha256": sha256_file(asar),
        "backend_executable_sha256": sha256_file(frozen),
        "backend_receipt_sha256": sha256_file(backend / "build-receipt.json"),
    }


def baseline_record(inputs, baseline):
    return {
        "manifest": str(inputs.manifest.resolve()),
        "audit": str(inputs.audit.resolve()),
        "manifest_sha256": inputs.manifest_sha256,
        "audit_sha256": inputs.audit_sha256,
        "historical_source_root": (
            str(inputs.historical_source_root.resolve())
            if inputs.historical_source_root
            else None
        ),
        "app_tree_sha256": baseline.tree["sha256"],
        "archive_sha256": sha256_file(baseline.archive),
    }


def baseline_input(record):
    return BaselineInput(
        Path(record["manifest"]),
        Path(record["audit"]),
        record["manifest_sha256"],
        record["audit_sha256"],
        Path(record["historical_source_root"])
        if record.get("historical_source_root")
        else None,
    )


def compare_candidate(app, tree, baseline, *, mode):
    if mode == "rehearsal":
        require(
            tree == baseline.tree,
            "Rehearsal payload differs from Package 9's application",
        )
        return {
            "scope": "exact-package-9-app",
            "application_tree_sha256": tree["sha256"],
        }
    from macos_distribution_signing import payload_sha256

    expected = payload_sha256(baseline.app)
    current = payload_sha256(app, stapled=True)
    require(expected == current, "Signed application payload differs from Package 9")
    return {
        "scope": "package-9-payload-with-distribution-signatures",
        "payload_sha256": current,
    }


def artifact_signature(app, *, mode, team_id):
    if mode == "rehearsal":
        require(team_id is None, "Rehearsal cannot declare a Developer ID team")
        return codesign(app, app.parent)
    from macos_distribution_signing import verify_developer_signature

    return verify_developer_signature(app, team_id)


def validate_transition(stage, app, tree, signature, baseline, payload, team_id):
    """Bind the final App to signing, the notarized transport and the stapled ticket."""
    from macos_distribution_notary import (
        TICKET_PATH,
        accepted_notary_receipt,
        validated_staple_receipt,
    )

    signing_path = owned_path(stage, "receipts/signing.json")
    notary_path = owned_path(stage, "receipts/notary.json")
    staple_path = owned_path(stage, "receipts/staple.json")
    signing = load_json(signing_path)
    notary = accepted_notary_receipt(notary_path)
    staple = validated_staple_receipt(staple_path)
    require(
        signing.get("schema") == "stingray-explorer.macos-distribution-signing.v1"
        and signing.get("kind") == "developer-id"
        and signing.get("source_tree_sha256") == baseline.tree["sha256"]
        and signing.get("payload_sha256") == payload["payload_sha256"],
        "Developer ID signing receipt is missing or belongs to a different candidate",
    )
    expected_team = (
        signing.get("signature", {}).get("team_id"),
        notary["team_id"],
        staple["team_id"],
    )
    expected_code = (
        signing.get("signature", {}).get("cdhash"),
        notary["cdhash"],
        staple["cdhash"],
    )
    require(
        all(value == team_id for value in expected_team)
        and all(value == signature["cdhash"] for value in expected_code),
        "Signing, notarization and stapling disagree with the final Developer ID signature",
    )
    require(
        signing.get("app_tree_sha256")
        == notary["app_tree_sha256"]
        == staple["before_app_tree_sha256"]
        and staple["after_app_tree_sha256"] == tree["sha256"]
        and staple["notary_receipt_sha256"] == sha256_file(notary_path)
        and staple["submission_id"] == notary["submission_id"],
        "Signing, notarization or stapling receipt belongs to a different App or submission",
    )
    transport = owned_path(stage, "receipts/notary-transport.zip")
    require(
        sha256_file(transport) == notary["archive_sha256"]
        and transport.stat().st_size == notary["archive_bytes"]
        and staple["archive_sha256"] == notary["archive_sha256"],
        "The notarization transport archive differs from Apple's submission receipt",
    )
    ticket = app / TICKET_PATH
    require(
        sha256_file(ticket) == staple["ticket_sha256"], "Stapled ticket bytes differ"
    )
    pre_staple_entries = [
        entry for entry in tree["entries"] if entry["path"] != TICKET_PATH
    ]
    require(
        len(pre_staple_entries) + 1 == len(tree["entries"])
        and object_digest(pre_staple_entries) == signing["app_tree_sha256"],
        "Removing the ticket does not reproduce the signed submission tree",
    )
    verify_archive_members(transport, app.name, pre_staple_entries, "darwin")
    apple_tool(["/usr/bin/xcrun", "stapler", "validate", app], cwd=stage)
    return {
        "submission_id": notary["submission_id"],
        "status": "accepted-and-stapled",
        "team_id": team_id,
        "cdhash": signature["cdhash"],
        "app_tree_sha256": tree["sha256"],
        "ticket_sha256": staple["ticket_sha256"],
        "transport_sha256": notary["archive_sha256"],
        "signing_receipt": file_identity(signing_path),
        "notary_receipt": file_identity(notary_path),
        "staple_receipt": file_identity(staple_path),
    }


def prior_inputs(stage, baseline, *, copy):
    facts = {}
    for key in ("project", "summary", "draft"):
        original = getattr(baseline.prior_pulsar, key)
        name = original.name
        destination = stage / "prior-pulsar" / name
        if copy:
            shutil.copy2(original, destination)
        else:
            destination = owned_path(stage, Path("prior-pulsar") / name)
        require(
            file_identity(destination) == baseline.prior_pulsar.identities[key],
            f"Staged Package 9 Pulsar {key} differs from its audited source",
        )
        facts[key] = str(destination)
    return {**facts, "identities": baseline.prior_pulsar.identities}


def describe_payload(stage, baseline, *, mode, team_id, known_tree=None):
    packaged = owned_path(stage, Path("payload") / APP_NAME)
    extracted = owned_path(stage, Path("extracted") / APP_NAME)
    packaged_tree = application_manifest(packaged)
    if known_tree is not None:
        require(packaged_tree == known_tree, "Candidate changed while being archived")
    info, application = bundle_info(packaged)
    require(
        bundle_info(extracted) == (info, application),
        "Extracted application identity differs",
    )
    package_name = f"Stingray-Explorer-{info['version']}-macos-arm64"
    suffix = "-rehearsal.zip" if mode == "rehearsal" else ".zip"
    archive = owned_path(stage, Path("archive") / (package_name + suffix))
    require(
        application_manifest(extracted) == packaged_tree,
        "ZIP extraction differs from its staged App",
    )
    verify_archive_members(archive, packaged.name, packaged_tree["entries"], "darwin")
    payload = compare_candidate(packaged, packaged_tree, baseline, mode=mode)
    signature = artifact_signature(packaged, mode=mode, team_id=team_id)
    extracted_signature = artifact_signature(extracted, mode=mode, team_id=team_id)
    require(
        signature == extracted_signature,
        "Extracted code signature differs from the staged App",
    )
    # The receipt describes the raw PyInstaller runtime. Its immutable bytes remain
    # the backend source/dependencies anchor after code signing changes Mach-O bytes.
    original_receipt = app_paths(baseline.app, "darwin")[2] / "build-receipt.json"
    require(
        application["backend_receipt_sha256"] == sha256_file(original_receipt),
        "Bundled backend receipt changed from the baseline",
    )
    transition = (
        validate_transition(
            stage, extracted, packaged_tree, signature, baseline, payload, team_id
        )
        if mode == "distribution"
        else None
    )
    binding = {
        "mode": mode,
        "platform": "darwin",
        "architecture": "arm64",
        "version": info["version"],
        "app": str(extracted),
        "archive": str(archive),
        "archive_sha256": sha256_file(archive),
        "size": archive.stat().st_size,
        "manifest_sha256": packaged_tree["sha256"],
        "signature": signature,
        "notarization": transition,
        **application,
        "prior_pulsar": prior_inputs(stage, baseline, copy=False),
    }
    return {
        "binding": binding,
        "bundle": info,
        "signature": signature,
        "baseline_payload": payload,
        "notarization": transition,
    }


def native_host():
    require(
        (platform.system(), platform.machine()) == ("Darwin", "arm64"),
        "The macOS arm64 ZIP must be staged and checked on an Apple Silicon Mac",
    )


def prepare_stage(args, *, mode):
    native_host()
    require(mode in RELEASE_MODES, "Unknown staging mode")
    baseline_inputs = BaselineInput(
        args.baseline_manifest,
        args.baseline_audit,
        args.manifest_sha256,
        args.audit_sha256,
        args.historical_source_root,
    )
    baseline = checked_baseline(baseline_inputs)
    signed = mode == "distribution"
    source_app = args.signed_app.resolve(strict=True) if signed else baseline.app
    if signed:
        require(not args.signed_app.is_symlink(), "Signed App input is a symlink")
    protected = [
        *baseline.protected_roots,
        baseline_inputs.manifest.resolve().parent.parent,
        baseline_inputs.audit.resolve().parent,
        baseline.app.parent,
        baseline.archive.parent,
        source_app,
    ]
    if args.historical_source_root:
        protected.append(args.historical_source_root)
    stage = fresh_output(args.output, protected)
    stage.mkdir(parents=True, exist_ok=False)
    for part in ("payload", "archive", "extracted", "prior-pulsar", "receipts"):
        (stage / part).mkdir()
    ditto = "/usr/bin/ditto"
    packaged = stage / "payload" / APP_NAME
    if signed:
        require(
            source_app.name == APP_NAME,
            f"Expected the signed App to be named {APP_NAME}",
        )
        for option, name, suffix in (
            ("signing_report", "signing.json", ".json"),
            ("notary_receipt", "notary.json", ".json"),
            ("staple_report", "staple.json", ".json"),
            ("notary_archive", "notary-transport.zip", ".zip"),
        ):
            shutil.copy2(
                public_file(getattr(args, option), suffix), stage / "receipts" / name
            )
    apple_tool(
        [ditto, source_app, packaged], cwd=stage, log=stage / "receipts/copy-app.log"
    )
    tree = application_manifest(packaged)
    require(
        tree == application_manifest(source_app),
        "App copy changed bytes, modes or links",
    )
    info, _ = bundle_info(packaged)
    if signed:
        artifact_signature(packaged, mode=mode, team_id=args.team_id)
    prior_inputs(stage, baseline, copy=True)
    suffix = "-rehearsal.zip" if mode == "rehearsal" else ".zip"
    archive = (
        stage / "archive" / f"Stingray-Explorer-{info['version']}-macos-arm64{suffix}"
    )
    apple_tool(
        [ditto, "-c", "-k", "--sequesterRsrc", "--keepParent", packaged, archive],
        cwd=stage,
        log=stage / "receipts/create-zip.log",
    )
    verify_archive_members(archive, packaged.name, tree["entries"], "darwin")
    apple_tool(
        [ditto, "-x", "-k", archive, stage / "extracted"],
        cwd=stage,
        log=stage / "receipts/extract-zip.log",
    )
    outcome = describe_payload(
        stage,
        baseline,
        mode=mode,
        team_id=args.team_id if signed else None,
        known_tree=tree,
    )
    archive_sha = outcome["binding"]["archive_sha256"]
    (stage / "SHA256SUMS.txt").write_text(
        f"{archive_sha}  {archive.name}\n", encoding="ascii"
    )
    report = {
        "schema": STAGE_SCHEMA,
        "mode": mode,
        "stage": str(stage),
        "baseline": baseline_record(baseline_inputs, baseline),
        "team_id": args.team_id if signed else None,
        **outcome,
    }
    save_json(stage / STAGE_NAME, report)
    return report


def verify_stage(stage):
    native_host()
    stage = Path(stage).resolve(strict=True)
    report = load_json(owned_path(stage, STAGE_NAME))
    require(
        report.get("schema") == STAGE_SCHEMA
        and report.get("mode") in RELEASE_MODES
        and report.get("stage") == str(stage),
        "Unknown, relocated or mismatched macOS ZIP stage",
    )
    inputs = baseline_input(report["baseline"])
    baseline = checked_baseline(inputs)
    require(
        report["baseline"] == baseline_record(inputs, baseline),
        "Baseline stage binding changed",
    )
    measured = describe_payload(
        stage, baseline, mode=report["mode"], team_id=report["team_id"]
    )
    require(
        all(report.get(key) == value for key, value in measured.items()),
        "Staged app, ZIP, signature or evidence differs",
    )
    expected_checksum = f"{measured['binding']['archive_sha256']}  {Path(measured['binding']['archive']).name}\n"
    require(
        owned_path(stage, "SHA256SUMS.txt").read_text(encoding="ascii")
        == expected_checksum,
        "SHA256SUMS.txt differs from the verified ZIP",
    )
    return report


def run_validation_for(stage, *, create):
    evidence, work = stage / "qualification", stage / "qualification-work"
    for directory in (evidence, work):
        require(
            not directory.is_symlink(),
            f"Qualification directory is redirected: {directory}",
        )
    return QualificationRun(ROOT, evidence, work, create=create)


def qualification_evidence(stage, report, run):
    from macos_distribution_validation import collect_validation

    return {
        **collect_validation(run, binding=report["binding"]),
        "staging_report_sha256": sha256_file(owned_path(stage, STAGE_NAME)),
        "baseline_manifest_sha256": report["baseline"]["manifest_sha256"],
        "baseline_audit_sha256": report["baseline"]["audit_sha256"],
    }


def verify_qualification(stage):
    stage = Path(stage).resolve(strict=True)
    report = verify_stage(stage)
    recorded = load_json(owned_path(stage, QUALIFICATION_NAME))
    run = run_validation_for(stage, create=False)
    current = qualification_evidence(stage, report, run)
    require(
        recorded == current,
        "Recorded artifact qualification differs from current evidence",
    )
    return current


def parser_for_cli():
    parser = argparse.ArgumentParser(description=__doc__)
    commands = parser.add_subparsers(dest="action", required=True)
    for name in ("prepare", "package-signed"):
        command = commands.add_parser(name)
        command.add_argument("--baseline-manifest", type=Path, required=True)
        command.add_argument("--baseline-audit", type=Path, required=True)
        command.add_argument("--manifest-sha256", required=True)
        command.add_argument("--audit-sha256", required=True)
        command.add_argument("--historical-source-root", type=Path)
        command.add_argument("--output", type=Path, required=True)
        if name == "package-signed":
            for argument in (
                "signed-app",
                "signing-report",
                "notary-receipt",
                "staple-report",
                "notary-archive",
            ):
                command.add_argument("--" + argument, type=Path, required=True)
            command.add_argument("--team-id", required=True)
    for name in ("verify", "qualify", "verify-qualification"):
        command = commands.add_parser(name)
        command.add_argument("--stage", type=Path, required=True)
        if name == "qualify":
            command.add_argument("--python", default=sys.executable)
            command.add_argument("--node", default="node")
            command.add_argument("--tools-dir", type=Path, required=True)
    return parser


def main():
    args = parser_for_cli().parse_args()
    try:
        if args.action in {"prepare", "package-signed"}:
            mode = "rehearsal" if args.action == "prepare" else "distribution"
            value = prepare_stage(args, mode=mode)
            print(f"Verified {mode} ZIP {value['binding']['archive']}")
        elif args.action == "verify":
            value = verify_stage(args.stage)
            print(f"Verified {value['mode']} ZIP {value['binding']['archive_sha256']}")
        elif args.action == "verify-qualification":
            value = verify_qualification(args.stage)
            print(f"Verified artifact qualification status {value['status']}")
            return int(value["status"] != "passed")
        else:
            from macos_distribution_validation import run_validation

            stage = args.stage.resolve(strict=True)
            report = verify_stage(stage)
            run = run_validation_for(stage, create=True)
            failure = None
            try:
                run_validation(
                    run,
                    binding=report["binding"],
                    python=resolve_executable(args.python),
                    node=resolve_executable(args.node),
                    tools_dir=args.tools_dir.resolve(strict=True),
                )
            except (
                OSError,
                ValueError,
                RuntimeError,
                subprocess.SubprocessError,
            ) as error:
                failure = error
            value = qualification_evidence(stage, report, run)
            path = stage / QUALIFICATION_NAME
            if path.exists():
                history = stage / "qualification-history"
                history.mkdir(exist_ok=True)
                path.rename(history / (sha256_file(path) + ".json"))
            save_json(path, value)
            print(f"Artifact qualification {value['status']}. Evidence at {path}")
            if failure:
                print(failure, file=sys.stderr)
            return int(value["status"] != "passed" or failure is not None)
    except (
        OSError,
        ValueError,
        KeyError,
        TypeError,
        RuntimeError,
        subprocess.SubprocessError,
        ET.ParseError,
    ) as error:
        print(f"macOS release preparation failed. {error}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
