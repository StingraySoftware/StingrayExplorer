"""Numerical and publication checks for periodograms with internal gaps."""

import math

import numpy as np
import pytest
from stingray import Lightcurve, powerspectrum

from services.gti_periodogram import GtiPeriodogramRequest, GtiPeriodogramService
from services.state_manager import StateManager
from tests.mission_rxte import reference_events
from tests.test_process_jobs import _client, _wait, worker_application


@pytest.fixture
def app():
    yield from worker_application(StateManager())


def install(state, n=128, compact=False):
    # Select two intervals from the real M82 exposure without interpolating
    # photons. Retain the mission clock in both full and compact grids.
    events = reference_events()
    origin = events.gti[0, 0]
    curve = events.to_lc(dt=0.125)
    t = curve.time[:n]
    observed = (t < origin + 4) | (t >= origin + 6)
    counts = curve.counts[:n]
    sl = observed if compact else slice(None)
    lc = Lightcurve(
        t[sl],
        counts[sl],
        dt=0.125,
        gti=[[origin, origin + 4], [origin + 6, origin + n / 8]],
        mjdref=events.mjdref,
        skip_checks=True,
    )
    state.add_lightcurve_data("sample", lc)
    return (
        dict(name="sample", expected_result_id=state.get_lightcurve_identity("sample")),
        counts,
        observed,
    )


