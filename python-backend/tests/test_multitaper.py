"""Multitaper comparison on measured RXTE PCA photons and independent DPSS."""

import json
from io import StringIO

import numpy as np
import pytest
from astropy.table import Table
from stingray.multitaper import Multitaper

from services.ecsv_header import EcsvTextWriter
from services.io_utility_service import _export_table_for_object
from services.project_service import decode, encode
from services.state_manager import StateManager
from tests.mission_rxte import partial_first_bin, reference_events
from tests.test_process_jobs import _client, _wait, worker_application


@pytest.fixture
def app():
    yield from worker_application(StateManager())


ENDPOINT = "/api/spectrum/multitaper"


def install(state, curve):
    state.add_lightcurve_data("m82", curve)
    return dict(name="m82", expected_result_id=state.get_lightcurve_identity("m82"))


def independent(curve, nw, norm):
    # Diagonalize the band-limiting kernel directly, rather than solving
    # SciPy's tridiagonal problem. Periodic DPSS discard the last sample.
    n = len(curve.time)
    width = nw / (n + 1)
    offsets = np.subtract.outer(np.arange(n + 1), np.arange(n + 1))
    concentration = 2 * width * np.sinc(2 * width * offsets)
    values, vectors = np.linalg.eigh(concentration)
    select = np.flatnonzero(values > 0.9)[::-1][: 2 * nw]
    weights = values[select]
    tapers = vectors[:-1, select].T
    counts = curve.counts.astype(float)
    k = np.arange(1, n // 2)
    dft = np.exp(-2j * np.pi * np.outer(np.arange(n), k) / n)
    raw = np.abs((tapers * (counts - counts.mean())) @ dft) ** 2
    p = 2 * np.average(raw, axis=0, weights=weights)
    leave_out = np.array(
        [
            np.log(
                2
                * np.average(
                    np.delete(raw, i, axis=0), axis=0, weights=np.delete(weights, i)
                )
            )
            for i in range(len(weights))
        ]
    )
    m = len(weights)
    var = (
        np.sum((leave_out - leave_out.mean(axis=0)) ** 2, axis=0)
        * (m - 1) ** 2
        / m
        / (m - 0.5)
    )
    scale = {
        "none": n,
        "leahy": 2 / counts.mean(),
        "abs": 2 / curve.dt,
        "frac": 2 * curve.dt / counts.mean() ** 2,
    }[norm]
    return k / (n * curve.dt), p * scale, var, weights


@pytest.mark.asyncio
@pytest.mark.parametrize("norm", ["none", "leahy", "frac", "abs"])
async def test_fixed_tapers(app, norm):
    curve = reference_events().to_lc(dt=0.125)[:128]
    options = install(app.state.state_manager, curve)
    async with await _client(app) as client:
        response = await client.post(ENDPOINT, json=dict(**options, nw=3, norm=norm))
        assert response.status_code == 200, response.text
        result = response.json()
    assert result["success"], result
    data = result["data"]
    direct = Multitaper(
        curve, NW=3, norm=norm, adaptive=False, jackknife=True, low_bias=True
    )
    for key in ("freq", "power", "power_err", "eigvals"):
        # Every public multitaper column is explicitly binary64; the
        # independent native estimator below checks the unrounded math.
        np.testing.assert_array_equal(data[key], np.asarray(getattr(direct, key), dtype=float))
    np.testing.assert_array_equal(data["log_power_variance"], np.asarray(direct.jk_var_deg_freedom, dtype=float))
    freq, power, variance, eigen = independent(curve, 3, norm)
    np.testing.assert_array_equal(data["freq"], np.asarray(freq, dtype=float))
    np.testing.assert_allclose(data["eigvals"], eigen, rtol=1e-13)
    np.testing.assert_allclose(data["power"], power, rtol=1e-11, atol=1e-12)
    np.testing.assert_allclose(
        data["log_power_variance"], variance, rtol=1e-9, atol=1e-11
    )
    assert not app.state.state_manager.list_analysis_result_names()


@pytest.mark.asyncio
@pytest.mark.parametrize("factor", [1, 7])
async def test_adaptive_worker_record_and_ecsv(app, factor):
    state = app.state.state_manager
    curve = reference_events().to_lc(dt=0.125)
    body = dict(
        **install(state, curve),
        adaptive=True,
        norm="abs",
        output_name="tapers",
        background=True,
        **({"rebin_factor": factor} if factor != 1 else {}),
    )
    async with await _client(app) as client:
        response = (await client.post(ENDPOINT, json=body)).json()
        assert response["success"], response
        job = await _wait(client, response["data"]["job_id"])
        assert job["status"] == "completed", job
        duplicate = (await client.post(ENDPOINT, json=body)).json()
        assert not duplicate["success"]
    record = state.get_analysis_result("tapers")
    assert record["provenance"]["result_id"] == job["result"]["result_id"]
    assert (
        record["provenance"]["input_source"]["result_id"] == body["expected_result_id"]
    )
    restored = decode(json.loads(json.dumps(encode(record), allow_nan=False)))
    assert restored == record
    table = _export_table_for_object(restored, "analysis_result")
    stream = StringIO()
    table.write(EcsvTextWriter(stream), format="ascii.ecsv")
    table = Table.read(stream.getvalue(), format="ascii.ecsv")
    assert "eigvals" not in table.colnames
    assert table.meta["provenance"]["result_id"] == job["result"]["result_id"]
    direct = Multitaper(curve, adaptive=True, norm="abs")
    params = table.meta["provenance"]["parameters"]
    assert params["rebin_factor"] == factor
    assert params["dropped_frequency_bins"] == len(direct.freq) % factor
    assert params["native_df"] == float(direct.df)
    if factor != 1:
        assert params["rebin_method"] == "mean"
        direct = direct.rebin(f=factor, method="mean")
    assert params["df"] == float(direct.df) == table.meta["df"]
    for key, ref in (
        ("freq", direct.freq),
        ("power", direct.power),
        ("power_err", direct.power_err),
        ("log_power_variance", direct.jk_var_deg_freedom),
    ):
        expected = np.asarray(ref, dtype=float)
        np.testing.assert_array_equal(restored[key], expected)
        np.testing.assert_array_equal(table[key], expected)
    assert len(table) == 395 // factor
    assert len(record["eigvals"]) == 7
    assert table["freq"].unit == "Hz"
    assert table["power"].unit == "ct2 / (Hz s2)"
    assert table["power_err"].unit == table["power"].unit


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "issue", ["constant", "gap", "partial", "too_large", "stale", "short", "bandwidth"]
)
async def test_refusal(app, issue):
    state = app.state.state_manager
    events = reference_events()
    curve = events.to_lc(dt=0.125)
    if issue == "constant":
        curve = events.to_lc(dt=1 / 256)[70:91]
    elif issue == "gap":
        start = events.gti[0, 0]
        curve.gti = start + np.array([[0, 40], [50, 99]])
    elif issue == "partial":
        curve = partial_first_bin()
    elif issue == "too_large":
        curve = events.to_lc(dt=1 / 1024)
    elif issue == "short":
        curve = curve[:15]
    body = dict(**install(state, curve), output_name="bad")
    if issue == "stale":
        install(state, curve)
    elif issue == "bandwidth":
        body["nw"] = 7
    async with await _client(app) as client:
        result = await client.post(ENDPOINT, json=body)
    if issue == "bandwidth":
        assert result.status_code == 422
    else:
        assert result.status_code == 200 and not result.json()["success"]
    assert not state.list_analysis_result_names()


