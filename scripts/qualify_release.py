#!/usr/bin/env python3
"""Run and verify Stingray Explorer qualification on the current source checkout."""

import argparse
import importlib
from pathlib import Path
import platform
import subprocess
import sys
import xml.etree.ElementTree as ET

from qualification_evidence import (
    QualificationRun, file_identity, load_json, path_identity, preserved, process_passed,
    resolve_executable, save_json, utc_now,
)


BACKEND = ("backend-runtime", "backend-full")
DESKTOP = ("desktop-runtime", "renderer-full", "typescript", "eslint-renderer",
           "eslint-electron", "production-build")
STATIC = ("ruff", "sphinx-strict", "workflow-lint", "qualification-adversarial")
SOURCE = (*BACKEND, *DESKTOP, "mission-renderer", *STATIC)
FROZEN = tuple(f"frozen-{kind}" for kind in
               ("core", "modeling", "posterior", "assessment", "simulator", "pulsar"))
NATIVE = tuple(f"native-{kind}" for kind in
               ("core", "modeling", "posterior", "assessment", "assessment-fresh",
                "simulator", "simulator-fresh", "pulsar", "pulsar-fresh"))
PROFILE_GATES = {
    "local-release": (*SOURCE, "compatibility", "candidate-build", "candidate-archive", *FROZEN,
                      *NATIVE, "portable-startup"),
    "source": SOURCE,
    "ci-backend": ("compatibility",),
    "ci-desktop": DESKTOP,
    "ci-frozen": ("candidate-build", "candidate-archive", *FROZEN),
}
GATE_OWNERS = {
    **dict.fromkeys(SOURCE, "source"),
    "compatibility": "compatibility",
    **dict.fromkeys(("candidate-build", "candidate-archive", "portable-startup", *FROZEN), "candidate"),
    **dict.fromkeys(NATIVE, "native"),
}
SCHEMA = "stingray-explorer.qualification.v1"
OUTPUT_NAME = "qualification-manifest.json"
EXTERNAL_GATES = (
    "Developer ID signing and notarization",
    "Clean-machine Gatekeeper and native desktop acceptance",
    "Hosted CI execution and other-platform native acceptance",
    "Publication",
)


def module_for(owner):
    name = "scientific_compatibility" if owner == "compatibility" else f"qualification_{owner}"
    return importlib.import_module(name)


def verify_semantics(gate_id, attempt, run, profile):
    owner = GATE_OWNERS[gate_id]
    verify_gate = getattr(module_for(owner), f"verify_{owner}")
    if gate_id == "renderer-full" and profile == "ci-desktop":
        result = verify_gate(gate_id, attempt, run, allow_portable_pending=True)
    else:
        result = verify_gate(gate_id, attempt, run)
    if gate_id == "compatibility":
        from scientific_compatibility import SUPPORTED_RELEASES

        releases = result["releases"]
        if profile != "ci-backend" and not result["release_qualified"]:
            raise ValueError("Portable CI evidence cannot qualify a local release")
        if profile == "local-release" and set(releases) != set(SUPPORTED_RELEASES):
            raise ValueError("Local release needs all supported Stingray releases")
        if profile == "ci-backend" and (len(releases) != 1 or result["coverage"] != "full"):
            raise ValueError("Backend CI needs one complete per-release backend suite")
    return result


def verify_attempt(gate_id, attempt, run, profile):
    baseline = run.metadata["source"]["sha256"]
    if attempt.get("source_before") != baseline or attempt.get("source_after") != baseline:
        raise ValueError("Source snapshot changed during the gate")
    if not process_passed(attempt):
        raise ValueError("Nonzero, missing or unclean process exit")
    if attempt.get("inputs_before") != attempt.get("inputs_after"):
        raise ValueError("Watched inputs changed during the gate")
    for name, expected in attempt["inputs_before"].items():
        if path_identity(Path(name)) != expected:
            raise ValueError(f"Watched input differs: {name}")
    return verify_semantics(gate_id, attempt, run, profile)


