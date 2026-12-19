"""Independent detector windows on the real two-detector LAXPC excerpt."""

from io import StringIO

from astropy.table import Table
import numpy as np
import pytest

from services.derived_events import DerivedEventService
from services.ecsv_header import EcsvTextWriter
from services.io_utility_service import _export_table_for_object
from services.project_service import decode, encode
from services.state_manager import StateManager
from tests.check_crab_deadtime import compare
from tests.mission_astrosat import crab_events
from tests.test_process_jobs import _client, worker_application


@pytest.fixture
def state():
    state = StateManager()
    state.add_event_data("crab", crab_events())
    return state


@pytest.fixture
def app(state):
    yield from worker_application(state)


@pytest.mark.asyncio
@pytest.mark.parametrize("paralyzable,duration", [(False, .0025), (True, .0025), (True, .000001)])
async def test_crab_detector_windows(app, state, paralyzable, duration):
    identity = state.get_event_identity("crab")
    endpoint = "/api/data/derived/deadtime"
    body = dict(
        event_list_name="crab", expected_dataset_id=identity, output_name="selected",
        dead_time=duration, paralyzable=paralyzable, per_detector=True,
    )
    async with await _client(app) as client:
        response = await client.post(endpoint, json=body)
        assert response.status_code == 200 and response.json()["success"], response.text
        actual = state.get_event_data("selected")
        assert not (await client.post(endpoint, json=body)).json()["success"]
        assert state.get_event_data("selected") is actual
        assert not (await client.post(endpoint, json=dict(
            body, expected_dataset_id=state.get_event_identity("selected"), output_name="stale"
        ))).json()["success"]
        assert not state.has_event_data("stale")
    restored = decode(encode(actual))
    table = _export_table_for_object(restored, "event_list")
    stream = StringIO()
    table.write(EcsvTextWriter(stream), format="ascii.ecsv")
    compare(state.get_event_data("crab"), restored, identity,
            Table.read(stream.getvalue(), format="ascii.ecsv"), paralyzable, duration)
    if duration == .000001:
        source = state.get_event_data("crab")
        np.testing.assert_array_equal(restored.detector_id[restored.time == source.time[987]],
                                      source.detector_id[987:989])


@pytest.mark.parametrize("case", ["missing", "masked", "jitter"])
def test_crab_invalid_detector_windows(state, case):
    source = state.get_event_data("crab")
    if case == "missing":
        source.detector_id = None
    elif case == "masked":
        source.detector_id = np.ma.masked_where(source.detector_id == 2, source.detector_id)
    response = DerivedEventService(state).derive_deadtime(
        "crab", .0025, "invalid", per_detector=True,
        dt_sigma=.0001 if case == "jitter" else None,
    )
    assert not response["success"] and "detector" in response["message"].lower()
    assert not state.has_event_data("invalid")
