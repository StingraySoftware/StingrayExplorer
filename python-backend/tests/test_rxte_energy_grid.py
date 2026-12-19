"""Compare energy-spectrum GTI accounting with measured RXTE event windows."""

import numpy as np
import pytest
from stingray.gti import time_intervals_from_gtis
from stingray.varenergyspectrum import CovarianceSpectrum, RmsSpectrum

from models.event_selection import NonSpectralEventSelection
from services.state_manager import StateManager
from services.varenergy_service import VarEnergyService
from tests.mission_rxte import load_observation, reference_events


@pytest.mark.parametrize("cut", ["tick", "same", "unequal", "tail"])
def test_covariance_segment_coverage(cut):
    state = StateManager()
    load_observation(state)
    raw = reference_events()
    t = raw.gti[0, 0]
    intervals, duration, n, exposure = {
        "tick": ([(0, 8 - raw.dt), (16, 24)], 8, 2, 16 - raw.dt),
        "same": ([(0, 32), (40, 72)], 32, 2, 64),
        "unequal": ([(0, 36), (40, 68)], 36, 1, 36),
        "tail": ([(0, 36), (40, 68)], 8, 7, 56),
    }[cut]
    gtis = t + np.array(intervals, dtype=np.longdouble)
    starts, stops = time_intervals_from_gtis(gtis, duration)
    assert len(starts) == len(stops) == n
    covered = sum(
        max(0, min(stop, hi) - max(start, lo))
        for start, stop in zip(starts, stops, strict=True) for lo, hi in gtis
    )
    assert covered == exposure
    keep = np.logical_or.reduce([(raw.time >= lo) & (raw.time < hi) for lo, hi in gtis])
    events = raw.apply_mask(keep)
    events.gti = gtis
    direct = CovarianceSpectrum(
        events, energy_spec=(0.5, 80.0, 3, "lin"), freq_interval=[0.1, 1.0],
        bin_time=1 / 16, segment_size=duration, norm="abs",
    )
    svc = VarEnergyService(state)
    options = dict(
        event_list_name="m82", bin_time=1 / 16, freq_min=0.1, freq_max=1,
        energy_min=0.5, energy_max=80, n_bands=3, norm="abs",
        selection=NonSpectralEventSelection(gti=gtis.tolist()), output_name=cut,
    )
    result = (svc.avg_covariance_spectrum(segment_size=duration, **options)
              if cut == "tail" else svc.covariance_spectrum(**options))
    assert result["success"], result["message"]
    data = result["data"]
    np.testing.assert_array_equal(data["energy"], direct.energy)
    for field in ("spectrum", "spectrum_error"):
        np.testing.assert_allclose(
            np.asarray(data[field], dtype=float), getattr(direct, field),
            rtol=2e-13, atol=2e-13, equal_nan=True,
        )
    for record in (data, state.get_analysis_result(cut)):
        assert record["n_segments_hint"] == n
        assert record["exposure_used"] == exposure <= record["exposure_total"]
        assert record["n_gtis_used"] == (1 if cut == "unequal" else 2)
        assert record["n_gtis_total"] == 2
    if cut == "tick":
        assert any("tolerance" in warning for warning in data["warnings"])
    if cut == "unequal":
        assert any("skipped" in warning for warning in data["warnings"])
    np.testing.assert_array_equal(state.get_event_data("m82").gti, raw.gti)


@pytest.mark.parametrize("edge", [1 / 8, 3 / 8])
def test_energy_frequency_interval_respects_exact_edges(edge):
    state = StateManager()
    load_observation(state)
    raw = reference_events()
    start, stop = raw.gti[0]
    events = raw.apply_mask((raw.time >= start) & (raw.time < stop))
    events.gti = raw.gti
    spectrum = VarEnergyService(state).rms_spectrum
    freq = np.fft.fftfreq(128, 1 / 16)
    upper = edge + 1 / 8
    kwargs = dict(
        event_list_name="m82", bin_time=1 / 16, segment_size=8,
        energy_min=0.5, energy_max=80, n_bands=3, norm="frac",
    )
    beyond = float(np.nextafter(edge, np.inf))
    assert not np.any((freq >= beyond) & (freq < upper))
    rejected = spectrum(**kwargs, freq_min=beyond, freq_max=upper, output_name="empty")
    assert not rejected["success"], rejected["message"]
    assert "no Fourier frequency bin" in rejected["message"]
    assert state.get_analysis_result("empty") is None

    for lo, hi, included in (
        (edge, upper, edge), (beyond, float(np.nextafter(upper, np.inf)), upper),
    ):
        np.testing.assert_array_equal(freq[(freq >= lo) & (freq < hi)], [included])
        direct = RmsSpectrum(
            events, energy_spec=(0.5, 80, 3, "lin"), freq_interval=[lo, hi],
            bin_time=1 / 16, segment_size=8, norm="frac",
        )
        response = spectrum(**kwargs, freq_min=lo, freq_max=hi)
        assert response["success"], response["message"]
        for field in ("energy", "spectrum", "spectrum_error"):
            np.testing.assert_allclose(response["data"][field], getattr(direct, field),
                                       rtol=2e-13, atol=2e-13)
