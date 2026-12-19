"""Weighted event sums checked by direct scalar enumeration."""

import hashlib

import numpy as np
import pytest

from services.state_manager import StateManager
from services.weighted_events import WeightedRequest, WeightedService
from tests.mission_session import grant, grant_session as grant_session
from tests.mission_rxte import observed_window
from tests.test_process_jobs import _client, _wait, worker_application


@pytest.fixture
def app():
    yield from worker_application(StateManager())


@pytest.mark.asyncio
@pytest.mark.parametrize("background", [False, True])
async def test_selected_masked_weights_cannot_be_published(app, background):
    state = app.state.state_manager
    events = observed_window()
    events.weight = np.ma.masked_where(events.pi >= 64, events.energy / events.energy.max())
    state.add_event_data("input", events)
    original = events.weight.copy()
    assert original.count() == 1084 and original.size == 2198
    async with await _client(app) as client:
        for name, cut in (("all", None), ("masked", [64, 256]), ("valid", [0, 64])):
            response = await client.post("/api/lightcurve/weighted", json={
                "event_list_name": "input",
                "expected_dataset_id": state.get_event_identity("input"),
                "selection": {"pi_range": cut} if cut else None,
                "weight_column": "weight", "dt": 1.0,
                "output_name": name, "background": background,
            })
            assert response.status_code == 200
            body = response.json()
            if background:
                assert body["success"], body["message"]
                job = await _wait(client, body["data"]["job_id"])
                assert job["status"] == ("completed" if name == "valid" else "failed")
                message = job.get("error")
            else:
                assert body["success"] == (name == "valid")
                message = body["message"]
            if name != "valid":
                assert "masked" in message and not state.get_lightcurve_identity(name)
    curve = state.get_lightcurve_data("valid")
    assert curve.counts.sum() == pytest.approx(original.sum(), rel=2e-14)
    assert np.sum(curve.counts_err**2) == pytest.approx(np.sum(original**2), rel=2e-14)
    np.testing.assert_array_equal(events.weight.data, original.data)
    np.testing.assert_array_equal(events.weight.mask, original.mask)


@pytest.mark.parametrize("mode", ["full", "index", "time"])
def test_missing_fits_weights_remain_masked(tmp_path, mode):
    from astropy.io import fits

    from services.data_service import DataService
    from services.utility_helpers import GrantedReadFile
    from tests.mission_rxte import OBSERVATION, reference_events

    raw = reference_events()
    # Store measured PI contrast, with the upper band explicitly excluded
    # by the FITS integer null convention. Use a scaled column so TNULL
    # differs from its value in the decoded physical units.
    path = tmp_path / "weights.evt"
    excluded = raw.pi >= 64
    contrast = raw.pi.astype(np.int32) - 32
    with fits.open(OBSERVATION) as hdus:
        weight = fits.Column(name="WEIGHT", format="J", null=-32768,
                             array=np.where(excluded, -32768, contrast))
        hdu = hdus[1]
        hdus[1] = fits.BinTableHDU.from_columns(
            hdu.columns + fits.ColDefs([weight]), header=hdu.header,
        )
        hdus[1].header[f"TSCAL{len(hdus[1].columns)}"] = 0.25
        hdus.writeto(path, checksum=True)

    state = StateManager()
    service = DataService(state)
    with path.open("rb") as stream:
        source = GrantedReadFile(path, stream, path.stat().st_size)
        options = dict(additional_columns=["WEIGHT"], _file_source=source)
        if mode == "index":
            rows = slice(123, 601)
            response = service.load_event_list_by_event_count(
                str(path), "input", start_index=123, count=478, **options
            )
        elif mode == "time":
            start, end = raw.time[[123, 601]]
            rows = (raw.time >= start) & (raw.time < end)
            response = service.load_event_list_by_time_range(
                str(path), "input", start_time=start, end_time=end, **options
            )
        else:
            rows = slice(None)
            response = service.load_event_list(str(path), "input", **options)
    assert response["success"], response["message"]
    events = state.get_event_data("input")
    np.testing.assert_array_equal(events.time, raw.time[rows])
    np.testing.assert_array_equal(events.pi, raw.pi[rows])
    args = dict(
        event_list_name="input", expected_dataset_id=state.get_event_identity("input"),
        weight_column="WEIGHT", dt=0.25, output_name="weighted",
    )
    failed = WeightedService(state).run(WeightedRequest(**args))
    assert not failed["success"] and "masked" in failed["message"]
    assert not state.get_lightcurve_identity("weighted")
    np.testing.assert_array_equal(np.ma.getmaskarray(events.weight), excluded[rows])
    valid = ~excluded[rows]
    np.testing.assert_array_equal(events.weight[valid], contrast[rows][valid] / 4)
    selected = WeightedService(state).run(
        WeightedRequest(**args, selection={"pi_range": [0, 64]})
    )
    assert selected["success"], selected["message"]
    curve = state.get_lightcurve_data("weighted")
    keep = valid & (events.time >= curve.gti[0, 0]) & (events.time < curve.gti[-1, 1])
    expected_weights = contrast[rows][keep] / 4
    assert curve.counts.sum() == expected_weights.sum()
    assert np.sum(curve.counts_err**2) == pytest.approx(np.sum(expected_weights**2), rel=2e-14)


