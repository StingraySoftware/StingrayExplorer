"""Tests for the var-energy spectrum service and routes on measured RXTE photons.

The legacy modulated_event_list helper still serves external test modules.
"""

import json

import numpy as np
import pytest
from stingray import EventList

from services.varenergy_service import VarEnergyService
from tests.mission_rxte import observed_window
from tests.backend_auth import (
    TEST_BACKEND_AUTH_HEADERS,
    TEST_BACKEND_SESSION_SECRET,
)

ESPEC = dict(energy_min=0.5, energy_max=10.0, n_bands=5)
FREQ = dict(freq_min=0.1, freq_max=1.0)


def modulated_event_list(
    seed: int = 17,
    n_events: int = 120000,
    length: float = 64.0,
    mod_freq: float = 0.5,
    amplitude: float = 0.6,
) -> EventList:
    """Event list with a shared sinusoidal rate modulation across all energies."""
    rng = np.random.default_rng(seed)
    kept = []
    total = 0
    while total < n_events:
        candidates = rng.uniform(0.0, length, n_events)
        accept = rng.uniform(0.0, 1.0, n_events) < (
            1 + amplitude * np.sin(2 * np.pi * mod_freq * candidates)
        ) / (1 + amplitude)
        kept.append(candidates[accept])
        total += int(accept.sum())
    times = np.sort(np.concatenate(kept)[:n_events])
    energy = rng.uniform(0.5, 10.0, n_events)
    return EventList(time=times, energy=energy, gti=[[0.0, length]])


def sparse_event_list() -> EventList:
    """Measured M82 window with low counts and negative reference excess."""
    from tests.mission_rxte import observed_window

    events = observed_window(pi=(0, 15))
    assert len(events.time) == 299
    return events


# All energy service checks below use actual photon selections from M82.


M82_BANDS = dict(energy_min=0.5, energy_max=80, n_bands=5)


@pytest.fixture()
def measured_state(state_manager):
    state_manager.add_event_data("m82", observed_window())
    return state_manager


def measured_products(state, duration=8):
    """Five actual bands, independent GTI counts and FFTs with a full reference."""
    events = state.get_event_data("m82")
    edges = np.arange(1025) / 16
    size = 16 * duration
    freq = np.fft.rfftfreq(size, 1 / 16)
    use = (freq >= 0.1) & (freq < 1)
    bandwidth = use.sum() / duration

    def transform(times):
        counts = np.diff(np.searchsorted(times, edges)).reshape(-1, size)
        assert np.all(counts.sum(axis=1) > 1)
        f = np.fft.rfft(counts)[:, use]
        return f, 2 * np.mean(abs(f)**2) / duration

    ref, reference = transform(events.time)
    ref_excess = reference - 2 * len(events.time) / 64
    assert ref_excess > 0
    values = []
    bands = np.linspace(0.5, 80, 6)
    for lo, hi in zip(bands[:-1], bands[1:], strict=True):
        times = events.time[(events.energy >= lo) & (events.energy < hi)]
        rate = len(times) / 64
        fft, power = transform(times)
        rms = np.sqrt(abs(power - 2 * rate) * bandwidth)
        cross = (fft.conj() * ref).mean(axis=0)
        lag = np.angle(cross.mean()) / (2 * np.pi * np.average(freq[use], weights=abs(cross)))
        covariance = abs(2 * cross.mean() / duration - 2 * rate) * np.sqrt(bandwidth / ref_excess)
        values.append([len(times), rate, rms, rms / rate, lag, covariance])
    return dict(zip(("counts", "rate", "absolute", "rms", "lag", "covariance"),
                    np.asarray(values).T, strict=True))


def finite_values(values):
    return np.asarray([v for v in values if v is not None], dtype=float)


# --------------------------------------------------------------------------
# rms-spectrum
# --------------------------------------------------------------------------


def test_rms_spectrum_returns_finite_spectrum_and_serializes(measured_state):
    svc = VarEnergyService(measured_state)
    result = svc.rms_spectrum(
        "m82", bin_time=0.0625, segment_size=8.0, norm="frac", **FREQ, **M82_BANDS
    )
    assert result["success"], result
    json.dumps(result, allow_nan=False)
    data = result["data"]
    assert len(data["energy"]) == 5
    assert len(data["spectrum"]) == 5
    assert len(data["spectrum_error"]) == 5
    assert all(v is not None for v in data["spectrum"])
    expected = measured_products(measured_state)
    np.testing.assert_allclose(data["spectrum"], expected["rms"], rtol=2e-12)
    assert data["freq_range"] == [0.1, 1.0]
    assert data["norm"] == "frac"
    assert data["n_segments_hint"] == 8  # 64 s of GTI / 8 s segments
    assert data["warnings"] == [] or isinstance(data["warnings"], list)


def test_rms_spectrum_abs_norm_differs_from_frac(measured_state):
    svc = VarEnergyService(measured_state)
    frac = svc.rms_spectrum(
        "m82", bin_time=0.0625, segment_size=8.0, norm="frac", **FREQ, **M82_BANDS
    )
    absolute = svc.rms_spectrum(
        "m82", bin_time=0.0625, segment_size=8.0, norm="abs", **FREQ, **M82_BANDS
    )
    assert absolute["success"], absolute
    expected = measured_products(measured_state)
    np.testing.assert_allclose(absolute["data"]["spectrum"], expected["absolute"], rtol=2e-12)
    np.testing.assert_allclose(
        np.asarray(frac["data"]["spectrum"]) * expected["rate"],
        absolute["data"]["spectrum"], rtol=2e-13,
    )
    assert absolute["data"]["norm"] == "abs"


