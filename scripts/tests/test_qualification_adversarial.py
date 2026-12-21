"""Adversarial qualification controls using real source, subprocesses and artifacts."""

import importlib
import json
import os
from pathlib import Path
import platform
import shutil
import signal
import sys
import xml.etree.ElementTree as ET
from qualification_artifacts import (
    EVIDENCE,
    ROOT,
    current_checkout_copy,
    read_record,
    require_file,
)

import pytest

pytest_plugins = ("qualification_artifacts",)


@pytest.fixture
def evidence():
    return importlib.import_module("qualification_evidence")


@pytest.fixture
def collector(evidence):
    return importlib.import_module("qualify_release")


@pytest.fixture
def checkout(tmp_path):
    return current_checkout_copy(tmp_path / "checkout")


@pytest.fixture
def run(evidence, checkout, tmp_path):
    return evidence.QualificationRun(
        checkout, tmp_path / "evidence", tmp_path / "working"
    )


def execute(run, gate="fixture", code=None, *arguments, watch=()):
    return run.execute(
        gate,
        lambda directory: (
            [sys.executable, "-c", code, *arguments]
            if code is not None
            else [sys.executable, "-B", "-m", "json.tool", run.root / "package.json"]
        ),
        cwd=run.workdir,
        timeout=20,
        watch=watch,
    )


def test_native_workflow_dispatch_matches_current_real_drivers():
    from qualification_native import (
        NATIVE_GATES, NATIVE_REPORT_SOURCES, PENDING_NATIVE_WORKFLOWS, REQUIRED_CHECKS, WORKFLOWS,
    )

    for gate in NATIVE_GATES:
        name = gate.removeprefix("native-")
        family = name.removesuffix("-fresh")
        source = (ROOT / "e2e" / f"{WORKFLOWS[family]}-workflow.mjs").read_text()
        if family in PENDING_NATIVE_WORKFLOWS:
            assert "runPackagedQualification" in source
        else:
            source_bindings = NATIVE_REPORT_SOURCES[family]
            implementation = (
                source_bindings.get("native_driver_sha256")
                or source_bindings.get("core_driver_sha256")
                or source_bindings["harness_source_sha256"]
            )
            driver = (ROOT / "e2e" / implementation).read_text()
            assert all(check in driver for check in REQUIRED_CHECKS[name])


def test_native_macos_architecture_uses_actual_host():
    from qualification_native import native_macos_architecture

    if platform.system() == "Darwin":
        from qualification_candidate import native_platform

        expected = platform.machine()
        assert expected in {"arm64", "x86_64"}
        assert native_macos_architecture() == expected
        assert native_platform() == ("darwin", expected)
    else:
        with pytest.raises(ValueError, match="requires a native macOS host"):
            native_macos_architecture()
        if platform.system() == "Linux":
            from qualification_candidate import native_platform

            expected = platform.machine()
            assert expected in {"x86_64", "aarch64"}
            assert native_platform() == ("linux", expected)


def test_source_change_during_actual_command_is_visible(run, evidence, checkout):
    source = checkout / "src" / "App.tsx"
    attempt = execute(
        run,
        "fixture",
        "from pathlib import Path; import sys; "
        "file = Path(sys.argv[1]); file.write_bytes(file.read_bytes() + b'\\n')",
        source,
    )
    assert evidence.process_passed(attempt)
    assert attempt["source_before"] != attempt["source_after"]
    with pytest.raises(ValueError, match="Sources differ"):
        run.require_current()


def test_windows_installer_hook_change_invalidates_source_evidence(
    evidence, checkout, tmp_path
):
    relative = Path("resources/installer.nsh")
    original = ROOT / relative
    owned = checkout / relative
    owned.parent.mkdir()
    shutil.copy2(original, owned)
    before = evidence.QualificationRun(checkout, tmp_path / "installer-evidence")
    assert before.metadata["source"]["entries"][relative.as_posix()] == evidence.file_identity(
        original
    )
    before.require_current()

    # Change only a task-owned copy of the real installer hook.
    content = owned.read_bytes()
    owned.write_bytes(content + b"\n")
    after = evidence.snapshot(checkout)
    assert after["sha256"] != before.metadata["source"]["sha256"]
    with pytest.raises(ValueError, match=r"resources/installer\.nsh"):
        before.require_current()
    assert original.read_bytes() == content


