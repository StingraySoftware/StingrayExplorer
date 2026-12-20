import json

import numpy as np
import pytest

from services.spectrum_service import SpectrumService, _finite_list
from tests.mission_rxte import observed_window


def test_cross_spectrum_is_strict_json_serializable(m82_pair):
    svc = SpectrumService(m82_pair)
    result = svc.create_cross_spectrum("ev1", "ev2", dt=0.0625)
    assert result["success"], result
    json.dumps(result, allow_nan=False)  # complex or NaN values raise here
    data = result["data"]
    assert all(isinstance(p, float) for p in data["power"][:10])
    assert data["power_phase"] is not None
    assert len(data["power_phase"]) == len(data["power"])


def test_averaged_cross_spectrum_is_strict_json_serializable(m82_pair):
    svc = SpectrumService(m82_pair)
    result = svc.create_averaged_cross_spectrum(
        "ev1", "ev2", dt=0.0625, segment_size=8.0
    )
    assert result["success"], result
    json.dumps(result, allow_nan=False)
    assert result["data"]["power_phase"] is not None
    assert result["data"]["n_segments"] == 8  # 64 s fixture / 8 s segments


def test_power_spectrum_has_null_phase(m82_pair):
    svc = SpectrumService(m82_pair)
    result = svc.create_power_spectrum("ev1", dt=0.0625)
    assert result["success"], result
    json.dumps(result, allow_nan=False)
    assert result["data"]["power_phase"] is None


def test_rebin_of_stored_cross_spectrum_serializes(m82_pair):
    svc = SpectrumService(m82_pair)
    created = svc.create_cross_spectrum("ev1", "ev2", dt=0.0625, output_name="cs1")
    assert created["success"], created
    rebinned = svc.rebin_spectrum("cs1", rebin_factor=0.1, log=True)
    assert rebinned["success"], rebinned
    json.dumps(rebinned, allow_nan=False)


def test_finite_list_maps_nonfinite_to_none(m82_pair):
    # A log hardness ratio is undefined for empty bands. Preserve finite
    # values and map all three non-finite cases to JSON null.
    soft, hard = [
        m82_pair.get_event_data(key).to_lc(dt=1 / 16).counts for key in ("ev1", "ev2")
    ]
    with np.errstate(divide="ignore", invalid="ignore"):
        ratios = np.log(hard / soft)
    assert (
        np.isnan(ratios).any()
        and np.isposinf(ratios).any()
        and np.isneginf(ratios).any()
    )
    assert _finite_list(ratios) == [
        float(value) if x and y else None
        for x, y, value in zip(soft, hard, ratios, strict=True)
    ]


def test_cross_spectrum_power_is_magnitude(m82_pair):
    svc = SpectrumService(m82_pair)
    result = svc.create_cross_spectrum("ev1", "ev2", dt=0.0625, output_name="cs_mag")
    assert result["success"], result
    cs = m82_pair.get_spectrum_data("cs_mag")
    a, b = [m82_pair.get_event_data(key) for key in ("ev1", "ev2")]
    edges = np.arange(1025) / 16
    x, y = [np.fft.rfft(np.diff(np.searchsorted(e.time, edges)))[1:-1] for e in (a, b)]
    independent = 2 * x.conj() * y / np.sqrt(len(a.time) * len(b.time))
    np.testing.assert_array_equal(cs.freq, np.arange(1, 512) / 64)
    np.testing.assert_allclose(cs.power, independent, rtol=1e-12, atol=1e-12)
    expected_mag = np.abs(np.asarray(cs.power))
    expected_phase = np.angle(np.asarray(cs.power))
    assert np.allclose(result["data"]["power"], expected_mag)
    assert np.allclose(result["data"]["power_phase"], expected_phase)


def test_linear_rebin_scales_df_by_factor(m82_pair):
    svc = SpectrumService(m82_pair)
    created = svc.create_power_spectrum("ev1", dt=0.0625, output_name="ps_lin")
    assert created["success"], created
    base_df = created["data"]["df"]
    result = svc.rebin_spectrum("ps_lin", rebin_factor=2.0, log=False)
    assert result["success"], result
    freq = result["data"]["freq"]
    new_df = freq[1] - freq[0]
    assert new_df == pytest.approx(2.0 * base_df, rel=1e-6)
    assert result["data"]["norm"] == created["data"]["norm"]


