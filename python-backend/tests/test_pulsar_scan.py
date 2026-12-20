"""RXTE coherent phase cuts, transient boundaries and worker publication."""

from decimal import Decimal, localcontext

import numpy as np
import pytest
from stingray.pulse.pulsar import pulse_phase, z_n_events

from services.state_manager import StateManager
from tests.mission_rxte import reference_events
from tests.test_process_jobs import _client, _wait, worker_application


@pytest.fixture
def app():
    yield from worker_application(StateManager())


def install(state, mode="acceleration"):
    raw = reference_events()
    origin = raw.gti[0, 0]
    time = raw.time - origin
    if mode == "acceleration":
        # Select measured arrivals near phase 0.125. This deliberately
        # conditions the sample on the grid, so no inference is possible.
        phase = (8 * time - 0.0005 * time**2) % 1
        rows = (time >= 0) & (time < 64) & (abs(phase - 0.125) < 0.01)
        gti = origin + np.array([[0, 64]])
        more = dict(
            acceleration_min=0.0, acceleration_max=74948.1145, acceleration_count=5
        )
    else:
        rows = (raw.pi >= 18) & (raw.pi < 20)
        gti = origin + 69.375 + np.array([[0, 4], [6, 12.5]])
        more = dict(window_s=2.0)
    events = raw.apply_mask(np.flatnonzero(rows)[::-1])
    assert np.all(np.diff(events.time) <= 0) and gti[-1, 1] < raw.gti[0, 1]
    events.gti = gti
    state.add_event_data("input", events)
    return dict(
        event_list_name="input",
        expected_event_list_id=state.get_event_identity("input"),
        mode=mode,
        frequency_min=7.95,
        frequency_max=8.05,
        frequency_count=5,
        nharm=2,
        output_name="trial",
        **more,
    )


def run(state, args):
    from services.pulsar_scan import ScanRequest, ScanService

    return ScanService(state).run(ScanRequest(**args))


def independent(times, frequency, drift):
    phase = times * frequency + 0.5 * drift * times**2
    return (
        2
        / len(times)
        * sum(abs(np.exp(2j * np.pi * h * phase).sum()) ** 2 for h in (1, 2))
    )


def test_acceleration_sign_and_all_grid_cells_match_complex_exponentials():
    state = StateManager()
    args = install(state)
    result = run(state, args)
    assert result["success"], result
    data = result["data"]
    events = state.get_event_data("input")
    time = np.sort(events.time) - events.gti[0, 0]
    assert len(time) == 44
    expected, direct = [], []
    for acceleration in np.linspace(0, 74948.1145, 5):
        for frequency in np.linspace(7.95, 8.05, 5):
            phases = pulse_phase(time.astype(float), float(frequency),
                                 -float(frequency) * (float(acceleration) / 299792458))
            direct.append(z_n_events(phases, 2))
            expected.append(
                independent(time, frequency, -acceleration * frequency / 299792458)
            )
    np.testing.assert_allclose(data["statistic"], expected, rtol=1e-10, atol=1e-9)
    np.testing.assert_array_equal(data["statistic"], direct)
    i = data["best_index"]
    assert any("relativistic" in warning for warning in data["warnings"])
    assert i == 12 and data["freq"][i] == 8
    assert data["fdot"][i] == pytest.approx(-0.001)
    # Each selected phasor lies within 0.01 cycles of the nominal phase.
    lower = sum(np.cos(2 * np.pi * h * 0.01)**2 for h in (1, 2)) * 2 * len(time)
    assert lower <= data["statistic"][i] <= 4 * len(time)
    assert "p_value" not in data