def test_native_windows_workspace_locks_are_bound_to_source_evidence(
    evidence, checkout, tmp_path
):
    workspace = Path("platforms/windows-arm64")
    names = (
        "pixi.toml", "pixi.lock", "requirements-runtime.in",
        "requirements-binary.lock", "requirements-source-build.lock",
        "requirements-freeze-tooling.lock", "requirements-dev.lock",
        "requirements-qualification.lock", "sources.json",
    )
    (checkout / workspace).mkdir(parents=True, exist_ok=True)
    for name in names:
        relative = workspace / name
        shutil.copy2(ROOT / relative, checkout / relative)
    before = evidence.QualificationRun(checkout, tmp_path / "native-workspace-evidence")
    entries = before.metadata["source"]["entries"]
    assert {name for name in entries if name.startswith(workspace.as_posix() + "/")} == {
        (workspace / name).as_posix() for name in names
    }
    for name in names:
        relative = workspace / name
        assert entries[relative.as_posix()] == evidence.file_identity(ROOT / relative)
    before.require_current()

    relative = workspace / "pixi.lock"
    owned = checkout / relative
    original = owned.read_bytes()
    owned.write_bytes(original + b"\n")
    assert evidence.snapshot(checkout)["sha256"] != before.metadata["source"]["sha256"]
    with pytest.raises(ValueError, match=r"platforms/windows-arm64/pixi\.lock"):
        before.require_current()
    assert (ROOT / relative).read_bytes() == original


@pytest.mark.parametrize(
    "filename", [
        "native-workspace-runtime.cjs", "packaged-native-win32-manager.cjs",
        "native-external-macos-harness.cjs",
    ]
)
def test_native_commonjs_driver_change_invalidates_source_evidence(
    evidence, checkout, tmp_path, filename
):
    relative = Path("e2e") / filename
    original = ROOT / relative
    owned = checkout / relative
    owned.parent.mkdir()
    shutil.copy2(original, owned)
    before = evidence.QualificationRun(checkout, tmp_path / "native-evidence")
    assert before.metadata["source"]["entries"][relative.as_posix()] == evidence.file_identity(
        original
    )
    before.require_current()

    content = owned.read_bytes()
    owned.write_bytes(content + b"\n")
    after = evidence.snapshot(checkout)
    assert after["sha256"] != before.metadata["source"]["sha256"]
    with pytest.raises(ValueError, match=rf"e2e/{relative.stem}\.cjs"):
        before.require_current()
    assert original.read_bytes() == content


def test_successful_process_after_source_change_does_not_qualify(
    run, collector, checkout
):
    source = checkout / "src" / "App.tsx"
    attempt = execute(
        run,
        "typescript",
        "from pathlib import Path; import sys; "
        "Path(sys.argv[1]).touch(); Path(sys.argv[1]).write_text('changed')",
        source,
    )
    with pytest.raises(ValueError, match="Source snapshot changed"):
        collector.verify_attempt("typescript", attempt, run, "source")


def test_source_added_after_command_invalidates_prior_evidence(run, checkout):
    execute(run)
    shutil.copy2(ROOT / "src/App.tsx", checkout / "src" / "added.ts")
    with pytest.raises(ValueError, match=r"src/added\.ts"):
        run.require_current()


def test_reverted_bytes_and_mtime_still_invalidate_the_gate(run, checkout, collector):
    source = checkout / "src" / "App.tsx"
    attempt = execute(
        run,
        "typescript",
        "import os, sys; from pathlib import Path; "
        "file = Path(sys.argv[1]); original = file.read_bytes(); status = file.stat(); "
        "file.write_bytes(b'changed'); file.write_bytes(original); "
        "os.utime(file, ns=(status.st_atime_ns, status.st_mtime_ns))",
        source,
    )
    assert attempt["exit_code"] == 0
    assert source.read_bytes() == (ROOT / "src/App.tsx").read_bytes()
    with pytest.raises(ValueError, match="Sources were touched"):
        run.require_current()
    with pytest.raises(ValueError, match="Source snapshot changed"):
        collector.verify_attempt("typescript", attempt, run, "source")


