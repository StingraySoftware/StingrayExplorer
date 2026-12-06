"""Authorized Apple notarization operations for a prepared macOS release."""

from __future__ import annotations

import argparse
from contextlib import contextmanager
import hashlib
import json
import os
from pathlib import Path, PurePosixPath
import re
import shutil
import subprocess
import tempfile

from qualification_candidate import (
    application_manifest,
    native_platform,
    require,
    verify_archive_members,
)
from qualification_evidence import (
    clean_environment,
    file_identity,
    json_bytes,
    load_json,
    utc_now,
)


NOTARY_SCHEMA = "stingray-explorer.macos-notarization.v1"
STAPLE_SCHEMA = "stingray-explorer.macos-stapling.v1"
NOTARYTOOL = ("/usr/bin/xcrun", "notarytool")
STAPLER = ("/usr/bin/xcrun", "stapler")
DITTO = "/usr/bin/ditto"
TICKET_PATH = "Contents/CodeResources"
SUBMISSION_PATTERN = re.compile(r"[0-9a-f]{8}-(?:[0-9a-f]{4}-){3}[0-9a-f]{12}", re.I)


def _is_hex(value, length):
    return (
        isinstance(value, str)
        and re.fullmatch(f"[0-9a-f]{{{length}}}", value) is not None
    )


def _is_submission(value):
    return isinstance(value, str) and SUBMISSION_PATTERN.fullmatch(value) is not None


def _valid_team(value):
    return isinstance(value, str) and re.fullmatch(r"[A-Z0-9]{10}", value) is not None


def _zero_exit(record, *fields):
    return all(
        type(record.get(field)) is int and record[field] == 0 for field in fields
    )


def _require_public_path(path):
    for part in path.parts:
        name = part.lower()
        require(
            name != ".env"
            and not name.startswith(".env.")
            and not any(
                word in name for word in ("credentials", "private_key", "secrets")
            )
            and Path(name).suffix not in {".key", ".pem", ".p8", ".p12", ".pfx"},
            "A release input or output path appears to contain credential material",
        )


def _receipt_object(path):
    path = Path(path)
    require(
        path.suffix == ".json" and path.is_file() and not path.is_symlink(),
        "Expected a regular JSON receipt",
    )
    _require_public_path(path.resolve(strict=True))
    record = load_json(path)
    require(isinstance(record, dict), "Invalid JSON receipt")
    return record


def accepted_notary_receipt(path):
    """Read a successful, archive-bound notarization receipt."""
    record = _receipt_object(path)
    log = record.get("notary_log")
    require(
        record.get("schema") == NOTARY_SCHEMA
        and record.get("status") == "accepted"
        and _is_submission(record.get("submission_id"))
        and _valid_team(record.get("team_id"))
        and _is_hex(record.get("app_tree_sha256"), 64)
        and _is_hex(record.get("cdhash"), 40)
        and _is_hex(record.get("archive_sha256"), 64)
        and type(record.get("archive_bytes")) is int
        and record["archive_bytes"] > 0
        and _zero_exit(record, "submit_exit_code", "wait_exit_code", "log_exit_code")
        and isinstance(log, dict)
        and log.get("status") == "Accepted"
        and log.get("submission_sha256") == record["archive_sha256"]
        and log.get("ticket_cdhash") == record["cdhash"]
        and type(log.get("issue_count")) is int
        and log["issue_count"] == 0
        and _is_hex(log.get("sha256"), 64),
        "Expected a complete accepted Apple notarization receipt",
    )
    return record


def validated_staple_receipt(path):
    """Read a successful staple receipt with separate before and after identities."""
    record = _receipt_object(path)
    require(
        record.get("schema") == STAPLE_SCHEMA
        and record.get("status") == "validated"
        and _is_submission(record.get("submission_id"))
        and _valid_team(record.get("team_id"))
        and _is_hex(record.get("cdhash"), 40)
        and _is_hex(record.get("archive_sha256"), 64)
        and _is_hex(record.get("before_app_tree_sha256"), 64)
        and _is_hex(record.get("after_app_tree_sha256"), 64)
        and record["before_app_tree_sha256"] != record["after_app_tree_sha256"]
        and _is_hex(record.get("notary_receipt_sha256"), 64)
        and _is_hex(record.get("ticket_sha256"), 64)
        and _zero_exit(record, "staple_exit_code", "validate_exit_code"),
        "Expected a complete validated Apple staple receipt",
    )
    return record


def _existing_path(path, suffix, *, directory=False):
    path = Path(path)
    present = path.is_dir() if directory else path.is_file()
    require(
        present and not path.is_symlink() and path.suffix == suffix,
        f"Expected an existing {suffix} {'directory' if directory else 'file'}",
    )
    resolved = path.resolve(strict=True)
    _require_public_path(resolved)
    return resolved


