"""Exercise and collect the exact extracted macOS distribution artifact."""

from pathlib import Path
import platform
import subprocess
from types import SimpleNamespace

from qualification_candidate import FROZEN_CHECKS, application_manifest, checker_for, codesign, verify_frozen
from qualification_evidence import (
    clean_environment,
    file_identity,
    path_identity,
    process_passed,
    resolve_executable,
    sha256_file,
)
from qualification_native import (
    NATIVE_GATES,
    app_files,
    execute_native,
    fail_if_unavailable,
    playwright_paths,
    run_native,
    verify_native,
    verify_portable,
)


SCHEMA = "stingray-explorer.macos-distribution-qualification.v1"
FROZEN_GATES = tuple(f"frozen-{kind}" for kind in FROZEN_CHECKS)
PREVIOUS_PROJECT_GATE = "native-prior-pulsar-reopen"
PORTABLE_GATE = "portable-startup"
VALIDATION_GATES = (PORTABLE_GATE, *FROZEN_GATES, *NATIVE_GATES, PREVIOUS_PROJECT_GATE)
VALIDATION_STAGES = ("all", "portable", "frozen", "native")
PRIOR_FILES = {
    "project": "pulsar-workspace-copy.srproj",
    "summary": "expected-pulsar-summary.json",
    "draft": "expected-pulsar-drafts.json",
}


def require(condition, message):
    if not condition:
        raise ValueError(message)


def prior_project_inputs(binding):
    previous = binding["prior_pulsar"]
    paths = tuple(Path(previous[key]) for key in PRIOR_FILES)
    require(len(set(paths)) == 3, "The previous project, summary and draft must be distinct files")
    for (key, expected_name), path in zip(PRIOR_FILES.items(), paths, strict=True):
        require(path.name == expected_name, f"Unexpected Package 9 Pulsar {key} filename")
        require(path.is_absolute() and path.resolve() == path,
                f"Previous Pulsar {key} must be a canonical regular path")
        require(file_identity(path) == previous["identities"][key],
                f"Previous Pulsar {key} differs from its qualified source")
    return paths


def verify_artifact_inputs(run, binding):
    """Check local execution prerequisites and the current exact artifact identity."""
    require((platform.system(), platform.machine()) == ("Darwin", "arm64"),
            "Distribution acceptance requires a native macOS arm64 host")
    require(binding["mode"] in {"rehearsal", "distribution"},
            "An explicit distribution or rehearsal mode is required")
    require((binding["platform"], binding["architecture"]) == ("darwin", "arm64"),
            "Unexpected distribution artifact platform or architecture")
    app, archive = (Path(binding[key]) for key in ("app", "archive"))
    require(app.suffix == ".app" and app.is_dir() and app.resolve() == app
            and not app.is_relative_to(run.root), "The extracted App must be a canonical external directory")
    require(archive.suffix == ".zip" and archive.is_file() and archive.resolve() == archive
            and not archive.is_relative_to(run.root), "The distribution ZIP must be a canonical external file")
    require(sha256_file(archive) == binding["archive_sha256"], "The distribution ZIP hash changed")
    require(application_manifest(app)["sha256"] == binding["manifest_sha256"],
            "The exact extracted application tree changed")
    _, _, backend, receipt = app_files(app)
    require(sha256_file(backend) == binding["backend_executable_sha256"]
            and sha256_file(receipt) == binding["backend_receipt_sha256"],
            "The exact embedded backend or the frozen receipt changed")
    if binding["mode"] == "rehearsal":
        require(binding["signature"]["type"] == "ad-hoc",
                "A rehearsal must use an explicitly identified ad-hoc artifact")
        require(binding["notarization"] is None,
                "An ad-hoc rehearsal cannot carry notarization evidence")
        require(codesign(app, run.workdir) == binding["signature"],
                "The live rehearsal App signature differs from the stage binding")
    else:
        from macos_distribution_signing import verify_developer_signature

        signature = binding["signature"]
        require(signature["type"] == "developer-id-application",
                "Distribution execution requires an actual Developer ID Application signature")
        notarization = binding["notarization"]
        require(isinstance(notarization, dict) and notarization.get("status") == "accepted-and-stapled",
                "Distribution execution requires accepted notarization and a stapled ticket")
        require(notarization.get("team_id") == signature["team_id"]
                and notarization.get("cdhash") == signature["cdhash"]
                and notarization.get("app_tree_sha256") == binding["manifest_sha256"],
                "Notarization and stapling do not match this signed application")
        current_signature = verify_developer_signature(app, signature["team_id"])
        require(current_signature["cdhash"] == signature["cdhash"],
                "The live Developer ID signature differs from the stage binding")
        subprocess.run(
            ["/usr/bin/xcrun", "stapler", "validate", app], cwd=run.workdir, check=True,
            timeout=90, env=clean_environment(),
        )
    prior_project_inputs(binding)
    return app, archive