@pytest.mark.parametrize(
    "change",
    ["rewrite", "delete"] + (["replace_with_link"] if os.name == "posix" else []),
)
def test_missing_or_tampered_command_log_is_refused(run, tmp_path, change):
    attempt_dir = Path(execute(run)["attempt_dir"])
    log = attempt_dir / "command.log"
    if change == "rewrite":
        log.write_text("fabricated success\n")
    else:
        original = log.read_bytes()
        log.unlink()
        if change == "replace_with_link":
            # The replacement has identical bytes and intentionally lies outside the run.
            other = tmp_path / "outside-log.txt"
            other.write_bytes(original)
            log.symlink_to(other)
    with pytest.raises(ValueError, match="Changed or missing"):
        run.latest("fixture")


def test_tampered_exit_receipt_refuses_apparent_success(run):
    attempt = execute(run, "fixture", "raise SystemExit(17)")
    assert attempt["exit_code"] == 17
    receipt = Path(attempt["attempt_dir"]) / "receipt.json"
    receipt.write_text(json.dumps({**attempt, "exit_code": 0}))
    with pytest.raises(ValueError, match="Tampered receipt"):
        run.latest("fixture")


def test_resealing_a_changed_receipt_detected_after_collect(run, evidence, collector):
    attempt = execute(run, "preflight")
    initial = collector.collect(run, "source")
    assert initial["status"] == "failed"
    receipt_dir = Path(attempt["attempt_dir"])
    receipt = receipt_dir / "receipt.json"
    receipt.write_text(json.dumps({**attempt, "finished_at": "2001-01-01T00:00:00Z"}))
    (receipt_dir / "receipt.sha256").write_text(evidence.sha256_file(receipt) + "\n")
    assert run.latest("preflight")["finished_at"].startswith("2001")
    with pytest.raises(ValueError, match="manifest differs"):
        collector.verify(run, "source")


def test_preflight_and_a_success_log_cannot_supply_missing_release_gates(
    run, collector
):
    execute(run, "preflight", "print('all checks passed')")
    manifest = collector.collect(run, "local-release")
    assert manifest["status"] == "failed"
    assert "candidate-build" in manifest["required_gates"]
    assert "candidate-archive" in manifest["required_gates"]
    assert "mission-renderer" in manifest["required_gates"]
    assert "compatibility" in manifest["required_gates"]
    assert "frozen-pulsar" in manifest["required_gates"]
    assert "native-pulsar-fresh" in manifest["required_gates"]
    assert "portable-startup" in manifest["required_gates"]
    assert manifest["accepted_gates"] == {}
    assert all(
        any(finding.startswith(f"{gate}:") for finding in manifest["findings"])
        for gate in manifest["required_gates"]
    )


def test_collector_records_failure_even_if_command_prints_success(run, collector):
    execute(run, "typescript", "print('success'); raise SystemExit(9)")
    manifest = collector.collect(run, "source")
    assert manifest["status"] == "failed"
    assert "typescript" not in manifest["accepted_gates"]
    assert manifest["attempt_history"]["typescript"][0]["exit_code"] == 9
    assert any(
        "typescript/" in finding and "process exit" in finding
        for finding in manifest["findings"]
    )


def test_source_collector_rejects_unexpected_skip_in_zero_exit_junit(run, collector):
    source = importlib.import_module("qualification_source")
    gate = "qualification-adversarial"
    # Run an actual source test collection in an isolated checkout without its
    # optional preserved stage evidence. Include an actual release-version test
    # module so this produces both ordinary passes and explicit skips.
    scripts = run.root / "scripts"
    tests = scripts / "tests"
    tests.mkdir(parents=True)
    for path in (ROOT / "scripts").glob("*.py"):
        shutil.copy2(path, scripts / path.name)
    for name in (
        "qualification_artifacts.py",
        "test_macos_distribution_summary.py",
        "test_release_version.py",
    ):
        shutil.copy2(ROOT / "scripts/tests" / name, tests / name)
    shutil.copy2(ROOT / "pyproject.toml", run.root / "pyproject.toml")
    run = importlib.import_module("qualification_evidence").QualificationRun(
        run.root,
        run.output.with_name("with-tests"),
        run.workdir.with_name("with-tests-work"),
    )

    def actual_command(directory):
        command = source._pytest_command(
            sys.executable, directory, run.root, allow_git=False, adversarial=True
        )
        selection = command.index(run.root / source.ADVERSARIAL_PATH)
        command[selection : selection + 1] = [
            str(tests / "test_macos_distribution_summary.py")
            + "::test_mismatched_or_incomplete_evidence_is_rejected[mode]",
            tests / "test_release_version.py",
        ]
        return command

    attempt = run.execute(gate, actual_command, cwd=run.root, timeout=90)
    assert attempt["exit_code"] == 0
    attempt["command"] = list(
        map(
            os.fspath,
            source._pytest_command(
                sys.executable,
                Path(attempt["attempt_dir"]),
                run.root,
                allow_git=False,
                adversarial=True,
            ),
        )
    )
    with pytest.raises(
        ValueError, match="Unexpected qualification-adversarial skip cases"
    ):
        collector.verify_semantics(gate, attempt, run, "source")