def install(state):
    events = observed_window()
    # Signed, fixed PI contrast in quarter-channel units. Keep the arrivals
    # outside the three GTIs to exercise gap and trailing-row exclusion.
    events.weight = (events.pi.astype(float) - np.median(events.pi)) / 4
    events.gti = events.time[0] + np.array([[0, 2], [3, 5], [7, 8]])
    state.add_event_data("source", events)
    return dict(
        event_list_name="source", expected_dataset_id=state.get_event_identity("source"),
        dt=1 / 32, output_name="weighted", weight_column="WEIGHT",
    )


def expected(events, band=(0, 256)):
    # Enumerate arrivals independently of the production searchsorted grid.
    origin = events.time[0]
    times, counts, errors = [], [], []
    contributed = 0
    selected = (events.pi >= band[0]) & (events.pi < band[1])
    arrivals = list(zip(events.time[selected], events.weight[selected], strict=True))
    for second in (0, 1, 3, 4, 7):
        for slot in range(32):
            left = origin + second + slot / 32
            weights = [w for t, w in arrivals if left <= t < left + 1 / 32]
            times.append(left + 1 / 64)
            counts.append(sum(weights))
            errors.append(np.sqrt(sum(w * w for w in weights)))
            contributed += len(weights)
    assert 0 < contributed < len(arrivals) and 0 in errors
    return times, counts, errors, contributed


def test_weighted_half_open_bins_and_selection():
    state = StateManager()
    args = install(state)
    events = state.get_event_data("source")
    raw = events.weight.copy()
    result = WeightedService(state).run(
        WeightedRequest(**args, selection={"pi_range": [11, 19]})
    )
    assert result["success"], result
    lc = state.get_lightcurve_data("weighted")
    times, counts, errors, contributed = expected(events, (11, 19))
    np.testing.assert_array_equal(lc.time, times)
    np.testing.assert_array_equal(lc.gti, events.gti)
    assert lc.err_dist == "gauss" and lc.timesys.upper() == "TDB"
    np.testing.assert_array_equal(lc.counts, counts)
    np.testing.assert_allclose(lc.counts_err, errors, rtol=2e-14)
    np.testing.assert_array_equal(events.weight, raw)
    params = result["data"]["parameters"]
    selected = raw[(events.pi >= 11) & (events.pi < 19)]
    assert (
        params["weight_sha256_float64_le"]
        == hashlib.sha256(selected.astype("<f8").tobytes()).hexdigest()
    )
    assert params["contributing_events"] == contributed == 27
    assert result["data"]["inputs"][0]["selection"]["pi_range"] == [11, 19]
    assert not WeightedService(state).run(WeightedRequest(**args))["success"]
    assert state.get_lightcurve_identity("weighted") == result["data"]["result_id"]


@pytest.mark.parametrize(
    "bad", [None, "vector", "infinite", "zero", "reserved", "replaced", "oversize"]
)
def test_invalid_weights_no_publication(bad):
    state = StateManager()
    args = install(state)
    events = state.get_event_data("source")
    if bad is None:
        del events.weight
    elif bad == "vector":
        events.weight = np.column_stack((events.pi, events.energy))
    elif bad == "infinite":
        with np.errstate(divide="ignore"):
            events.weight = 1 / (events.energy - events.energy.min())
    elif bad == "zero":
        channel = int(np.median(events.pi))
        assert np.any(events.pi == channel)
        args["selection"] = {"pi_range": [channel, channel + 1]}
    elif bad == "reserved":
        args["weight_column"] = "pi"
    elif bad == "replaced":
        install(state)
    elif bad == "oversize":
        args["dt"] = 1e-8
    response = WeightedService(state).run(WeightedRequest(**args))
    assert not response["success"]
    assert not state.list_lightcurve_names()


