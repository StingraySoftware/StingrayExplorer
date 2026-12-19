"""Segment variability against independent scalar sample statistics."""

from math import sqrt
from statistics import mean, variance

import numpy as np
import pytest
from stingray import Lightcurve

from services.curve_segments import SegmentRequest, SegmentService
from services.state_manager import StateManager
from tests.mission_rxte import partial_first_bin, reference_events
from tests.test_process_jobs import _client, _wait, worker_application


@pytest.fixture
def app():
    yield from worker_application(StateManager())


def install(state, error_model="poisson"):
    # This measured interval has one variable, one noise-dominated and
    # one quiet segment, plus two incomplete tails and a three-bin gap.
    full = reference_events().to_lc(dt=1 / 32)
    times = full.time[1559:1577]
    counts = full.counts[1559:1577]
    errors = None if error_model == "poisson" else full.counts_err[1559:1577]
    curve = Lightcurve(
        times,
        counts,
        dt=full.dt,
        mjdref=full.mjdref,
        gti=times[0] - full.dt / 2 + np.array([[0, 5], [8, 18]]) * full.dt,
        err=errors,
        err_dist=error_model,
        skip_checks=True,
    )
    state.add_lightcurve_data("segments", curve)
    return dict(
        name="segments",
        expected_result_id=state.get_lightcurve_identity("segments"),
        segment_size=float(4 * full.dt),
    )


@pytest.mark.parametrize("model", ["poisson", "gauss"])
def test_segments_match_scalar_statistics(model):
    state = StateManager()
    args = install(state, model)
    curve = state.get_lightcurve_data("segments")
    service = SegmentService(state)
    request = SegmentRequest(**args, output_name="summary")
    response = service.run(request)
    assert response["success"], response
    data = response["data"]
    start = curve.time[0] - curve.dt / 2
    for field, offset in (("start", 0), ("stop", 4), ("time", 2)):
        expected = start + (np.array([0, 8, 12]) + offset) * curve.dt
        np.testing.assert_array_equal(data[field], expected.astype(float))
    assert data["intrinsic_rms"][0] > 0
    assert data["intrinsic_rms"][1] is None
    assert data["mean_rate"][2] == 0
    assert data["excluded_bins"] == data["discarded_tail_bins"] == 3
    for row, i in enumerate([0, 8, 12]):
        rates = [float(count) / curve.dt for count in curve.counts[i : i + 4]]
        noise = (
            mean(rates) / curve.dt
            if model == "poisson"
            else mean(
                [(float(err) / curve.dt) ** 2 for err in curve.counts_err[i : i + 4]]
            )
        )
        excess = variance(rates) - noise
        assert data["mean_rate"][row] == mean(rates)
        assert data["sample_rms"][row] == pytest.approx(sqrt(variance(rates)))
        assert data["mean_rate_error"][row] == pytest.approx(sqrt(noise / 4))
        assert data["excess_variance"][row] == pytest.approx(excess)
        if excess < 0:
            assert data["intrinsic_rms"][row] is None
        else:
            assert data["intrinsic_rms"][row] == pytest.approx(sqrt(excess))
        if mean(rates) <= 0 or excess < 0:
            assert data["fractional_variability"][row] is None
        else:
            assert data["fractional_variability"][row] == pytest.approx(
                sqrt(excess) / mean(rates)
            )
    assert not service.run(request)["success"]


@pytest.mark.parametrize(
    "issue", ["width", "no_window", "negative", "partial", "replaced", "unknown_error"]
)
def test_refuse_unusable_measurement(issue):
    state = StateManager()
    args = install(state)
    curve = state.get_lightcurve_data("segments")
    if issue == "width":
        args["segment_size"] = 0.6
    if issue == "no_window":
        args["segment_size"] = 3
    if issue == "negative":
        # A difference of two measured energy bands is not Poisson data.
        events = reference_events()
        lo, hi = [
            events.filter_energy_range(band, use_pi=True).to_lc(dt=curve.dt)
            for band in ([0, 64], [64, 256])
        ]
        curve.counts = (lo.counts - hi.counts)[1559:1577]
        assert curve.counts[:4].min() < 0 or curve.counts[8:16].min() < 0
    if issue == "partial":
        state.add_lightcurve_data("segments", partial_first_bin(dt=curve.dt))
        args["expected_result_id"] = state.get_lightcurve_identity("segments")
    if issue == "replaced":
        install(state)
    if issue == "unknown_error":
        curve.err_dist = "gauss"
    response = SegmentService(state).run(SegmentRequest(**args, output_name="unsafe"))
    assert not response["success"]
    assert not state.list_analysis_result_names()


@pytest.mark.asyncio
async def test_segment_worker_and_stale_guard(app):
    state = app.state.state_manager
    args = install(state)
    async with await _client(app) as client:
        endpoint = "/api/lightcurve/segments"
        direct = (await client.post(endpoint, json=args)).json()
        assert direct["success"], direct
        response = (
            await client.post(
                endpoint, json={**args, "background": True, "output_name": "report"}
            )
        ).json()
        job = await _wait(client, response["data"]["job_id"])
        assert job["status"] == "completed", job
        worker = (await client.get(f"/api/jobs/{job['id']}/result")).json()
        assert worker["data"] == direct["data"]
        with state._lock:
            submitted = SegmentService(state).run(
                SegmentRequest(**args, background=True, output_name="stale"),
                app.state.job_manager,
            )
            install(state)
        stale = await _wait(client, submitted["data"]["job_id"])
        assert stale["status"] == "failed" and "replaced" in stale["error"]
        assert not state.has_analysis_result("stale")


def test_segment_uncertainty_uses_observed_photons_before_rate_scaling():
    state = StateManager()
    raw = partial_first_bin(dt=1.0)
    fractions = raw.frac_exp.copy()
    observed = raw.counts.copy()
    assert observed[0] > 0
    # Reconstruct the rate-scaled input convention of binned FITS readers.
    raw.counts = observed / fractions
    raw.input_frac_exp = fractions
    raw.frac_exp = None
    state.add_lightcurve_data("scaled", raw)
    request = SegmentRequest(
        name="scaled",
        expected_result_id=state.get_lightcurve_identity("scaled"),
        segment_size=4.0,
    )
    response = SegmentService(state).run(request)
    assert response["success"], response
    expected = sqrt(sum(observed[:4] / fractions[:4] ** 2)) / 4
    assert response["data"]["mean_rate_error"][0] == pytest.approx(expected)