def verify_attempt_inputs(attempt, run, watched):
    """Require successful real process exit and the same owned artifact inputs."""
    source = run.metadata["source"]["sha256"]
    require(process_passed(attempt), "The gate did not exit normally with owned children cleaned up")
    require(attempt["source_before"] == attempt["source_after"] == source,
            "The gate does not match the current source snapshot")
    require(attempt["inputs_before"] == attempt["inputs_after"],
            "One or more watched inputs changed during the gate")
    for name, identity in watched.items():
        require(attempt["inputs_before"].get(name) == identity,
                f"Gate omitted or used a stale watched input: {name}")
    for name, identity in attempt["inputs_before"].items():
        require(name in watched or path_identity(Path(name)) == identity,
                f"A gate input changed since execution: {name}")


def verify_gate(run, gate_id, attempt, binding, app, watched):
    verify_attempt_inputs(attempt, run, watched)
    application = (app, binding["manifest_sha256"])
    if gate_id in FROZEN_GATES:
        summary = verify_frozen(gate_id.removeprefix("frozen-"), attempt, binding)
    elif gate_id in NATIVE_GATES:
        summary = verify_native(gate_id, attempt, run, application=application)
    elif gate_id == PREVIOUS_PROJECT_GATE:
        previous = prior_project_inputs(binding)
        summary = verify_native("native-pulsar-fresh", attempt, run, application=application,
                                fresh_inputs=previous)
        summary.update(kind="native-previous-project-reopen", baseline="package-9",
                       prior_project_sha256=sha256_file(previous[0]))
    elif gate_id == PORTABLE_GATE:
        summary = verify_portable(attempt, app, run.root)
    else:
        raise ValueError(f"Unknown distribution gate: {gate_id}")
    return {**summary, "artifact_mode": binding["mode"], "archive_sha256": binding["archive_sha256"],
            "application_manifest_sha256": binding["manifest_sha256"],
            "backend_receipt_sha256": binding["backend_receipt_sha256"]}


def _can_reuse(run, gate_id, binding, app, watched):
    attempt = run.latest(gate_id)
    if attempt is None:
        return False
    try:
        verify_gate(run, gate_id, attempt, binding, app, watched)
    except (OSError, ValueError, KeyError, TypeError) as error:
        print(f"{gate_id}: retrying after evidence verification: {error}", flush=True)
        return False
    print(f"{gate_id}: verified previous successful attempt", flush=True)
    return True


def _run_portable(run, args, app, archive):
    return run.execute(
        PORTABLE_GATE,
        lambda attempt: [
            args.node, run.root / "e2e/packaged-portability-smoke.mjs",
            "--app", app, "--python", args.python, "--tools-dir", args.tools_dir,
            "--output", attempt / "portability", "--disconnect-inspector-on-quit",
        ],
        timeout=600, cwd=run.workdir,
        watch=(app, archive, *playwright_paths(args.tools_dir),
               Path(args.node).resolve(), Path(args.python).resolve()),
    )


def _run_frozen(run, args, gate_id, app, archive):
    _, _, executable, _ = app_files(app)
    return run.execute(
        gate_id,
        lambda attempt: [
            args.python, "-X", "context_aware_warnings=1",
            checker_for(gate_id.removeprefix("frozen-")), "--executable", executable,
            "--output", attempt / "frozen",
        ],
        cwd=run.workdir, timeout=2700, watch=(app, archive, Path(args.python).resolve()),
    )