def test_rms_spectrum_rejects_unknown_norm(measured_state):
    svc = VarEnergyService(measured_state)
    result = svc.rms_spectrum(
        "m82", bin_time=0.0625, segment_size=8.0, norm="leahy", **FREQ, **M82_BANDS
    )
    assert not result["success"]
    assert "norm" in result["message"]


def test_rms_spectrum_missing_event_list(state_manager):
    svc = VarEnergyService(state_manager)
    result = svc.rms_spectrum(
        "nope", bin_time=0.0625, segment_size=8.0, **FREQ, **M82_BANDS
    )
    assert not result["success"]
    assert "not found" in result["message"]


def test_rms_spectrum_rejects_tiny_segment_size(measured_state):
    svc = VarEnergyService(measured_state)
    result = svc.rms_spectrum(
        "m82", bin_time=0.0625, segment_size=0.125, **FREQ, **M82_BANDS
    )
    assert not result["success"]
    assert "3x dt" in result["message"]


def test_rms_spectrum_rejects_segment_longer_than_gti(measured_state):
    svc = VarEnergyService(measured_state)
    result = svc.rms_spectrum(
        "m82", bin_time=0.0625, segment_size=200.0, **FREQ, **M82_BANDS
    )
    assert not result["success"]
    assert "good-time interval" in result["message"]
    assert "64" in result["message"]


def test_rms_spectrum_rejects_freq_max_above_nyquist(measured_state):
    svc = VarEnergyService(measured_state)
    result = svc.rms_spectrum(
        "m82",
        bin_time=0.0625,
        segment_size=8.0,
        freq_min=0.1,
        freq_max=20.0,
        **M82_BANDS,
    )
    assert not result["success"]
    assert "Nyquist" in result["message"]


def test_rms_spectrum_rejects_inverted_freq_range(measured_state):
    svc = VarEnergyService(measured_state)
    result = svc.rms_spectrum(
        "m82", bin_time=0.0625, segment_size=8.0, freq_min=1.0, freq_max=0.1, **M82_BANDS
    )
    assert not result["success"]
    assert "freq_min" in result["message"]


def test_rms_spectrum_rejects_bad_energy_range(measured_state):
    svc = VarEnergyService(measured_state)
    result = svc.rms_spectrum(
        "m82",
        bin_time=0.0625,
        segment_size=8.0,
        energy_min=10.0,
        energy_max=0.5,
        n_bands=5,
        **FREQ,
    )
    assert not result["success"]
    assert "energy_min" in result["message"]


def test_rms_spectrum_rejects_single_band(measured_state):
    svc = VarEnergyService(measured_state)
    result = svc.rms_spectrum(
        "m82",
        bin_time=0.0625,
        segment_size=8.0,
        energy_min=0.5,
        energy_max=10.0,
        n_bands=1,
        **FREQ,
    )
    assert not result["success"]
    assert "n_bands" in result["message"]


def test_log_bands_rejected_for_zero_energy_min(measured_state):
    svc = VarEnergyService(measured_state)
    result = svc.rms_spectrum(
        "m82",
        bin_time=0.0625,
        segment_size=8.0,
        energy_min=0.0,
        energy_max=10.0,
        n_bands=5,
        log_bands=True,
        **FREQ,
    )
    assert not result["success"]
    assert "log" in result["message"]


def test_log_bands_produce_log_spaced_energies(measured_state):
    svc = VarEnergyService(measured_state)
    result = svc.rms_spectrum(
        "m82",
        bin_time=0.0625,
        segment_size=8.0,
        log_bands=True,
        **FREQ,
        **M82_BANDS,
    )
    assert result["success"], result
    energies = np.asarray(result["data"]["energy"], dtype=float)
    # Log-spaced edges give increasing bin widths -> increasing centre spacing.
    spacing = np.diff(energies)
    assert np.all(np.diff(spacing) > 0)


def test_event_list_without_energy_is_rejected(state_manager):
    events = observed_window()
    events.energy = None
    state_manager.add_event_data("ev_noe", events)
    svc = VarEnergyService(state_manager)
    result = svc.rms_spectrum(
        "ev_noe", bin_time=0.0625, segment_size=8.0, **FREQ, **M82_BANDS
    )
    assert not result["success"]
    assert "energy" in result["message"]


def test_low_count_data_yields_nulls_and_warnings(state_manager):
    state_manager.add_event_data("ev_few", sparse_event_list())
    svc = VarEnergyService(state_manager)
    result = svc.rms_spectrum(
        "ev_few", bin_time=0.0625, segment_size=8.0, **FREQ, **ESPEC
    )
    assert result["success"], result
    json.dumps(result, allow_nan=False)
    data = result["data"]
    assert any(v is None for v in data["spectrum"])
    assert data["warnings"], "stingray's low-count advisory must reach the payload"
    assert any("Low count rate" in w for w in data["warnings"])


# --------------------------------------------------------------------------
# lag-spectrum
# --------------------------------------------------------------------------


def test_lag_spectrum_returns_seconds_and_serializes(measured_state):
    svc = VarEnergyService(measured_state)
    result = svc.lag_spectrum(
        "m82", bin_time=0.0625, segment_size=8.0, **FREQ, **M82_BANDS
    )
    assert result["success"], result
    json.dumps(result, allow_nan=False)
    data = result["data"]
    assert len(data["energy"]) == 5
    assert all(v is not None for v in data["spectrum"])
    np.testing.assert_allclose(
        data["spectrum"], measured_products(measured_state)["lag"], rtol=2e-12, atol=2e-14,
    )
    assert data["ref_band"] is None
    assert data["freq_range"] == [0.1, 1.0]
    assert data["n_segments_hint"] == 8


