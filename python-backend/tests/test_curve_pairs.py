"""Known common grids, independent Fourier checks and stale-light-curve guards."""

import numpy as np
import pytest
from astropy.io import fits

from services.curve_pairs import CurvePairRequest, CurvePairService
from services.state_manager import StateManager
from tests.mission_rxte import OBSERVATION, checked_observation, reference_events
from tests.test_process_jobs import _client, _wait, worker_application


@pytest.fixture
def app():
    yield from worker_application(StateManager())


def install(state, gap=True):
    """Two M82 PI bands. Start the second one second later."""
    events = reference_events()
    origin = events.gti[0, 0]
    windows = [[0, 8], [12, 20]] if gap else [[0, 16]]
    intervals = origin + np.array(windows, dtype=float)
    edges = origin + np.arange(161) / 8
    names = ["soft", "hard"]
    counts = []
    for i, band in enumerate(([0, 32], [32, 256])):
        photons = events.filter_energy_range(band, use_pi=True)
        measured = np.diff(np.searchsorted(photons.time, edges))
        counts.append(measured)
        curve = photons.to_lc(dt=0.125)[:160][8 * i:]
        np.testing.assert_array_equal(curve.counts, measured[8 * i:])
        curve.gti = intervals.copy()
        for field in ("timesys", "timeref", "ephem", "mission", "instr"):
            setattr(curve, field, getattr(events, field))
        state.add_lightcurve_data(names[i], curve)
    return (
        {
            "lightcurve_names": names,
            "expected_lightcurve_ids": [
                state.get_lightcurve_identity(name) for name in names
            ],
        },
        *counts,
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
    width = state.get_lightcurve_data("soft").dt
    native_freq = np.fft.rfftfreq(bins, width)[1:-1]
    freq = np.asarray(native_freq, dtype=float)
    expected = (
        2
        * np.mean(first.conj() * second, axis=0)
        / np.sqrt(x.sum(axis=1).mean() * y.sum(axis=1).mean())
    )
    np.testing.assert_array_equal(result["freq"], freq)
    assert result["provenance"]["input_source"]["kind"] == "lightcurve_pair"
    assert state.get_lightcurve_data("soft").time[0] == checked_observation()[0, 0] + 0.0625
    if operation.endswith("spectrum"):
        stored = state.get_spectrum_data("pair")
        np.testing.assert_array_equal(stored.freq, native_freq)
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


def test_pair_preserves_binary64_carrier_frequency():
    state = StateManager()
    args, _, _ = install(state, gap=False)
    for name in args["lightcurve_names"]:
        curve = state.get_lightcurve_data(name)
        # Same measured RXTE bins, explicitly stored with an ordinary width.
        curve.dt = float(curve.dt)
    result = CurvePairService(state).run(CurvePairRequest(
        **args, operation="cross_spectrum", output_name="binary64",
    ))
    assert result["success"], result
    stored = state.get_spectrum_data("binary64")
    expected = np.fft.rfftfreq(120, 0.125)[1:-1]
    assert stored.freq.dtype == expected.dtype
    np.testing.assert_array_equal(stored.freq, expected)
    np.testing.assert_array_equal(result["data"]["freq"], expected)


@pytest.mark.parametrize(
    "issue", ["width", "offset", "clock", "gap", "replaced", "partial"]
)
def test_pair_refuses_unsafe_alignment(issue):
    state = StateManager()
    args, _, _ = install(state, gap=issue == "gap")
    second = state.get_lightcurve_data("hard")
    if issue == "width":
        state.add_lightcurve_data("hard", second.rebin(f=2))
    elif issue == "offset":
        state.add_lightcurve_data("hard", second.shift(0.0625))
    elif issue == "clock":
        state.add_lightcurve_data("hard", second.change_mjdref(second.mjdref - 1))
    elif issue == "partial":
        # Cut the hard band's first bin in half. Count only photons from
        # the surviving half and keep the original sampling grid.
        events = reference_events().filter_energy_range([32, 256], use_pi=True)
        centre = second.time[0]
        second.counts[0] = np.sum((events.time >= centre) & (events.time < centre + second.dt / 2))
        second.frac_exp = np.minimum(1, (second.time + second.dt / 2 - centre) / second.dt)
    elif issue == "replaced":
        state.add_lightcurve_data("hard", second)
    if issue != "replaced":
        args["expected_lightcurve_ids"][1] = state.get_lightcurve_identity("hard")
    response = CurvePairService(state).run(
        CurvePairRequest(**args, operation="cross_spectrum", output_name="unsafe")
    )
    assert not response["success"]
    assert not state.list_spectrum_names()


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "operation", ["cross_spectrum", "averaged_cross_spectrum", "time_lags", "coherence"]
)
async def test_curve_worker_records_ordered_pair(app, operation):
    state = app.state.state_manager
    averaged = operation != "cross_spectrum"
    args, _, _ = install(state, gap=averaged)
    body = {**args, "operation": operation, "segment_size": 2.0 if averaged else None}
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
            "cross_spectrum": "power_phase",
        }[operation]
        for field in ("freq", key, "warnings"):
            assert result["data"][field] == direct["data"][field]
        if operation.endswith("spectrum"):
            stored = state.get_spectrum_data("stored")
            width = state.get_lightcurve_data("soft").dt
            native_freq = np.fft.rfftfreq(16 if averaged else 120, width)[1:-1]
            np.testing.assert_array_equal(stored.freq, native_freq)
            np.testing.assert_array_equal(result["data"]["freq"], np.asarray(native_freq, dtype=float))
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


