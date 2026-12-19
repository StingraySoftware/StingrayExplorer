"""Mixed tabular and OGIP desktop selections using real M82 observations."""

import time

import numpy as np
import pytest

from services.data_service import DataService
from services.io_utility_service import IOUtilityService
from services.job_manager import JobManager
from services.state_manager import StateManager
from tests.mission_rxte import OBSERVATION, reference_events
from tests.mission_session import grant, grant_session as grant_session


def _wait_for_load(job):
    deadline = time.monotonic() + 60
    while job.status.value not in ("completed", "failed", "cancelled"):
        assert time.monotonic() < deadline
        time.sleep(0.02)


def _mixed_batch(root, mode, fmt, tabular_first, event_path=OBSERVATION):
    raw = reference_events()
    original = StateManager()
    original.add_event_data("m82", raw)
    tabular = root / ("m82." + fmt)
    result = IOUtilityService(original).export_object(
        "event_list",
        "m82",
        fmt,
        str(tabular),
        grant(tabular, "write"),
        expected_result_id=original.get_event_identity("m82"),
    )
    assert result["success"], result["message"]
    paths = [tabular, event_path] if tabular_first else [event_path, tabular]
    settings = (
        "ogip" if not tabular_first else "ascii.ecsv" if fmt == "ecsv" else "hdf5"
    )
    files = [
        dict(
            file_path=str(path),
            file_grant=grant(path, "read"),
            fmt=settings,
            name=path.name,
            notes=raw.mission,
        )
        for path in paths
    ]
    state = StateManager()
    service = DataService(state)
    if mode == "direct":
        result = service.load_batch_event_lists(files, shared_fmt=settings)
        assert result["success"], result["data"]["failed"]
    else:
        manager = JobManager(state, service, max_workers=1)
        try:
            job = manager.submit_batch_load_job(files, shared_fmt=settings)
            _wait_for_load(job)
            assert job.status.value == "completed", job.error
            assert job.result["success_count"] == 2, job.result["failed"]
        finally:
            manager.shutdown()
    for path in paths:
        restored = state.get_event_data(path.name)
        assert restored.notes == raw.mission
        for key in ("time", "gti", "energy", "pi", "detector_id", "mjdref", "timesys"):
            np.testing.assert_array_equal(getattr(restored, key), getattr(raw, key))


@pytest.mark.parametrize("mode", ["direct", "job"])
@pytest.mark.parametrize(
    "fmt,tabular_first", [("ecsv", True), ("hdf5", True), ("ecsv", False)]
)
def test_mixed_m82_batch_keeps_notes_and_scientific_columns(
    tmp_path, grant_session, mode, fmt, tabular_first
):
    if fmt == "hdf5":
        pytest.importorskip("h5py")
    grant_session.submit(_mixed_batch, tmp_path, mode, fmt, tabular_first).result()


@pytest.mark.parametrize(
    "codec,mode", [("bzip2", "direct"), ("xz", "job"), ("lzw", "direct"), ("zip", "job")]
)
def test_mixed_tabular_first_batch_recognizes_compressed_mission_fits(
    tmp_path, grant_session, codec, mode,
):
    from tests.test_compressed_mission_fits import _require_lzw

    if codec == "lzw":
        _require_lzw()
    grant_session.submit(_mixed_compressed_batch, tmp_path, codec, mode).result(timeout=90)


def _mixed_compressed_batch(root, codec, mode):
    import gzip
    from tests.test_compressed_mission_fits import EVENT_ENCODERS, SUFFIXES
    from tests.mission_rxte import checked_observation

    checked_observation()
    path = root / ("measured.evt" + SUFFIXES.get(codec, ".zip"))
    path.write_bytes(EVENT_ENCODERS[codec](gzip.decompress(OBSERVATION.read_bytes())))
    _mixed_batch(root, mode, "ecsv", True, event_path=path)