def test_lag_spectrum_with_reference_band(measured_state):
    svc = VarEnergyService(measured_state)
    result = svc.lag_spectrum(
        "m82",
        bin_time=0.0625,
        segment_size=8.0,
        ref_min=8.0,
        ref_max=10.0,
        **FREQ,
        **M82_BANDS,
    )
    assert result["success"], result
    assert result["data"]["ref_band"] == [8.0, 10.0]
    full = svc.lag_spectrum(
        "m82", bin_time=0.0625, segment_size=8.0, **FREQ, **M82_BANDS
    )
    assert result["data"]["spectrum"] != full["data"]["spectrum"]
    # A narrow reference band makes stingray's error formula take the sqrt of a
    # negative number; the bare numpy text must not reach the UI unexplained.
    for warning in result["data"]["warnings"]:
        assert not warning.startswith("invalid value encountered"), warning


def test_bare_numpy_warnings_are_wrapped_in_an_explanation(state_manager):
    import warnings
    from stingray.varenergyspectrum import ExcessVarianceSpectrum
    from services.varenergy_service import _humanize_warnings

    events = sparse_event_list()
    state_manager.add_event_data("sparse", events)
    with warnings.catch_warnings(record=True) as captured:
        warnings.simplefilter("always")
        ExcessVarianceSpectrum(
            events, [0.0, 8.0], (0.5, 10.0, 5, "lin"), bin_time=1 / 16,
        )
    invalid = [str(w.message) for w in captured if "invalid value encountered in sqrt" in str(w.message)]
    assert len(invalid) >= 2
    result = VarEnergyService(state_manager).rms_spectrum(
        "sparse", bin_time=1 / 16, segment_size=8, **FREQ, **ESPEC
    )
    assert result["success"], result
    low = next(w for w in result["data"]["warnings"] if w.startswith("Low count rate"))
    readable = _humanize_warnings([*invalid, low])
    assert len(readable) == 2, "duplicates must collapse"
    assert readable[0].startswith("undefined maths")
    assert "invalid value encountered in sqrt" in readable[0]
    assert readable[1].startswith("Low count rate")


@pytest.mark.parametrize("ref_min,ref_max", [(8.0, None), (None, 10.0)])
def test_lag_spectrum_rejects_half_a_reference_band(measured_state, ref_min, ref_max):
    svc = VarEnergyService(measured_state)
    result = svc.lag_spectrum(
        "m82",
        bin_time=0.0625,
        segment_size=8.0,
        ref_min=ref_min,
        ref_max=ref_max,
        **FREQ,
        **M82_BANDS,
    )
    assert not result["success"]
    assert "ref_min" in result["message"] and "ref_max" in result["message"]


def test_lag_spectrum_rejects_inverted_reference_band(measured_state):
    svc = VarEnergyService(measured_state)
    result = svc.lag_spectrum(
        "m82",
        bin_time=0.0625,
        segment_size=8.0,
        ref_min=10.0,
        ref_max=8.0,
        **FREQ,
        **M82_BANDS,
    )
    assert not result["success"]
    assert "ref_min" in result["message"]


# --------------------------------------------------------------------------
# excess-variance
# --------------------------------------------------------------------------


# These actual windows and bands were selected to exercise five positive
# estimates with and without a gap. This is a numerical regression case,
# not a detection of intrinsic source variability.
VARIANCE_BANDS = dict(bin_time=2.0, energy_min=3.5, energy_max=63.5, n_bands=5)


@pytest.fixture
def variance_state(state_manager):
    state_manager.add_event_data("whole", observed_window(((24.5, 40.5),)))
    state_manager.add_event_data("gap", observed_window(((24.5, 26.5), (28.5, 40.5))))
    return state_manager


def check_positive_variance(events, result):
    from scipy.special import gammaincinv, ndtr
    from stingray import Lightcurve
    from stingray.utils import excess_variance

    assert result["success"], result
    json.dumps(result, allow_nan=False)
    data = result["data"]
    bands = np.linspace(3.5, 63.5, 6)
    np.testing.assert_array_equal(data["energy"], bands[:-1] + 6)
    for i, (low, high) in enumerate(zip(bands[:-1], bands[1:], strict=True)):
        times = events.time[(events.energy >= low) & (events.energy < high)]
        starts = np.concatenate([np.arange(lo, hi, 2) for lo, hi in events.gti])
        counts = np.searchsorted(times, starts + 2) - np.searchsorted(times, starts)
        assert counts.sum() == len(times)
        curve = Lightcurve(starts + 1, counts, dt=2.0, gti=events.gti)
        direct = excess_variance(curve, data["normalization"])

        upper = gammaincinv(counts + 1, ndtr(1.0))
        lower = np.zeros_like(upper)
        lower[counts > 0] = gammaincinv(counts[counts > 0], ndtr(-1.0))
        noise = np.mean(((upper - lower) / 2)**2)
        variance = np.mean((counts - counts.mean())**2) - noise
        assert variance > 0
        error = np.sqrt((2 * noise**2 + 4 * noise * variance) / len(counts))
        if data["normalization"] == "fvar":
            error /= 2 * counts.mean() * np.sqrt(variance)
            variance = np.sqrt(variance) / counts.mean()
        measured = [data["spectrum"][i], data["spectrum_error"][i]]
        np.testing.assert_allclose(measured, direct, rtol=2e-13, atol=2e-14)
        np.testing.assert_allclose(measured, [variance, error], rtol=2e-12, atol=2e-14)


