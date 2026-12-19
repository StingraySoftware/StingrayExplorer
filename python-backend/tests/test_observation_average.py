"""Independent Fourier and source-identity checks for pooled observations."""

import numpy as np
import pytest
from stingray import AveragedPowerspectrum, Lightcurve

from services.observation_average import (
    ObservationAverageRequest,
    ObservationAverageService,
)
from services.state_manager import StateManager
from tests.mission_rxte import observed_window, reference_events
from tests.test_process_jobs import _client, _wait, app as app


@pytest.mark.parametrize("offset", [-1, 0, 1])
def test_one_timestamp_step_between_pooled_observations(offset):
    events = reference_events()
    t = events.time[1000]
    step = np.spacing(float(t))
    end = t + offset * step
    assert step == events.dt / 16
    state = StateManager()
    names = ["early", "late"]
    totals = []
    for name, lo, hi in (("early", end - 1, end), ("late", t, t + 1)):
        events.gti = np.array([[lo, hi]])
        curve = events.to_lc(dt=1 / 16)
        np.testing.assert_array_equal(
            curve.counts, np.diff(np.searchsorted(events.time, lo + np.arange(17) / 16))
        )
        totals.append(curve.counts.sum())
        state.add_lightcurve_data(name, curve)
    # This photon belongs to both inputs only for the true overlap.
    assert totals == [29 if offset > 0 else 28, 40]
    response = ObservationAverageService(state).run(
        ObservationAverageRequest(
            lightcurve_names=names,
            expected_lightcurve_ids=[state.get_lightcurve_identity(n) for n in names],
            segment_size=1,
            output_name="pooled",
        )
    )
    if offset > 0:
        assert not response["success"]
        assert "double-count" in response["message"]
        assert not state.has_spectrum_data("pooled")
        return
    assert response["success"], response
    pooled = state.get_spectrum_data("pooled")
    assert pooled.nphots == 34 and pooled.m == 2
    np.testing.assert_array_equal(pooled.gti, [[end - 1, end], [t, t + 1]])


def install(state):
    counts = []
    for name, gti in (
        ("first", ((0, 4.5), (6.25, 12.5))),
        ("second", ((20, 40.5),)),
    ):
        events = observed_window(gti, pi=(12, 14))
        curve = events.to_lc(dt=0.25)
        edges = np.arange(gti[0][0], gti[-1][1] + 0.25, 0.25)
        measured = np.diff(np.searchsorted(events.time, edges))
        np.testing.assert_array_equal(curve.counts, measured)
        counts.append(measured)
        for key in ("mission", "instr", "ephem", "timesys", "timeref"):
            setattr(curve, key, getattr(events, key))
        state.add_lightcurve_data(name, curve)
    first, second = counts
    np.testing.assert_array_equal(
        second[:80].reshape(-1, 16).sum(axis=1), [5, 2, 0, 3, 6]
    )
    names = ["second", "first"]
    return dict(
        lightcurve_names=names,
        expected_lightcurve_ids=[state.get_lightcurve_identity(n) for n in names],
        segment_size=4,
        output_name="pooled",
    ), np.vstack(
        [
            first[:16],
            first[25:41],
            second[:16],
            second[16:32],
            second[48:64],
            second[64:80],
        ]
    )


def reference(blocks, norm):
    per_segment = blocks.sum(axis=1).mean()
    scale = {
        "none": 1,
        "leahy": 2 / per_segment,
        "frac": 8 / per_segment**2,
        "abs": 0.5,
    }[norm]
    return np.mean(np.abs(np.fft.rfft(blocks, axis=1)[:, 1:-1]) ** 2, axis=0) * scale


@pytest.mark.parametrize("norm", ["leahy", "frac", "abs", "none"])
def test_matches_independent_segment_pool(norm):
    state = StateManager()
    args, blocks = install(state)
    result = ObservationAverageService(state).run(
        ObservationAverageRequest(**args, norm=norm)
    )
    assert result["success"], result
    data = result["data"]
    np.testing.assert_array_equal(data["freq"], np.arange(1, 8) / 4)
    expected = reference(blocks, norm)
    direct = AveragedPowerspectrum.from_lc_iterable(
        iter(blocks.astype(float)),
        0.25,
        segment_size=4,
        norm=norm,
        silent=True,
        use_common_mean=True,
    )
    for field in ("freq", "power", "power_err"):
        np.testing.assert_allclose(
            getattr(state.get_spectrum_data("pooled"), field),
            getattr(direct, field),
            rtol=1e-12,
            atol=1e-13,
        )
    np.testing.assert_allclose(data["power"], expected, rtol=1e-12)
    np.testing.assert_allclose(
        state.get_spectrum_data("pooled").power_err, expected / np.sqrt(6), rtol=1e-12
    )
    assert data["n_segments"] == 6 and data["parameters"]["exposure_s"] == 24
    assert data["provenance"]["input_source"]["kind"] == "lightcurve_collection"
    assert [row["n_segments"] for row in data["inputs"]] == [4, 2]
    assert [row["dropped_tail_bins"] for row in data["inputs"]] == [2, 11]
    assert [row["empty_segments"] for row in data["inputs"]] == [1, 0]
    assert [row["result_id"] for row in data["inputs"]] == args[
        "expected_lightcurve_ids"
    ]
    np.testing.assert_array_equal(
        state.get_spectrum_data("pooled").gti,
        [[0, 4], [6.25, 10.25], [20, 28], [32, 40]],
    )
    if norm == "leahy":
        from services.spectrum_service import SpectrumService

        rebinned = SpectrumService(state).rebin_spectrum(
            "pooled", 2, output_name="rebin"
        )
        assert rebinned["success"], rebinned
        assert (
            rebinned["data"]["provenance"]["input_source"]["kind"]
            == "lightcurve_collection"
        )


