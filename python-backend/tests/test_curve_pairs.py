"""Known common grids, independent Fourier checks and stale-light-curve guards."""

import numpy as np
import pytest
from stingray import Lightcurve

from services.curve_pairs import CurvePairRequest, CurvePairService
from services.state_manager import StateManager
from tests.test_process_jobs import _client, _wait, app as app


def install(state, gap=True):
    rng = np.random.default_rng(744)
    intervals = [[0, 8], [12, 20]] if gap else [[0, 16]]
    # The second curve lacks the first second, so the common grid starts at 1.
    t = np.arange(160) / 8 + 0.0625
    a, b = rng.poisson([47, 43], (160, 2)).T
    for name, sl, values in (("soft", slice(None), a), ("hard", slice(8, None), b)):
        curve = Lightcurve(t[sl], values[sl], dt=0.125, gti=intervals, skip_checks=True)
        state.add_lightcurve_data(name, curve)
    names = ["soft", "hard"]
    return (
        {
            "lightcurve_names": names,
            "expected_lightcurve_ids": [
                state.get_lightcurve_identity(name) for name in names
            ],
        },
        a,
        b,
    )


@pytest.mark.parametrize(
    "operation", ["cross_spectrum", "averaged_cross_spectrum", "time_lags", "coherence"]
)
def test_pair_matches_independent_common_grid(operation):
    averaged = operation != "cross_spectrum"
    state = StateManager()
    args, a, b = install(state, gap=averaged)
    params = CurvePairRequest(
        **args,
        operation=operation,
        output_name="pair",
        segment_size=2 if averaged else None,
    )
    response = CurvePairService(state).run(params)
    assert response["success"], response
    result = response["data"]
    # Leave the incomplete final second of GTI 1 out of the average.
    samples = np.r_[8:56, 96:160] if averaged else np.arange(8, 128)
    bins = 16 if averaged else 120
    x, y = [values[samples].reshape(-1, bins) for values in (a, b)]
    first, second = [np.fft.rfft(values, axis=1)[:, 1:-1] for values in (x, y)]
    freq = np.fft.rfftfreq(bins, 0.125)[1:-1]
    expected = (
        2
        * np.mean(first.conj() * second, axis=0)
        / np.sqrt(x.sum(axis=1).mean() * y.sum(axis=1).mean())
    )
    np.testing.assert_array_equal(result["freq"], freq)
    assert result["provenance"]["input_source"]["kind"] == "lightcurve_pair"
    assert state.get_lightcurve_data("soft").time[0] == 0.0625
    if operation.endswith("spectrum"):
        stored = state.get_spectrum_data("pair")
        np.testing.assert_allclose(stored.power, expected, rtol=1e-12, atol=1e-12)
        assert [item["result_id"] for item in result["inputs"]] == args[
            "expected_lightcurve_ids"
        ]
        state.remove_lightcurve_data("soft")
        from services.spectrum_service import SpectrumService

        derived = SpectrumService(state).rebin_spectrum(
            "pair", 2, output_name="derived"
        )
        assert derived["success"], derived
        assert (
            derived["data"]["provenance"]["input_source"]["kind"] == "lightcurve_pair"
        )
    elif operation == "time_lags":
        np.testing.assert_allclose(result["phase_lags"], np.angle(expected), atol=1e-12)
        np.testing.assert_allclose(
            result["time_lags"], np.angle(expected) / (2 * np.pi * freq), atol=1e-12
        )
    else:
        p = 2 * np.mean(abs(first) ** 2, axis=0) / x.sum(axis=1).mean()
        q = 2 * np.mean(abs(second) ** 2, axis=0) / y.sum(axis=1).mean()
        raw = np.maximum(abs(expected) ** 2 - (2 * p + 2 * q - 4) / len(x), 0) / (p * q)
        np.testing.assert_allclose(result["coherence"], raw, atol=1e-12)
        assert result["n_segments"] == len(x)


