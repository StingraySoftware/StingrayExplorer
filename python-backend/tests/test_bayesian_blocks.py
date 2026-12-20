"""Poisson change points against exhaustive partitions of observed RXTE bins."""

from itertools import combinations
from math import log

import numpy as np
import pytest
from scipy.stats import chi2, norm

from services.state_manager import StateManager
from tests.mission_rxte import partial_first_bin, reference_events
from tests.test_process_jobs import _client, _wait, worker_application


@pytest.fixture
def app():
    yield from worker_application(StateManager())


ENDPOINT = "/api/lightcurve/bayesian-blocks"


def install(state, curve):
    state.add_lightcurve_data("m82", curve)
    return dict(name="m82", expected_result_id=state.get_lightcurve_identity("m82"))


def exhaustive(counts, exposure, penalty):
    # Evaluate all 2^(n-1) partitions using scalar Poisson likelihoods.
    best = -np.inf
    for changes in range(len(counts)):
        for cuts in combinations(range(1, len(counts)), changes):
            edges = (0, *cuts, len(counts))
            score = -penalty * (changes + 1)
            for i, j in zip(edges, edges[1:]):
                photons = sum(int(x) for x in counts[i:j])
                duration = sum(exposure[i:j])
                if photons:
                    score += photons * log(photons / duration) - photons
            if score > best:
                best = score
                chosen = edges
    return chosen


@pytest.mark.asyncio
@pytest.mark.parametrize("kind", ["complete", "partial", "scaled", "gap", "quiet"])
async def test_exhaustive_blocks(app, kind):
    events = reference_events()
    curve = events.to_lc(dt=0.125)[:12]
    if kind in ("partial", "scaled"):
        curve = partial_first_bin(dt=1.0, bins=12)
    elif kind == "gap":
        curve.gti = events.gti[0, 0] + np.array([[0, 0.5], [0.75, 1.5]])
    elif kind == "quiet":
        curve = events.to_lc(dt=1 / 256)[70:82]
        assert not curve.counts.any()
    counts = curve.counts.copy()
    fraction = curve.frac_exp if curve.frac_exp is not None else np.ones(12)
    exposure = fraction * curve.dt
    if kind == "scaled":
        curve.counts = counts / fraction
        curve.input_frac_exp = fraction.copy()
        curve.frac_exp = None
    state = app.state.state_manager
    options = install(state, curve)
    async with await _client(app) as client:
        response = await client.post(ENDPOINT, json={**options, "penalty": 4.0})
    assert response.status_code == 200, response.text
    result = response.json()
    assert result["success"], result
    data = result["data"]
    runs = [(0, 4), (6, 12)] if kind == "gap" else [(0, 12)]
    expected = []
    for start, stop in runs:
        edges = exhaustive(counts[start:stop], exposure[start:stop], 4.0)
        expected.extend((start + i, start + j) for i, j in zip(edges, edges[1:]))
    assert list(zip(data["first_bin"], data["stop_bin"])) == expected
    for row, (i, j) in enumerate(expected):
        n = counts[i:j].sum()
        duration = exposure[i:j].sum()
        low = 0 if not n else chi2.ppf(norm.cdf(-1), 2 * n) / 2
        high = chi2.isf(norm.sf(1), 2 * n + 2) / 2
        assert data["counts"][row] == n
        assert data["exposure"][row] == duration
        # The table's public rate is binary64. The measured exposure and
        # independent Poisson partition above retain native clock precision.
        assert data["rate"][row] == float(n / duration)
        assert data["rate_low"][row] == pytest.approx(low / duration, rel=1e-12)
        assert data["rate_high"][row] == pytest.approx(high / duration, rel=1e-12)
        assert data["start"][row] == (i - 0.5) * curve.dt
        assert data["stop"][row] == (j - 0.5) * curve.dt
    assert not state.list_analysis_result_names()


