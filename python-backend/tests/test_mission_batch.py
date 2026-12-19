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


def _mixed_batch(root, mode, fmt, tabular_first):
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
    paths = [tabular, OBSERVATION] if tabular_first else [OBSERVATION, tabular]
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
            deadline = time.monotonic() + 60
            while job.status.value not in ("completed", "failed", "cancelled"):
                assert time.monotonic() < deadline
                time.sleep(0.02)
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