def _fresh_path(path, suffix):
    path = Path(path)
    require(path.suffix == suffix, f"Expected a new {suffix} output path")
    destination = path.parent.resolve(strict=True) / path.name
    require(
        destination.parent.is_dir() and not os.path.lexists(destination),
        f"Output already exists or parent is not a directory: {destination.name}",
    )
    _require_public_path(destination)
    return destination


@contextmanager
def _record_attempt(path, initial):
    """Write an exclusive receipt with progress, even when the operation fails."""
    lock = path.with_name(f".{path.name}.attempt")
    lock.mkdir(mode=0o700)
    record = {**initial, "status": "failed", "started_at": utc_now()}
    temporary = lock / "receipt.json"
    try:
        require(not os.path.lexists(path), f"Receipt already exists: {path.name}")
        try:
            yield record
        finally:
            record["finished_at"] = utc_now()
            with temporary.open("xb") as stream:
                stream.write(json_bytes(record))
            os.chmod(temporary, 0o600)
            os.link(temporary, path)
    finally:
        temporary.unlink(missing_ok=True)
        lock.rmdir()


def _execute(command, *, cwd, timeout, record=None, phase=None):
    try:
        result = subprocess.run(
            command,
            cwd=cwd,
            env=clean_environment(),
            stdin=subprocess.DEVNULL,
            capture_output=True,
            timeout=timeout,
            check=False,
        )
    except subprocess.TimeoutExpired:
        if record is not None:
            record["timed_out"] = phase
        raise ValueError(f"{phase or Path(command[0]).name} timed out") from None
    except OSError:
        raise ValueError(f"Unable to start {phase or Path(command[0]).name}") from None
    if record is not None:
        record[f"{phase}_exit_code"] = result.returncode
    return result


def _apple_object(raw):
    try:
        value = json.loads(raw)
    except (UnicodeError, json.JSONDecodeError):
        raise ValueError("Apple returned an invalid JSON response") from None
    require(isinstance(value, dict), "Apple returned an invalid JSON response")
    return value


def _verified_app(path, team_id):
    # Kept lazy so the signing CLI can register these commands.
    from macos_distribution_signing import verify_developer_signature

    signature = verify_developer_signature(path, team_id)
    require(
        signature.get("type") == "developer-id-application"
        and signature.get("team_id") == team_id
        and _is_hex(signature.get("cdhash"), 40),
        "The app is not signed by the expected Developer ID team",
    )
    return signature, application_manifest(path)


def _verified_submission_zip(
    archive, app, team_id, app_signature, app_manifest, workspace
):
    identity = file_identity(archive)
    # Submit an owned copy whose bytes were checked against the original and
    # independently extracted, so the live input path cannot change the upload.
    owned = workspace / archive.name
    shutil.copyfile(archive, owned)
    require(
        file_identity(archive) == identity
        and file_identity(owned)["sha256"] == identity["sha256"],
        "The submission ZIP changed while it was copied",
    )
    verify_archive_members(owned, app.name, app_manifest["entries"], "darwin")
    extracted = workspace / "extracted"
    extracted.mkdir()
    unpack = _execute((DITTO, "-x", "-k", owned, extracted), cwd=workspace, timeout=180)
    require(
        unpack.returncode == 0, "The submission ZIP could not be extracted by ditto"
    )
    unpacked_app = extracted / app.name
    signature, manifest = _verified_app(unpacked_app, team_id)
    require(
        manifest == app_manifest and signature["cdhash"] == app_signature["cdhash"],
        "The submission ZIP does not contain the selected signed app",
    )
    return owned, identity


def _read_apple_log(raw, record, app_name):
    value = _apple_object(raw)
    issues = value.get("issues")
    ticket_rows = value.get("ticketContents")
    has_app_ticket = isinstance(ticket_rows, list) and any(
        isinstance(ticket, dict)
        and ticket.get("arch") == "arm64"
        and ticket.get("digestAlgorithm") == "SHA-256"
        and ticket.get("cdhash") == record["cdhash"]
        and isinstance(ticket.get("path"), str)
        and PurePosixPath(ticket["path"]).name == app_name
        for ticket in ticket_rows
    )
    # Retain hashes and safe diagnostics. Apple output can contain account or
    # machine-specific details and is deliberately excluded from the receipt.
    status = value.get("status")
    record["notary_log"] = {
        "sha256": hashlib.sha256(raw).hexdigest(),
        "status": status
        if status in ("Accepted", "Invalid", "Rejected")
        else "unrecognized",
        "submission_sha256": value.get("sha256")
        if _is_hex(value.get("sha256"), 64)
        else None,
        "ticket_cdhash": record["cdhash"] if has_app_ticket else None,
        "issue_count": len(issues)
        if isinstance(issues, list)
        else (0 if issues is None else None),
    }
    require(
        value.get("jobId") == record["submission_id"]
        and value.get("sha256") == record["archive_sha256"],
        "Apple's notarization log does not match the exact submission",
    )
    require(
        status == "Accepted"
        and type(value.get("statusCode")) is int
        and value["statusCode"] == 0
        and "issues" in value
        and issues in (None, [])
        and has_app_ticket,
        "Apple did not return an accepted issue-free notarization and ARM64 app ticket",
    )