def test_dynamical_power_spectrum_serializes(m82_pair):
    svc = SpectrumService(m82_pair)
    result = svc.create_dynamical_power_spectrum("ev1", dt=0.0625, segment_size=8.0)
    assert result["success"], result
    json.dumps(result, allow_nan=False)


def test_averaged_power_spectrum_serializes_with_n_segments(m82_pair):
    svc = SpectrumService(m82_pair)
    result = svc.create_averaged_power_spectrum("ev1", dt=0.0625, segment_size=8.0)
    assert result["success"], result
    json.dumps(result, allow_nan=False)
    assert result["data"]["n_segments"] == 8


def test_tiny_segment_size_rejected_with_readable_message(m82_pair):
    svc = SpectrumService(m82_pair)
    result = svc.create_averaged_power_spectrum("ev1", dt=0.0625, segment_size=0.125)
    assert not result["success"]
    assert "3x dt" in result["message"]


def test_disjoint_event_lists_rejected_readably(m82_pair):
    m82_pair.add_event_data("ev_far", observed_window(((65, 90),)))
    svc = SpectrumService(m82_pair)
    result = svc.create_cross_spectrum("ev1", "ev_far", dt=0.0625)
    assert not result["success"]
    assert "no overlapping time range" in result["message"]


@pytest.mark.parametrize("requested,bins", [(16, 16), (16.8, 16), (17.6, 17)])
def test_dynamical_times_match_the_actual_nonempty_fft_windows(requested, bins):
    from services.analysis_jobs import _preview
    from services.state_manager import StateManager

    dt = 1 / 256
    origin = 27 * dt
    requested *= dt
    events = observed_window(((origin, origin + 128 * dt),))
    counts = np.diff(np.searchsorted(events.time, origin + np.arange(129) * dt))
    # Keep photons in the gap. The next GTI starts with a one-photon
    # segment, following an empty segment in the first GTI.
    events.gti = origin + np.array([[0, 48], [64, 128]]) * dt
    assert counts[48:64].sum() and counts[bins : 2 * bins].sum() == 0
    assert counts[64 : 64 + bins].sum() == 1
    requested_dt = dt - 0.45 * events.dt
    state = StateManager()
    state.add_event_data("ticks", events)
    response = SpectrumService(state).create_dynamical_power_spectrum(
        "ticks", requested_dt, requested, output_name="dynamic"
    )
    assert response["success"], response
    result = response["data"]
    # A public analysis request/parameter is a binary64 scalar, even
    # when its independently selected native photon clock is wider.
    assert result["parameters"]["requested_dt"] == float(requested_dt)
    assert result["dt"] == dt
    assert result["requested_segment_size"] == requested
    assert result["segment_size"] == bins * dt
    assert any("empty" in warning for warning in result["warnings"])
    starts = [
        i
        for a, b in ((0, 48), (64, 128))
        for i in range(a, b - bins + 1, bins)
        if counts[i : i + bins].sum()
    ]
    blocks = np.array([counts[i : i + bins] for i in starts])
    expected = (
        2
        * abs(np.fft.fft(blocks, axis=1)[:, 1 : (bins + 1) // 2]) ** 2
        / blocks.sum(axis=1).mean()
    )
    stored = state.get_spectrum_data("dynamic")
    # Independently build the native FFT centers before the public binary64
    # projection. For odd lengths the two arithmetic precisions can differ.
    native = stored.freq.dtype.type
    frequency = np.arange(1, (bins + 1) // 2) * (native(1) / (native(bins) * native(dt)))
    np.testing.assert_array_equal(stored.freq, frequency)
    for product in (result, _preview(events, requested_dt, requested, "leahy")):
        np.testing.assert_array_equal(product["freq"], np.asarray(frequency, dtype=float))
        np.testing.assert_array_equal(
            product["time"], origin + (np.array(starts) + bins / 2) * dt
        )
        np.testing.assert_allclose(
            product["dyn_ps"], expected.T, rtol=1e-12, atol=1e-12
        )
    np.testing.assert_array_equal(
        state.get_spectrum_data("dynamic").time, result["time"]
    )