def evaluate(run, profile):
    """Recompute qualification from current files, completed attempts and gate policy."""
    errors = []
    try:
        run.require_current()
    except (OSError, ValueError) as error:
        errors.append(str(error))
    preservation = run.metadata["preservation"]
    current = preserved(run.root)
    changed_history = sorted(name for name, identity in preservation["entries"].items()
                             if current["entries"].get(name) != identity)
    if changed_history:
        errors.append("Historical artifacts changed: " + ", ".join(changed_history[:12]))

    required = PROFILE_GATES[profile]
    attempts = {}
    observed = {}
    gates_dir = run.output / "gates"
    existing = sorted(path.name for path in gates_dir.iterdir() if path.is_dir()) if gates_dir.exists() else []
    for gate_id in dict.fromkeys((*required, *existing)):
        records = []
        try:
            paths = run.attempts(gate_id)
        except (OSError, ValueError) as error:
            errors.append(str(error))
            continue
        if (gates_dir / gate_id / ".running").exists():
            errors.append(f"{gate_id}: gate is still running or was interrupted")
        for attempt_path in paths:
            try:
                attempt = run.read_attempt(gate_id, attempt_path)
                record = {
                    "receipt": attempt_path.relative_to(run.output).as_posix() + "/receipt.json",
                    "identity": file_identity(attempt_path / "receipt.json"),
                    "exit_code": attempt["exit_code"], "started_at": attempt["started_at"],
                    "finished_at": attempt["finished_at"], "process_passed": process_passed(attempt),
                    "source_unchanged": attempt["source_before"] == attempt["source_after"],
                    "inputs_unchanged": attempt["inputs_before"] == attempt["inputs_after"],
                }
                records.append(record)
                if attempt_path == paths[-1] and gate_id in GATE_OWNERS:
                    observed[gate_id] = verify_attempt(gate_id, attempt, run, profile)
            except (OSError, ValueError, KeyError, TypeError, AssertionError, ET.ParseError,
                    subprocess.SubprocessError) as error:
                errors.append(f"{gate_id}/{attempt_path.name}: {error}")
        if records:
            attempts[gate_id] = records
        if gate_id in required and gate_id not in observed:
            errors.append(f"{gate_id}: a qualifying final attempt is required")

    try:
        run.require_current()
    except (OSError, ValueError) as error:
        errors.append(str(error))
    return {
        "schema": SCHEMA, "profile": profile, "run_id": run.metadata["run_id"],
        "platform": {"system": platform.system(), "architecture": platform.machine()},
        "status": "failed" if errors else "passed",
        "run_metadata": file_identity(run.metadata_path),
        "source_sha256": run.metadata["source"]["sha256"],
        "preservation": {"baseline_sha256": preservation["sha256"],
                         "baseline_entries": len(preservation["entries"]),
                         "changed_paths": changed_history},
        "required_gates": list(required),
        "attempt_history": attempts, "accepted_gates": observed, "findings": errors,
        "count_note": "Full, focused and per-release results overlap. Counts are per gate.",
        "external_gates": list(EXTERNAL_GATES),
    }


def collect(run, profile):
    value = evaluate(run, profile)
    path = run.output / OUTPUT_NAME
    if path.exists():
        # Keep superseded manifests, including failed attempts and their findings.
        history = run.output / "manifest-history"
        history.mkdir(exist_ok=True)
        path.rename(history / (utc_now().replace(":", "-") + ".json"))
    save_json(path, value)
    return value


def verify(run, profile):
    recorded = load_json(run.output / OUTPUT_NAME)
    current = evaluate(run, profile)
    if recorded != current:
        raise ValueError("Recorded manifest differs from current evidence, source, or platform")
    return current


def parser_for_cli():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("stage", choices=(
        "preflight", "source", "compatibility", "candidate", "frozen", "native", "portable",
        "full", "collect", "verify",
    ))
    parser.add_argument("--root", type=Path, default=Path(__file__).resolve().parents[1])
    parser.add_argument("--output", type=Path, required=True)
    parser.add_argument("--workdir", type=Path)
    parser.add_argument("--profile", choices=PROFILE_GATES, default="local-release")
    parser.add_argument("--subset", choices=("full", "backend", "desktop", "static"), default="full")
    parser.add_argument("--python", "--source-python", default=sys.executable)
    parser.add_argument("--runtime", help="Locked scientific Python for freezing")
    parser.add_argument("--reuse-raw-backend", type=Path, help="Reuse an accepted unchanged raw scientific bundle")
    parser.add_argument("--reuse-raw-receipt-sha256", help="Original accepted raw backend receipt SHA-256")
    parser.add_argument("--node", default="node")
    parser.add_argument("--npm", default="npm")
    parser.add_argument("--docs-python")
    parser.add_argument("--ruff")
    parser.add_argument("--actionlint")
    parser.add_argument("--runtime-root", type=Path)
    parser.add_argument("--coverage", choices=("full", "focused"))
    parser.add_argument("--portable-ci", action="store_true", help="Report exact unavailable evidence in one hosted backend compatibility suite")
    parser.add_argument("--release")
    parser.add_argument("--matrix-jobs", type=int, default=2)
    parser.add_argument("--allow-git", action="store_true")
    parser.add_argument(
        "--mission-fixture-root", type=Path,
        help="Explicit genuine mission observation/archive root for source tests",
    )
    parser.add_argument("--tools-dir", type=Path)
    parser.add_argument("--app", type=Path)
    parser.add_argument("--archive", type=Path)
    return parser