@pytest.fixture(scope="module")
def native_precision_junit(tmp_path_factory):
    import numpy as np
    from qualification_skip_policy import expected_skips
    from scientific_compatibility import read_junit
    import subprocess

    precision = {
        "longdouble_mantissa": np.finfo(np.longdouble).nmant,
        "float64_mantissa": np.finfo(np.float64).nmant,
    }
    expected = expected_skips(precision, coverage="pulsar")
    directory = tmp_path_factory.mktemp("native-precision-junit")
    report = directory / "junit.xml"
    backend = ROOT / "python-backend"
    cases = [
        backend
        / "tests/test_pulsar_adversarial.py::test_phaseogram_outer_edges_cover_extended_precision_observing_window",
        backend
        / "tests/test_pulsar_products.py::test_source_fingerprint_retains_extended_precision_and_ignores_padding",
    ]
    subprocess.run(
        [
            sys.executable,
            "-B",
            "-m",
            "pytest",
            "-q",
            "-p",
            "no:cacheprovider",
            *cases,
            "-o",
            "junit_family=xunit1",
            "--junitxml",
            report,
            "--basetemp",
            directory / "pytest",
        ],
        cwd=ROOT,
        check=True,
        timeout=90,
    )
    observed = read_junit(report)["skips"]
    assert observed == expected
    return report.read_bytes(), expected


@pytest.mark.parametrize("field", ["classname", "name", "message"])
def test_platform_skip_policy_preserves_identity_and_reason(
    native_precision_junit, tmp_path, field
):
    from scientific_compatibility import read_junit

    original, expected = native_precision_junit
    if not expected:
        return  # Actual x87 results contain no such skips.
    report = tmp_path / "junit.xml"
    report.write_bytes(original)
    # Deliberately corrupt an actual pytest receipt in place.
    tree = ET.parse(report)
    testcase = tree.getroot().findall(".//testcase")[1]
    target = testcase.find("skipped") if field == "message" else testcase
    target.set(field, target.attrib[field] + "-changed")
    tree.write(report, encoding="utf-8")
    changed = read_junit(report)
    assert changed["statistics"]["skipped"] == len(expected)
    assert changed["skips"] != expected


