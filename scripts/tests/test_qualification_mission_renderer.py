"""The real mission renderer suite is a mandatory combined-source gate."""

from pathlib import Path
import sys


ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "scripts"))

from qualification_source import (  # noqa: E402
    MISSION_RENDERER_IDENTITY,
    SOURCE_GATES,
    _mission_renderer_command,
)
from qualify_release import GATE_OWNERS, PROFILE_GATES  # noqa: E402


def test_measured_renderer_suite_is_required_for_combined_source_qualification():
    gate = "mission-renderer"
    assert gate in SOURCE_GATES["full"]
    assert gate in PROFILE_GATES["source"]
    assert gate in PROFILE_GATES["local-release"]
    assert gate not in SOURCE_GATES["desktop"]
    assert gate not in SOURCE_GATES["backend"]
    assert gate not in PROFILE_GATES["ci-desktop"]
    assert GATE_OWNERS[gate] == "source"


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
