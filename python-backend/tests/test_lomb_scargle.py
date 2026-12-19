"""Independent checks for floating-mean Lomb–Scargle fits and source identity."""

from astropy.timeseries import LombScargle
import numpy as np
import pytest
from stingray import Lightcurve

from services.lomb_scargle import LombScargleService, periodogram
from services.state_manager import StateManager
from tests.mission_rxte import reference_events
from tests.test_process_jobs import _client, _wait, worker_application


@pytest.fixture
def app():
    yield from worker_application(StateManager())


def irregular():
    # Keep measured one-second bins on the original M82 clock. Omit a
    # subset of samples and apply two separate time selections.
    events = reference_events()
    curve = events.to_lc(dt=1)
    take = np.arange(len(curve.time)) % 7 != 2
    counts = curve.counts[take]
    assert counts.min() >= 20
    return Lightcurve(
        curve.time[take],
        counts,
        dt=1.0,
        err=np.sqrt(counts),
        err_dist="gauss",
        gti=events.gti[0, 0] + np.array([[0, 23], [44, 99]]),
        mjdref=events.mjdref,
        skip_checks=True,
    )


def request(curve, **params):
    return {
        "curve": curve,
        "lightcurve_name": "sample",
        "lightcurve_id": "original",
        "freq_min": 0.125,
        "freq_max": 0.375,
        "n_freq": 193,
        "weighted": False,
        **params,
    }


@pytest.mark.parametrize("weighted", [False, True])
def test_uneven_periodogram_matches_astropy_with_known_peak(weighted):
    curve = irregular()
    original = curve.counts.copy()
    keep = (curve.time + 0.5 <= curve.gti[0, 1]) | (curve.time - 0.5 >= curve.gti[1, 0])
    data = periodogram(request(curve, weighted=weighted))
    t = curve.time[keep]
    expected = LombScargle(
        (t - t[0]).astype(float),
        curve.counts[keep],
        dy=curve.counts_err[keep] if weighted else None,
        fit_mean=True,
        normalization="standard",
    ).power(np.linspace(0.125, 0.375, 193), method="chi2")
    np.testing.assert_allclose(data["power"], expected, atol=1e-12, rtol=1e-12)
    assert (
        data["peak_frequency"]
        == np.linspace(0.125, 0.375, 193)[123 if weighted else 13]
    )
    assert data["n_samples"] == keep.sum()
    assert data["excluded_bins"] == (~keep).sum()
    assert "Excluded" in data["warnings"][0]
    np.testing.assert_array_equal(curve.counts, original)


@pytest.mark.parametrize(
    "case",
    [
        "constant",
        "insufficient",
        "overlap",
        "nyquist",
        "poisson",
        "nonfinite",
        "degenerate",
        "budget",
    ],
)
def test_periodogram_invalid_samples_or_grid_are_not_published(case):
    events = reference_events()
    curve = events.to_lc(dt=0.25)
    options = dict(freq_min=0.1, freq_max=0.4, n_freq=9)
    if case == "constant":
        curve = events.to_lc(dt=1 / 256)[70:91]
        assert not curve.counts.any()
    elif case == "insufficient":
        curve = curve[:3]
    elif case == "overlap":
        curve.time[1] = events.to_lc(dt=0.125).time[1]
    elif case == "nyquist":
        options["freq_max"] = 2
    elif case == "poisson":
        options["weighted"] = True
    elif case == "nonfinite":
        # A ratio of observed bands is undefined in bins with no reference photons.
        soft, hard = [
            events.filter_energy_range(band, use_pi=True).to_lc(dt=1 / 8)
            for band in ([0, 64], [64, 256])
        ]
        with np.errstate(divide="ignore", invalid="ignore"):
            soft.counts = soft.counts / hard.counts
        assert not np.isfinite(soft.counts).all()
        curve = soft
    elif case == "degenerate":
        # Every fourth measured bin gives exactly two phases at 0.5 Hz.
        curve = Lightcurve(
            curve.time[::4],
            curve.counts[::4],
            dt=curve.dt,
            gti=curve.gti,
            mjdref=curve.mjdref,
            skip_checks=True,
        )
        options["freq_min"], options["freq_max"] = 0.5, 0.6
    elif case == "budget":
        curve = events.to_lc(dt=1 / 32)
        options["n_freq"] = 8192
    state = StateManager()
    state.add_lightcurve_data("sample", curve)
    result = LombScargleService(state).calculate("sample", output_name="bad", **options)
    assert not result["success"]
    assert not state.list_analysis_result_names()


@pytest.mark.asyncio
@pytest.mark.parametrize("change", ["replace", "counts", "gti", "errors", "unchanged"])
async def test_lightcurve_replaced_before_or_during_periodogram(app, change):
    state = app.state.state_manager
    service = LombScargleService(state)
    curve = irregular()
    state.add_lightcurve_data("sample", curve)
    identity = state.get_lightcurve_identity("sample")
    options = dict(expected_lightcurve_id=identity, output_name="result", weighted=True)
    async with await _client(app) as client:
        with state._lock:
            submitted = service.calculate(
                "sample", 0.1, 0.3, 5, **options, manager=app.state.job_manager
            )
            if change == "replace":
                state.add_lightcurve_data("sample", irregular())
            elif change == "counts":
                selected = (
                    reference_events()
                    .filter_energy_range([0, 64], use_pi=True)
                    .to_lc(dt=1)
                )
                curve.counts[:] = selected.counts[
                    np.arange(len(selected.time)) % 7 != 2
                ]
            elif change == "gti":
                curve.gti[0, 1] -= 1
            elif change == "errors":
                measured = reference_events().to_lc(dt=1)
                errors = measured.counts_err[np.arange(len(measured.time)) % 7 != 2]
                assert np.any(errors != curve.counts_err)
                curve.counts_err[:] = errors
        assert submitted["success"], submitted
        job = await _wait(client, submitted["data"]["job_id"])
    if change == "unchanged":
        assert job["status"] == "completed", job
        assert job["display_name"] == "Lomb-Scargle periodogram"
        assert state.get_analysis_result("result") is not None
        return
    assert job["status"] == "failed", job
    if change == "replace":
        assert "replaced" in job["error"]
        stale = service.calculate("sample", 0.1, 0.3, 5, **options)
        assert not stale["success"] and "no longer" in stale["message"]
    else:
        assert "changed" in job["error"]
    assert not state.list_analysis_result_names()