def test_excess_variance_workaround_returns_finite_values(variance_state):
    from stingray.varenergyspectrum import ExcessVarianceSpectrum

    events = variance_state.get_event_data("whole")
    raw = ExcessVarianceSpectrum(
        events=events, freq_interval=[0, 0.25], energy_spec=(3.5, 63.5, 5, "lin"), bin_time=2,
    )
    assert np.all(np.isnan(raw.spectrum)), "Recheck the upstream constructor workaround"
    svc = VarEnergyService(variance_state)
    result = svc.excess_variance_spectrum("whole", **VARIANCE_BANDS)
    check_positive_variance(events, result)
    assert result["data"]["normalization"] == "fvar"


def test_excess_variance_normalization_none_is_unnormalized(variance_state):
    svc = VarEnergyService(variance_state)
    result = svc.excess_variance_spectrum("whole", normalization="none", **VARIANCE_BANDS)
    check_positive_variance(variance_state.get_event_data("whole"), result)
    assert result["data"]["normalization"] == "none"


def test_excess_variance_rejects_unknown_normalization(variance_state):
    result = VarEnergyService(variance_state).excess_variance_spectrum(
        "whole", normalization="norm_xs", **VARIANCE_BANDS
    )
    assert not result["success"]
    assert "normalization" in result["message"]


def test_excess_variance_is_not_invented_by_inter_gti_gaps(state_manager):
    # Two real M82 intervals 72 seconds apart. All four noise-subtracted
    # variances are negative. Treating the gap as measured zeros instead
    # produces apparent F_var above 1.5 in every band.
    from scipy.special import gammaincinv, ndtr
    from stingray.varenergyspectrum import ExcessVarianceSpectrum
    from tests.mission_rxte import observed_window

    events = observed_window(((0, 8), (80, 88)))
    state_manager.add_event_data("ev_gappy", events)
    raw, _ = ExcessVarianceSpectrum(
        events=events, freq_interval=[0.0, 0.5], energy_spec=(0.5, 40.0, 4, "lin"),
        bin_time=1.0,
    )._spectrum_function()
    assert np.all(raw > 1.5), (
        "upstream stopped counting gap bins as data; revisit the workaround", raw,
    )

    svc = VarEnergyService(state_manager)
    params = dict(bin_time=1.0, energy_min=0.5, energy_max=40.0, n_bands=4)
    result = svc.excess_variance_spectrum("ev_gappy", **params)
    signed = svc.excess_variance_spectrum("ev_gappy", normalization="none", **params)
    assert result["success"] and signed["success"], (result, signed)
    json.dumps([result, signed], allow_nan=False)
    assert result["data"]["spectrum"] == result["data"]["spectrum_error"] == [None] * 4
    bands = np.linspace(0.5, 40, 5)
    for i, (low, high) in enumerate(zip(bands[:-1], bands[1:], strict=True)):
        times = events.time[(events.energy >= low) & (events.energy < high)]
        counts = np.diff(np.searchsorted(times, np.arange(89)))
        assert counts[8:80].sum() == 0
        kept = np.r_[counts[:8], counts[80:]]
        upper = gammaincinv(kept + 1, ndtr(1.0))
        lower = np.zeros_like(upper)
        lower[kept > 0] = gammaincinv(kept[kept > 0], ndtr(-1.0))
        expected = np.var(kept) - np.mean(((upper - lower) / 2)**2)
        assert expected < 0
        assert signed["data"]["spectrum"][i] == pytest.approx(expected, rel=2e-12, abs=2e-14)


def test_excess_variance_still_measures_real_variability_across_gtis(variance_state):
    svc = VarEnergyService(variance_state)
    whole = svc.excess_variance_spectrum("whole", **VARIANCE_BANDS)
    gappy = svc.excess_variance_spectrum("gap", **VARIANCE_BANDS)
    check_positive_variance(variance_state.get_event_data("whole"), whole)
    check_positive_variance(variance_state.get_event_data("gap"), gappy)
    whole_fvar = finite_values(whole["data"]["spectrum"])
    gappy_fvar = finite_values(gappy["data"]["spectrum"])
    assert len(gappy_fvar) == len(whole_fvar) == 5
    assert np.all(np.abs(gappy_fvar - whole_fvar) < 0.1)


def test_excess_variance_builds_each_light_curve_once(state_manager):
    # Observe the real constructor. No replacement method or patched return.
    import sys
    from stingray import Lightcurve
    from tests.mission_rxte import observed_window

    events = observed_window()
    state_manager.add_event_data("obs", events)
    built = []

    def observe(frame, event, result):
        if event == "return" and frame.f_code is Lightcurve.make_lightcurve.__code__:
            built.append(result)

    previous = sys.getprofile()
    try:
        sys.setprofile(observe)
        result = VarEnergyService(state_manager).excess_variance_spectrum(
            "obs", bin_time=0.0625, energy_min=0.5, energy_max=80.0, n_bands=3
        )
    finally:
        sys.setprofile(previous)
    assert result["success"], result
    assert len(built) == 3, "one light curve per energy band, not two"
    bands = np.linspace(0.5, 80, 4)
    for lc, low, high in zip(built, bands[:-1], bands[1:], strict=True):
        times = events.time[(events.energy >= low) & (events.energy < high)]
        np.testing.assert_array_equal(lc.counts, np.diff(np.searchsorted(times, np.arange(1025) / 16)))


