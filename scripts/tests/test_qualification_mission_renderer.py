"""The real mission renderer suite is a mandatory combined-source gate."""

from pathlib import Path
import sys


ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "scripts"))

from qualification_source import (  # noqa: E402
    MISSION_RENDERER_IDENTITY,
    SOURCE_GATES,
    _mission_renderer_command,
    _renderer_pending_evidence,
    _vitest_terminal_counts,
)
from qualify_release import GATE_OWNERS, PROFILE_GATES  # noqa: E402


def test_measured_renderer_suite_is_required_for_combined_source_qualification():
    gate = "mission-renderer"
    assert gate in SOURCE_GATES["full"]
    assert gate in PROFILE_GATES["source"]
    assert gate in PROFILE_GATES["local-release"]
    assert gate not in SOURCE_GATES["desktop"]
    assert gate not in SOURCE_GATES["backend"]
    assert gate not in SOURCE_GATES["static"]
    assert gate not in PROFILE_GATES["ci-desktop"]
    assert GATE_OWNERS[gate] == "source"


def test_static_subset_does_not_repeat_backend_or_renderer_suites(tmp_path):
    from qualify_release import STATIC, parser_for_cli

    assert SOURCE_GATES["static"] == STATIC
    args = parser_for_cli().parse_args(["source", "--subset", "static", "--output", str(tmp_path)])
    assert args.subset == "static"
    assert set(STATIC) <= set(PROFILE_GATES["source"])
    assert not set(STATIC) & set(SOURCE_GATES["backend"] + SOURCE_GATES["desktop"])


def test_mission_renderer_command_targets_entire_actual_suite(tmp_path):
    command = _mission_renderer_command(sys.executable, "node", tmp_path, ROOT)
    assert command[:7] == [
        sys.executable, "-B", "-X", "utf8", "-c", MISSION_RENDERER_IDENTITY, ROOT
    ]
    assert command[7:] == [
        tmp_path, "node", ROOT / "node_modules/vitest/vitest.mjs", "run",
        "--config", ROOT / "e2e/mission.vitest.config.ts", "--maxWorkers=1",
        "--reporter=default", "--reporter=junit",
        f"--outputFile.junit={tmp_path / 'junit.xml'}",
    ]
    assert (ROOT / "e2e/mission.vitest.config.ts").is_file()


def test_vitest_pending_summary_counts_actual_skip_and_todo_output():
    # Actual focused run: measured CombinedFigure, explicitly unavailable
    # native archive and project-panel fault controls.
    assert _vitest_terminal_counts("      Tests  4 passed | 3 skipped | 1 todo (8)\n") == (4, 4, 8)
    # Actual measured complex-cross mission renderer launcher check.
    assert _vitest_terminal_counts("      Tests  1 passed (1)\n") == (1, 0, 1)


def test_renderer_pending_registry_names_real_preserved_controls():
    for record in _renderer_pending_evidence(ROOT):
        source = (ROOT / record["classname"]).read_text(encoding="utf-8")
        assert record["name"].split(" > ")[-1] in source
        assert record["reason"] in source


def test_source_fixture_root_reaches_real_capability_probe(tmp_path):
    import hashlib
    import json
    import shutil

    import pytest

    from qualification_evidence import process_passed, run_process
    from qualification_source import mission_fixture_environment
    from qualify_release import parser_for_cli

    configured = mission_fixture_environment().get(
        "STINGRAY_TEST_NAS_ROOT", "/Volumes/data/StingrayExplorer"
    )
    relative = Path("mission-observations/nustar/30001023002/nu30001023002A01_cl.evt.gz")
    source = Path(configured) / relative
    if not source.is_file():
        pytest.skip("Requires verified original NuSTAR 30001023002 FPMA observation")
    alternate = tmp_path / "actual-observations"
    copied = alternate / relative
    copied.parent.mkdir(parents=True)
    shutil.copyfile(source, copied)
    with copied.open("rb") as stream:
        assert hashlib.file_digest(stream, "sha256").hexdigest() == (
            "16bb367ef24254782b87a1995da1d217be49ad0726f29d54d411467f9948c80a"
        )
    args = parser_for_cli().parse_args([
        "source", "--subset", "backend", "--output", str(tmp_path / "output"),
        "--mission-fixture-root", str(alternate),
    ])
    environment = mission_fixture_environment(args.mission_fixture_root)
    assert environment == {"STINGRAY_TEST_NAS_ROOT": str(alternate.resolve())}
    command = [
        sys.executable, "-B", "-c",
        "import json,sys; sys.path[:0] = sys.argv[1:]; "
        "from compatibility_runtime import optional_evidence_capabilities; "
        "print(json.dumps(optional_evidence_capabilities()))",
        str(ROOT / "scripts"),
    ]
    default_log = tmp_path / "default.log"
    explicit_log = tmp_path / "explicit.log"
    for log, overrides in ((default_log, {}), (explicit_log, environment)):
        result = run_process(command, cwd=tmp_path, log=log, env=overrides, timeout=30)
        assert process_passed(result), result
    default = json.loads(default_log.read_text())
    explicit = json.loads(explicit_log.read_text())
    assert "mission_fixture_root" not in default
    assert explicit["mission_fixture_root"] == str(alternate.resolve())
    assert explicit["nustar_a_nas"] and explicit["nustar_a"]
    assert not explicit["nicer_tutorial"] and not explicit["vela_pair"]
    assert explicit["darwin_smb"] == default["darwin_smb"]