def test_pca_anode_epoch_alignment_and_delay_sign():
    """Two recorded arrivals one bin apart, with the second epoch rebased."""
    from services.curve_transforms import CurveTransformRequest, CurveTransformService

    state = StateManager()
    events = reference_events()
    with fits.open(OBSERVATION) as hdus:
        anodes = hdus["XTE_SE"].data["ANODEID"].copy()
    dt = 1 / 64
    start = events.time[127] - 3.25 * dt
    for i, anode in enumerate((11, 31)):
        photons = events.apply_mask(anodes == anode)
        photons.gti = np.array([[start, start + 8 * dt]])
        curve = photons.to_lc(dt=dt)
        assert curve.counts.sum() == 1 and curve.counts[3 + i] == 1
        for field in ("timesys", "timeref", "ephem", "mission"):
            setattr(curve, field, getattr(events, field))
        curve.instr = f"{events.instr} ANODEID {anode}"
        if i:
            curve = curve.change_mjdref(events.mjdref - 1)
        state.add_lightcurve_data(str(anode), curve)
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

    mismatch = lag("11", "31", "mismatch")
    assert not mismatch["success"] and "MJDREF" in str(mismatch)
    assert not state.get_analysis_result()
    aligned = CurveTransformService(state).run(
        CurveTransformRequest(
            name="31",
            expected_result_id=state.get_lightcurve_identity("31"),
            method="epoch",
            mjdref=str(events.mjdref),
            output_name="aligned",
        )
    )
    assert aligned["success"], aligned
    corrected = state.get_lightcurve_data("aligned")
    first_curve = state.get_lightcurve_data("11")
    assert corrected.mjdref == first_curve.mjdref == events.mjdref
    np.testing.assert_array_equal(corrected.time, first_curve.time)
    np.testing.assert_array_equal(corrected.gti, first_curve.gti)
    for first, second, sign in (("11", "aligned", -1), ("aligned", "11", 1)):
        response = lag(first, second, "lag_" + first)
        assert response["success"], response
        result = response["data"]
        assert any("clock calibration" in w for w in result["warnings"])
        np.testing.assert_allclose(result["time_lags"], sign / 64, atol=1e-13)
        inputs = result["provenance"]["input_source"]["inputs"]
        assert [row["timing"]["instr"] for row in inputs] == (
            [f"PCA ANODEID {k}" for k in ((11, 31) if sign < 0 else (31, 11))]
        )
    assert state.get_lightcurve_data("31").mjdref == events.mjdref - 1
    assert state.get_lightcurve_data("31").time[0] == start + 86400 + dt / 2
    for field, value in (("ephem", "DE440"), ("timesys", "TT"), ("timeref", None)):
        curve = state.get_lightcurve_data("aligned")
        original = getattr(curve, field)
        setattr(curve, field, value)
        refused = lag("11", "aligned", "incompatible")
        assert not refused["success"] and field.upper() in str(refused)
        assert state.get_analysis_result("incompatible") is None
        setattr(curve, field, original)