def test_nan_advice_on_the_excess_variance_page_names_only_its_own_controls(
    state_manager,
):
    # ExcessVarianceSpectrum has no reference band and the endpoint exposes no
    # segment_size, so the shared advisory sent users hunting for controls that
    # do not exist on that page.
    state_manager.add_event_data("ev_few", sparse_event_list())
    svc = VarEnergyService(state_manager)
    result = svc.excess_variance_spectrum("ev_few", bin_time=0.0625, **ESPEC)
    assert result["success"], result
    assert all(v is None for v in result["data"]["spectrum"])
    advice = [w for w in result["data"]["warnings"] if "could not be computed" in w]
    assert advice, result["data"]["warnings"]
    assert "segment_size" not in advice[0]
    assert "reference band" not in advice[0]
    assert "bin_time" in advice[0] and "energy bands" in advice[0]

    # The segmented spectra do have both controls, and keep naming them.
    covariance = svc.avg_covariance_spectrum(
        "ev_few", bin_time=0.0625, segment_size=8.0, **FREQ, **ESPEC
    )
    segmented_advice = [
        w for w in covariance["data"]["warnings"] if "could not be computed" in w
    ]
    assert segmented_advice, covariance["data"]["warnings"]
    assert "segment_size" in segmented_advice[0]
    assert "reference band" in segmented_advice[0]


# --------------------------------------------------------------------------
# variable-energy-spectrum
# --------------------------------------------------------------------------


def test_variable_energy_spectrum_returns_three_panels(measured_state):
    svc = VarEnergyService(measured_state)
    result = svc.variable_energy_spectrum(
        "m82", bin_time=0.0625, segment_size=8.0, **FREQ, **M82_BANDS
    )
    assert result["success"], result
    json.dumps(result, allow_nan=False)
    data = result["data"]
    assert len(data["energy"]) == 5
    for key in ("counts", "rms", "lag"):
        assert set(data[key]) == {"spectrum", "error"}
        assert len(data[key]["spectrum"]) == 5
        assert len(data[key]["error"]) == 5
    expected = measured_products(measured_state)
    for key in ("counts", "rms", "lag"):
        np.testing.assert_allclose(data[key]["spectrum"], expected[key], rtol=2e-12, atol=2e-14)
    assert data["freq_range"] == [0.1, 1.0]
    assert data["ref_band"] is None
    assert data["n_segments_hint"] == 8


def test_variable_energy_spectrum_honours_reference_band(measured_state):
    svc = VarEnergyService(measured_state)
    result = svc.variable_energy_spectrum(
        "m82",
        bin_time=0.0625,
        segment_size=8.0,
        ref_min=8.0,
        ref_max=10.0,
        **FREQ,
        **M82_BANDS,
    )
    assert result["success"], result
    assert result["data"]["ref_band"] == [8.0, 10.0]


def test_variable_energy_spectrum_rejects_half_a_reference_band(measured_state):
    svc = VarEnergyService(measured_state)
    result = svc.variable_energy_spectrum(
        "m82", bin_time=0.0625, segment_size=8.0, ref_min=8.0, **FREQ, **M82_BANDS
    )
    assert not result["success"]
    assert "ref_min" in result["message"]


# --------------------------------------------------------------------------
# covariance-spectrum / avg-covariance-spectrum
# --------------------------------------------------------------------------


def test_covariance_spectrum_uses_the_whole_gti_as_one_segment(measured_state):
    svc = VarEnergyService(measured_state)
    result = svc.covariance_spectrum("m82", bin_time=0.0625, **FREQ, **M82_BANDS)
    assert result["success"], result
    json.dumps(result, allow_nan=False)
    data = result["data"]
    assert data["segment_size"] == 64.0
    assert data["n_segments_hint"] == 1
    assert data["norm"] == "abs"
    assert data["ref_band"] is None
    assert all(v is not None for v in data["spectrum"])
    assert np.all(finite_values(data["spectrum"]) > 0)


def test_covariance_spectrum_frac_norm(measured_state):
    svc = VarEnergyService(measured_state)
    result = svc.covariance_spectrum(
        "m82", bin_time=0.0625, norm="frac", **FREQ, **M82_BANDS
    )
    assert result["success"], result
    assert result["data"]["norm"] == "frac"
    products = measured_products(measured_state, duration=64)
    np.testing.assert_allclose(
        result["data"]["spectrum"], products["covariance"] / products["rate"], rtol=2e-12,
    )


def test_avg_covariance_spectrum_averages_segments(measured_state):
    svc = VarEnergyService(measured_state)
    result = svc.avg_covariance_spectrum(
        "m82", bin_time=0.0625, segment_size=8.0, **FREQ, **M82_BANDS
    )
    assert result["success"], result
    json.dumps(result, allow_nan=False)
    data = result["data"]
    assert data["segment_size"] == 8.0
    assert data["n_segments_hint"] == 8
    assert all(v is not None for v in data["spectrum"])
    assert np.all(finite_values(data["spectrum"]) > 0)
    # The two FFT grids need not have the same integrated covariance.
    single = svc.covariance_spectrum("m82", bin_time=0.0625, **FREQ, **M82_BANDS)
    assert single["success"], single
    for duration, values in ((8, data), (64, single["data"])):
        np.testing.assert_allclose(
            values["spectrum"], measured_products(measured_state, duration)["covariance"],
            rtol=2e-12, atol=2e-14,
        )


def test_avg_covariance_spectrum_rejects_segment_longer_than_gti(measured_state):
    svc = VarEnergyService(measured_state)
    result = svc.avg_covariance_spectrum(
        "m82", bin_time=0.0625, segment_size=100.0, **FREQ, **M82_BANDS
    )
    assert not result["success"]
    assert "good-time interval" in result["message"]


