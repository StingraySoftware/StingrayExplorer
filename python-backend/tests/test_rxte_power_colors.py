"""Exercise the same M82 selection as the desktop Power Colors qualification."""

from services.io_utility_service import IOUtilityService
from services.project_service import ProjectService
from services.state_manager import StateManager
from services.timing_service import TimingService
from tests.check_rxte_power_colors import BANDS, DT, DURATION, check
from tests.mission_rxte import load_observation
from tests.mission_session import grant, grant_session as grant_session


def _round_trip(folder):
    source = load_observation(StateManager())
    state = StateManager()
    state.add_event_data("a", source.apply_mask(source.pi < 64, inplace=False))
    result = TimingService(state).calculate_power_colors(
        "a",
        DT,
        DURATION,
        BANDS,
        output_name="M82 colours",
        expected_dataset_id=state.get_event_identity("a"),
    )
    assert result["success"], result["message"]
    output = folder / "M82 colours.json"
    exported = IOUtilityService(state).export_object(
        "analysis_result",
        "M82 colours",
        "json",
        str(output),
        grant(output, "write"),
        expected_result_id=result["data"]["provenance"]["result_id"],
    )
    assert exported["success"], exported["message"]
    project = folder / "M82.srproj"
    saved = ProjectService(state).save(str(project), grant(project, "write"), {})
    assert saved["success"], saved["message"]
    check(project, output)


def test_measured_power_colors_project_and_export(grant_session, tmp_path):
    grant_session.submit(_round_trip, tmp_path).result()
