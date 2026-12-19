"""The reported segment duration must reproduce the RXTE Fourier grid."""

import numpy as np
import pytest
from stingray import AveragedCrossspectrum, AveragedPowerspectrum, DynamicalPowerspectrum

from services.spectrum_service import SpectrumService
from services.state_manager import StateManager
from tests.mission_rxte import load_observation, reference_events


@pytest.mark.parametrize("kind", ["averaged_power", "averaged_cross", "dynamical_power"])
def test_m82_effective_segment(kind):
    state = StateManager()
    measured = load_observation(state)
    events = reference_events()
    service = SpectrumService(state)
    dt = 1 / 16
    options = dict(dt=dt, segment_size=8.01, norm="frac", output_name=kind)
    if kind == "averaged_cross":
        bands = {"soft": [0, 64], "hard": [64, 256]}
        for name, band in bands.items():
            state.add_event_data(name, measured.filter_energy_range(band, use_pi=True))
        response = service.create_averaged_cross_spectrum("soft", "hard", **options)
        direct = AveragedCrossspectrum.from_events(
            *(events.filter_energy_range(band, use_pi=True) for band in bands.values()),
            dt=dt, segment_size=8, norm="frac", silent=True,
        )
    elif kind == "averaged_power":
        response = service.create_averaged_power_spectrum("m82", **options)
        direct = AveragedPowerspectrum.from_lightcurve(
            events.to_lc(dt), segment_size=8, norm="frac", silent=True
        )
    else:
        response = service.create_dynamical_power_spectrum("m82", **options)
        direct = DynamicalPowerspectrum(events.to_lc(dt), segment_size=8, norm="frac")

    assert response["success"], response["message"]
    data = response["data"]
    product = state.get_spectrum_data(kind)
    assert data["requested_segment_size"] == data["parameters"]["requested_segment_size"] == 8.01
    assert data["segment_size"] == data["parameters"]["segment_size"] == 8
    assert product.df == 1 / data["segment_size"]
    np.testing.assert_array_equal(product.freq, np.fft.rfftfreq(128, dt)[1:-1])
    np.testing.assert_array_equal(product.freq, direct.freq)
    if kind == "dynamical_power":
        np.testing.assert_array_equal(product.dyn_ps, direct.dyn_ps)
        np.testing.assert_array_equal(product.time, events.gti[0, 0] + np.arange(4, 96, 8))
    else:
        assert data["n_segments"] == direct.m == 12
        np.testing.assert_array_equal(product.power, direct.power)
        np.testing.assert_array_equal(product.power_err, direct.power_err)
    assert "(segment=8.0s)" in response["message"]
    assert response["warnings"] == data["warnings"] == product.result_identity["warnings"]
    note = "FFT segments use 128 bins (8.0 s), requested 8.01 s."
    assert data["warnings"].count(note) == 1
