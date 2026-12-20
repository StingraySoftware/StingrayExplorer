"""Pair RXTE GoodXenon bands at the recorded detector clock resolution."""

import numpy as np
import pytest
from stingray import Crossspectrum

from services.curve_pairs import CurvePairRequest, CurvePairService
from services.state_manager import StateManager
from tests.mission_rxte import reference_events


@pytest.mark.parametrize("offset_ulps", [0, 1, 8])
def test_native_clock_pair(offset_ulps):
    events = reference_events()
    dt = events.dt
    start = events.time[100] - dt
    assert dt == 2**-20 and 0 < np.spacing(start) <= dt / 16
    state = StateManager()
    names = ["soft", "hard"]
    curves, amplitudes = [], []
    n = 131072
    for i, band in enumerate(([0, 32], [32, 256])):
        photons = events.filter_energy_range(band, use_pi=True)
        left = start + i * offset_ulps * np.spacing(start)
        photons.gti = np.array([[left, left + n * dt]])
        curve = photons.to_lc(dt=dt)
        np.testing.assert_array_equal(np.diff(curve.time), dt)
        assert curve.time[0] == left + dt / 2
        state.add_lightcurve_data(names[i], curve)
        curves.append(curve)
        measured = photons.time[(photons.time >= left) & (photons.time < left + n * dt)]
        assert len(measured) == curve.counts.sum() == 3
        ticks = np.floor((measured - left) / dt).astype(np.int64)
        phase = 2 * np.pi * (np.outer(np.arange(1, n // 2), ticks) % n) / n
        amplitudes.append(np.cos(phase).sum(axis=1) - 1j * np.sin(phase).sum(axis=1))

    result = CurvePairService(state).run(CurvePairRequest(
        operation="cross_spectrum", lightcurve_names=names,
        expected_lightcurve_ids=[state.get_lightcurve_identity(name) for name in names],
        output_name="native",
    ))
    stored = state.get_spectrum_data("native")
    if offset_ulps:
        assert not result["success"] and "aligned bin grid" in result["message"]
        assert stored is None
        return
    assert result["success"], result["message"]
    direct = Crossspectrum.from_lightcurve(*curves, norm="leahy", gti=curves[0].gti)
    for field in ("freq", "power", "power_err", "unnorm_power", "gti"):
        np.testing.assert_array_equal(getattr(stored, field), getattr(direct, field))
    np.testing.assert_array_equal(stored.freq, np.arange(1, n // 2) / (n * dt))
    np.testing.assert_array_equal(stored.gti, [[start, start + n * dt]])
    independent = 2 * amplitudes[0].conj() * amplitudes[1] / 3
    np.testing.assert_allclose(stored.power, independent, rtol=0, atol=1e-12)