def test_sparse_clock_adjustment_and_partial_bins():
    state = StateManager()
    events = observed_window(((0, 1), (88, 89)))
    times, tick = events.time, events.dt
    events.weight = events.energy / events.energy.max()
    # The gap spans over five million bins. Only two short windows are
    # exposed. Each ends just after a photon in a partial final bin.
    events.gti = np.array([
        [times[0], times[1] + tick], [times[-2], times[-1] + tick],
    ])
    state.add_event_data("source", events)
    res = WeightedService(state).run(WeightedRequest(
        event_list_name="source", expected_dataset_id=state.get_event_identity("source"),
        dt=15.8 * tick, output_name="weighted", weight_column="weight",
    ))
    assert res["success"], res
    dt = 16 * tick
    assert res["data"]["dt"] == dt
    origin = times[0]
    centers = []
    for lo, hi in events.gti:
        first = int(np.ceil((lo - origin) / dt))
        stop = int((hi - origin) // dt)
        centers.extend(origin + (i + 0.5) * dt for i in range(first, stop))
    curve = state.get_lightcurve_data("weighted")
    np.testing.assert_array_equal(curve.time, centers)
    assert len(centers) < 10_000 and (times[-2] - times[1]) / dt > 5_000_000
    assert curve.counts[0] == events.weight[0]
    assert np.count_nonzero(curve.counts) == 1
    np.testing.assert_array_equal(curve.counts_err, curve.counts)
    assert any("resolution" in w for w in res["warnings"])


@pytest.mark.asyncio
@pytest.mark.parametrize("action", ["complete", "replace", "cancel"])
async def test_weighted_job(app, action):
    state = app.state.state_manager
    args = dict(**install(state), background=True)
    async with await _client(app) as client:
        if action == "replace":
            with state._lock:
                response = WeightedService(state).run(
                    WeightedRequest(**args), app.state.job_manager
                )
                install(state)
        else:
            response = (await client.post("/api/lightcurve/weighted", json=args)).json()
        assert response["success"], response
        job_id = response["data"]["job_id"]
        if action == "cancel":
            assert (await client.post(f"/api/jobs/{job_id}/cancel")).json()["success"]
        job = await _wait(client, job_id)
        if action == "complete":
            assert job["status"] == "completed", job
            data = (await client.get(f"/api/jobs/{job_id}/result")).json()["data"]
            times, counts, errors, n = expected(state.get_event_data("source"))
            assert data["time"] == times and data["counts"] == counts
            assert data["parameters"]["contributing_events"] == n
            curve = state.get_lightcurve_data("weighted")
            np.testing.assert_allclose(curve.counts_err, errors, rtol=2e-14)
            assert state.get_lightcurve_identity("weighted") == data["result_id"]
        else:
            assert job["status"] == ("failed" if action == "replace" else "cancelled")
            assert not state.get_lightcurve_identity("weighted")


def test_weighted_lightcurve_project_and_export(tmp_path, grant_session):
    from services.utility_helpers import SECURE_DIR_FD_OPERATIONS_SUPPORTED

    if not SECURE_DIR_FD_OPERATIONS_SUPPORTED:
        pytest.skip("POSIX descriptor-relative publication primitives are required")
    grant_session.submit(_round_trip, tmp_path).result(timeout=60)


def _round_trip(tmp_path):
    from astropy.table import Table

    from services.io_utility_service import IOUtilityService
    from services.project_service import ProjectService

    state = StateManager()
    args = install(state)
    result = WeightedService(state).run(WeightedRequest(**args))
    assert result["success"], result
    project = tmp_path / "weighted.srproj"
    saved = ProjectService(state).save(str(project), grant(project, "write"), {})
    assert saved["success"], saved
    restored = StateManager()
    opened = ProjectService(restored).reopen(
        str(project), grant(project, "read")
    )
    assert opened["success"], opened
    np.testing.assert_array_equal(
        restored.get_event_data("source").weight, state.get_event_data("source").weight
    )
    curve = restored.get_lightcurve_data("weighted")
    assert curve.result_identity == state.get_lightcurve_data("weighted").result_identity
    path = tmp_path / "weighted.ecsv"
    exported = IOUtilityService(restored).export_object(
        "lightcurve", "weighted", "ecsv", str(path), grant(path, "write"),
        expected_result_id=result["data"]["result_id"],
    )
    assert exported["success"], exported
    table = Table.read(path, format="ascii.ecsv")
    times, counts, errors, _ = expected(state.get_event_data("source"))
    assert min(counts) < 0 < max(counts)
    np.testing.assert_array_equal(table["counts"], counts)
    np.testing.assert_allclose(table["counts_err"], errors, rtol=2e-14)
    np.testing.assert_array_equal(table["time"], times)
    np.testing.assert_array_equal(curve.gti, state.get_event_data("source").gti)