def test_avg_covariance_spectrum_with_reference_band(measured_state):
    svc = VarEnergyService(measured_state)
    result = svc.avg_covariance_spectrum(
        "m82",
        bin_time=0.0625,
        segment_size=8.0,
        ref_min=8.0,
        ref_max=10.0,
        **FREQ,
        **M82_BANDS,
    )
    assert result["success"], result
    assert result["data"]["ref_band"] == [8.0, 10.0]


def test_covariance_spectrum_reports_the_gtis_it_dropped(state_manager):
    # segment_size is derived as the longest GTI, and stingray's
    # time_intervals_from_gtis skips every shorter one outright, so "1 segment
    # (full GTI)" is only true for a single-GTI observation. The payload has to
    # say how much exposure actually contributed.
    state_manager.add_event_data(
        "ev_gaps", observed_window(((0.0, 24.0), (28.0, 64.0)))
    )
    svc = VarEnergyService(state_manager)
    result = svc.covariance_spectrum("ev_gaps", bin_time=0.0625, **FREQ, **M82_BANDS)
    assert result["success"], result
    json.dumps(result, allow_nan=False)
    data = result["data"]
    assert data["segment_size"] == 36.0
    assert data["n_segments_hint"] == 1
    assert data["n_gtis_total"] == 2
    assert data["n_gtis_used"] == 1
    assert data["exposure_total"] == 60.0
    assert data["exposure_used"] == 36.0
    dropped = [w for w in data["warnings"] if "skipped entirely" in w]
    assert dropped, data["warnings"]
    assert "36s of the 60s" in dropped[0]
    assert "60%" in dropped[0]
    assert "1 of 2 good-time intervals" in result["message"]


def test_single_gti_covariance_says_nothing_about_dropped_exposure(measured_state):
    svc = VarEnergyService(measured_state)
    result = svc.covariance_spectrum("m82", bin_time=0.0625, **FREQ, **M82_BANDS)
    assert result["success"], result
    data = result["data"]
    assert data["n_gtis_total"] == data["n_gtis_used"] == 1
    assert data["exposure_used"] == data["exposure_total"] == 64.0
    assert not [w for w in data["warnings"] if "skipped entirely" in w]
    assert result["message"] == "Computed covariance spectrum in 5 energy bands"


def test_segmented_endpoints_warn_when_a_gti_is_too_short_for_the_segment(
    state_manager,
):
    state_manager.add_event_data(
        "ev_gaps", observed_window(((0.0, 6.0), (8.0, 64.0)))
    )
    svc = VarEnergyService(state_manager)
    result = svc.rms_spectrum(
        "ev_gaps", bin_time=0.0625, segment_size=8.0, **FREQ, **M82_BANDS
    )
    assert result["success"], result
    skipped = [w for w in result["data"]["warnings"] if "skips entirely" in w]
    assert skipped, result["data"]["warnings"]
    assert "1 of the 2 good-time intervals" in skipped[0]


def test_covariance_on_sparse_poisson_data_is_null_with_warnings(state_manager):
    events = sparse_event_list()
    counts = np.diff(np.searchsorted(events.time, np.arange(1025) / 16)).reshape(8, 128)
    fft = np.fft.rfft(counts)[:, 1:8]
    assert np.mean(abs(fft)**2) < counts.sum() / 8
    state_manager.add_event_data("ev_few", events)
    svc = VarEnergyService(state_manager)
    result = svc.avg_covariance_spectrum(
        "ev_few", bin_time=0.0625, segment_size=8.0, **FREQ, **ESPEC
    )
    assert result["success"], result
    json.dumps(result, allow_nan=False)
    data = result["data"]
    assert all(v is None for v in data["spectrum"])
    assert data["warnings"], "the all-NaN result must come with an explanation"
    assert any("could not be computed" in w for w in data["warnings"])


# --------------------------------------------------------------------------
# segment_size / bin_time compatibility
# --------------------------------------------------------------------------


@pytest.mark.parametrize(
    "bin_time,segment_size,expected",
    [(0.03, 8.0, 8.01), (0.07, 10.0, 10.01), (0.05, 8.03, 8.05), (0.09, 32.0, 32.04)],
)
def test_segment_size_is_snapped_to_a_whole_number_of_bins(
    measured_state, bin_time, segment_size, expected
):
    # stingray masks frequencies on rint(segment_size/bin_time) bins but sizes
    # the FFT with floor(); when they disagree sub_power[good] raised
    # "IndexError: boolean index did not match indexed array", and when they
    # happened to match in length the mask was applied to the wrong grid.
    svc = VarEnergyService(measured_state)
    result = svc.rms_spectrum(
        "m82", bin_time=bin_time, segment_size=segment_size, **FREQ, **M82_BANDS
    )
    assert result["success"], result
    assert "IndexError" not in (result["message"] or "")
    note = [w for w in result["data"]["warnings"] if "segment_size was adjusted" in w]
    assert note, result["data"]["warnings"]
    assert f"to {expected:g}s" in note[0], note


@pytest.mark.parametrize(
    "bin_time,segment_size", [(0.03, 8.0), (0.07, 10.0), (0.05, 8.03), (0.09, 32.0)]
)
def test_adjusted_segment_puts_stingrays_two_grids_on_one_bin_count(
    measured_state, bin_time, segment_size
):
    from stingray.utils import fix_segment_size_to_integer_samples

    svc = VarEnergyService(measured_state)
    adjusted, note = svc._fit_segment_to_bins(segment_size, bin_time, None)
    assert note
    _, fft_bins = fix_segment_size_to_integer_samples(adjusted, bin_time)
    assert fft_bins == int(np.rint(adjusted / bin_time))


