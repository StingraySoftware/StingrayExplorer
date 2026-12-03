"""Write a path-free summary of verified macOS ZIP qualification evidence."""

import argparse
import json
from pathlib import Path
import re
import sys

from macos_distribution_validation import (
    FROZEN_GATES,
    SCHEMA as QUALIFICATION_SCHEMA,
    VALIDATION_GATES,
)


SCHEMA = "stingray-explorer.macos-distribution-public-summary.v1"
SIGNATURE_BY_MODE = {
    "rehearsal": "ad-hoc",
    "distribution": "developer-id-application",
}


def sha256_value(value):
    if not isinstance(value, str) or not re.fullmatch(r"[a-f0-9]{64}", value):
        raise ValueError("Invalid SHA-256 in distribution evidence")
    return value


def public_summary(stage, qualification):
    """Select public values from live-verified stage and qualification reports."""
    binding = stage["binding"]
    version = binding["version"]
    if not isinstance(version, str) or not re.fullmatch(
        r"\d+\.\d+\.\d+", version, re.ASCII
    ):
        raise ValueError("Invalid application version in distribution evidence")

    mode = stage["mode"]
    if (
        mode not in SIGNATURE_BY_MODE
        or binding["mode"] != mode
        or qualification["mode"] != mode
    ):
        raise ValueError("Stage and qualification modes differ")
    if (binding["platform"], binding["architecture"]) != ("darwin", "arm64"):
        raise ValueError("Public summary requires a macOS arm64 stage")
    if (
        qualification["schema"] != QUALIFICATION_SCHEMA
        or qualification["status"] != "passed"
        or qualification["findings"] != []
        or tuple(qualification["required_gates"]) != VALIDATION_GATES
        or set(qualification["accepted_gates"]) != set(VALIDATION_GATES)
    ):
        raise ValueError("A complete passing local qualification is required")

    artifact = qualification["artifact"]
    hashes = {
        "archive_sha256": "archive_sha256",
        "application_manifest_sha256": "manifest_sha256",
        "backend_receipt_sha256": "backend_receipt_sha256",
        "backend_executable_sha256": "backend_executable_sha256",
    }
    artifact_hashes = {}
    for field, stage_field in hashes.items():
        verified_hash = sha256_value(binding[stage_field])
        if artifact[field] != verified_hash:
            raise ValueError(
                f"Qualification does not bind the staged artifact field {field}"
            )
        artifact_hashes[field] = verified_hash
    size = binding["size"]
    if type(size) is not int or size <= 0 or artifact["archive_size"] != size:
        raise ValueError("Qualification does not bind the staged ZIP length")

    pending = [
        "clean_machine_gatekeeper",
        "hosted_ci",
        "redistribution_review",
        "publication",
    ]
    if mode == "rehearsal":
        pending[:0] = ["developer_id_signing", "apple_notarization"]

    return {
        "schema": SCHEMA,
        "application": "Stingray Explorer",
        "version": version,
        "platform": "macOS",
        "architecture": "arm64",
        "mode": mode,
        "signature_type": SIGNATURE_BY_MODE[mode],
        "source_sha256": sha256_value(qualification["source_sha256"]),
        "qualified_baseline": {
            field: sha256_value(stage["baseline"][field])
            for field in ("manifest_sha256", "audit_sha256", "archive_sha256")
        },
        "artifact": {"archive_size": size, **artifact_hashes},
        "local_qualification": {
            "status": "passed",
            "verified_gates": len(VALIDATION_GATES),
            "frozen_backend_gates": len(FROZEN_GATES),
            "native_workflow_gates": len(VALIDATION_GATES) - len(FROZEN_GATES) - 1,
            "extracted_startup_gates": 1,
        },
        "ready_to_publish": False,
        "separate_release_gates": pending,
    }


def summarize_stage(stage_directory):
    from macos_release import verify_qualification, verify_stage

    verified_stage = verify_stage(stage_directory)
    qualification = verify_qualification(stage_directory)
    return public_summary(verified_stage, qualification)


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--stage", required=True, type=Path, help="Completed local qualification stage"
    )
    parser.add_argument(
        "--output", required=True, type=Path, help="New summary JSON file"
    )
    args = parser.parse_args(argv)
    try:
        if args.output.exists() or args.output.is_symlink():
            raise ValueError("Summary output already exists")
        summary = summarize_stage(args.stage.resolve(strict=True))
        content = json.dumps(summary, indent=2, sort_keys=True) + "\n"
        with args.output.open("x", encoding="utf-8") as stream:
            stream.write(content)
    except (KeyError, OSError, TypeError, ValueError) as error:
        print(f"Distribution summary refused: {error}", file=sys.stderr)
        return 1
    print(f"Wrote {summary['mode']} summary to {args.output}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
