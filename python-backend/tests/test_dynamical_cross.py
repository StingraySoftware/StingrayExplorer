"""Common time windows, complex cells, gaps and ordered clock identities."""

import numpy as np
import pytest

from services.curve_pairs import CurvePairRequest, CurvePairService
from services.state_manager import StateManager
from tests.mission_rxte import checked_observation, reference_events
from tests.test_curve_pairs import app as app, install
from tests.test_process_jobs import _client, _wait


@pytest.mark.parametrize("norm", ["none", "leahy", "frac", "abs"])
def test_dynamic_cells_and_mean(norm):
    state = StateManager()
    args, first, second = install(state)
    # A direct Stingray to_lc result may lack mission/instrument metadata.
    # Retain the timing frame for both and verify the clock warning.
    state.get_lightcurve_data("hard").mission = None
    params = dict(**args, segment_size=2, norm=norm)
    service = CurvePairService(state)
    response = service.run(
        CurvePairRequest(
            **params, operation="dynamical_cross_spectrum", output_name="dynamic"
        )
    )
    assert response["success"], response
    data = response["data"]
    origin = checked_observation()[0, 0]
    np.testing.assert_array_equal(data["time"], origin + np.repeat([2, 4, 6, 13, 15, 17, 19], 7))
    np.testing.assert_array_equal(data["freq"], np.tile(np.arange(1, 8) / 2, 7))
    assert data["dropped_tail_bins"] == 8
    assert data["empty_segments"] == 0
    unit = {"none": "ct2", "leahy": "", "frac": "1 / Hz", "abs": "ct2 / (Hz s2)"}[norm]
    expected_units = {"time": "s", "freq": "Hz", "phase": "rad", "power_real": unit, "power_imag": unit}
    assert data["metadata"]["units"] == state.get_analysis_result("dynamic")["metadata"]["units"] == expected_units
    assert any("clock calibration" in w for w in data["warnings"])
    provenance = state.get_analysis_result("dynamic")["provenance"]
    inputs = provenance["input_source"]["inputs"]
    assert [row["timing"]["mission"] for row in inputs] == ["xte", None]
    assert all(row["timing"]["ephem"] == "de430" for row in inputs)
    x, y = [a[np.r_[8:56, 96:160]].reshape(-1, 16) for a in (first, second)]
    counts = np.sqrt(x.sum(axis=1).mean() * y.sum(axis=1).mean())
    scale = {"none": 1, "leahy": 2 / counts, "frac": 4 / counts**2, "abs": 1}[norm]
    transform = np.exp(-2j * np.pi * np.arange(16)[:, None] * np.arange(1, 8) / 16)
    expected = (x @ transform).conj() * (y @ transform) * scale
    cells = (np.array(data["power_real"]) + 1j * np.array(data["power_imag"])).reshape(
        7, 7
    )
    np.testing.assert_allclose(cells, expected, rtol=1e-11, atol=1e-10)
    np.testing.assert_allclose(
        np.exp(1j * np.array(data["phase"])),
        np.exp(1j * np.angle(expected.ravel())),
        atol=1e-11,
    )
    average = service.run(
        CurvePairRequest(
            **params, operation="averaged_cross_spectrum", output_name="average"
        )
    )
    assert average["success"], average
    np.testing.assert_allclose(
        cells.mean(axis=0),
        state.get_spectrum_data("average").power,
        rtol=1e-12,
        atol=1e-12,
    )


def test_empty_segment_does_not_shift_odd_grid():
    state = StateManager()
    events = reference_events()
    dt = 1 / 128
    start = events.gti[0, 0] + 39 * 15 * dt
    names = ["soft", "hard"]
    counts = []
    for name, band in zip(names, ([0, 32], [32, 256]), strict=True):
        photons = events.filter_energy_range(band, use_pi=True)
        photons.gti = np.array([[start, start + 30 * dt]])
        curve = photons.to_lc(dt=dt)
        state.add_lightcurve_data(name, curve)
        counts.append(np.diff(np.searchsorted(photons.time, start + np.arange(31) * dt)))
        np.testing.assert_array_equal(curve.counts, counts[-1])
    assert not counts[0][:15].any()
    request = CurvePairRequest(
        lightcurve_names=names,
        expected_lightcurve_ids=[state.get_lightcurve_identity(name) for name in names],
        segment_size=15 * dt, operation="dynamical_cross_spectrum",
    )
    result = CurvePairService(state).run(request)
    assert result["success"], result
    data = result["data"]
    assert data["empty_segments"] == 1
    assert data["n_freq"] == 7
    assert data["time"] == [start + 22.5 * dt] * 7
    # The soft arrivals at bins 0, 2 and 13 are equally spaced in phase
    # at harmonic 5. Their complex sum vanishes exactly.
    np.testing.assert_array_equal(np.flatnonzero(counts[0][15:]), [0, 2, 13])
    assert data["phase"][4] is None
    x, y = [np.fft.rfft(c[15:])[1:] for c in counts]
    valid = np.arange(7) != 4
    np.testing.assert_allclose(
        np.exp(1j * np.asarray(data["phase"], dtype=float)[valid]),
        np.exp(1j * np.angle(x.conj() * y)[valid]),
        rtol=0, atol=1e-12,
    )
    assert state.get_analysis_result() == []


@pytest.mark.asyncio
@pytest.mark.parametrize("action", ["complete", "cancel", "replace"])
async def test_dynamic_worker(app, action):
    state = app.state.state_manager
    args, _, _ = install(state)
    request = CurvePairRequest(
        **args,
        segment_size=2,
        operation="dynamical_cross_spectrum",
        background=True,
        output_name="map",
    )
    async with await _client(app) as client:
        if action == "replace":
            with state._lock:
                response = CurvePairService(state).run(request, app.state.job_manager)
                install(state)
        else:
            response = (
                await client.post(
                    "/api/spectrum/lightcurve-pair", json=request.model_dump()
                )
            ).json()
        assert response["success"], response
        job_id = response["data"]["job_id"]
        if action == "cancel":
            assert (await client.post(f"/api/jobs/{job_id}/cancel")).json()["success"]
        job = await _wait(client, job_id)
        if action == "complete":
            assert job["status"] == "completed", job
            assert state.get_analysis_result("map")["n_segments"] == 7
            result = (await client.get(f"/api/jobs/{job_id}/result")).json()
            assert result["success"], result
            assert result["data"]["metadata"]["units"] == state.get_analysis_result("map")["metadata"]["units"]
        else:
            assert job["status"] == ("cancelled" if action == "cancel" else "failed")
            assert state.get_analysis_result("map") is None