@pytest.mark.asyncio
@pytest.mark.parametrize("action", ["complete", "cancel", "change_gti"])
async def test_worker(app, action):
    from services.bayesian_blocks import BlockRequest, BlockService
    from services.project_service import encode, decode
    from services.io_utility_service import _export_table_for_object
    from services.ecsv_header import EcsvTextWriter
    from astropy.table import Table
    from io import StringIO

    state = app.state.state_manager
    curve = reference_events().to_lc(dt=0.125)
    body = install(state, curve)
    async with await _client(app) as client:
        if action == "complete":
            direct = (await client.post(ENDPOINT, json=body)).json()
            assert direct["success"], direct
        request = BlockRequest(**body, output_name="blocks", background=True)
        with state._lock:
            submitted = BlockService(state).run(request, app.state.job_manager)
            if action == "change_gti":
                curve.gti[0, 1] -= 1
        assert submitted["success"], submitted
        job_id = submitted["data"]["job_id"]
        if action == "cancel":
            assert (await client.post(f"/api/jobs/{job_id}/cancel")).json()["success"]
        job = await _wait(client, job_id)
        if action != "complete":
            assert job["status"] == ("cancelled" if action == "cancel" else "failed"), (
                job
            )
            assert not state.list_analysis_result_names()
            return
        assert job["status"] == "completed", job
        result = (await client.get(f"/api/jobs/{job_id}/result")).json()
        assert result["data"] == direct["data"]
        duplicate = (await client.post(ENDPOINT, json=request.model_dump())).json()
        assert not duplicate["success"] and "already exists" in duplicate["message"]
    record = state.get_analysis_result("blocks")
    assert record["provenance"]["result_id"] == result["stored_result"]["result_id"]
    assert sum(record["counts"]) == 3415
    assert sum(record["exposure"]) == 99.0
    assert record["n_observed"] == 792
    restored = decode(encode(record))
    assert record == restored
    table = _export_table_for_object(restored, "analysis_result")
    stream = StringIO()
    table.write(EcsvTextWriter(stream), format="ascii.ecsv")
    restored = Table.read(stream.getvalue(), format="ascii.ecsv")
    assert restored.meta["provenance"] == record["provenance"]
    for column in record["metadata"]["units"]:
        np.testing.assert_array_equal(restored[column], record[column])


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "issue", ["penalty", "fractional_counts", "work", "stale", "short"]
)
async def test_invalid_blocks(app, issue):
    state = app.state.state_manager
    events = reference_events()
    curve = events.to_lc(dt=0.125)
    if issue == "fractional_counts":
        # Rates averaged across two measured bins are not raw Poisson counts.
        curve = curve.rebin(f=2, method="mean")
        assert np.any(curve.counts != np.floor(curve.counts))
    elif issue == "work":
        curve = events.to_lc(dt=1 / 128)
    elif issue == "short":
        curve = curve[:1]
    args = install(state, curve)
    if issue == "penalty":
        args["penalty"] = 0
    elif issue == "stale":
        install(state, curve)
    async with await _client(app) as client:
        response = await client.post(ENDPOINT, json=dict(**args, output_name="invalid"))
    if issue == "penalty":
        assert response.status_code == 422
    else:
        assert response.status_code == 200 and not response.json()["success"]
        if issue == "work":
            assert "20 million" in str(response.json())
    assert not state.list_analysis_result_names()


def test_full_rxte_blocks(tmp_path):
    from astropy.table import Table
    from services.bayesian_blocks import BlockRequest, BlockService
    from services.io_utility_service import _export_table_for_object
    from services.lightcurve_service import LightcurveService
    from services.project_service import encode, decode
    from tests.check_rxte_blocks import check
    from tests.mission_rxte import load_observation

    state = StateManager()
    events = load_observation(state)
    result = LightcurveService(state).create_lightcurve_from_event_list(
        "m82", 0.125, "m82_lc", expected_dataset_id=state.get_event_identity("m82")
    )
    assert result["success"], result["message"]
    identity = state.get_lightcurve_identity("m82_lc")
    request = BlockRequest(
        name="m82_lc", expected_result_id=identity, output_name="m82_blocks"
    )
    result = BlockService(state).run(request)
    assert result["success"], result["message"]
    curve = state.get_lightcurve_data("m82_lc")
    record = state.get_analysis_result("m82_blocks")
    path = tmp_path / "m82_blocks.ecsv"
    _export_table_for_object(record, "analysis_result").write(path, format="ascii.ecsv")
    check(
        *decode(encode([events, curve, identity, record])),
        Table.read(path, format="ascii.ecsv"),
    )


def test_unexposed_bins_break_the_fit():
    from services.bayesian_blocks import BlockRequest, BlockService

    events = reference_events()
    curve = events.to_lc(dt=0.125)[:12]
    # Select the first half-second and the final three quarters. Preserve
    # the complete sampling grid and histogram only the selected photons.
    edges = events.gti[0, 0] + np.arange(13) * curve.dt
    keep = (events.time < edges[4]) | (events.time >= edges[6])
    curve.counts = np.histogram(events.time[keep], bins=edges)[0]
    curve.frac_exp = ((edges[1:] <= edges[4]) | (edges[:-1] >= edges[6])).astype(float)
    state = StateManager()
    args = install(state, curve)
    result = BlockService(state).run(BlockRequest(**args, penalty=100.0))
    assert result["success"], result["message"]
    data = result["data"]
    assert data["n_runs"] == data["n_blocks"] == 2
    assert data["n_observed"] == 10
    assert data["first_bin"] == [0, 6] and data["stop_bin"] == [4, 12]
    assert data["exposure"] == [0.5, 0.75]
    assert data["counts"] == [sum(curve.counts[:4]), sum(curve.counts[6:])]