def _notarize(args):
    require(
        args.authorize_credential_use and args.authorize_upload,
        "Apple submission requires separate credential-use and upload authorization",
    )
    require(native_platform() == ("darwin", "arm64"), "Apple Silicon macOS is required")
    require(
        _valid_team(args.team_id),
        "An uppercase ten-character Apple Team ID is required",
    )
    profile = args.keychain_profile
    require(
        profile and not profile.startswith("-") and profile.isprintable(),
        "A valid named notarytool Keychain profile is required",
    )
    keychain = None
    if args.keychain is not None:
        # CI keeps its notary profile in a temporary keychain outside the
        # user's search list; name it so notarytool reads only that keychain.
        keychain = _existing_path(args.keychain, ".keychain-db")
    app = _existing_path(args.app, ".app", directory=True)
    archive = _existing_path(args.archive, ".zip")
    receipt = _fresh_path(args.receipt, ".json")
    require(not receipt.is_relative_to(app), "Receipt must be outside the application")
    signature, manifest = _verified_app(app, args.team_id)
    require(
        TICKET_PATH not in {entry["path"] for entry in manifest["entries"]},
        "Notarization requires the unstapled signed application",
    )

    with tempfile.TemporaryDirectory(
        prefix="stingray-notarize-", dir=receipt.parent
    ) as directory:
        work = Path(directory)
        owned, identity = _verified_submission_zip(
            archive, app, args.team_id, signature, manifest, work
        )
        initial = {
            "schema": NOTARY_SCHEMA,
            "team_id": args.team_id,
            "cdhash": signature["cdhash"],
            "app_tree_sha256": manifest["sha256"],
            "archive_sha256": identity["sha256"],
            "archive_bytes": identity["bytes"],
        }
        with _record_attempt(receipt, initial) as record:
            options = ("--keychain-profile", profile)
            if keychain is not None:
                options += ("--keychain", keychain)
            submission = _execute(
                (
                    *NOTARYTOOL,
                    "submit",
                    owned,
                    *options,
                    "--no-wait",
                    "--output-format",
                    "json",
                ),
                cwd=work,
                timeout=3600,
                record=record,
                phase="submit",
            )
            require(submission.returncode == 0, "Apple submission command failed")
            job_id = _apple_object(submission.stdout).get("id")
            require(_is_submission(job_id), "Apple did not return a submission ID")
            record["submission_id"] = job_id
            wait = _execute(
                (
                    *NOTARYTOOL,
                    "wait",
                    job_id,
                    *options,
                    "--timeout",
                    "60m",
                    "--output-format",
                    "json",
                ),
                cwd=work,
                timeout=3670,
                record=record,
                phase="wait",
            )
            # Fetch the log even on a rejected wait result where possible.
            log = _execute(
                (*NOTARYTOOL, "log", job_id, *options),
                cwd=work,
                timeout=180,
                record=record,
                phase="log",
            )
            require(
                log.returncode == 0, "Apple notarization log could not be retrieved"
            )
            _read_apple_log(log.stdout, record, app.name)
            require(
                wait.returncode == 0,
                "Apple notarization wait did not complete successfully",
            )
            waited = _apple_object(wait.stdout)
            require(
                waited.get("status") == "Accepted" and waited.get("id") == job_id,
                "Apple wait did not report an accepted job for this submission",
            )
            require(
                file_identity(archive) == identity
                and application_manifest(app) == manifest,
                "Signed inputs changed during notarization",
            )
            record["status"] = "accepted"
    return receipt


def _verify_staple_change(before, after):
    original = {entry["path"]: entry for entry in before["entries"]}
    observed = {entry["path"]: entry for entry in after["entries"]}
    ticket = observed.pop(TICKET_PATH, None)
    require(
        TICKET_PATH not in original
        and original == observed
        and isinstance(ticket, dict)
        and ticket.get("kind") == "file"
        and _is_hex(ticket.get("sha256"), 64)
        and type(ticket.get("size")) is int
        and ticket["size"] > 0,
        "Stapling changed the signed application beyond adding the expected ticket",
    )
    return ticket["sha256"]