@pytest.mark.parametrize("norm", ["leahy", "frac", "abs", "none"])
@pytest.mark.parametrize("n,compact", [(128, False), (127, True)])
def test_against_independent_transform(norm, n, compact):
    state = StateManager()
    args, counts, valid = install(state, n, compact)
    result = GtiPeriodogramService(state).run(GtiPeriodogramRequest(**args, norm=norm))
    assert result["success"], result
    data = result["data"]
    mean = counts[valid].mean()
    f = valid.mean()
    assert data["n_observed"] == valid.sum() and data["n_grid"] == n
    assert data["exposure_fraction"] == f
    assert np.longdouble(data["origin"]) == state.get_lightcurve_data("sample").time[0]
    k = np.arange(1, (n + 1) // 2)
    transform = np.exp(-2j * np.pi * np.outer(k, np.arange(n)) / n)
    expected = abs(transform @ np.where(valid, counts, mean)) ** 2 / f
    expected *= {
        "leahy": 2 / (mean * n),
        "abs": 16 / n,
        "frac": 0.25 / (mean**2 * n),
        "none": 1,
    }[norm]
    window = 2 * abs(transform @ (valid * mean / f)) ** 2 / (n * mean)
    threshold = -2 * math.log(math.erfc(3 / math.sqrt(2)) / 2)
    assert data["threshold"] == pytest.approx(threshold)
    np.testing.assert_allclose(data["freq"], k * 8 / n)
    for column in ("power", "power_err"):
        np.testing.assert_allclose(data[column], expected, rtol=1e-10, atol=1e-9)
    np.testing.assert_allclose(data["window_leahy"], window, atol=1e-10)
    np.testing.assert_array_equal(data["retained"], window <= threshold)
    assert data["n_flagged"] == (window > threshold).sum() > 0
    original = state.get_lightcurve_data("sample")
    np.testing.assert_array_equal(original.counts, counts[valid] if compact else counts)
    assert not state.get_analysis_result()
    if not compact and hasattr(powerspectrum, "GtiCorrPowerspectrum"):
        reference = powerspectrum.GtiCorrPowerspectrum(original, norm=norm)
        reference.clean_gti_features()
        np.testing.assert_allclose(data["power"], reference.power)
        np.testing.assert_array_equal(data["retained"], reference.mask)


@pytest.mark.parametrize("case", ["empty", "large", "irregular", "stale", "partial"])
def test_invalid_input_never_publishes(case):
    state = StateManager()
    args, _, _ = install(state)
    curve = state.get_lightcurve_data("sample")
    events = reference_events()
    if case == "empty":
        fine = events.to_lc(dt=1 / 128)
        start = np.flatnonzero(np.convolve(fine.counts, np.ones(8), "valid") == 0)[0]
        state.add_lightcurve_data("sample", fine[start : start + 8])
    if case == "large":
        state.add_lightcurve_data("sample", events.to_lc(dt=1 / 2048))
    if case == "irregular":
        # A bin from a second extraction is not centered on this grid.
        curve.time[2] = events.to_lc(dt=0.25).time[1]
    if case == "partial":
        # The GTI ends partway through the next nominal 125 ms bin.
        start, stop = events.gti[0]
        edges = start + np.arange(794) / 8
        counts = np.histogram(events.time[events.time < stop], edges)[0]
        partial = Lightcurve(
            edges[:-1] + 1 / 16,
            counts,
            dt=0.125,
            gti=[[start, edges[-1]]],
            mjdref=events.mjdref,
            skip_checks=True,
        )
        partial.frac_exp = np.minimum(1, (stop - edges[:-1]) * 8)
        assert 0 < partial.frac_exp[-1] < 1
        state.add_lightcurve_data("sample", partial)
    if case == "stale":
        install(state)
    else:
        args["expected_result_id"] = state.get_lightcurve_identity("sample")
    result = GtiPeriodogramService(state).run(
        GtiPeriodogramRequest(**args, output_name="new")
    )
    assert not result["success"], result
    assert not state.get_analysis_result()


@pytest.mark.asyncio
@pytest.mark.parametrize("action", ["cancel", "replace", "change_counts", "change_gti"])
async def test_worker_guards(app, action):
    state = app.state.state_manager
    args, _, _ = install(state)
    request = GtiPeriodogramRequest(**args, output_name="new", background=True)
    async with await _client(app) as client:
        with state._lock:
            response = GtiPeriodogramService(state).run(request, app.state.job_manager)
            if action == "replace":
                install(state)
            elif action == "change_counts":
                curve = state.get_lightcurve_data("sample")
                # Rebin the same exposure with a measured PI selection, keeping the ID.
                selected = (
                    reference_events()
                    .filter_energy_range([0, 8], use_pi=True)
                    .to_lc(dt=0.125)
                )
                assert np.any(curve.counts != selected.counts[:128])
                curve.counts[:] = selected.counts[:128]
            elif action == "change_gti":
                state.get_lightcurve_data("sample").gti[0, 1] -= 0.125
        assert response["success"], response
        job_id = response["data"]["job_id"]
        if action == "cancel":
            assert (await client.post(f"/api/jobs/{job_id}/cancel")).json()["success"]
        job = await _wait(client, job_id)
        assert job["status"] == ("cancelled" if action == "cancel" else "failed")
        assert state.get_analysis_result("new") is None


@pytest.mark.parametrize("n,compact,frequency", [(128, False, 1.0), (127, True, 1.374)])
def test_sampling_response_against_direct_sums(n, compact, frequency):
    state = StateManager()
    args, _, valid = install(state, n, compact)
    service = GtiPeriodogramService(state)
    baseline = service.run(GtiPeriodogramRequest(**args))["data"]
    result = service.run(GtiPeriodogramRequest(**args, probe_frequency=frequency))
    assert result["success"], result
    data = result["data"]
    assert "probe_frequency" not in baseline
    for key in ("freq", "power", "power_err", "window_leahy", "retained"):
        np.testing.assert_array_equal(data[key], baseline[key])
    for key, keep in (
        ("sampled_response", valid),
        ("continuous_response", np.ones(n, bool)),
    ):
        centers = (np.flatnonzero(keep) + 0.5) / 8
        wave = np.exp(2j * np.pi * frequency * centers)
        expected = [
            abs(np.mean((wave - wave.mean()) * np.exp(-2j * np.pi * f * centers))) ** 2
            for f in data["freq"]
        ]
        np.testing.assert_allclose(data[key], expected, atol=2e-14)
    if frequency == 1:
        assert data["continuous_response"][15] == pytest.approx(1.0)
        assert np.max(np.delete(data["sampled_response"], 15)) > 0.01


@pytest.mark.parametrize("frequency", [4.0, 4.1])
def test_probe_refuses_nyquist_and_aliases(frequency):
    state = StateManager()
    args, _, _ = install(state)
    response = GtiPeriodogramService(state).run(
        GtiPeriodogramRequest(**args, probe_frequency=frequency, output_name="unsafe")
    )
    assert not response["success"] and "Nyquist" in response["message"]
    assert not state.get_analysis_result()
