"""FFT inputs must match the measured RXTE exposure on the original grid."""

import numpy as np
import pytest
from stingray import AveragedPowerspectrum, Powerspectrum

from services.spectrum_service import SpectrumService
from services.state_manager import StateManager
from tests.mission_rxte import partial_first_bin, reference_events


def compute(selection, *, average=False):
    state = StateManager()
    events = reference_events()
    curve = events.to_lc(dt=0.125)
    start = events.gti[0, 0]
    intervals = start + np.array([[0, 16], [32, 48]])
    if selection == "event_gap":
        events.gti = intervals
    if selection == "curve_gap":
        curve.gti = intervals
    if selection == "restricted":
        curve.gti = start + np.array([[16, 32]])
    if selection in ("missing", "rejected"):
        use = (curve.time < start + 16) | (curve.time >= start + 32)
        if selection == "missing":
            curve = curve.apply_mask(use, inplace=False)
        else:
            curve.exposure_accepted = use
    if selection == "partial":
        curve = partial_first_bin(dt=0.125, bins=128)
    state.add_event_data("m82", events)
    state.add_lightcurve_data("curve", curve)
    before = [v.copy() for v in (curve.time, curve.counts, curve.gti, events.gti)]
    options = dict(dt=0.125, norm="leahy", output_name="power")
    if selection.startswith("event"):
        options["event_list_name"] = "m82"
    else:
        options["lightcurve_name"] = "curve"
    service = SpectrumService(state)
    result = (
        service.create_averaged_power_spectrum(segment_size=8.0, **options)
        if average
        else service.create_power_spectrum(**options)
    )
    for old, new in zip(
        before, (curve.time, curve.counts, curve.gti, events.gti), strict=True
    ):
        np.testing.assert_array_equal(new, old)
    return result, state.get_spectrum_data("power")


@pytest.mark.parametrize(
    "selection", ["event_gap", "curve_gap", "missing", "rejected", "partial"]
)
def test_single_power_cannot_bridge_gaps_or_treat_partial_exposure_as_full(selection):
    result, power = compute(selection)
    assert not result["success"]
    assert power is None
    assert ("exposure" if selection == "partial" else "continuous") in result["message"]


def test_single_power_uses_only_complete_selected_bins():
    result, power = compute("restricted")
    assert result["success"], result["message"]
    events = reference_events()
    start = events.gti[0, 0] + 16
    direct = Powerspectrum(events.to_lc(dt=0.125)[128:256], norm="leahy")
    np.testing.assert_array_equal(power.gti, [[start, start + 16]])
    for field in ("freq", "power", "power_err"):
        np.testing.assert_array_equal(getattr(power, field), getattr(direct, field))
    counts = np.diff(np.searchsorted(events.time, start + np.arange(129) / 8))
    assert power.n == 128 and power.nphots == counts.sum()
    expected = 2 * abs(np.fft.rfft(counts)[1:-1]) ** 2 / counts.sum()
    np.testing.assert_allclose(power.power, expected, rtol=1e-12, atol=1e-12)


@pytest.mark.parametrize(
    "selection", ["missing", "rejected", "curve_gap", "event_gap", "partial"]
)
def test_averaged_power_restarts_after_exposure_breaks(selection):
    result, power = compute(selection, average=True)
    if selection == "partial":
        assert not result["success"] and power is None
        assert "exposure" in result["message"]
        return
    assert result["success"], result["message"]
    events = reference_events()
    start = events.gti[0, 0]
    end = 48 if selection.endswith("gap") else 99
    intervals = start + np.array([[0, 16], [32, end]])
    curve = events.to_lc(dt=0.125)
    curve.gti = intervals
    direct = AveragedPowerspectrum.from_lightcurve(
        curve, 8.0, norm="leahy", silent=True
    )
    assert power.m == direct.m
    for field in ("freq", "power", "power_err"):
        np.testing.assert_array_equal(getattr(power, field), getattr(direct, field))
    np.testing.assert_array_equal(power.gti, intervals)
    samples = np.diff(np.searchsorted(events.time, start + np.arange(793) / 8))
    blocks = np.concatenate([samples[:128], samples[256 : end * 8]])[
        : power.m * 64
    ].reshape(-1, 64)
    expected = (
        2
        * np.mean(abs(np.fft.rfft(blocks, axis=1)[:, 1:-1]) ** 2, axis=0)
        / blocks.sum(axis=1).mean()
    )
    np.testing.assert_allclose(power.power, expected, rtol=1e-12, atol=1e-12)