def test_variable_energy_spectrum_survives_a_non_integer_segment_ratio(measured_state):
    svc = VarEnergyService(measured_state)
    result = svc.variable_energy_spectrum(
        "m82", bin_time=0.03, segment_size=8.0, **FREQ, **M82_BANDS
    )
    assert result["success"], result
    assert all(v is not None for v in result["data"]["rms"]["spectrum"])


def test_segment_size_that_already_fits_is_left_alone(measured_state):
    svc = VarEnergyService(measured_state)
    result = svc.rms_spectrum(
        "m82", bin_time=0.0625, segment_size=8.0, **FREQ, **M82_BANDS
    )
    assert result["success"], result
    assert not [
        w for w in result["data"]["warnings"] if "segment_size was adjusted" in w
    ]


# --------------------------------------------------------------------------
# frequency window vs frequency resolution
# --------------------------------------------------------------------------


@pytest.fixture
def m82_state(state_manager):
    from tests.mission_rxte import load_observation

    load_observation(state_manager)
    return state_manager


def test_frequency_window_with_no_fourier_bin_is_rejected(m82_state):
    # segment_size 8 s -> the lowest sampled frequency is 1/8 = 0.125 Hz, so
    # 0.001-0.05 Hz selects nothing and every band used to come back null
    # behind a bare "Mean of empty slice." warning.
    svc = VarEnergyService(m82_state)
    result = svc.rms_spectrum(
        "m82",
        bin_time=0.05,
        segment_size=8.0,
        freq_min=0.001,
        freq_max=0.05,
        **ESPEC,
    )
    assert not result["success"]
    assert "1/segment_size" in result["message"]
    assert "0.125 Hz" in result["message"]


def test_frequency_window_floor_applies_to_the_covariance_endpoints(m82_state):
    svc = VarEnergyService(m82_state)
    result = svc.avg_covariance_spectrum(
        "m82",
        bin_time=0.05,
        segment_size=8.0,
        freq_min=0.001,
        freq_max=0.05,
        **ESPEC,
    )
    assert not result["success"]
    assert "1/segment_size" in result["message"]


def test_frequency_window_wider_than_one_bin_is_accepted(m82_state):
    svc = VarEnergyService(m82_state)
    result = svc.rms_spectrum(
        "m82", bin_time=0.05, segment_size=8.0, freq_min=0.001, freq_max=0.5, **ESPEC
    )
    assert result["success"], result


# --------------------------------------------------------------------------
# reference bands with no events
# --------------------------------------------------------------------------


@pytest.mark.parametrize(
    "method", ["lag_spectrum", "variable_energy_spectrum", "avg_covariance_spectrum"]
)
def test_empty_reference_band_is_rejected_readably(measured_state, method):
    svc = VarEnergyService(measured_state)
    result = getattr(svc, method)(
        "m82",
        bin_time=0.0625,
        segment_size=8.0,
        ref_min=130.0,
        ref_max=140.0,
        **FREQ,
        **M82_BANDS,
    )
    assert not result["success"]
    assert "reference band" in result["message"]
    assert "no events" in result["message"]
    assert "NoneType" not in result["message"]


def test_empty_reference_band_is_rejected_by_covariance_spectrum(measured_state):
    svc = VarEnergyService(measured_state)
    result = svc.covariance_spectrum(
        "m82", bin_time=0.0625, ref_min=130.0, ref_max=140.0, **FREQ, **M82_BANDS
    )
    assert not result["success"]
    assert "reference band" in result["message"]
    assert "NoneType" not in result["message"]


# --------------------------------------------------------------------------
# routes
# --------------------------------------------------------------------------


def test_all_routes_are_registered():
    from routes import varenergy_routes

    paths = {route.path for route in varenergy_routes.router.routes}
    assert paths == {
        "/rms-spectrum",
        "/lag-spectrum",
        "/excess-variance",
        "/variable-energy-spectrum",
        "/covariance-spectrum",
        "/avg-covariance-spectrum",
        # Colour-colour and hardness-intensity diagrams (services/color_service).
        "/color-evolution",
    }


def test_rms_request_model_has_no_reference_band_field():
    # ref_band is silently inert for RmsSpectrum in stingray 2.2.10, so the
    # endpoint must not offer a control that does nothing.
    from routes.varenergy_routes import RmsSpectrumRequest

    fields = set(RmsSpectrumRequest.model_fields)
    assert not fields & {"ref_band", "ref_min", "ref_max"}


def test_route_bodies_offload_to_a_thread():
    import inspect

    from routes import varenergy_routes

    for route in varenergy_routes.router.routes:
        source = inspect.getsource(route.endpoint)
        assert "asyncio.to_thread" in source, route.path


@pytest.mark.asyncio
async def test_rms_spectrum_endpoint_end_to_end():
    import httpx

    from main import create_app
    from services.state_manager import StateManager
    from utils.performance_monitor import PerformanceMonitor

    app = create_app(session_secret=TEST_BACKEND_SESSION_SECRET)
    app.state.state_manager = StateManager()
    app.state.performance_monitor = PerformanceMonitor()
    app.state.state_manager.add_event_data("ev_mod", observed_window())

    transport = httpx.ASGITransport(app=app)
    async with httpx.AsyncClient(
        transport=transport,
        base_url="http://test",
        headers=TEST_BACKEND_AUTH_HEADERS,
    ) as client:
        response = await client.post(
            "/api/varenergy/rms-spectrum",
            json={
                "event_list_name": "ev_mod",
                "bin_time": 0.0625,
                "segment_size": 8.0,
                "freq_min": 0.1,
                "freq_max": 1.0,
                "energy_min": 0.5,
                "energy_max": 10.0,
                "n_bands": 5,
            },
        )
    assert response.status_code == 200
    body = response.json()
    assert body["success"], body
    assert len(body["data"]["energy"]) == 5
    assert body["data"]["norm"] == "frac"


