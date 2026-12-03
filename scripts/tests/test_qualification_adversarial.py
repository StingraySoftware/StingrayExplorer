"""Adversarial checks of qualification evidence using harmless fixture commands."""

import importlib
import json
import os
from pathlib import Path
import shutil
import signal
import stat
import sys
import xml.etree.ElementTree as ET
from zipfile import ZipFile, ZipInfo

import pytest


@pytest.fixture
def evidence(monkeypatch):
    monkeypatch.syspath_prepend(str(Path(__file__).resolve().parents[1]))
    return importlib.import_module("qualification_evidence")


@pytest.fixture
def collector(evidence):
    return importlib.import_module("qualify_release")


@pytest.fixture
def checkout(tmp_path):
    checkout = tmp_path / "checkout"
    (checkout / "src").mkdir(parents=True)
    (checkout / "package.json").write_text('{"name":"qualification-fixture"}\n')
    (checkout / "src" / "analysis.ts").write_text("export const setting = 4;\n")
    return checkout


@pytest.fixture
def run(evidence, checkout, tmp_path):
    return evidence.QualificationRun(
        checkout, tmp_path / "evidence", tmp_path / "working"
    )


def execute(run, gate="fixture", code="print('observed exit')", *arguments, watch=()):
    return run.execute(
        gate,
        lambda directory: [sys.executable, "-c", code, *arguments],
        cwd=run.workdir,
        timeout=20,
        watch=watch,
    )


def test_source_change_during_actual_command_is_visible(run, evidence, checkout):
    source = checkout / "src" / "analysis.ts"
    attempt = execute(
        run,
        "fixture",
        "from pathlib import Path; import sys; "
        "Path(sys.argv[1]).write_text('export const setting = 5;\\n')",
        source,
    )
    assert evidence.process_passed(attempt)
    assert attempt["source_before"] != attempt["source_after"]
    with pytest.raises(ValueError, match="Sources differ"):
        run.require_current()


def test_successful_process_after_source_change_does_not_qualify(
    run, collector, checkout
):
    source = checkout / "src" / "analysis.ts"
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
    (checkout / "src" / "added.ts").write_text("export const declared = true;\n")
    with pytest.raises(ValueError, match=r"src/added\.ts"):
        run.require_current()


def test_reverted_bytes_and_mtime_still_invalidate_the_gate(run, checkout, collector):
    source = checkout / "src" / "analysis.ts"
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
    assert source.read_text() == "export const setting = 4;\n"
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


def make_junit(directory, skipped_cases):
    suite = ET.Element(
        "testsuite",
        tests=str(1 + len(skipped_cases)),
        skipped=str(len(skipped_cases)),
        failures="0",
        errors="0",
    )
    ET.SubElement(suite, "testcase", classname="fixture", name="test_ordinary_pass")
    for case in skipped_cases:
        test = ET.SubElement(
            suite, "testcase", classname=case["classname"], name=case["name"]
        )
        ET.SubElement(test, "skipped", message=case["message"])
    ET.ElementTree(suite).write(directory / "junit.xml", encoding="utf-8")


