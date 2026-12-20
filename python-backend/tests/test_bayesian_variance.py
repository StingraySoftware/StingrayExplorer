"""Bexvar regression checks through the service, process, grant and project paths."""

import warnings

from astropy.table import Table
import numpy as np
import pytest

from services.bayesian_variance import VarianceRequest, VarianceService, _inputs
from services.state_manager import StateManager
from tests.mission_rxte import load_observation, partial_first_bin, reference_events
from tests.mission_session import grant, grant_session as grant_session
from tests.test_process_jobs import _client, _wait, worker_application


ENDPOINT = "/api/lightcurve/bayesian-excess-variance"


@pytest.fixture
def app():
    yield from worker_application(StateManager())


def fit_and_export(root):
    from services.io_utility_service import IOUtilityService
    from services.lightcurve_service import LightcurveService
    from services.project_service import ProjectService
    from tests.check_rxte_bexvar import compare

    state = StateManager()
    load_observation(state)
    response = LightcurveService(state).create_lightcurve_from_event_list(
        "m82", 0.125, "m82_lc", expected_dataset_id=state.get_event_identity("m82")
    )
    assert response["success"], response["message"]
    request = VarianceRequest(
        name="m82_lc",
        expected_result_id=state.get_lightcurve_identity("m82_lc"),
        output_name="m82_variance",
    )
    # Stingray's modeling module can enable NumPy underflow warnings in
    # the application. The same measured posterior must still normalize.
    with np.errstate(under="warn"), warnings.catch_warnings():
        warnings.filterwarnings("error", message="underflow encountered in", category=RuntimeWarning)
        fit = VarianceService(state).run(request)
    assert fit["success"], fit["message"]
    record = state.get_analysis_result("m82_variance")
    assert record["lightcurve_id"] == request.expected_result_id
    assert record["n_unique"] == 15
    assert any("prior boundary" in msg for msg in record["warnings"])
    assert not VarianceService(state).run(request)["success"]
    project = root / "bexvar.srproj"
    saved = ProjectService(state).save(str(project), grant(project, "write"), {})
    assert saved["success"], saved["message"]
    target = StateManager()
    opened = ProjectService(target).reopen(str(project), grant(project, "read"))
    assert opened["success"], opened["message"]
    assert target.get_analysis_result("m82_variance") == record
    table = root / "m82_variance.ecsv"
    exported = IOUtilityService(target).export_object(
        "analysis_result",
        "m82_variance",
        "ecsv",
        str(table),
        grant(table, "write"),
        expected_result_id=record["provenance"]["result_id"],
    )
    assert exported["success"], exported["message"]
    compare(record, Table.read(table, format="ascii.ecsv"))


def test_rxte_posterior_export(tmp_path, grant_session):
    grant_session.submit(fit_and_export, tmp_path).result()


@pytest.mark.parametrize("case", ["partial", "gap", "scaled", "short"])
def test_observed_exposures(case):
    curve = partial_first_bin(dt=1, bins=32)
    if case == "short":
        with pytest.raises(ValueError, match="2"):
            _inputs(curve[:1])
        return
    if case == "gap":
        curve.gti = np.array([curve[:9].gti[0], curve[12:].gti[0]])
    raw = curve.counts.copy()
    if case == "scaled":
        curve.counts = raw / curve.frac_exp
        curve.input_frac_exp = curve.frac_exp.copy()
        curve.frac_exp = None
    data = _inputs(curve)
    expected = np.r_[0:9, 12:32] if case == "gap" else np.arange(32)
    np.testing.assert_array_equal(data["retained"], expected)
    assert data["rows"][:, 0] @ data["repeats"] == raw[expected].sum()
    assert data["rows"][:, 3] @ data["repeats"] == len(expected) - 0.5


def test_tenth_exposure_excluded_from_origin():
    from stingray import Lightcurve

    events = reference_events()
    start, stop = events.gti[0]
    edges = start - 27 + np.arange(4) * 30
    assert edges[-1] < stop
    clipped = np.maximum(edges, start)
    observed = np.diff(np.searchsorted(events.time, clipped))
    curve = Lightcurve(
        edges[:-1] + 15,
        observed,
        dt=30,
        mjdref=events.mjdref,
        gti=[[edges[0], edges[-1]]],
        skip_checks=True,
    )
    curve.frac_exp = np.diff(clipped) / 30
    # The exact observed fraction is one tenth in the native array dtype.
    # A Python literal is binary64, even on a binary128 clock ABI.
    native = curve.frac_exp.dtype.type
    assert curve.frac_exp[0] == native(1) / native(10)
    data = _inputs(curve)
    np.testing.assert_array_equal(data["retained"], [1, 2])
    assert np.longdouble(data["origin"]) == curve.time[1]
    np.testing.assert_array_equal(data["offsets"], [0, 30])
    assert data["rows"][:, 0] @ data["repeats"] == observed[1:].sum()