@pytest.mark.parametrize("source", ["event", "stored"])
def test_resolved_native_clock_bins_survive_power_grid_checks(source):
    events = reference_events()
    start = events.time[100]
    events.gti = np.array([[start, start + 0.125]])
    curve = events.to_lc(dt=events.dt)
    assert len(curve.time) == 131072 and curve.counts.sum() == 6
    np.testing.assert_array_equal(np.diff(curve.time), events.dt)
    state = StateManager()
    state.add_event_data("m82", events)
    state.add_lightcurve_data("curve", curve)
    options = (
        dict(event_list_name="m82")
        if source == "event"
        else dict(lightcurve_name="curve")
    )
    result = SpectrumService(state).create_power_spectrum(
        **options, dt=events.dt, norm="leahy", output_name="power"
    )
    assert result["success"], result["message"]
    product = state.get_spectrum_data("power")
    direct = Powerspectrum(curve, norm="leahy")
    np.testing.assert_array_equal(product.freq, direct.freq)
    np.testing.assert_array_equal(product.power, direct.power)
    np.testing.assert_array_equal(product.power_err, direct.power_err)
    np.testing.assert_array_equal(product.gti, events.gti)
    measured = events.time[(events.time >= start) & (events.time < start + 0.125)]
    # Sum one phasor per photon at the *binned* time. Reduce the
    # integer phase modulo the FFT length before calling sin and cos.
    ticks = np.floor((measured - start) / events.dt).astype(np.int64)
    n = len(curve.time)
    phase = 2 * np.pi * (np.outer(np.arange(1, n // 2), ticks) % n) / n
    independent = (
        2
        * (np.cos(phase).sum(axis=1) ** 2 + np.sin(phase).sum(axis=1) ** 2)
        / len(measured)
    )
    np.testing.assert_allclose(product.power, independent, atol=1e-12, rtol=0)


def test_measured_exposure_correction_preserves_gaussian_power():
    from services.curve_transforms import CurveTransformRequest, CurveTransformService

    state = StateManager()
    curve = partial_first_bin(dt=1.0, bins=64)
    state.add_lightcurve_data("measured", curve)
    result = CurveTransformService(state).run(
        CurveTransformRequest(
            name="measured",
            expected_result_id=state.get_lightcurve_identity("measured"),
            method="exposure",
            min_exposure=0.0,
            output_name="corrected",
        )
    )
    assert result["success"], result["message"]
    corrected = state.get_lightcurve_data("corrected")
    assert corrected.err_dist == "gauss"
    expected = curve.counts / curve.frac_exp
    np.testing.assert_array_equal(corrected.counts, expected)
    np.testing.assert_allclose(
        corrected.counts_err, np.sqrt(curve.counts) / curve.frac_exp, rtol=1e-14
    )
    direct = Powerspectrum(corrected, norm="abs")
    response = SpectrumService(state).create_power_spectrum(
        lightcurve_name="corrected", norm="abs", output_name="power"
    )
    assert response["success"], response["message"]
    product = state.get_spectrum_data("power")
    for field in ("freq", "power", "power_err"):
        np.testing.assert_array_equal(getattr(product, field), getattr(direct, field))
    np.testing.assert_allclose(
        product.power,
        2 * abs(np.fft.rfft(expected)[1:-1]) ** 2 / 64,
        rtol=1e-12,
        atol=1e-12,
    )
