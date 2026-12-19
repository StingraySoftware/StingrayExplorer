"""Prevent an RXTE photon at a GTI start entering an earlier segment FFT."""

import numpy as np
import pytest
from stingray.varenergyspectrum import CovarianceSpectrum, LagSpectrum, RmsSpectrum

from models.event_selection import NonSpectralEventSelection
from services.state_manager import StateManager
from services.varenergy_service import VarEnergyService
from tests.mission_rxte import load_observation, reference_events


def observation():
    events = reference_events()
    chosen = (
        (events.time > events.gti[0, 0] + 12)
        & (events.energy >= 0.5)
        & (events.energy < 80)
    )
    t = events.time[chosen][0]
    assert events.energy[events.time == t].item() == pytest.approx(43.7)
    tick = events.dt
    gtis = np.array([[t - 8 + tick, t - tick], [t, t + 8]])
    return events, gtis


def separated(events, gtis):
    # Independent reference clock. A one-second gap between the transforms
    # changes no intra-segment times and prevents Stingray's endpoint tolerance
    # from picking the next GTI's first photon up in the earlier transform.
    keep = np.logical_or.reduce(
        [(events.time >= lo) & (events.time < hi) for lo, hi in gtis]
    )
    result = events.apply_mask(keep)
    result.gti = gtis.copy()
    result.time[result.time >= gtis[1, 0]] += 1
    result.gti[1] += 1
    return result


def independent(events, gtis):
    def fft(low, high):
        counts = []
        for lo, hi in gtis:
            times = events.time[
                (events.time >= lo)
                & (events.time < hi)
                & (events.energy >= low)
                & (events.energy < high)
            ]
            counts.append(np.histogram(times - lo, bins=64, range=(0, 8))[0])
        return np.sum(counts, axis=1), np.fft.rfft(counts)[:, 1:8]

    total, _ = fft(0.5, 80)
    np.testing.assert_array_equal(total, [248, 277])
    _, ref = fft(0, np.inf)
    for lower, upper in ((0.5, 40.25), (40.25, 80)):
        counts, sub = fft(lower, upper)
        assert np.all(counts >= 2)
        rate = counts.sum() / 16
        power = 2 * np.mean(abs(sub) ** 2) / 8
        rms = np.sqrt(abs(power - 2 * rate) * 7 / 8)
        noise = np.sqrt(2 * rate * 7 / 8)
        error = np.sqrt((rms**4 + noise**4 + 2 * rms * noise) / (4 * 14 * rms**2))
        cross = np.mean(sub.conj() * ref, axis=0)
        omega = 2 * np.pi * np.average(np.arange(1, 8) / 8, weights=abs(cross))
        yield counts.sum(), rms / rate, error / rate, np.angle(cross.mean()) / omega


def compare(values, expected):
    np.testing.assert_allclose(
        np.asarray(values, float), expected, rtol=2e-12, atol=2e-14
    )


@pytest.mark.parametrize(
    "operation",
    [
        "rms_spectrum",
        "lag_spectrum",
        "avg_covariance_spectrum",
        "variable_energy_spectrum",
    ],
)
def test_energy_fft_one_tick_gap(operation):
    state = StateManager()
    original = load_observation(state)
    events, gtis = observation()
    inside = separated(events, gtis)
    service = VarEnergyService(state)
    result = getattr(service, operation)(
        "m82",
        bin_time=0.125,
        segment_size=8,
        freq_min=0.125,
        freq_max=1,
        energy_min=0.5,
        energy_max=80,
        n_bands=2,
        output_name="gap",
        selection=NonSpectralEventSelection(gti=gtis.tolist()),
    )
    assert result["success"], result["message"]
    data = result["data"]
    opts = dict(
        bin_time=0.125,
        segment_size=8,
        energy_spec=(0.5, 80, 2, "lin"),
        freq_interval=[0.125, 1],
    )
    counts, rms, errors, lag = np.asarray(list(independent(events, gtis))).T
    if operation == "variable_energy_spectrum":
        compare(data["counts"]["spectrum"], counts)
        compare(data["rms"]["spectrum"], rms)
        compare(data["rms"]["error"], errors)
        compare(data["lag"]["spectrum"], lag)
    else:
        if operation == "rms_spectrum":
            direct = RmsSpectrum(inside, norm="frac", **opts)
            compare(data["spectrum"], rms)
            compare(data["spectrum_error"], errors)
        elif operation == "lag_spectrum":
            direct = LagSpectrum(inside, **opts)
            compare(data["spectrum"], lag)
        else:
            direct = CovarianceSpectrum(inside, norm=data["norm"], **opts)
        compare(data["spectrum"], direct.spectrum)
        compare(data["spectrum_error"], direct.spectrum_error)
    np.testing.assert_array_equal(data["energy"], [20.375, 60.125])
    assert data["n_segments_hint"] == 2
    assert any("separately" in w for w in data["warnings"])
    record = state.get_analysis_result("gap")
    provenance = record["provenance"]
    assert provenance["parameters"]["fft_gti_guard"]["before_gti"] == [1]
    assert provenance["input_source"]["dataset_id"] == state.get_event_identity("m82")
    np.testing.assert_array_equal(events.time, original.time)
    np.testing.assert_array_equal(events.gti, original.gti)
