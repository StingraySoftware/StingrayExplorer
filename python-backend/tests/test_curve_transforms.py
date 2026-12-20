"""Measure transformed bin edges, clocks, errors, identities and publication."""

from fractions import Fraction

import numpy as np
import pytest
from stingray import Lightcurve

from services.curve_transforms import CurveTransformRequest, CurveTransformService
from services.scientific_compatibility import stored_gti
from services.state_manager import StateManager
from tests.mission_rxte import reference_events
from tests.test_process_jobs import _client, _wait, worker_application


@pytest.fixture
def app():
    yield from worker_application(StateManager())


def sampled_bands(fractions, *, dt=0.5, offset=0):
    """Select the leading live interval of each bin from the actual M82 GTI.

    These are analysis cuts, not an estimate of detector dead time. The
    disjoint PI bands use the same detector aperture and same time cuts.
    """
    events = reference_events()
    start, stop = events.gti[0]
    edges = start + offset + np.arange(len(fractions) + 1) * dt
    assert start <= edges[0] and edges[-1] <= stop
    ends = edges[:-1] + np.asarray(fractions) * dt
    live = (ends - edges[:-1]) / dt
    np.testing.assert_array_equal(live, fractions)
    counts = []
    for select in (events.pi < 64, events.pi >= 64):
        times = events.time[select]
        first = np.searchsorted(times, edges[:-1])
        last = np.searchsorted(times, ends)
        counts.append((last - first).astype(float))
    return events, edges, live, *counts


def install(state, name="base", offset=0):
    events, edges, live, source, control = sampled_bands(
        np.minimum(np.arange(10, 22), 16) / 16, offset=offset
    )
    # Supply the measured standard errors explicitly to exercise the
    # Gaussian propagation path including partial exposures.
    c = Lightcurve(
        edges[:-1] + 0.25,
        source,
        dt=0.5,
        err=np.sqrt(source),
        err_dist="gauss",
        frac_exp=live,
        bg_counts=control,
        bg_ratio=np.ones_like(control),
        mjdref=events.mjdref,
        gti=edges[[[0, 5], [8, 12]]],
        skip_checks=True,
        mission=events.mission,
        instr=events.instr,
    )
    c.timesys = events.timesys
    c.timeref = events.timeref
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
    origin = base.gti[0, 0]
    apply(state, args, "trim", "result", start=origin + 0.26, stop=origin + 5.6)
    result = state.get_lightcurve_data("result")
    keep = [1, 2, 3, 4, 8, 9, 10]
    for key in ("time", "counts", "counts_err", "bg_counts", "bg_ratio", "frac_exp"):
        np.testing.assert_array_equal(getattr(result, key), getattr(base, key)[keep])
    np.testing.assert_array_equal(result.gti, origin + np.array([[0.5, 2.5], [4, 5.5]]))
    np.testing.assert_array_equal(base.gti, original_gti)
    assert result.tstart == origin + 0.5 and result.tseg == 5
    assert (result.mission, result.instr, result.timesys, result.timeref) == (
        "xte", "PCA", "tdb", "solarsystem"
    )


@pytest.mark.parametrize(
    "method,params,offset",
    [("epoch", {"mjdref": None}, 86400), ("shift", {"offset": -1.75}, -1.75)],
)
def test_shift_and_change_epoch(method, params, offset):
    state = StateManager()
    args = install(state)
    base = state.get_lightcurve_data("base")
    before = base.time.copy()
    original_epoch = base.mjdref
    if method == "epoch":
        params = dict(mjdref=str(base.mjdref - 1))
        target_epoch = np.longdouble(params["mjdref"])
        exact_offset = (_exact_clock(base.mjdref) - _exact_clock(target_epoch)) * 86400
        offset = np.longdouble(exact_offset.numerator) / np.longdouble(exact_offset.denominator)
        direct = base.change_mjdref(target_epoch)
    else:
        exact_offset = _exact_clock(offset)
        direct = base.shift(offset)
    apply(state, args, method, "output", **params)
    curve = state.get_lightcurve_data("output")
    np.testing.assert_array_equal(curve.time, before + offset)
    np.testing.assert_array_equal(curve.gti, base.gti + offset)
    np.testing.assert_array_equal(curve.time, direct.time)
    np.testing.assert_array_equal(curve.gti, direct.gti)
    np.testing.assert_array_equal(base.time, before)
    assert base.mjdref == original_epoch
    np.testing.assert_array_equal(curve.counts_err, base.counts_err)
    assert curve.tstart == base.tstart + offset and curve.tseg == 6
    assert curve.mjdref == np.longdouble(params.get("mjdref", base.mjdref))
    if method == "epoch":
        np.testing.assert_array_equal(
            curve.time + (curve.mjdref - base.mjdref) * 86400, before
        )
        _assert_physical_epoch(before, curve.time, offset, exact_offset)


def _exact_clock(value):
    return Fraction(*np.longdouble(value).as_integer_ratio())


def _assert_physical_epoch(before, after, offset, exact_offset):
    # Bound physical-time error by the independent rational rounding budget.
    offset_rounding = abs(_exact_clock(offset) - exact_offset)
    for old, new in zip(before, after, strict=True):
        error = abs(_exact_clock(new) - _exact_clock(old) - exact_offset)
        assert error <= abs(_exact_clock(np.spacing(new))) / 2 + offset_rounding


def test_epoch_keeps_historical_numeric_request_semantics():
    state = StateManager()
    args = install(state)
    base = state.get_lightcurve_data("base")
    target = float(base.mjdref) - 1
    # Numeric JSON clients still explicitly request binary64 epochs.
    original_epoch = base.mjdref
    before = base.time.copy()
    exact_offset = (_exact_clock(base.mjdref) - _exact_clock(target)) * 86400
    offset = np.longdouble(exact_offset.numerator) / np.longdouble(exact_offset.denominator)
    direct = base.change_mjdref(np.longdouble(target))
    apply(state, args, "epoch", "numeric_epoch", mjdref=target)
    transformed = state.get_lightcurve_data("numeric_epoch")
    assert transformed.mjdref == np.longdouble(target)
    np.testing.assert_array_equal(transformed.time, before + offset)
    np.testing.assert_array_equal(transformed.gti, base.gti + offset)
    np.testing.assert_array_equal(transformed.time, direct.time)
    np.testing.assert_array_equal(transformed.gti, direct.gti)
    np.testing.assert_array_equal(base.time, before)
    assert base.mjdref == original_epoch
    _assert_physical_epoch(before, transformed.time, offset, exact_offset)


def test_missing_gti_stays_missing_after_shift_and_split_tracks_sampling_gaps():
    state = StateManager()
    measured = reference_events().to_lc(dt=1)
    keep = [0, 1, 4, 5]
    curve = Lightcurve(
        measured.time[keep], measured.counts[keep], dt=1,
        mjdref=measured.mjdref, skip_checks=True,
    )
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
        origin = state.get_lightcurve_data("base").gti[0, 0]
        method, params = "trim", dict(start=origin + 2.6, stop=origin + 3.9)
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