# --------------------------------------------------------------------------
# lag errors match Stingray 2.3 on every supported release
# --------------------------------------------------------------------------


def _noise_dominated_state(state_manager):
    """The measured 8–28 keV bands straddle the noise-bias threshold."""
    from tests.mission_rxte import observed_window

    state_manager.add_event_data("noise", observed_window())
    return state_manager


NOISE_LAG = dict(
    bin_time=1 / 16,
    segment_size=16.0,
    freq_min=0.5,
    freq_max=1.0,
    energy_min=8.0,
    energy_max=28.0,
    n_bands=4,
    ref_min=0.5,
    ref_max=8.0,
)


def _measured_lags(events, *, common=False):
    """Derive lag inputs and uncertainties from 4 × 256 RXTE count bins."""
    edges = np.arange(1025) / 16
    frequencies = np.fft.rfftfreq(256, 1 / 16)[8:16]
    assert len(events.time) == 2198

    def transform(lo, hi):
        times = events.time[(events.energy >= lo) & (events.energy < hi)]
        counts = np.diff(np.searchsorted(times, edges)).reshape(4, 256)
        assert np.all(counts.sum(axis=1) > 1)
        fft = np.fft.rfft(counts)[:, 8:16]
        return fft, np.mean(abs(fft)**2), counts.sum() / 4

    ref, reference, nr = transform(0.5, 28 if common else 8)
    for lo in (8, 13, 18, 23):
        fft, subject, ns = transform(lo, lo + 5)
        cross = np.mean(fft.conj() * ref, axis=0)
        omega = 2 * np.pi * np.average(frequencies, weights=abs(cross))
        c = np.mean(cross)
        m = fft.size
        bias = (subject * nr + reference * ns - ns * nr) / m
        g2 = max(0, abs(c)**2 - bias) / (subject * reference)
        phase_error = np.sqrt((1 - g2) / (2 * g2 * m)) if g2 > 0 else np.inf
        yield (c, subject, reference, m, ns, nr), phase_error, np.angle(c) / omega, omega


def test_lag_error_of_a_noise_dominated_band_is_undefined_on_every_release(state_manager):
    from services.scientific_compatibility import _error_on_averaged_cross_spectrum_2_3
    from stingray.fourier import error_on_averaged_cross_spectrum

    events = _noise_dominated_state(state_manager).get_event_data("noise")
    for args, expected, _, _ in _measured_lags(events):
        actual = _error_on_averaged_cross_spectrum_2_3(*args)
        if np.isinf(expected):
            assert np.isinf(actual[2])
        else:
            assert actual[2] == pytest.approx(expected, rel=2e-13)
            np.testing.assert_allclose(actual, error_on_averaged_cross_spectrum(*args), rtol=1e-14)
    # A real shared reference follows the installed release in every band.
    for args, *_ in _measured_lags(events, common=True):
        np.testing.assert_allclose(
            _error_on_averaged_cross_spectrum_2_3(*args, common_ref=True),
            error_on_averaged_cross_spectrum(*args, common_ref=True),
            rtol=1e-14, equal_nan=True,
        )


def test_rebound_lag_spectrum_matches_stingray_where_it_already_agrees(state_manager):
    """Exercise the actual old or new release, including its finite errors."""
    from packaging.version import Version
    from services import scientific_compatibility
    import stingray
    from stingray.varenergyspectrum import LagSpectrum

    state = _noise_dominated_state(state_manager)
    events = state.get_event_data("noise")
    options = dict(
        freq_interval=[0.5, 1.0],
        energy_spec=(8.0, 28.0, 4, "lin"),
        ref_band=[0.5, 8.0],
        bin_time=1 / 16,
        segment_size=16.0,
    )
    direct = LagSpectrum(events, **options)
    rebound = scientific_compatibility.compatible_lag_spectrum(events, **options)
    assert type(rebound) is LagSpectrum
    assert "_spectrum_function" not in vars(rebound)
    np.testing.assert_array_equal(rebound.spectrum, direct.spectrum)
    np.testing.assert_array_equal(rebound.energy, [10.5, 15.5, 20.5, 25.5])
    if Version(stingray.__version__) >= Version("2.3.0"):
        np.testing.assert_array_equal(rebound.spectrum_error, direct.spectrum_error)
    else:
        np.testing.assert_allclose(rebound.spectrum_error[::2], direct.spectrum_error[::2], rtol=2e-13)
    for i, (_, phase_error, lag, omega) in enumerate(_measured_lags(events)):
        assert rebound.spectrum[i] == pytest.approx(lag, rel=2e-12, abs=2e-14)
        np.testing.assert_allclose(rebound.spectrum_error[i], phase_error / omega, rtol=2e-12)


def test_null_lag_errors_are_explained(state_manager):
    state = _noise_dominated_state(state_manager)
    result = VarEnergyService(state).lag_spectrum("noise", **NOISE_LAG)
    assert result["success"], result
    data = result["data"]
    assert all(v is not None for v in data["spectrum"])
    assert [i for i, error in enumerate(data["spectrum_error"]) if error is None] == [1, 3]
    note, = [w for w in data["warnings"] if "lag uncertainties are undefined" in w]
    assert "disjoint bands" in note and "overlap" not in note
