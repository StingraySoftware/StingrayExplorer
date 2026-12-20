"""Compare energy-resolved Fourier results on the absolute and local M82 clocks."""

import numpy as np
import pytest
from stingray.varenergyspectrum import CovarianceSpectrum, LagSpectrum, RmsSpectrum

from services.varenergy_service import VarEnergyService
from tests.clock_oracles import expected_fft_origin
from tests.mission_rxte import reference_events

DT = 0.0005
DURATION = 2.4
BANDS = (0.5, 50.5, 2, "lin")
FREQUENCIES = [0.1, 4.0]


def _check(actual, expected):
    np.testing.assert_allclose(
        np.asarray(actual, dtype=float), expected, rtol=2e-12, atol=2e-14, equal_nan=True
    )


@pytest.fixture
def observation(state_manager):
    events = reference_events()
    origin = events.gti[0, 0]
    events = events.apply_mask((events.time >= origin) & (events.time < origin + 96))
    events.gti = np.array([[origin, origin + 96]])
    state_manager.add_event_data("m82", events)
    local = events.shift(-origin)
    assert len(local.time) == 3311
    np.testing.assert_array_equal(local.gti, [[0, 96]])
    yield local, origin
    np.testing.assert_array_equal(events.time, local.time + origin)
    np.testing.assert_array_equal(events.gti, local.gti + origin)


def _independent(events):
    edges = np.arange(192001) * DT
    freq = np.arange(1, 10) / DURATION
    bandwidth = len(freq) / DURATION

    def transform(times):
        hist = np.diff(np.searchsorted(times, edges)).reshape(40, 4800)
        assert np.min(hist.sum(axis=1)) >= 2
        return np.fft.rfft(hist)[:, 1:10]

    ref = transform(events.time)
    ref_power = np.mean(abs(ref) ** 2)
    ref_noise = len(events.time) / 40
    excess = 2 * np.mean(abs(ref) ** 2) / DURATION - 2 * len(events.time) / 96
    assert excess > 0
    values = []
    for low, high in ((0.5, 25.5), (25.5, 50.5)):
        times = events.time[(events.energy >= low) & (events.energy < high)]
        rate = len(times) / 96
        subject = transform(times)
        power = 2 * np.mean(abs(subject) ** 2) / DURATION
        rms = np.sqrt(abs(power - 2 * rate) * bandwidth) / rate
        cross = (subject.conj() * ref).mean(axis=0)
        # Both subjects overlap the full reference. Ingram (2019), eq. 19
        # can have a negative radicand even with positive raw coherence.
        subject_power = np.mean(abs(subject) ** 2)
        subject_noise = len(times) / 40
        averages = 40 * len(freq)
        product = subject_power * ref_power
        bias = (product - (subject_power - subject_noise) * (ref_power - ref_noise)) / averages
        corrected = abs(cross.mean()) ** 2 - bias
        assert 0 < corrected / product < 1
        variance = ref_power / (2 * averages) * (
            subject_power / corrected - 1 / (ref_power - ref_noise)
        )
        assert variance < 0
        lag = np.angle(cross.mean()) / (2 * np.pi * np.average(freq, weights=abs(cross)))
        covariance = abs(2 * cross.mean() / DURATION - 2 * rate) * np.sqrt(bandwidth / excess)
        values.append([len(times), rms, lag, covariance])
    return dict(zip(("counts", "rms", "lag", "covariance"), np.asarray(values).T, strict=True))


@pytest.mark.parametrize("kind", ["rms", "lag", "avg_covariance", "variable_energy"])
def test_energy_fft_matches_local_m82_clock(state_manager, observation, kind):
    events, origin = observation
    service = VarEnergyService(state_manager)
    result = getattr(service, kind + "_spectrum")(
        "m82", DT, DURATION, *FREQUENCIES, *BANDS[:3], output_name=kind
    )
    assert result["success"], result["message"]
    data = result["data"]
    expected = _independent(events)
    assert data["n_segments_hint"] == 40
    assert data["energy"] == [13.0, 38.0]
    if kind == "variable_energy":
        _check(data["counts"]["spectrum"], expected["counts"])
        _check(data["counts"]["error"], np.sqrt(expected["counts"]))
        panels = {"rms": data["rms"], "lag": data["lag"]}
    else:
        panels = {kind.removeprefix("avg_"): data}

    for panel, values in panels.items():
        constructor = {"rms": RmsSpectrum, "lag": LagSpectrum, "covariance": CovarianceSpectrum}[panel]
        direct = constructor(
            events, energy_spec=BANDS, freq_interval=FREQUENCIES,
            bin_time=DT, segment_size=DURATION,
        )
        _check(direct.spectrum, expected[panel])
        _check(values["spectrum"], expected[panel])
        _check(values["error" if kind == "variable_energy" else "spectrum_error"],
               direct.spectrum_error)
        if panel == "lag":
            assert not np.isfinite(direct.spectrum_error).any()
            note, = [w for w in data["warnings"] if "lag uncertainties are undefined" in w]
            assert "coherence is zero" not in note
            assert "overlap" in note and "2 of 2" in note
    stored = state_manager.get_analysis_result(kind)
    params = stored["provenance"]["parameters"]
    expected_origin = expected_fft_origin(events.gti + origin, params["segment_size"])
    assert np.longdouble(params["fft_origin_s"]) == expected_origin
