"""Common exposure and half-open event selection for one cross spectrum."""

import numpy as np
import pytest
from stingray import AveragedCrossspectrum, Crossspectrum

from services.spectrum_service import SpectrumService
from services.state_manager import StateManager
from services.timing_service import TimingService
from tests.mission_rxte import reference_events


@pytest.mark.parametrize("selection", ["tail", "edge", "whole", "gap"])
def test_single_cross_and_lags_respect_the_common_grid(selection):
    events = reference_events()
    start, stop = events.gti[0]
    bands = [
        events.filter_energy_range(band, use_pi=True) for band in ((0, 64), (64, 256))
    ]
    start += 1
    if selection == "edge":
        # Pick an actual arrival as the exact right boundary of a 16 s grid.
        stop = bands[0].time[len(bands[0].time) // 2]
        start = stop - 16
    if selection == "whole":
        stop = start + 16
    intervals = np.array([[start, stop]])
    if selection == "gap":
        intervals = np.array([[start, start + 16], [start + 32, start + 48]])
    bands[0].gti = intervals.copy()
    state = StateManager()
    for name, photons in zip(("soft", "hard"), bands, strict=True):
        state.add_event_data(name, photons)
    originals = [(ev.time.copy(), ev.gti.copy()) for ev in bands]
    service = SpectrumService(state)
    timing = TimingService(state)
    result = service.create_cross_spectrum("soft", "hard", 0.125, output_name="cs")
    lag = timing.calculate_time_lags(
        "soft", "hard", 0.125, None, spectrum_type="single", output_name="lag"
    )
    for band, (time, gti) in zip(bands, originals, strict=True):
        np.testing.assert_array_equal(band.time, time)
        np.testing.assert_array_equal(band.gti, gti)
    if selection == "gap":
        for response in (result, lag):
            assert not response["success"]
            assert "one continuous common" in response["message"]
        assert state.get_spectrum_data("cs") is None
        assert state.get_analysis_result("lag") is None
        averaged = service.create_averaged_cross_spectrum(
            "soft", "hard", 0.125, 8.0, output_name="average"
        )
        assert averaged["success"], averaged["message"]
        direct = AveragedCrossspectrum.from_events(
            *bands, dt=0.125, segment_size=8.0, norm="leahy", gti=intervals, silent=True
        )
        measured = state.get_spectrum_data("average")
        assert measured.m == direct.m == 4
        np.testing.assert_array_equal(measured.power, direct.power)
        return
    assert result["success"], result["message"]
    assert lag["success"], lag["message"]
    count = int((stop - start) // 0.125)
    edges = start + np.arange(count + 1) / 8
    used = np.array([[start, edges[-1]]])
    selected = [
        ev.apply_mask((ev.time >= start) & (ev.time < edges[-1])) for ev in bands
    ]
    direct = Crossspectrum.from_events(*selected, dt=0.125, gti=used, norm="leahy")
    cs = state.get_spectrum_data("cs")
    for field in ("freq", "power", "power_err", "unnorm_power", "gti"):
        np.testing.assert_array_equal(getattr(cs, field), getattr(direct, field))
    np.testing.assert_array_equal(lag["data"]["phase_lags"], direct.phase_lag())
    np.testing.assert_array_equal(lag["data"]["time_lags"], np.asarray(direct.time_lag(), dtype=float))
    assert lag["data"]["time_lags_err"] is None
    a, b = [np.diff(np.searchsorted(ev.time, edges)) for ev in bands]
    x, y = [np.fft.rfft(row)[1:-1] for row in (a, b)]
    power = 2 * x.conj() * y / np.sqrt(a.sum() * b.sum())
    np.testing.assert_allclose(cs.power, power, rtol=1e-12, atol=1e-12)
    np.testing.assert_allclose(
        lag["data"]["phase_lags"], np.angle(power), atol=1e-12, rtol=0
    )
    for params, warnings in (
        (cs.result_identity["parameters"], result["warnings"]),
        (lag["data"]["provenance"]["parameters"], lag["warnings"]),
    ):
        np.testing.assert_array_equal(
            np.array(params["analysis_gti"], dtype=np.longdouble), used
        )
        assert any("incomplete final bin" in item for item in warnings) == (
            selection == "tail"
        )


@pytest.fixture
def app():
    from tests.test_process_jobs import worker_application

    yield from worker_application(StateManager())


@pytest.mark.asyncio
@pytest.mark.parametrize("kind", ["cross", "lags"])
async def test_rxte_single_workers_use_identical_pi_windows(app, kind):
    from tests.mission_rxte import load_observation
    from tests.test_process_jobs import _client, _wait

    state = app.state.state_manager
    events = load_observation(state)
    identity = state.get_event_identity("m82")
    settings = dict(
        event_list_1_name="m82",
        event_list_2_name="m82",
        expected_dataset_ids=[identity, identity],
        selection_1=dict(pi_range=[0, 64]),
        selection_2=dict(pi_range=[64, 256]),
        dt=0.125,
        background=True,
        output_name=kind,
    )
    endpoint = "/api/spectrum/cross-spectrum"
    if kind == "lags":
        settings["spectrum_type"] = "single"
        endpoint = "/api/timing/time-lags"
    async with await _client(app) as client:
        submitted = (await client.post(endpoint, json=settings)).json()
        assert submitted["success"], submitted
        job_id = submitted["data"]["job_id"]
        job = await _wait(client, job_id)
        assert job["status"] == "completed", job
        result = (await client.get(f"/api/jobs/{job_id}/result")).json()
    assert any("incomplete final bin" in item for item in result["warnings"])
    original = reference_events()
    np.testing.assert_array_equal(events.time, original.time)
    np.testing.assert_array_equal(events.gti, original.gti)
    start = original.gti[0, 0]
    a, b = [
        original.filter_energy_range(pi, use_pi=True) for pi in ((0, 64), (64, 256))
    ]
    direct = Crossspectrum.from_events(
        a, b, dt=0.125, norm="leahy", gti=np.array([[start, start + 99]])
    )
    if kind == "cross":
        product = state.get_spectrum_data(kind)
        np.testing.assert_array_equal(product.power, direct.power)
        np.testing.assert_array_equal(product.power_err, direct.power_err)
        assert product.result_identity["result_id"] == result["data"]["result_id"]
    else:
        product = state.get_analysis_result(kind)
        np.testing.assert_array_equal(product["phase_lags"], direct.phase_lag())
        np.testing.assert_array_equal(product["time_lags"], np.asarray(direct.time_lag(), dtype=float))
        assert (
            product["provenance"]["result_id"] == result["stored_result"]["result_id"]
        )