def _partial_m82(route, mode, response):
    from astropy.io import fits

    from tests.test_mission_response import RESPONSE, checked_bounds

    raw = reference_events()
    state = StateManager()
    service = DataService(state)
    source = dict(
        name="slice", file_path=str(OBSERVATION), file_grant=grant(OBSERVATION, "read")
    )
    settings = dict(
        partial_mode=mode, use_partial_loading=True, additional_columns=["ANODEID"]
    )
    if mode == "event_count":
        settings.update(event_start_index=100, event_count=256)
        rows = slice(100, 356)
    else:
        source["scan_all_times"] = True
        settings.update(time_range_start=2.0, time_range_end=10.0)
        relative = raw.time - raw.gti[0, 0]
        rows = (relative >= 2.0) & (relative < 10.0)
    if response:
        checked_bounds()
        settings.update(rmf_file=str(RESPONSE), rmf_grant=grant(RESPONSE, "read"))

    if route == "direct":
        result = service.load_batch_event_lists(
            [source], **{"shared_" + key: value for key, value in settings.items()}
        )
        success = result["success"]
        if response and not success:
            assert result["data"]["failed"][0]["error"] == "response_identity_mismatch"
    else:
        manager = JobManager(state, service, max_workers=1)
        try:
            if route == "single":
                job = manager.submit_load_job(**source, **settings)
            else:
                job = manager.submit_batch_load_job(
                    [{**source, **settings}], use_same_settings=False
                )
            _wait_for_load(job)
            assert job.status.value in ("completed", "failed")
            success = job.status.value == "completed"
            assert str(RESPONSE) not in str(job.error)
            if response:
                public = job.to_dict()
                assert "response" in public["error"].lower()
                assert "mission" in public["error"].lower()
                assert str(RESPONSE) not in str(public)
                assert str(OBSERVATION) not in str(public)
        finally:
            manager.shutdown()

    assert success is not response
    item = state.get_event_data("slice")
    if response:
        assert item is None
        return
    for field in ("time", "pi", "energy", "detector_id"):
        np.testing.assert_array_equal(getattr(item, field), getattr(raw, field)[rows])
    with fits.open(OBSERVATION) as hdus:
        np.testing.assert_array_equal(item.anodeid, hdus["XTE_SE"].data["ANODEID"][rows])
    assert item.anodeid.flags.owndata
    if mode == "time_range":
        np.testing.assert_array_equal(item.gti, raw.gti[0, 0] + np.array([[2.0, 10.0]]))
    else:
        np.testing.assert_array_equal(item.gti, raw.gti)


@pytest.mark.parametrize("route", ["single", "worker", "direct"])
@pytest.mark.parametrize("mode", ["event_count", "time_range"])
@pytest.mark.parametrize("response", [True, False], ids=["reject_nustar", "anode"])
def test_partial_m82_settings(grant_session, route, mode, response):
    grant_session.submit(_partial_m82, route, mode, response).result()


def _public_batch_errors():
    from tests.test_mission_response import RESPONSE, checked_bounds

    raw = reference_events()
    checked_bounds()
    state = StateManager()
    manager = JobManager(state, DataService(state), max_workers=1)
    try:
        files = [
            dict(name=name, file_path=str(OBSERVATION), file_grant=grant(OBSERVATION, "read"))
            for name in ("m82", "mismatch", "past_end")
        ]
        files[1].update(rmf_file=str(RESPONSE), rmf_grant=grant(RESPONSE, "read"))
        files[2].update(
            use_partial_loading=True, partial_mode="event_count",
            event_start_index=len(raw.time), event_count=1,
        )
        job = manager.submit_batch_load_job(files, use_same_settings=False)
        _wait_for_load(job)
        public = job.to_dict()
        assert public["status"] == "completed"
        assert public["result"]["success_count"] == 1
        failed = {item["name"]: item["error"] for item in public["result"]["failed"]}
        assert set(failed) == {"mismatch", "past_end"}
        assert "mission" in failed["mismatch"].lower()
        assert failed["past_end"] == "The selected file could not be loaded"
        assert str(RESPONSE) not in str(public)
        assert str(OBSERVATION) not in str(public)
        assert not any(file["file_grant"] in str(public) for file in files)
        assert files[1]["rmf_grant"] not in str(public)
        assert state.get_event_data("mismatch") is None
        assert state.get_event_data("past_end") is None
        np.testing.assert_array_equal(state.get_event_data("m82").time, raw.time)
    finally:
        manager.shutdown()


def test_rxte_public_batch_errors(grant_session):
    grant_session.submit(_public_batch_errors).result()