def test_limit_before_integration():
    curve = reference_events().to_lc(dt=1 / 2048)
    with pytest.raises(ValueError, match="100,000"):
        _inputs(curve)


def test_empty_measured_bins_warn_about_priors():
    curve = reference_events().to_lc(dt=0.125)[:2]
    assert not curve.counts.any()
    state = StateManager()
    state.add_lightcurve_data("m82_start", curve)
    result = VarianceService(state).run(
        VarianceRequest(
            name="m82_start",
            expected_result_id=state.get_lightcurve_identity("m82_start"),
        )
    )
    assert result["success"], result
    assert any("No photons" in item for item in result["warnings"])


@pytest.mark.asyncio
@pytest.mark.parametrize("action", ["complete", "cancel", "change_gti"])
async def test_worker(app, action):
    state = app.state.state_manager
    curve = reference_events().to_lc(dt=0.125)
    state.add_lightcurve_data("m82", curve)
    body = dict(
        name="m82",
        expected_result_id=state.get_lightcurve_identity("m82"),
        output_name="bexvar",
        background=True,
    )
    async with await _client(app) as client:
        if action == "change_gti":
            with state._lock:
                response = VarianceService(state).run(
                    VarianceRequest(**body), app.state.job_manager
                )
                curve.gti[0, 1] = curve.time[320] - curve.dt / 2
        else:
            response = (await client.post(ENDPOINT, json=body)).json()
        assert response["success"], response
        job_id = response["data"]["job_id"]
        if action == "cancel":
            assert (await client.post(f"/api/jobs/{job_id}/cancel")).json()["success"]
        job = await _wait(client, job_id, timeout=240)
        if action != "complete":
            assert job["status"] == ("cancelled" if action == "cancel" else "failed"), (
                job
            )
            if action == "change_gti":
                assert "changed" in job["error"]
            assert state.list_analysis_result_names() == []
            return
        assert job["status"] == "completed", job
        result = (await client.get(f"/api/jobs/{job_id}/result")).json()
        saved = state.get_analysis_result("bexvar")
        assert saved["provenance"]["result_id"] == result["stored_result"]["result_id"]
        assert saved["cdf"] == result["data"]["cdf"]
        assert saved["n_observed"] == 792


def export_fits(root):
    import json
    from astropy.io import fits
    from services.io_utility_service import IOUtilityService

    state = StateManager()
    state.add_lightcurve_data("m82_start", reference_events().to_lc(dt=0.125)[:12])
    response = VarianceService(state).run(
        VarianceRequest(
            name="m82_start",
            expected_result_id=state.get_lightcurve_identity("m82_start"),
            output_name="scatter",
        )
    )
    assert response["success"], response["message"]
    record = state.get_analysis_result("scatter")
    dest = root / "scatter.fits"
    exported = IOUtilityService(state).export_object(
        "analysis_result",
        "scatter",
        "fits",
        str(dest),
        grant(dest, "write"),
        expected_result_id=record["provenance"]["result_id"],
    )
    assert exported["success"] and exported["data"]["verified"], exported
    with fits.open(dest, checksum=True, memmap=False) as hdus:
        meta = json.loads(hdus["METADATA"].data["JSON"][0])
        assert meta["provenance"] == record["provenance"]
        assert meta["metadata"]["units"]["scatter_dex"] == "dex"
        if not hdus["DATA"].columns["scatter_dex"].unit:
            assert any(
                "dex" in warning and "METADATA" in warning
                for warning in exported["data"]["warnings"]
            ), exported["data"]["warnings"]
        for key in ("scatter_dex", "cdf"):
            np.testing.assert_array_equal(hdus["DATA"].data[key], record[key])


def test_fits_logarithmic_units(tmp_path, grant_session):
    grant_session.submit(export_fits, tmp_path).result()