@pytest.mark.parametrize(
    "bad",
    ["epoch", "overlap", "gaussian", "stale", "partial", "fractional", "empty", "name"],
)
def test_refuse_incompatible_observations(bad):
    state = StateManager()
    args, _ = install(state)
    other = state.get_lightcurve_data("second")
    if bad == "epoch":
        other.mjdref += 1
    elif bad == "overlap":
        overlapping = observed_window(((0, 20.5),), pi=(12, 14)).to_lc(dt=0.25)
        other.time, other.counts, other.gti = (
            overlapping.time,
            overlapping.counts,
            overlapping.gti,
        )
    elif bad == "gaussian":
        other.err_dist = "gauss"
    elif bad == "stale":
        state.add_lightcurve_data("second", other)
    elif bad == "partial":
        # Trim the first half-bin of measured exposure.
        photons = observed_window(((20.125, 40.5),), pi=(12, 14))
        edges = np.arange(20, 40.75, 0.25)
        other.frac_exp = np.diff(np.maximum(edges, photons.gti[0, 0])) / other.dt
        other.counts = np.diff(np.searchsorted(photons.time, edges))
    elif bad == "fractional":
        args["segment_size"] = 2.1
    elif bad == "empty":
        photons = observed_window(((20, 40.5),))
        empty = photons.time[photons.pi < 2]
        assert empty.size == 0
        other.counts = np.diff(np.searchsorted(empty, np.arange(20, 40.75, 0.25)))
    else:
        assert ObservationAverageService(state).run(ObservationAverageRequest(**args))[
            "success"
        ]
    before = state.get_spectrum_data("pooled")
    response = ObservationAverageService(state).run(ObservationAverageRequest(**args))
    assert not response["success"]
    assert state.get_spectrum_data("pooled") is before


@pytest.mark.asyncio
@pytest.mark.parametrize("action", ["complete", "replace", "cancel"])
async def test_observation_job(app, action):
    state = app.state.state_manager
    args, blocks = install(state)
    args["background"] = True
    async with await _client(app) as client:
        if action == "replace":
            with state._lock:
                response = ObservationAverageService(state).run(
                    ObservationAverageRequest(**args), app.state.job_manager
                )
                install(state)
        else:
            response = (
                await client.post("/api/spectrum/observation-average", json=args)
            ).json()
        assert response["success"], response
        job_id = response["data"]["job_id"]
        if action == "cancel":
            assert (await client.post(f"/api/jobs/{job_id}/cancel")).json()["success"]
        job = await _wait(client, job_id)
        if action == "complete":
            assert job["status"] == "completed", job
            data = (await client.get(f"/api/jobs/{job_id}/result")).json()["data"]
            np.testing.assert_allclose(data["power"], reference(blocks, "leahy"))
        else:
            assert job["status"] == ("failed" if action == "replace" else "cancelled")
            assert state.get_spectrum_data("pooled") is None


@pytest.mark.parametrize("bins", [3, 5, 6, 8])
def test_touching_observations_never_join_tails(bins):
    state = StateManager()
    names = ["early", "late"]
    series = []
    events = observed_window()
    for i, name in enumerate(names):
        start = i * (bins / 10)
        # A user grid on measured times, preserving decimal edge roundoff.
        values = np.diff(np.searchsorted(events.time, start + np.arange(bins + 1) / 10))
        series.append(values[:3])
        curve = Lightcurve(
            start + (np.arange(bins) + 0.5) / 10,
            values,
            dt=0.1,
            gti=[[start, start + bins / 10]],
            mjdref=events.mjdref,
            skip_checks=True,
        )
        state.add_lightcurve_data(name, curve)
        if bins >= 6:
            series.append(values[3:6])
    response = ObservationAverageService(state).run(
        ObservationAverageRequest(
            lightcurve_names=names,
            expected_lightcurve_ids=[state.get_lightcurve_identity(n) for n in names],
            segment_size=0.3,
            norm="none",
        )
    )
    assert response["success"], response
    assert response["data"]["n_segments"] == len(series)
    gti = np.array(response["data"]["parameters"]["analysis_gti"], np.longdouble)
    assert gti[0, 1] <= gti[1, 0]
    for i, row in enumerate(response["data"]["inputs"]):
        np.testing.assert_array_equal(
            np.array(row["analysis_gti"], np.longdouble)[0], gti[i]
        )
    expected = np.mean(np.abs(np.fft.rfft(series, axis=1)[:, 1:]) ** 2, axis=0)
    np.testing.assert_allclose(response["data"]["power"], expected)