def test_portable_ci_preserves_actual_pending_evidence_and_rejects_changed_skip(
    tmp_path,
):
    """An unavailable mission fixture may qualify CI accounting, never a release."""
    import subprocess

    from compatibility_runtime import isolated_environment
    from qualification_skip_policy import expected_skips, pending_evidence_skips
    from scientific_compatibility import (
        classify_skip_evidence,
        read_identity,
        read_junit,
    )
    import stingray

    for directory in ("tmp", "matplotlib", "numba-cache"):
        (tmp_path / directory).mkdir()
    backend = ROOT / "python-backend"
    pending_node = "test_positive_measured_power_colours_capture"
    measured_node = "test_real_localhost_resolution_is_rejected"
    pending_module = backend / "tests/test_nicer_positive_power_colors.py"
    measured_module = backend / "tests/test_remote_source.py"
    empty_observations = tmp_path / "unavailable-observations"
    empty_observations.mkdir()
    environment = isolated_environment(Path(sys.executable), tmp_path, backend=backend)
    environment["STINGRAY_TEST_NAS_ROOT"] = str(empty_observations)
    report = tmp_path / "actual.xml"
    log = tmp_path / "actual.log"
    with log.open("wb") as stream:
        subprocess.run(
            [
                sys.executable,
                "-B",
                ROOT / "scripts/scientific_compatibility.py",
                "--worker",
                stingray.__version__,
                "",
                "-q",
                "-p",
                "no:cacheprovider",
                "--junitxml",
                report,
                "--basetemp",
                tmp_path / "pytest",
                f"{pending_module}::{pending_node}",
                f"{measured_module}::{measured_node}",
            ],
            cwd=ROOT,
            env=environment,
            stdout=stream,
            stderr=subprocess.STDOUT,
            timeout=90,
            check=True,
        )
    identity = read_identity(log)
    observed = read_junit(report)
    assert observed["statistics"]["passed"] == 1
    assert observed["statistics"]["skipped"] == 1
    selected = {tuple(case) for case in observed["identities"]}
    allowances = [
        case
        for case in expected_skips(identity, allow_git=True)
        if (case["classname"], case["name"]) in selected
    ]
    pending = [
        case
        for case in pending_evidence_skips(identity)
        if (case["classname"], case["name"]) in selected
    ]
    assert len(pending) == 1 and pending[0]["name"] == pending_node
    assert observed["skips"] == pending
    with pytest.raises(ValueError, match="Required qualification evidence unavailable"):
        classify_skip_evidence(
            observed["skips"], allowances, pending, portable_ci=False
        )
    accounted = classify_skip_evidence(
        observed["skips"], allowances, pending, portable_ci=True
    )
    assert accounted["pending_evidence_skips"] == pending
    assert accounted["release_qualified"] is False

    # Alter only the actual skipped result's reason, preserving the original
    # case identity and passed/skipped counts.
    tree = ET.parse(report)
    skipped = tree.find(".//skipped")
    assert skipped is not None
    skipped.set("message", skipped.attrib["message"] + "-changed")
    altered = tmp_path / "altered.xml"
    tree.write(altered, encoding="utf-8")
    changed = read_junit(altered)
    assert changed["statistics"] == observed["statistics"]
    with pytest.raises(ValueError, match="Unexpected pytest skips"):
        classify_skip_evidence(changed["skips"], allowances, pending, portable_ci=True)


def test_actual_failure_stays_in_attempt_history(run, evidence):
    passed = execute(run)
    failed = execute(run, "fixture", "raise SystemExit(19)")
    assert len(run.attempts("fixture")) == 2
    assert evidence.process_passed(
        run.read_attempt("fixture", Path(passed["attempt_dir"]))
    )
    assert run.latest("fixture") == failed
    assert not evidence.process_passed(failed)


def test_receipt_replay_into_another_run_fails_even_at_same_source(
    run, evidence, tmp_path
):
    source_attempt = execute(run)
    other = evidence.QualificationRun(run.root, tmp_path / "other-evidence")
    destination = (
        other.output / "gates" / "fixture" / Path(source_attempt["attempt_dir"]).name
    )
    shutil.copytree(source_attempt["attempt_dir"], destination)
    assert other.metadata["source"] == run.metadata["source"]
    with pytest.raises(ValueError, match="Stale or mismatched"):
        other.latest("fixture")


def test_root_exit_zero_with_owned_detached_child_must_fail(run, evidence, collector):
    attempt = execute(
        run,
        "typescript",
        "import os, subprocess, sys, time; "
        "child = subprocess.Popen([sys.executable, '-c', 'import time; time.sleep(30)'], "
        "start_new_session=os.name == 'posix'); print(child.pid, flush=True); time.sleep(2)",
    )
    pid = int((Path(attempt["attempt_dir"]) / "command.log").read_text().strip())
    assert attempt["exit_code"] == 0
    assert pid in attempt["leaked_children"]
    assert attempt["surviving_children"] == []
    assert not evidence.process_passed(attempt)
    with pytest.raises(ValueError, match="unclean process exit"):
        collector.verify_attempt("typescript", attempt, run, "source")


