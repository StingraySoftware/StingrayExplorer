"""Segment variability against independent scalar sample statistics."""

from math import sqrt
from statistics import mean, variance

import numpy as np
import pytest
from stingray import Lightcurve

from services.curve_segments import SegmentRequest, SegmentService
from services.state_manager import StateManager
from tests.test_process_jobs import _client, _wait, app as app


def install(state, error_model="poisson"):
    times = (np.arange(18) + 0.5) * 0.25
    counts = [2, 3, 7, 15, 44, 99, 99, 99, 2, 2, 2, 2, 0, 0, 0, 0, 17, 33]
    errors = None if error_model == "poisson" else np.linspace(0.1, 0.8, 18)
    curve = Lightcurve(
        times,
        counts,
        dt=0.25,
        gti=[[0, 1.25], [2, 4.5]],
        err=errors,
        err_dist=error_model,
        skip_checks=True,
    )
    state.add_lightcurve_data("segments", curve)
    return dict(
        name="segments",
        expected_result_id=state.get_lightcurve_identity("segments"),
        segment_size=1,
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
    assert data["start"] == [0, 2, 3]
    assert data["stop"] == [1, 3, 4]
    assert data["time"] == [0.5, 2.5, 3.5]
    assert data["excluded_bins"] == data["discarded_tail_bins"] == 3
    for row, i in enumerate([0, 8, 12]):
        rates = [float(count) * 4 for count in curve.counts[i : i + 4]]
        noise = (
            mean(rates) * 4
            if model == "poisson"
            else mean([(4 * float(err)) ** 2 for err in curve.counts_err[i : i + 4]])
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
        curve.counts[0] = -1
    if issue == "partial":
        curve.frac_exp = np.full(18, 0.5)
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
    args = install(state)
    curve = state.get_lightcurve_data("segments")
    curve.input_frac_exp = np.ones(len(curve.time))
    curve.input_frac_exp[0] = .5
    response = SegmentService(state).run(SegmentRequest(**args))
    assert response["success"], response
    # Four bins cover one second. The first scaled count of two came from one photon.
    assert response["data"]["mean_rate_error"][0] == pytest.approx(sqrt(4+3+7+15))