def execute_stage(stage, run, args):
    if stage == "preflight":
        module_for("preflight").run_preflight(run, args)
    elif stage == "source":
        module_for("source").run_source(run, args, args.subset)
    elif stage == "compatibility":
        module_for("compatibility").run_compatibility(run, args)
    elif stage == "native":
        module_for("native").run_native(run, args)
    else:
        getattr(module_for("candidate"), f"run_{stage}")(run, args)
    expected = {
        "preflight": ("preflight",),
        "source": {"full": SOURCE, "backend": BACKEND, "desktop": DESKTOP, "static": STATIC}[args.subset],
        "compatibility": ("compatibility",),
        "candidate": ("candidate-build", "candidate-archive"),
        "frozen": FROZEN,
        "native": NATIVE,
        "portable": ("portable-startup",),
    }[stage]
    failed = []
    for gate_id in expected:
        attempt = run.latest(gate_id)
        if (
            attempt is None or not process_passed(attempt)
            or attempt["source_before"] != attempt["source_after"]
            or attempt["inputs_before"] != attempt["inputs_after"]
        ):
            failed.append(gate_id)
    run.require_current()
    if failed:
        raise ValueError(f"{stage} did not complete these gates: {', '.join(failed)}")


def main():
    args = parser_for_cli().parse_args()
    try:
        selected_runner = args.root.resolve() / "scripts/qualify_release.py"
        if selected_runner != Path(__file__).resolve():
            if not selected_runner.is_file() or selected_runner.is_symlink():
                raise ValueError(f"Missing qualification runner in the selected checkout: {selected_runner}")
            return subprocess.run([sys.executable, selected_runner, *sys.argv[1:]], check=False).returncode
        collecting = args.stage in {"collect", "verify"}
        run = QualificationRun(args.root, args.output, args.workdir, create=not collecting)
        if collecting:
            result = {"collect": collect, "verify": verify}[args.stage](run, args.profile)
            print(f"{result['status']}: {run.output / OUTPUT_NAME}")
            for finding in result["findings"]:
                print(finding, file=sys.stderr)
            return int(result["status"] != "passed")
        args.python = resolve_executable(args.python)
        if args.stage in {"full", "source", "candidate", "native", "portable"}:
            if args.stage != "source" or args.subset in {"full", "desktop"}:
                args.node = resolve_executable(args.node)
                args.npm = resolve_executable(args.npm)
        if args.stage in {"full", "candidate"} or args.runtime:
            args.runtime = resolve_executable(args.runtime or args.python)
        if bool(args.reuse_raw_backend) != bool(args.reuse_raw_receipt_sha256):
            raise ValueError("Provide both --reuse-raw-backend and --reuse-raw-receipt-sha256")
        if args.reuse_raw_backend and args.stage not in {"candidate", "full"}:
            raise ValueError("Raw backend reuse is only available for building a candidate")
        for name in ("tools_dir", "app", "archive", "runtime_root", "reuse_raw_backend"):
            value = getattr(args, name)
            if value is not None:
                setattr(args, name, value.resolve())
        args.coverage = args.coverage or ("full" if args.release else "focused")
        if args.portable_ci and (args.stage != "compatibility" or not args.release or args.coverage != "full"):
            raise ValueError("--portable-ci requires compatibility with a single release and full coverage")
        if args.stage == "full":
            from qualification_native import native_macos_architecture

            native_macos_architecture()
            if args.subset != "full" or args.release:
                raise ValueError("Full needs every source gate and every supported release")
            args.profile = "local-release"
            stages = ("preflight", "source", "compatibility", "candidate", "frozen", "native", "portable")
            for stage in stages:
                print(f"Running {stage}", flush=True)
                try:
                    execute_stage(stage, run, args)
                except (OSError, ValueError, RuntimeError) as error:
                    print(f"{stage}: {error}", file=sys.stderr)
                    if stage == "preflight":
                        break
            result = collect(run, "local-release")
            print(f"{result['status']}: {run.output / OUTPUT_NAME}")
            for finding in result["findings"]:
                print(finding, file=sys.stderr)
            return int(result["status"] != "passed")
        execute_stage(args.stage, run, args)
        return 0
    except (OSError, ValueError, RuntimeError) as error:
        print(f"Qualification failed: {error}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    sys.exit(main())
