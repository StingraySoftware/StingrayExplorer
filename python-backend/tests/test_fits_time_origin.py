"""Choose event-clock seconds or offsets explicitly on measured M82 rows."""

import json
from contextlib import contextmanager

from astropy.io import fits
import numpy as np
import pytest

from services.data_service import DataService
from services.project_service import ProjectService
from services.state_manager import StateManager
from tests import mission_astrosat as crab
from tests.mission_rxte import OBSERVATION, local_epoch_events
from tests.mission_session import grant, grant_session as grant_session, run_async
from tests.test_process_jobs import _client, _wait, worker_application


def rebased_file(path):
    events = local_epoch_events()
    # Move the FITS zero point by exactly 5830 + 4070/4096 d.
    days = 5830 + 4070 / 4096
    seconds = days * 86400
    with fits.open(OBSERVATION) as hdus:
        for hdu in hdus[1:]:
            hdu.header["MJDREFI"] += int(days)
            hdu.header["MJDREFF"] += days - int(days)
            for key in ("TSTART", "TSTOP"):
                hdu.header[key] -= seconds
            for field in ("TIME",) if hdu.name == "XTE_SE" else ("START", "STOP"):
                hdu.data[field] -= seconds
        np.testing.assert_array_equal(hdus[1].data["TIME"] + 2**-21, events.time)
        hdus.writeto(path, checksum=True)
    with fits.open(path) as hdus:
        for hdu in hdus:
            assert hdu.verify_checksum() == hdu.verify_datasum() == 1
        np.testing.assert_array_equal(hdus[1].data["TIME"] + 2**-21, events.time)
    return events


def check_rows(selected, events, low, high):
    rows = (events.time >= low) & (events.time < high)
    assert rows.any()
    np.testing.assert_array_equal(selected.gti, [[low, high]])
    for field in ("time", "pi", "energy", "detector_id"):
        np.testing.assert_array_equal(
            getattr(selected, field), getattr(events, field)[rows]
        )
    assert abs(selected.mjdref - events.mjdref) < 1e-11


@pytest.mark.parametrize("origin", ["absolute", "gti_start", "auto"])
def test_small_times_with_explicit_origin(tmp_path, grant_session, origin):
    grant_session.submit(_select, tmp_path / "m82.evt", origin).result()


def _select(path, origin):
    events = rebased_file(path)
    state = StateManager()
    start, stop = 2.0, 10.0
    relative = origin != "absolute"
    offset = events.gti[0, 0] if relative else 0
    options = {} if origin == "auto" else {"time_origin": origin}
    result = DataService(state).load_event_list_by_time_range(
        str(path), "selected", start, stop, file_grant=grant(path, "read"), **options
    )
    assert result["success"], result["message"]
    check_rows(state.get_event_data("selected"), events, offset + start, offset + stop)
    info = result["data"]["lazy_loading_info"]
    assert info["time_origin"] == origin
    assert info["resolved_time_origin"] == ("gti_start" if relative else "absolute")
    np.testing.assert_array_equal(info["actual_range"], [offset + start, offset + stop])


def test_offsets_require_a_gti_and_allow_a_long_window(tmp_path, grant_session):
    grant_session.submit(_check_bounds, tmp_path / "long.evt").result()


def _check_bounds(path):
    events = rebased_file(path)
    state = StateManager()
    service = DataService(state)
    result = service.load_event_list_by_time_range(
        str(crab.OBSERVATION),
        "crab",
        0,
        1,
        time_origin="gti_start",
        file_grant=grant(crab.OBSERVATION, "read"),
    )
    assert not result["success"] and "first GTI" in result["message"]
    assert state.get_event_data("crab") is None
    result = service.load_event_list_by_time_range(
        str(path),
        "long",
        2,
        1000,
        time_origin="gti_start",
        file_grant=grant(path, "read"),
    )
    assert result["success"], result["message"]
    check_rows(
        state.get_event_data("long"), events, events.gti[0, 0] + 2, events.gti[0, 1]
    )


@pytest.mark.parametrize(
    "route",
    [
        "load-by-time-range",
        "submit-load",
        "submit-batch",
        "submit-batch-individual",
        "load-batch",
        "load-batch-stream",
    ],
)
def test_origin_on_native_routes(tmp_path, grant_session, route):
    grant_session.submit(run_async, _routes, tmp_path, route).result()


async def _routes(root, route):
    path = root / "m82.evt"
    events = rebased_file(path)
    state = StateManager()
    low, high = map(float, events.time[[266, 300]])
    entry = dict(name="slice", file_path=str(path), file_grant=grant(path, "read"))
    clock = dict(time_origin="absolute", scan_all_times=True)
    job = route.startswith("submit")
    url = ("/api/jobs/" if job else "/api/data/") + route.removesuffix("-individual")
    window = dict(use_partial_loading=True, time_range_start=low, time_range_end=high)
    if route == "load-by-time-range":
        body = dict(**entry, start_time=low, end_time=high, **clock)
    elif route == "submit-load":
        body = {**entry, **window, **clock}
    elif route in ("load-batch", "submit-batch-individual"):
        body = dict(files=[{**entry, **window, **clock}], use_same_settings=False)
    else:
        body = dict(
            files=[entry],
            use_same_settings=True,
            shared_time_origin="absolute",
            shared_use_partial_loading=True,
            shared_time_range_start=low,
            shared_time_range_end=high,
        )
    with contextmanager(worker_application)(state) as app:
        async with await _client(app) as client:
            if "time_origin" in body:
                refused = await client.post(
                    url, json={**body, "time_origin": "unknown"}
                )
                assert refused.status_code == 422
                assert not state.get_event_data()
                assert not app.state.job_manager.list_jobs()
            response = await client.post(url, json=body)
            assert response.status_code == 200
            if job:
                assert response.json()["success"], response.json()["message"]
                result = await _wait(client, response.json()["data"]["id"])
                assert result["status"] == "completed", result
            elif route.endswith("stream"):
                terminal = json.loads(
                    response.text.strip().splitlines()[-1].removeprefix("data: ")
                )
                assert terminal["type"] == "complete", terminal
            else:
                assert response.json()["success"], response.json()["message"]
    saved = root / "clock.srproj"
    result = ProjectService(state).save(str(saved), grant(saved, "write"), {})
    assert result["success"], result["message"]
    restored = StateManager()
    result = ProjectService(restored).reopen(str(saved), grant(saved, "read"))
    assert result["success"], result["message"]
    for store in state, restored:
        selected = store.get_event_data("slice")
        check_rows(selected, events, low, high)
        assert len(selected.time) == 34
        assert selected.gti_selection["time_origin"] == "absolute"
        assert selected.gti_selection["requested_range"] == [low, high]
        assert selected.gti_selection["scanned_all_times"] == (
            "shared_time_origin" not in body
        )