def test_signalled_child_cannot_be_counted_as_normal_exit(run, evidence):
    attempt = execute(
        run, "fixture", "import os, signal; os.kill(os.getpid(), signal.SIGTERM)"
    )
    if os.name == "posix":
        assert attempt["exit_code"] == -signal.SIGTERM
    else:
        assert attempt["exit_code"] != 0
    assert not evidence.process_passed(attempt)


@pytest.mark.parametrize("artifact", ["app", "archive"])
def test_changed_native_artifact_is_detected_after_actual_command(
    run, collector, tmp_path, artifact, beta_package
):
    original_app, original_archive, *_ = beta_package
    app = tmp_path / "Stingray Explorer.app"
    app.mkdir(mode=0o755)
    binary = app / "electron"
    shutil.copy2(original_app / "Contents/MacOS/Stingray Explorer", binary)
    archive = tmp_path / "candidate.zip"
    shutil.copy2(original_archive, archive)
    target = binary if artifact == "app" else archive
    code = (
        "import os, sys; os.chmod(sys.argv[1], 0o644)"
        if artifact == "app" and os.name == "posix"
        else "from pathlib import Path; import sys; file = Path(sys.argv[1]); file.open('ab').write(b'changed')"
    )
    attempt = execute(run, "candidate-archive", code, target, watch=(app, archive))
    changed = str(app if artifact == "app" else archive)
    untouched = str(archive if artifact == "app" else app)
    assert attempt["exit_code"] == 0
    assert attempt["inputs_before"][changed] != attempt["inputs_after"][changed]
    assert attempt["inputs_before"][untouched] == attempt["inputs_after"][untouched]
    with pytest.raises(ValueError, match="Watched inputs changed"):
        collector.verify_attempt("candidate-archive", attempt, run, "local-release")


def test_mismatched_zip_is_refused_even_with_correct_old_extraction_and_fresh_checksum(
    evidence, tmp_path, beta_package
):
    candidate = importlib.import_module("qualification_candidate")
    from zipfile import ZipFile

    app, archive, original, signature, *_ = beta_package
    # Deliberately substitute one real member with its same-length mutated
    # bytes. The member-level hash must reject before any missing-member check.
    changed = tmp_path / "candidate.zip"
    with ZipFile(archive) as source, ZipFile(changed, "w") as destination:
        member = source.getinfo(f"{app.name}/Contents/MacOS/Stingray Explorer")
        data = source.read(member)
        destination.writestr(member, bytes([data[0] ^ 1]) + data[1:])
    application = {
        "app": str(app),
        "platform": "darwin",
        "architecture": "arm64",
        "manifest_sha256": original["sha256"],
        "signature": signature,
    }
    report = {
        "schema": "stingray-explorer.qualification-archive.v1",
        "archive": str(changed),
        "sha256": evidence.sha256_file(changed),
        "size": changed.stat().st_size,
        "extracted_app": str(app),
        **application,
    }
    (tmp_path / candidate.ARCHIVE_REPORT).write_text(json.dumps(report))
    with pytest.raises(ValueError, match="Archived data differs"):
        candidate.verify_archive(tmp_path, application)


def test_startup_smoke_cannot_qualify_named_native_workflow(
    checkout, evidence, collector, tmp_path, beta_package
):
    native = importlib.import_module("qualification_native")
    app, _, manifest, *_ = beta_package
    tools = ROOT / "release" / "verified-distribution-evidence" / "tools"
    report = require_file(EVIDENCE / "packaged-portability-pulsar-2026-11-16.json")
    harness = checkout / "e2e/modeling-workflow.mjs"
    harness.parent.mkdir()
    shutil.copy2(ROOT / "e2e/modeling-workflow.mjs", harness)
    run = evidence.QualificationRun(checkout, tmp_path / "run")
    attempt = run.execute(
        "native-modeling",
        lambda directory: [
            sys.executable,
            "-c",
            "import shutil, sys; from pathlib import Path; output=Path(sys.argv[1]); output.mkdir(); shutil.copy2(sys.argv[2], output/'result.json')",
            directory / "workflow",
            report,
        ],
        watch=(app, Path(sys.executable).resolve()),
        cwd=run.workdir,
    )
    # Mutate the genuine copy-command receipt to claim the real native workflow.
    # The verifier must reject the preserved startup report at its schema gate.
    attempt["command"] = [
        sys.executable,
        str(harness),
        "--app",
        str(app),
        "--tools-dir",
        str(tools),
        "--python",
        sys.executable,
        "--output",
        str(Path(attempt["attempt_dir"]) / "workflow"),
    ]
    with pytest.raises(ValueError, match="wrong workflow schema"):
        native.verify_native(
            "native-modeling", attempt, run, application=(app, manifest["sha256"])
        )


