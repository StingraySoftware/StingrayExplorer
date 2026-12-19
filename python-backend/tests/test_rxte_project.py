"""A mission reader may attach a FITS processing function to decoded events."""

import json
import numpy as np
import pytest

from services.project_service import encode, decode
from services.state_manager import StateManager
from tests.mission_rxte import load_observation, reference_events
from tests.mission_session import grant_session as grant_session


def test_rxte_project_contains_only_decoded_science():
    state = StateManager()
    events = load_observation(state)
    reference = reference_events()
    processing = getattr(events, "_mission_specific_processing", None)
    payload = json.dumps(encode(events), allow_nan=False)
    assert "rxte_pca_event_file_interpretation" not in payload
    restored = decode(json.loads(payload))
    assert getattr(events, "_mission_specific_processing", None) is processing
    for key in (
        "time",
        "gti",
        "pi",
        "energy",
        "detector_id",
        "mjdref",
        "dt",
        "timesys",
        "timeref",
        "ephem",
        "mission",
        "instr",
    ):
        np.testing.assert_array_equal(getattr(restored, key), getattr(reference, key))
    for key in ("header", "energy_origin", "timezero", "mode"):
        assert getattr(restored, key) == getattr(events, key)
    np.testing.assert_array_equal(
        restored.to_lc(dt=0.125).counts, reference.to_lc(dt=0.125).counts
    )


def test_codec_still_rejects_functions_outside_reader_context():
    events = load_observation(StateManager())
    processor = getattr(events, "_mission_specific_processing", None)
    if processor is not None:
        with pytest.raises(ValueError, match="Unsupported project value"):
            encode(processor)
    with pytest.raises(ValueError, match="Unsupported project value"):
        encode(events.to_lc)


def _save_analysis(tmp_path, issue):
    from astropy.table import Table
    from services.bayesian_blocks import BlockRequest, BlockService
    from services.data_service import DataService
    from services.io_utility_service import IOUtilityService
    from services.lightcurve_service import LightcurveService
    from services.multitaper import MultitaperRequest, MultitaperService
    from services.project_service import ProjectService
    from tests.check_rxte_blocks import check
    from tests.mission_rxte import OBSERVATION, checked_observation
    from tests.mission_session import grant

    checked_observation()
    state = StateManager()
    source = "xte_gx_test"
    opened = DataService(state).load_event_list(
        str(OBSERVATION), source, file_grant=grant(OBSERVATION, "read")
    )
    assert opened["success"], opened["message"]
    source_id = state.get_event_identity(source)
    curve = LightcurveService(state).create_lightcurve_from_event_list(
        source, 0.125, "m82_lc", expected_dataset_id=source_id
    )
    assert curve["success"], curve["message"]
    identity = state.get_lightcurve_identity("m82_lc")
    request = BlockRequest(
        name="m82_lc", expected_result_id=identity, output_name="m82_blocks"
    )
    result = BlockService(state).run(request)
    assert result["success"], result["message"]
    record = state.get_analysis_result("m82_blocks")
    result_id = record["provenance"]["result_id"]
    view = dict(
        result=result["data"],
        warnings=result["warnings"],
        resultInputs=request.model_dump(exclude={"background"}),
        resultIdentity=dict(resultId=result_id, backendSessionId=state.session_id),
    )
    if issue == "warnings":
        view["warnings"] = view["warnings"][0]
    elif issue == "missing":
        del view["result"]
    elif issue == "identity":
        view["resultIdentity"]["resultId"] = [result_id]
    renderer = {"Bayesian blocks": view}
    project = tmp_path / "m82.srproj"
    saved = ProjectService(state).save(str(project), grant(project, "write"), renderer)
    if issue:
        if saved["success"]:
            reloaded = ProjectService(StateManager()).reopen(
                str(project), grant(project, "read")
            )
            raise AssertionError(
                f"Published invalid project. Reopen returned {reloaded['message']}"
            )
        assert "Invalid saved analysis" in saved["message"]
        assert not project.exists()
        assert state.get_analysis_result("m82_blocks") == record
        return
    assert saved["success"], saved["message"]
    initial = project.read_bytes()
    # Add a second real method and save under another name. Neither save
    # nor opening an older archive may overwrite an existing workspace.
    spectrum = MultitaperService(state).run(
        MultitaperRequest(
            name="m82_lc",
            expected_result_id=identity,
            norm="abs",
            adaptive=True,
            output_name="m82_adaptive",
        )
    )
    assert spectrum["success"], spectrum["message"]
    duplicate = ProjectService(state).save(
        str(project), grant(project, "write"), renderer
    )
    assert not duplicate["success"] and project.read_bytes() == initial
    both = tmp_path / "both.srproj"
    saved = ProjectService(state).save(str(both), grant(both, "write"), renderer)
    assert saved["success"], saved["message"]
    for path in (both, project):
        target = StateManager()
        loaded = ProjectService(target).reopen(str(path), grant(path, "read"))
        assert loaded["success"], loaded["message"]
        assert loaded["data"]["renderer"] == renderer
        assert target.get_event_identity(source) == source_id
        assert target.get_lightcurve_identity("m82_lc") == identity
        assert target.get_analysis_result("m82_blocks") == record
        assert target.get_analysis_result("m82_adaptive") == (
            state.get_analysis_result("m82_adaptive") if path == both else None
        )
        output = path.with_suffix(".ecsv")
        exported = IOUtilityService(target).export_object(
            "analysis_result",
            "m82_blocks",
            "ecsv",
            str(output),
            grant(output, "write"),
            expected_result_id=result_id,
        )
        assert exported["success"], exported["message"]
        check(
            target.get_event_data(source),
            target.get_lightcurve_data("m82_lc"),
            identity,
            target.get_analysis_result("m82_blocks"),
            Table.read(output, format="ascii.ecsv"),
        )
    assert project.read_bytes() == initial