def run_validation(run, *, binding, python, node, tools_dir, stage="all"):
    """Run real gates against a stage binding already verified by the release CLI."""
    require(stage in VALIDATION_STAGES, f"Unknown validation stage: {stage}")
    run.require_current()
    app, archive = verify_artifact_inputs(run, binding)
    args = SimpleNamespace(
        python=resolve_executable(python),
        node=resolve_executable(node) if stage != "frozen" else None,
        tools_dir=Path(tools_dir).resolve() if tools_dir else None,
    )
    if stage != "frozen":
        fail_if_unavailable(args.tools_dir)
    watched = {str(path): path_identity(path) for path in (app, archive)}
    errors = []

    def run_gate(gate_id, operation):
        if _can_reuse(run, gate_id, binding, app, watched):
            return
        print(f"{gate_id}: running", flush=True)
        attempt = operation()
        print(f"{gate_id}: exit {attempt['exit_code']} ({attempt['attempt_dir']})", flush=True)
        try:
            verify_gate(run, gate_id, attempt, binding, app, watched)
        except (OSError, ValueError, KeyError, TypeError) as error:
            print(f"{gate_id}: {error}", flush=True)
            errors.append(f"{gate_id}: {error}")

    if stage in {"all", "portable"}:
        run_gate(PORTABLE_GATE, lambda: _run_portable(run, args, app, archive))
    if stage in {"all", "frozen"}:
        for gate_id in FROZEN_GATES:
            run_gate(gate_id, lambda: _run_frozen(run, args, gate_id, app, archive))
    if stage in {"all", "native"}:
        application = (app, binding["manifest_sha256"])
        try:
            run_native(run, args, application=application, additional_inputs=(archive,))
        except (OSError, ValueError, KeyError, TypeError) as error:
            errors.append(str(error))
        prior = prior_project_inputs(binding)
        run_gate(
            PREVIOUS_PROJECT_GATE,
            lambda: execute_native(
                run, args, "native-pulsar-fresh", application, fresh_inputs=prior,
                additional_inputs=(archive,), receipt_gate=PREVIOUS_PROJECT_GATE,
            ),
        )
    require(not errors, "Distribution validation encountered failures: " + "; ".join(errors))
    run.require_current()


def collect_validation(run, *, binding):
    """Recheck every required gate and preserve all attempt outcomes."""
    run.require_current()
    app, archive = verify_artifact_inputs(run, binding)
    watched = {str(path): path_identity(path) for path in (app, archive)}
    history = {}
    accepted = {}
    findings = []
    for gate_id in VALIDATION_GATES:
        gate_dir = run.output / "gates" / gate_id
        records = history[gate_id] = []
        if (gate_dir / ".running").exists():
            findings.append(f"{gate_id}: active or interrupted gate")
            continue
        attempts = run.attempts(gate_id)
        for index, path in enumerate(attempts):
            try:
                attempt = run.read_attempt(gate_id, path)
                records.append({
                    "receipt": (path / "receipt.json").relative_to(run.output).as_posix(),
                    "receipt_sha256": sha256_file(path / "receipt.json"),
                    "exit_code": attempt["exit_code"],
                    "process_passed": process_passed(attempt),
                    "source_unchanged": attempt["source_before"] == attempt["source_after"],
                    "inputs_unchanged": attempt["inputs_before"] == attempt["inputs_after"],
                })
                if index == len(attempts) - 1:
                    accepted[gate_id] = verify_gate(run, gate_id, attempt, binding, app, watched)
            except (OSError, ValueError, KeyError, TypeError, subprocess.SubprocessError) as error:
                findings.append(f"{gate_id}/{path.name}: {error}")
        if gate_id not in accepted:
            findings.append(f"{gate_id}: missing a qualifying final attempt")
    run.require_current()
    require(all(path_identity(Path(path)) == identity for path, identity in watched.items()),
            "The App or ZIP changed during collection")
    return {
        "schema": SCHEMA,
        "mode": binding["mode"],
        "status": "failed" if findings else "passed",
        "signature_type": binding["signature"]["type"],
        "notarization_status": (
            binding["notarization"]["status"] if binding["notarization"] is not None else "pending"
        ),
        "source_sha256": run.metadata["source"]["sha256"],
        "artifact": {
            "archive_sha256": binding["archive_sha256"],
            "archive_size": archive.stat().st_size,
            "application_manifest_sha256": binding["manifest_sha256"],
            "backend_receipt_sha256": binding["backend_receipt_sha256"],
            "backend_executable_sha256": binding["backend_executable_sha256"],
        },
        "required_gates": list(VALIDATION_GATES),
        "accepted_gates": accepted,
        "attempt_history": history,
        "findings": findings,
        "clean_machine_gatekeeper": "pending",
        "hosted_ci": "pending",
        "publication": "pending",
    }