@pytest.mark.asyncio
@pytest.mark.parametrize("change", ["gti", "cancel"])
async def test_multitaper_worker_guards(app, change):
    from services.multitaper import MultitaperRequest, MultitaperService

    state = app.state.state_manager
    curve = reference_events().to_lc(dt=0.125)
    request = MultitaperRequest(
        **install(state, curve), output_name="late", background=True
    )
    async with await _client(app) as client:
        with state._lock:
            submitted = MultitaperService(state).run(request, app.state.job_manager)
            if change == "gti":
                curve.gti[0, 1] -= 1
        assert submitted["success"], submitted
        job_id = submitted["data"]["job_id"]
        if change == "cancel":
            assert (await client.post(f"/api/jobs/{job_id}/cancel")).json()["success"]
        job = await _wait(client, job_id)
    assert job["status"] == ("cancelled" if change == "cancel" else "failed"), job
    assert not state.list_analysis_result_names()


def test_implicit_interval_odd_grid_leaves_source_untouched():
    from stingray import Lightcurve
    from services.multitaper import MultitaperRequest, MultitaperService
    from services.scientific_compatibility import stored_gti

    observed = reference_events().to_lc(dt=0.125)
    curve = Lightcurve(
        observed.time[:127],
        observed.counts[:127],
        dt=0.125,
        mjdref=observed.mjdref,
        skip_checks=True,
    )
    state = StateManager()
    args = install(state, curve)
    assert stored_gti(curve) is None
    response = MultitaperService(state).run(
        MultitaperRequest(**args, output_name="odd")
    )
    assert response["success"], response
    assert stored_gti(curve) is None
    assert any("odd" in item for item in response["warnings"])
    # Use the same explicit bin-width representation as the submitted
    # Lightcurve. A slice of observed inherits the mission-native dt dtype
    # and its FFT grid can round differently before the public projection.
    reference = Lightcurve(
        observed.time[:127], observed.counts[:127], dt=curve.dt,
        mjdref=observed.mjdref, skip_checks=True,
    )
    direct = Multitaper(reference, norm="leahy")
    expected_freq = np.fft.rfftfreq(127, float(curve.dt))[1:-1]
    np.testing.assert_array_equal(direct.freq, expected_freq)
    np.testing.assert_array_equal(response["data"]["freq"], np.asarray(direct.freq, dtype=float))
    np.testing.assert_array_equal(response["data"]["power"], np.asarray(direct.power, dtype=float))