@pytest.mark.parametrize("issue", ["warnings", "missing", "identity", None])
def test_project_rejects_unreadable_analysis_before_publication(
    tmp_path, grant_session, issue
):
    grant_session.submit(_save_analysis, tmp_path, issue).result()


def _check_import_history(folder, reset):
    from services.project_service import ProjectService
    from tests.mission_session import grant

    def save(state, name):
        path = folder / (name + ".srproj")
        result = ProjectService(state).save(str(path), grant(path, "write"), {})
        assert result["success"], result["message"]
        return path

    def reopen(state, path):
        result = ProjectService(state).reopen(str(path), grant(path, "read"))
        assert result["success"], result["message"]
        return result["data"]["compatibility"]

    original = StateManager()
    events = load_observation(original)
    observation = save(original, "original")
    state = StateManager()
    initial = reopen(state, observation)
    if reset:
        state.clear_all()
        load_observation(state, "next")
        fresh = StateManager()
        report = reopen(fresh, save(state, "after-reset"))
        assert fresh._project_compatibility_history == [report]
        assert fresh.get_event_identity("next") == state.get_event_identity("next")
        return

    # Merge actual import histories. Removing the event list frees the name
    # while retaining the import history. Reusing the last saved history in
    # both inputs exercises the limit with ten small, real project merges.
    assert state.clear_event_data() == 1
    reports = [initial]
    for step in range(9):
        previous = save(state, f"step-{step}")
        merged = reopen(state, previous)
        reports = [*reports, *reports, merged]
    reports.append(reopen(state, observation))
    assert len(reports) == 1024
    combined = save(state, "combined")
    from services.project_compatibility import pack_history, unpack_history

    # A previous release wrote this flat list even when the reader could
    # not reopen it. The current reader accepts the original v1 reports.
    assert unpack_history(json.loads(json.dumps(reports))) == reports
    pages = pack_history(reports)
    assert [len(page["reports"]) for page in pages] == [1000, 24]
    with pytest.raises(ValueError, match="history page"):
        unpack_history([{**pages[0], "reports": pages}])
    with pytest.raises(ValueError, match="history page"):
        unpack_history([{**pages[0], "reports": reports}])
    with pytest.raises(ValueError, match="exceeds"):
        unpack_history([*reports, pages[0]])
    restored = StateManager()
    reports.append(reopen(restored, combined))
    assert restored._project_compatibility_history == reports
    assert restored.get_event_identity("m82") == original.get_event_identity("m82")
    np.testing.assert_array_equal(restored.get_event_data("m82").time, events.time)


@pytest.mark.parametrize("reset", [False, True])
def test_mission_project_history(tmp_path, grant_session, reset):
    grant_session.submit(_check_import_history, tmp_path, reset).result()


def _check_destination_support(folder):
    import errno
    import os
    from services.project_service import ProjectService
    from tests.mission_rxte import OBSERVATION
    from tests.mission_session import grant

    source = StateManager()
    events = load_observation(source)
    target = folder / "m82.srproj"
    probe = folder / "source.evt.gz"
    with probe.open("xb") as file:
        file.write(OBSERVATION.read_bytes())
    # Check the real filesystem independently. A network volume can permit
    # creation and verification of temporary files but refuse hard links.
    supported = True
    try:
        if os.name == "posix":
            os.link(probe, folder / "linked.evt.gz")
    except OSError as error:
        if error.errno not in {errno.ENOTSUP, errno.EOPNOTSUPP}:
            raise
        supported = False
    before = set(folder.iterdir())
    saved = ProjectService(source).save(str(target), grant(target, "write"), {})
    if not supported:
        assert not saved["success"]
        assert set(folder.iterdir()) == before
        assert "hard links" in saved["message"], saved["message"]
        assert "different volume" in saved["message"]
    else:
        assert saved["success"], saved["message"]
        assert set(folder.iterdir()) == before | {target}
        restored = StateManager()
        opened = ProjectService(restored).reopen(str(target), grant(target, "read"))
        assert opened["success"], opened["message"]
        assert restored.get_event_identity("m82") == source.get_event_identity("m82")
        np.testing.assert_array_equal(restored.get_event_data("m82").time, events.time)
    # Both filesystems must preserve a previously occupied destination.
    rejected = ProjectService(source).save(str(probe), grant(probe, "write"), {})
    assert not rejected["success"]
    assert probe.read_bytes() == OBSERVATION.read_bytes()


def test_mission_project_destination_support(tmp_path, grant_session):
    grant_session.submit(_check_destination_support, tmp_path).result()