def test_transients_never_bridge_gaps_and_keep_quiet_windows():
    state = StateManager()
    args = install(state, "transient")
    result = run(state, args)
    assert result["success"], result
    data = result["data"]
    assert data["photons"][::5] == [3, 1, 0, 3, 1]
    raw = reference_events()
    t = raw.time[(raw.pi >= 18) & (raw.pi < 20)] - raw.gti[0, 0] - 69.375
    assert np.count_nonzero((t >= 4) & (t < 6)) == 2
    assert np.count_nonzero((t >= 12) & (t < 12.5)) == 1
    assert any("Discarded 1 photon in partial tails" in warning for warning in data["warnings"])
    windows = np.array([[0, 2], [2, 4], [6, 8], [8, 10], [10, 12]])
    np.testing.assert_array_equal(np.asarray(data["windows"], float),
                                  raw.gti[0, 0] + 69.375 + windows)
    assert data["statistic"][5:15] == [None] * 10
    assert data["statistic"][20:] == [None] * 5
    assert data["best_index"] == 17
    for row in (0, 3):
        start, stop = windows[row]
        times = t[(t >= start) & (t < stop)] - start
        grid = np.linspace(7.95, 8.05, 5)
        actual = data["statistic"][row * 5:(row + 1) * 5]
        direct = [z_n_events(pulse_phase(times.astype(float), float(f)), 2) for f in grid]
        np.testing.assert_array_equal(actual, direct)
        np.testing.assert_allclose(actual, [independent(times, f, 0) for f in grid],
                                   rtol=0, atol=1e-10)


@pytest.mark.parametrize("case", ["stale", "work", "drift", "duration", "precision"])
def test_invalid_scan_does_not_publish(case):
    state = StateManager()
    args = install(state, "transient" if case == "duration" else "acceleration")
    args.update(
        {
            "stale": dict(expected_event_list_id="old"),
            "work": dict(frequency_count=8192, acceleration_count=256),
            "drift": dict(acceleration_max=3e8),
            "duration": dict(window_s=1e-10),
            "precision": dict(reference_time="1e25"),
        }[case]
    )
    assert not run(state, args)["success"]
    assert state.get_analysis_result("trial") is None


@pytest.mark.asyncio
@pytest.mark.parametrize("action", ["cancel", "mutate"])
async def test_worker_guards(app, action):
    from services.pulsar_scan import ScanRequest, ScanService

    state = app.state.state_manager
    request = ScanRequest(**install(state), background=True)
    async with await _client(app) as client:
        with state._lock:
            response = ScanService(state).run(request, app.state.job_manager)
            if action == "mutate":
                events = state.get_event_data("input")
                # Reorder intact mission rows while the worker is running.
                events.apply_mask(np.arange(len(events.time))[::-1], inplace=True)
        assert response["success"], response
        job_id = response["data"]["job_id"]
        if action == "cancel":
            assert (await client.post(f"/api/jobs/{job_id}/cancel")).json()["success"]
        job = await _wait(client, job_id)
        assert job["status"] == ("cancelled" if action == "cancel" else "failed")
        assert state.get_analysis_result("trial") is None


@pytest.mark.parametrize(
    ("arrival_index", "boundary"),
    [(13, 1), (13, 2), (21, 3), (20, 1), (20, 2), (20, 3)],
)
@pytest.mark.parametrize("shorten", [False, True])
def test_decimal_windows_and_high_epoch_keep_half_open_bins(boundary, shorten, arrival_index):
    state = StateManager()
    args = install(state, "transient")
    events = reference_events()
    # Align one recorded photon to each internal edge or the excluded stop.
    # The FITS reader may retain an extended native clock. Round each decimal
    # edge once at that clock's precision, and shorten by one native ULP.
    dtype = np.result_type(events.time.dtype, events.gti.dtype, np.float64)
    arrival = dtype.type(events.time[arrival_index])

    def as_decimal(value):
        numerator, denominator = value.as_integer_ratio()
        return Decimal(numerator) / Decimal(denominator)

    with localcontext() as context:
        context.prec = 180
        step = Decimal("0.3")
        origin = dtype.type(str(as_decimal(arrival) - boundary * step))
        edges = np.asarray([dtype.type(str(as_decimal(origin) + i * step)) for i in range(4)], dtype=dtype)
    assert edges[boundary] == arrival and edges[0] > events.gti[0, 0]
    stop = np.nextafter(edges[-1], dtype.type(-np.inf)) if shorten else edges[-1]
    events.gti = np.array([[origin, stop]], dtype=dtype)
    state.add_event_data("input", events)
    result = run(
        state,
        dict(
            args, window_s=0.3, expected_event_list_id=state.get_event_identity("input")
        ),
    )
    assert result["success"], result
    data = result["data"]
    rows = 2 if shorten else 3
    expected = np.diff(np.searchsorted(events.time, edges, side="left"))[:rows]
    np.testing.assert_array_equal(data["photons"][::5], expected)
    np.testing.assert_array_equal(np.asarray(data["windows"], dtype=dtype),
                                  np.column_stack((edges[:-1], edges[1:]))[:rows])