@pytest.mark.asyncio
@pytest.mark.parametrize("samples,factor", [(128, 7), (98, 4), (100, 7), (128, 63)])
async def test_rxte_rebin_complete_groups(app, samples, factor):
    curve = reference_events().to_lc(dt=0.125)[:samples]
    body = dict(**install(app.state.state_manager, curve), nw=3, norm="frac", rebin_factor=factor)
    async with await _client(app) as client:
        response = await client.post(ENDPOINT, json=body)
    assert response.status_code == 200 and response.json()["success"], response.text
    data = response.json()["data"]
    raw = Multitaper(curve, NW=3, norm="frac", adaptive=False, jackknife=True, low_bias=True)
    freq, power, variance, eigen = independent(curve, 3, "frac")
    count, remainder = divmod(len(freq), factor)

    def groups(values):
        return values[:count * factor].reshape(count, factor)

    assert data["rebin_factor"] == factor
    assert data["dropped_frequency_bins"] == remainder
    assert data["df"] == float(raw.df * factor)
    assert data["half_bandwidth_hz"] == float(3 / (samples * curve.dt))
    np.testing.assert_allclose(data["eigvals"], eigen, rtol=1e-13)
    np.testing.assert_allclose(data["freq"], groups(freq).mean(axis=1), rtol=1e-14)
    np.testing.assert_allclose(data["power"], groups(power).mean(axis=1), rtol=1e-11, atol=1e-12)
    np.testing.assert_allclose(
        data["power_err"], np.linalg.norm(groups(power), axis=1) / factor,
        rtol=1e-11, atol=1e-12,
    )
    np.testing.assert_allclose(
        data["log_power_variance"], groups(variance).mean(axis=1), rtol=1e-9, atol=1e-11
    )
    direct = raw.rebin(f=factor, method="mean")
    if len(direct.freq) == count:
        assert data["rebin_grid"] == "Hz"
        for key in ("freq", "power", "power_err"):
            np.testing.assert_array_equal(data[key], np.asarray(getattr(direct, key), dtype=float))
        np.testing.assert_array_equal(data["log_power_variance"], np.asarray(direct.jk_var_deg_freedom, dtype=float))
    else:
        assert data["rebin_grid"] == "fourier_index"
        assert any("rounding" in warning for warning in data["warnings"])


@pytest.mark.asyncio
@pytest.mark.parametrize("factor", [0, 1.5, 64])
async def test_rxte_rebin_refusal(app, factor):
    state = app.state.state_manager
    curve = reference_events().to_lc(dt=0.125)[:128]
    body = dict(**install(state, curve), output_name="m82_tapers", rebin_factor=factor)
    async with await _client(app) as client:
        response = await client.post(ENDPOINT, json=body)
    if factor == 64:
        assert response.status_code == 200 and not response.json()["success"]
        assert "factor" in response.json()["message"].lower()
    else:
        assert response.status_code == 422
    assert not state.list_analysis_result_names()
