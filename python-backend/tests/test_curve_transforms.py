"""Measure transformed bin edges, clocks, errors, identities and publication."""

import numpy as np
import pytest
from stingray import Lightcurve

from services.curve_transforms import CurveTransformRequest, CurveTransformService
from services.scientific_compatibility import stored_gti
from services.state_manager import StateManager
from tests.test_process_jobs import _client, _wait, app as app


def install(state, name="base", offset=0):
    t = np.arange(12) * 0.5 + 0.25 + offset
    c = Lightcurve(
        t,
        np.arange(12) + 10.0,
        dt=0.5,
        err=np.arange(12) + 0.25,
        err_dist="gauss",
        frac_exp=np.linspace(0.7, 1, 12),
        bg_counts=np.arange(12) + 3,
        bg_ratio=np.arange(12) + 1,
        mjdref=58000.5,
        gti=np.array([[0, 2.5], [4, 6]]) + offset,
        skip_checks=True,
        mission="detector",
        instr="test",
    )
    c.timesys = "TT"
    c.timeref = "LOCAL"
    state.add_lightcurve_data(name, c)
    return dict(name=name, expected_result_id=state.get_lightcurve_identity(name))


def apply(state, args, method, name, **kwargs):
    response = CurveTransformService(state).run(
        CurveTransformRequest(**args, method=method, output_name=name, **kwargs)
    )
    assert response["success"], response
    for product in response["data"]["products"]:
        curve = state.get_lightcurve_data(product["name"])
        assert (
            curve.result_identity["inputs"][0]["result_id"]
            == args["expected_result_id"]
        )
        assert product["result_id"] == state.get_lightcurve_identity(product["name"])
    return response["data"]["products"]


def test_trim_preserves_exposure_errors_and_full_bins_only():
    state = StateManager()
    args = install(state)
    base = state.get_lightcurve_data("base")
    original_gti = base.gti.copy()
    apply(state, args, "trim", "result", start=0.26, stop=5.6)
    result = state.get_lightcurve_data("result")
    keep = [1, 2, 3, 4, 8, 9, 10]
    for key in ("time", "counts", "counts_err", "bg_counts", "bg_ratio", "frac_exp"):
        np.testing.assert_array_equal(getattr(result, key), getattr(base, key)[keep])
    np.testing.assert_array_equal(result.gti, [[0.5, 2.5], [4, 5.5]])
    np.testing.assert_array_equal(base.gti, original_gti)
    assert result.tstart == 0.5 and result.tseg == 5
    assert (result.mission, result.instr, result.timesys, result.timeref) == (
        "detector",
        "test",
        "TT",
        "LOCAL",
    )


@pytest.mark.parametrize(
    "method,params,offset",
    [("epoch", {"mjdref": 57999.5}, 86400), ("shift", {"offset": -1.75}, -1.75)],
)
def test_shift_and_change_epoch(method, params, offset):
    state = StateManager()
    args = install(state)
    base = state.get_lightcurve_data("base")
    before = base.time.copy()
    apply(state, args, method, "output", **params)
    curve = state.get_lightcurve_data("output")
    np.testing.assert_array_equal(curve.time, before + offset)
    np.testing.assert_array_equal(curve.gti, base.gti + offset)
    np.testing.assert_array_equal(base.time, before)
    np.testing.assert_array_equal(curve.counts_err, base.counts_err)
    assert curve.tstart == offset and curve.tseg == 6
    assert curve.mjdref == params.get("mjdref", base.mjdref)
    if method == "epoch":
        np.testing.assert_array_equal(
            curve.time + (curve.mjdref - base.mjdref) * 86400, before
        )


def test_missing_gti_stays_missing_after_shift_and_split_tracks_sampling_gaps():
    state = StateManager()
    curve = Lightcurve([1, 2, 5, 6], [3, 5, 2, 4], dt=1, skip_checks=True)
    state.add_lightcurve_data("base", curve)
    args = dict(name="base", expected_result_id=state.get_lightcurve_identity("base"))
    apply(state, args, "shift", "shifted", offset=0.25)
    assert stored_gti(state.get_lightcurve_data("shifted")) is None
    products = apply(state, args, "split", "pieces")
    assert [p["n_bins"] for p in products] == [2, 2]
    assert stored_gti(curve) is None


def test_split_and_reverse_join_restore_complete_good_time_samples():
    state = StateManager()
    args = install(state)
    parts = apply(state, args, "split", "part")
    assert [p["n_bins"] for p in parts] == [5, 4]
    assert len({p["result_id"] for p in parts}) == 2
    params = dict(
        name="part_02",
        expected_result_id=parts[1]["result_id"],
        second_name="part_01",
        second_result_id=parts[0]["result_id"],
    )
    apply(state, params, "join", "combined")
    result = state.get_lightcurve_data("combined")
    base = state.get_lightcurve_data("base")
    np.testing.assert_array_equal(result.gti, base.gti)
    keep = np.r_[0:5, 8:12]
    for key in ("time", "counts", "counts_err", "bg_counts", "bg_ratio", "frac_exp"):
        np.testing.assert_array_equal(getattr(result, key), getattr(base, key)[keep])
    assert [item["result_id"] for item in result.result_identity["inputs"]] == [
        parts[1]["result_id"],
        parts[0]["result_id"],
    ]


@pytest.mark.parametrize(
    "problem",
    ["clock", "overlap", "exposure", "stale", "empty", "collision", "precision"],
)
def test_failed_transforms_are_atomic(problem):
    state = StateManager()
    args = install(state)
    output = "part"
    other = install(state, "other", 0 if problem == "overlap" else 10)
    method = "join"
    params = dict(second_name="other", second_result_id=other["expected_result_id"])
    if problem == "clock":
        state.get_lightcurve_data("other").mjdref += 1
    if problem == "exposure":
        state.get_lightcurve_data("other").frac_exp = None
    if problem == "stale":
        install(state, "other", 12)
    if problem == "empty":
        method, params = "trim", dict(start=2.6, stop=3.9)
    if problem == "collision":
        install(state, "part_02")
        method, params = "split", {}
    if problem == "precision":
        method, params = "shift", dict(offset=1e20)
    before = {
        name: state.get_lightcurve_identity(name)
        for name in state.list_lightcurve_names()
    }
    result = CurveTransformService(state).run(
        CurveTransformRequest(**args, method=method, output_name=output, **params)
    )
    assert not result["success"]
    assert before == {
        name: state.get_lightcurve_identity(name)
        for name in state.list_lightcurve_names()
    }


@pytest.mark.asyncio
@pytest.mark.parametrize("replace", [False, True])
async def test_worker_split(app, replace):
    state = app.state.state_manager
    args = install(state)
    body = dict(**args, method="split", output_name="parts", background=True)
    async with await _client(app) as client:
        if replace:
            with state._lock:
                response = CurveTransformService(state).run(
                    CurveTransformRequest(**body), app.state.job_manager
                )
                install(state)
        else:
            response = (
                await client.post("/api/lightcurve/transform", json=body)
            ).json()
        assert response["success"], response
        job = await _wait(client, response["data"]["job_id"])
        if replace:
            assert job["status"] == "failed" and "replaced" in job["error"]
            assert state.list_lightcurve_names() == ["base"]
        else:
            assert job["status"] == "completed", job
            products = (await client.get(f"/api/jobs/{job['id']}/result")).json()[
                "data"
            ]["products"]
            assert [entry["name"] for entry in products] == ["parts_01", "parts_02"]