@pytest.mark.parametrize(
    "issue", ["width", "offset", "clock", "gap", "replaced", "partial"]
)
def test_pair_refuses_unsafe_alignment(issue):
    state = StateManager()
    args, _, _ = install(state, gap=issue == "gap")
    second = state.get_lightcurve_data("hard")
    if issue == "width":
        second.dt = 0.25
    elif issue == "offset":
        second.time = second.time + 0.0625
    elif issue == "clock":
        second.mjdref = np.longdouble("0.00000000001")
    elif issue == "partial":
        second.frac_exp = np.full(len(second.time), 0.5)
    elif issue == "replaced":
        state.add_lightcurve_data("hard", second)
    response = CurvePairService(state).run(
        CurvePairRequest(**args, operation="cross_spectrum", output_name="unsafe")
    )
    assert not response["success"]
    assert not state.list_spectrum_names()


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "operation", ["averaged_cross_spectrum", "time_lags", "coherence"]
)
async def test_curve_worker_records_ordered_pair(app, operation):
    state = app.state.state_manager
    args, _, _ = install(state)
    body = {**args, "operation": operation, "segment_size": 2.0}
    endpoint = "/api/spectrum/lightcurve-pair"
    async with await _client(app) as client:
        direct = (await client.post(endpoint, json=body)).json()
        assert direct["success"], direct
        submitted = (
            await client.post(
                endpoint, json={**body, "background": True, "output_name": "stored"}
            )
        ).json()
        job = await _wait(client, submitted["data"]["job_id"])
        assert job["status"] == "completed", job
        result = (await client.get(f"/api/jobs/{job['id']}/result")).json()
        assert result["success"], result
        key = {
            "time_lags": "phase_lags",
            "coherence": "coherence",
            "averaged_cross_spectrum": "power_phase",
        }[operation]
        for field in ("freq", key, "warnings"):
            assert result["data"][field] == direct["data"][field]
        duplicate = (
            await client.post(endpoint, json={**body, "output_name": "stored"})
        ).json()
        assert not duplicate["success"]


@pytest.mark.asyncio
@pytest.mark.parametrize("operation", ["cross_spectrum", "coherence"])
async def test_worker_refuses_changed_curve_at_publication(app, operation):
    state = app.state.state_manager
    args, _, _ = install(state, gap=False)
    request = CurvePairRequest(
        **args, operation=operation, background=True, output_name="stale",
        segment_size=2 if operation == "coherence" else None,
    )
    with state._lock:
        result = CurvePairService(state).run(request, app.state.job_manager)
        state.add_lightcurve_data("soft", state.get_lightcurve_data("hard"))
    async with await _client(app) as client:
        job = await _wait(client, result["data"]["job_id"])
        assert job["status"] == "failed" and "replaced" in job["error"]
        assert not state.list_spectrum_names() and not state.list_analysis_result_names()


def test_cross_instrument_epoch_alignment_and_delay_sign():
    """A second-instrument delay of one bin must change sign on reversal."""
    from services.curve_transforms import CurveTransformRequest, CurveTransformService

    state = StateManager()
    samples = np.random.default_rng(358).poisson(75, 512)
    for i, (mission, instrument) in enumerate((("NICER", "XTI"), ("NuSTAR", "FPMA"))):
        start = i * 86400
        curve = Lightcurve(
            start + (np.arange(512) + 0.5) / 64,
            np.roll(samples, i),
            dt=1 / 64,
            gti=[[start, start + 8]],
            mjdref=58000 - i,
            mission=mission,
            instr=instrument,
            skip_checks=True,
        )
        curve.timesys = "TDB"
        curve.timeref = "SOLARSYSTEM"
        curve.ephem = "DE440"
        state.add_lightcurve_data(mission, curve)
    service = CurvePairService(state)

    def lag(first, second, name):
        return service.run(
            CurvePairRequest(
                operation="time_lags",
                lightcurve_names=[first, second],
                expected_lightcurve_ids=[
                    state.get_lightcurve_identity(key) for key in (first, second)
                ],
                output_name=name,
            )
        )

    mismatch = lag("NICER", "NuSTAR", "mismatch")
    assert not mismatch["success"] and "MJDREF" in str(mismatch)
    assert not state.get_analysis_result()
    aligned = CurveTransformService(state).run(
        CurveTransformRequest(
            name="NuSTAR",
            expected_result_id=state.get_lightcurve_identity("NuSTAR"),
            method="epoch",
            mjdref=58000,
            output_name="aligned",
        )
    )
    assert aligned["success"], aligned
    for first, second, sign in (("NICER", "aligned", -1), ("aligned", "NICER", 1)):
        response = lag(first, second, "lag_" + first)
        assert response["success"], response
        result = response["data"]
        assert any("clock calibration" in w for w in result["warnings"])
        np.testing.assert_allclose(result["time_lags"], sign / 64, atol=1e-13)
        inputs = result["provenance"]["input_source"]["inputs"]
        assert [row["timing"]["instr"] for row in inputs] == (
            ["XTI", "FPMA"] if sign < 0 else ["FPMA", "XTI"]
        )
    assert state.get_lightcurve_data("NuSTAR").mjdref == 57999
    assert state.get_lightcurve_data("NuSTAR").time[0] == 86400 + 1 / 128
    for field, value in (("ephem", "DE430"), ("timesys", "TT"), ("timeref", None)):
        curve = state.get_lightcurve_data("aligned")
        original = getattr(curve, field)
        setattr(curve, field, value)
        refused = lag("NICER", "aligned", "incompatible")
        assert not refused["success"] and field.upper() in str(refused)
        assert state.get_analysis_result("incompatible") is None
        setattr(curve, field, original)