def _staple(args):
    require(
        args.authorize_apple_request,
        "Stapling requires authorization to retrieve the Apple ticket",
    )
    require(native_platform() == ("darwin", "arm64"), "Apple Silicon macOS is required")
    require(
        _valid_team(args.team_id),
        "An uppercase ten-character Apple Team ID is required",
    )
    app = _existing_path(args.app, ".app", directory=True)
    output = _fresh_path(args.output_app, ".app")
    notary_path = _existing_path(args.notary_receipt, ".json")
    report = _fresh_path(args.report, ".json")
    require(
        output.name == app.name,
        "Fresh stapled copy must retain the signed App basename",
    )
    require(
        all(not path.is_relative_to(app) for path in (report, output)),
        "Stapling outputs must be outside the signed source app",
    )
    before_receipt = file_identity(notary_path)
    notary = accepted_notary_receipt(notary_path)
    signature, before = _verified_app(app, args.team_id)
    require(
        notary["team_id"] == args.team_id
        and notary["cdhash"] == signature["cdhash"]
        and notary["app_tree_sha256"] == before["sha256"],
        "The Apple acceptance receipt does not bind this signed application",
    )
    require(
        TICKET_PATH not in {entry["path"] for entry in before["entries"]},
        "Stapling input must be the unstapled signed application",
    )
    initial = {
        "schema": STAPLE_SCHEMA,
        "submission_id": notary["submission_id"],
        "team_id": args.team_id,
        "cdhash": signature["cdhash"],
        "before_app_tree_sha256": before["sha256"],
        "archive_sha256": notary["archive_sha256"],
        "notary_receipt_sha256": before_receipt["sha256"],
    }
    with _record_attempt(report, initial) as record:
        with tempfile.TemporaryDirectory(
            prefix="stingray-staple-", dir=output.parent
        ) as directory:
            work = Path(directory)
            staged = work / output.name
            copy = _execute((DITTO, app, staged), cwd=work, timeout=180)
            require(
                copy.returncode == 0 and application_manifest(staged) == before,
                "Fresh stapling copy differs from the signed source",
            )
            stapled = _execute(
                (*STAPLER, "staple", staged),
                cwd=work,
                timeout=180,
                record=record,
                phase="staple",
            )
            require(stapled.returncode == 0, "Apple's staple operation failed")
            validated = _execute(
                (*STAPLER, "validate", staged),
                cwd=work,
                timeout=180,
                record=record,
                phase="validate",
            )
            require(
                validated.returncode == 0, "Apple's stapled ticket validation failed"
            )
            after_sig, after = _verified_app(staged, args.team_id)
            require(
                after_sig["cdhash"] == signature["cdhash"],
                "Stapling changed the signed code identity",
            )
            record["ticket_sha256"] = _verify_staple_change(before, after)
            require(
                file_identity(notary_path) == before_receipt
                and application_manifest(app) == before,
                "Signed input or notarization receipt changed while stapling",
            )
            # Reserve the destination exclusively before moving the verified copy.
            output.mkdir()
            try:
                staged.rename(output)
            except BaseException:
                output.rmdir()
                raise
            record["after_app_tree_sha256"] = after["sha256"]
            record["status"] = "validated"
    return report


def add_notary_commands(subparsers):
    notarize = subparsers.add_parser(
        "notarize-submit", help="Submit an inspected signed ZIP to Apple"
    )
    notarize.add_argument("--app", required=True, type=Path)
    notarize.add_argument("--archive", required=True, type=Path)
    notarize.add_argument("--team-id", required=True)
    notarize.add_argument("--keychain-profile", required=True)
    notarize.add_argument(
        "--keychain",
        type=Path,
        help="Keychain file holding the profile, instead of the search list",
    )
    notarize.add_argument("--receipt", required=True, type=Path)
    notarize.add_argument("--authorize-credential-use", action="store_true")
    notarize.add_argument("--authorize-upload", action="store_true")
    staple = subparsers.add_parser(
        "staple", help="Staple the ticket into a fresh verified App copy"
    )
    staple.add_argument("--app", required=True, type=Path)
    staple.add_argument("--output-app", required=True, type=Path)
    staple.add_argument("--notary-receipt", required=True, type=Path)
    staple.add_argument("--team-id", required=True)
    staple.add_argument("--report", required=True, type=Path)
    staple.add_argument("--authorize-apple-request", action="store_true")
    notarize.set_defaults(operation=_notarize)
    staple.set_defaults(operation=_staple)


def run_notary_command(args):
    return args.operation(args)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    add_notary_commands(parser.add_subparsers(required=True))
    try:
        print(run_notary_command(parser.parse_args()))
    except subprocess.CalledProcessError as error:
        parser.exit(1, f"Native verification exited {error.returncode}\n")
    except subprocess.TimeoutExpired:
        parser.exit(1, "Native verification timed out\n")
    except (OSError, ValueError) as error:
        parser.exit(1, f"{error}\n")


if __name__ == "__main__":
    main()
