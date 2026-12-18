"""Independent checks for floating-mean Lomb–Scargle fits and source identity."""

import sys

from astropy.timeseries import LombScargle
import numpy as np
import pytest
from stingray import Lightcurve

from services.lomb_scargle import LombScargleService, periodogram
from services.state_manager import StateManager


def irregular():
    offset = 580000000.0
    relative = np.arange(120) * 0.6 + 0.04 * np.sin(np.arange(120))
    t = offset + relative
    values = 12.0 + 2.0 * np.cos(2 * np.pi * 0.25 * relative) + 0.5 * np.sin(relative)
    return Lightcurve(
        t,
        values,
        dt=0.25,
        err=np.linspace(0.1, 0.8, len(t)),
        err_dist="gauss",
        gti=offset + np.array([[-0.125, 23.5], [44, 72]]),
        skip_checks=True,
    )


def request(curve, **params):
    return {
        "curve": curve,
        "lightcurve_name": "sample",
        "lightcurve_id": "original",
        "freq_min": 0.125,
        "freq_max": 0.5,
        "n_freq": 193,
        "weighted": False,
        **params,
    }


@pytest.mark.parametrize("weighted", [False, True])
def test_uneven_periodogram_matches_astropy_with_known_peak(weighted):
    curve = irregular()
    original = curve.counts.copy()
    keep = (curve.time + 0.125 <= curve.gti[0, 1]) | (
        curve.time - 0.125 >= curve.gti[1, 0]
    )
    data = periodogram(request(curve, weighted=weighted))
    t = curve.time[keep]
    expected = LombScargle(
        t - t[0],
        curve.counts[keep],
        dy=curve.counts_err[keep] if weighted else None,
        fit_mean=True,
        normalization="standard",
    ).power(np.linspace(0.125, 0.5, 193), method="chi2")
    np.testing.assert_allclose(data["power"], expected, atol=1e-12, rtol=1e-12)
    assert data["peak_frequency"] == 0.25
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
    t = np.arange(2500, dtype=float)
    values = 4 + np.sin(t)
    options = dict(freq_min=0.1, freq_max=0.4, n_freq=9)
    if case == "constant":
        values[:] = 1
    elif case == "insufficient":
        t, values = t[:3], values[:3]
    elif case == "overlap":
        t[1] = 0.125
    elif case == "nyquist":
        options["freq_max"] = 1
    elif case == "poisson":
        options["weighted"] = True
    elif case == "nonfinite":
        values[-1] = np.nan
    elif case == "degenerate":
        options["freq_min"], options["freq_max"] = 0.5, 0.6
    elif case == "budget":
        options["n_freq"] = 8192
    state = StateManager()
    state.add_lightcurve_data("sample", Lightcurve(t, values, dt=0.5, skip_checks=True))
    result = LombScargleService(state).calculate("sample", output_name="bad", **options)
    assert not result["success"]
    assert not state.list_analysis_result_names()


def test_lightcurve_replaced_before_or_during_periodogram():
    state = StateManager()
    service = LombScargleService(state)
    state.add_lightcurve_data("sample", irregular())
    identity = state.get_lightcurve_identity("sample")
    options = dict(expected_lightcurve_id=identity, output_name="result")

    def replace_before_publication(frame, event, result):
        if event == "return" and frame.f_code is periodogram.__code__:
            state.add_lightcurve_data("sample", irregular())

    previous = sys.getprofile()
    sys.setprofile(replace_before_publication)
    try:
        changed = service.calculate("sample", 0.1, 0.3, 5, **options)
    finally:
        sys.setprofile(previous)
    assert not changed["success"] and "replaced" in changed["message"]
    stale = service.calculate("sample", 0.1, 0.3, 5, **options)
    assert not stale["success"] and "no longer" in stale["message"]
    assert not state.list_analysis_result_names()