def test_source_collector_rejects_unexpected_skip_in_zero_exit_junit(run, collector):
    source = importlib.import_module("qualification_source")
    gate = "qualification-adversarial"
    attempt = execute(run, gate, "print('1 passed, 1 skipped in 0.02s')")
    directory = Path(attempt["attempt_dir"])
    make_junit(
        directory,
        [{"classname": "fixture", "name": "test_silent_skip", "message": "local"}],
    )
    # Exercise semantic evidence admission independently of the file seals and runner.
    attempt["command"] = list(
        map(
            os.fspath,
            source._pytest_command(
                sys.executable,
                directory,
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


@pytest.mark.parametrize("field", ["classname", "name", "message"])
def test_platform_skip_policy_preserves_identity_and_reason(evidence, tmp_path, field):
    policy = importlib.import_module("qualification_skip_policy")
    compatibility = importlib.import_module("scientific_compatibility")
    expected = policy.expected_skips(
        {"longdouble_mantissa": 52, "float64_mantissa": 52},
        coverage="pulsar",
    )
    assert expected == [
        {
            "classname": "python-backend.tests.test_pulsar_adversarial",
            "name": f"test_phaseogram_outer_edges_cover_extended_precision_observing_window[{edge}]",
            "message": "This platform has no extended native timing precision",
        }
        for edge in ("start", "stop")
    ] + [
        {
            "classname": "python-backend.tests.test_pulsar_products",
            "name": "test_source_fingerprint_retains_extended_precision_and_ignores_padding",
            "message": "This native platform has no extra long-double precision",
        }
    ]
    make_junit(tmp_path, expected)
    assert compatibility.read_junit(tmp_path / "junit.xml")["skips"] == expected
    changed = [dict(case) for case in expected]
    changed[1][field] += "-changed"
    make_junit(tmp_path, changed)
    result = compatibility.read_junit(tmp_path / "junit.xml")
    assert result["statistics"]["skipped"] == len(expected)
    assert result["skips"] != expected
    assert not policy.expected_skips(
        {"longdouble_mantissa": 63, "float64_mantissa": 52},
        coverage="pulsar",
    )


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
    run, collector, tmp_path, artifact
):
    app = tmp_path / "Stingray Explorer.app"
    app.mkdir(mode=0o755)
    binary = app / "electron"
    binary.write_bytes(b"test app bytes")
    binary.chmod(0o755)
    archive = tmp_path / "candidate.zip"
    archive.write_bytes(b"archive identity fixture")
    target = binary if artifact == "app" else archive
    code = (
        "import os, sys; os.chmod(sys.argv[1], 0o644)"
        if artifact == "app" and os.name == "posix"
        else "from pathlib import Path; import sys; Path(sys.argv[1]).write_bytes(b'different')"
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
    evidence,
    tmp_path,
):
    candidate = importlib.import_module("qualification_candidate")
    app = tmp_path / "Stingray Explorer.app"
    app.mkdir()
    app.chmod(0o755)
    binary = app / "electron"
    binary.write_bytes(b"intended")
    binary.chmod(0o755)
    file_mode = stat.S_IMODE(binary.stat().st_mode)
    directory_mode = stat.S_IMODE(app.stat().st_mode)
    extracted = tmp_path / "retained-extraction" / app.name
    shutil.copytree(app, extracted)
    original = candidate.application_manifest(app)
    assert candidate.application_manifest(extracted) == original
    archive = tmp_path / "candidate.zip"
    with ZipFile(archive, "w") as document:
        root = ZipInfo(f"{app.name}/")
        root.create_system = 3
        root.external_attr = (stat.S_IFDIR | directory_mode) << 16
        document.writestr(root, b"")
        member = ZipInfo(f"{app.name}/electron")
        member.create_system = 3
        member.external_attr = (stat.S_IFREG | file_mode) << 16
        document.writestr(member, b"switched")
    application = {
        "app": str(app),
        "platform": "darwin",
        "architecture": "arm64",
        "manifest_sha256": original["sha256"],
        "signature": None,
    }
    report = {
        "schema": "stingray-explorer.qualification-archive.v1",
        "archive": str(archive),
        "sha256": evidence.sha256_file(archive),
        "size": archive.stat().st_size,
        "extracted_app": str(extracted),
        **application,
    }
    (tmp_path / candidate.ARCHIVE_REPORT).write_text(json.dumps(report))
    with pytest.raises(ValueError, match="Archived data differs"):
        candidate.verify_archive(tmp_path, application)


def test_startup_smoke_cannot_qualify_named_native_workflow(
    checkout, evidence, collector, tmp_path, monkeypatch
):
    candidate = importlib.import_module("qualification_candidate")
    native = importlib.import_module("qualification_native")
    app = tmp_path / "Stingray Explorer.app"
    mac = app / "Contents/MacOS"
    mac.mkdir(parents=True)
    (mac / "Stingray Explorer").write_bytes(b"desktop fixture")
    resources = app / "Contents/Resources"
    (resources / "python-backend").mkdir(parents=True)
    (resources / "app.asar").write_bytes(b"renderer fixture")
    (resources / "python-backend/stingray-backend").write_bytes(b"backend fixture")
    monkeypatch.setattr(
        candidate,
        "candidate_application",
        lambda *args: (app, "fixture-digest"),
        raising=False,
    )
    tools = tmp_path / "tools"
    for package in native.playwright_paths(tools):
        package.mkdir(parents=True)
        (package / "package.json").write_text(
            json.dumps({"version": native.PLAYWRIGHT_VERSION})
        )
    harness = checkout / "e2e" / "modeling-workflow.mjs"
    harness.parent.mkdir()
    harness.write_text(
        "from pathlib import Path\nimport json, sys\n"
        "output = Path(sys.argv[sys.argv.index('--output') + 1])\n"
        "output.mkdir()\n"
        "(output / 'result.json').write_text(json.dumps({"
        "'schema': 'stingray-explorer.portable-startup.v1', 'status': 'passed', 'checks': [],"
        "'backend_status': {'phase': 'ready'}}))\n"
    )
    run = evidence.QualificationRun(checkout, tmp_path / "run")
    attempt = run.execute(
        "native-modeling",
        lambda directory: [
            sys.executable,
            harness,
            "--app",
            app,
            "--tools-dir",
            tools,
            "--python",
            sys.executable,
            "--output",
            directory / "workflow",
        ],
        watch=(app, *native.playwright_paths(tools), Path(sys.executable).resolve()),
    )
    assert attempt["exit_code"] == 0
    with pytest.raises(ValueError, match="wrong workflow schema"):
        collector.verify_attempt("native-modeling", attempt, run, "local-release")


@pytest.mark.parametrize("relabelled_as_frozen", [False, True])
def test_source_only_result_cannot_qualify_as_frozen_even_with_copied_backend_receipt(
    run,
    collector,
    tmp_path,
    monkeypatch,
    relabelled_as_frozen,
):
    candidate = importlib.import_module("qualification_candidate")
    app = tmp_path / "Stingray Explorer.app"
    backend = app / "Contents/Resources/python-backend"
    backend.mkdir(parents=True)
    executable = backend / "stingray-backend"
    executable.write_bytes(b"frozen executable fixture")
    build_receipt = {
        "schema": "stingray-explorer.frozen-backend.v1",
        "source_sha256": "fixture",
    }
    (backend / "build-receipt.json").write_text(json.dumps(build_receipt))
    app_report = {
        "app": str(app),
        "platform": "darwin",
        "backend_receipt_sha256": "copied",
        "backend_executable_sha256": "fixture",
        "manifest_sha256": "fixture",
    }
    monkeypatch.setattr(candidate, "app_report_for", lambda *args: app_report)
    kind = "pulsar"
    _, expected_checks, expected_roots = candidate.FROZEN_CHECKS[kind]
    checks = [
        {"name": f"preflight-{index}", "status": "passed"}
        for index in range(expected_checks)
    ]
    for index in range(expected_roots):
        checks[index]["shutdown"] = {
            "root": {
                "pid": 9000000 + index,
                "created_at": 1,
                "executable": str(executable),
            },
            "exit_code": 0,
            "remaining_owned_children": [],
            "captured_owned_children": [{"pid": 9000010}],
        }
    report = {
        "schema": (
            "stingray-explorer.packaged-pulsar-smoke.v1"
            if relabelled_as_frozen
            else "stingray-explorer.source-http-preflight.v1"
        ),
        "scope": "source-only",
        "status": "passed",
        "remaining_owned_children": 0,
        "checks": checks,
        "backend_receipt": build_receipt,
    }
    attempt = run.execute(
        f"frozen-{kind}",
        lambda directory: [
            sys.executable,
            "-c",
            "from pathlib import Path; import sys; "
            "output = Path(sys.argv[1]); output.mkdir(); "
            "(output / 'result.json').write_text(sys.argv[2]); print('source preflight passed')",
            directory / "frozen",
            json.dumps(report),
        ],
        watch=(app,),
    )
    attempt["command"] = [
        sys.executable,
        "-X",
        "context_aware_warnings=1",
        str(candidate.checker_for(kind)),
        "--executable",
        str(executable),
        "--output",
        str(Path(attempt["attempt_dir"]) / "frozen"),
    ]
    assert attempt["exit_code"] == 0
    assert attempt["observed_children"] == []
    rejection = (
        "do not match observed processes"
        if relabelled_as_frozen
        else "schema|failed frozen checker"
    )
    with pytest.raises(ValueError, match=rejection):
        collector.verify_attempt(f"frozen-{kind}", attempt, run, "local-release")