@pytest.mark.parametrize("relabelled_as_frozen", [False, True])
def test_source_only_result_cannot_qualify_as_frozen_even_with_copied_backend_receipt(
    run, collector, tmp_path, relabelled_as_frozen
):
    candidate = importlib.import_module("qualification_candidate")
    # This is an actual, complete measured M82 Linux frozen smoke receipt.
    frozen_path = require_file(EVIDENCE / "q7-linux-c507cdf-2026-12-19/result.json")
    old_frozen = read_record(frozen_path)
    app = tmp_path.resolve() / "Stingray Explorer"
    backend = app / "resources/python-backend"
    backend.mkdir(parents=True)
    build_receipt = backend / "build-receipt.json"
    build_receipt.write_text(json.dumps(old_frozen["backend_receipt"]))
    app_report = {"app": str(app), "platform": "linux"}
    # A genuine source-only qualification receipt or a replay of a genuine
    # historical frozen receipt can never be accepted as this process's result.
    source_record = collector.collect(run, "source")
    report = frozen_path if relabelled_as_frozen else tmp_path / "source-evidence.json"
    if not relabelled_as_frozen:
        report.write_text(
            json.dumps(
                {**source_record, "backend_receipt": old_frozen["backend_receipt"]}
            )
        )
    attempt = execute(
        run,
        "frozen-core",
        "import shutil, sys; from pathlib import Path; output=Path(sys.argv[1]); output.mkdir(); shutil.copy2(sys.argv[2], output/'result.json')",
        tmp_path / "frozen-output",
        report,
        watch=(app,),
    )
    output = Path(attempt["attempt_dir"]) / "frozen"
    shutil.move(tmp_path / "frozen-output", output)
    executable = backend / "stingray-backend"
    attempt["command"] = [
        sys.executable,
        "-X",
        "context_aware_warnings=1",
        str(candidate.checker_for("core")),
        "--executable",
        str(executable),
        "--output",
        str(output),
    ]
    assert attempt["exit_code"] == 0
    assert attempt["observed_children"] == []
    rejection = (
        "do not match observed processes"
        if relabelled_as_frozen
        else "failed frozen checker"
    )
    with pytest.raises(ValueError, match=rejection):
        candidate.verify_frozen("core", attempt, app_report)


@pytest.mark.parametrize(
    "kind", ["modeling", "posterior", "simulator", "pulsar", "assessment"]
)
def test_frozen_measured_check_count_and_names_match_actual_receipts(evidence, kind):
    candidate = importlib.import_module("qualification_candidate")
    receipt_fixture = (
        "frozen_check_receipts_1ef7416.json"
        if kind == "assessment"
        else "frozen_check_receipts_67d6ff1.json"
    )
    fixture = json.loads(Path(__file__).with_name(receipt_fixture).read_text())
    report = fixture["reports"][kind]
    assert report["schema"] == candidate.FROZEN_SCHEMAS[kind]
    checks = candidate._validated_frozen_checks(kind, report)
    assert checks == report["checks"]

    # Deliberately omit one actual receipt. The previous check count must not
    # make a partially recorded current run look complete.
    with pytest.raises(ValueError, match="expected all .* distinct frozen checks"):
        candidate._validated_frozen_checks(kind, {**report, "checks": checks[:-1]})

    # Corrupt the name of the actual measured-rate check. The simulator also
    # binds every historical workflow check, so exercise each identity there.
    indices = (
        range(len(checks))
        if kind == "simulator"
        else [
            i for i, check in enumerate(checks) if check["name"].startswith("measured ")
        ]
    )
    assert indices
    for index in indices:
        changed = [dict(check) for check in checks]
        changed[index]["name"] += "-changed"
        with pytest.raises(
            ValueError,
            match="missing required named|missing measured RXTE M82|missing measured phase-selection",
        ):
            candidate._validated_frozen_checks(kind, {**report, "checks": changed})
