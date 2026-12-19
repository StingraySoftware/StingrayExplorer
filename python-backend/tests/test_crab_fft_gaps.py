"""AstroSat Crab at a short gap in an explicit user selection, not live time."""

import numpy as np
import pytest
from stingray import AveragedCrossspectrum, AveragedPowerspectrum
from stingray.deadtime.fad import FAD

from services.deadtime_service import DeadtimeService
from services.spectrum_service import SpectrumService
from services.state_manager import StateManager
from services.timing_service import TimingService
from tests.mission_astrosat import detector_pair
from tests.test_cross_mission_clock import _check
from tests.test_deadtime_mission_clock import _fractional_fad_from_counts


@pytest.fixture
def gap():
    a, b = detector_pair()
    dt = 20 * float(a.dt)
    segment = 24 * dt
    t = b.time[np.searchsorted(b.time, b.gti[0, 0] + 20 * segment)]
    gtis = np.array(
        [[t - 20 * segment + 2e-6, t - 2e-6], [t, t + 16 * segment]],
        dtype=np.longdouble,
    )
    a.gti = gtis.copy()
    state = StateManager()
    state.add_event_data("first", a)
    state.add_event_data("second", b)
    direct = []
    hist = []
    for ev in (a, b):
        keep = np.logical_or.reduce(
            [(ev.time >= lo) & (ev.time < hi) for lo, hi in gtis]
        )
        # Translate the second transform group by an independent exact offset.
        stream = ev.apply_mask(keep)
        stream.time = stream.time - gtis[0, 0]
        stream.gti = gtis - gtis[0, 0]
        stream.time[stream.time >= stream.gti[1, 0]] += 1 / 1024
        stream.gti[1] += 1 / 1024
        direct.append(stream)
        counts = []
        for (lo, hi), n in zip(gtis, (20, 16), strict=True):
            inside = ev.time[(ev.time >= lo) & (ev.time < hi)]
            counts.extend(
                np.histogram(inside - lo, bins=np.arange(24 * n + 1) * dt)[0].reshape(
                    n, 24
                )
            )
        hist.append(counts)
    counts = np.array(hist)
    np.testing.assert_array_equal(counts[:, 19:21].sum(axis=2), [[3, 3], [8, 18]])
    original = b.gti.copy()
    yield state, direct, dt, segment, counts, gtis
    np.testing.assert_array_equal(a.gti, gtis)
    np.testing.assert_array_equal(b.gti, original)
    assert t in b.time


@pytest.mark.parametrize("kind", ["cross", "lags", "coherence"])
def test_crab_two_counter_gap(gap, kind):
    state, streams, dt, segment, rows, gtis = gap
    direct = AveragedCrossspectrum.from_events(
        *streams, dt=dt, segment_size=segment, norm="leahy", silent=True
    )
    accepted = rows[:, np.all(rows.sum(axis=2) >= 2, axis=0)]
    m = accepted.shape[1]
    assert direct.m == m
    x, y = np.fft.rfft(accepted, axis=2)[:, :, 1:-1]
    n1, n2 = accepted.sum(axis=2).mean(axis=1)
    cross = (x.conj() * y).mean(axis=0)
    _check(direct.power, 2 * cross / np.sqrt(n1 * n2))
    args = ("first", "second", dt, segment)
    if kind == "cross":
        result = SpectrumService(state).create_averaged_cross_spectrum(
            *args, output_name=kind
        )
    elif kind == "lags":
        result = TimingService(state).calculate_time_lags(*args, output_name=kind)
    else:
        result = TimingService(state).calculate_coherence(*args, output_name=kind)
    assert result["success"], result["message"]
    data = result["data"]
    _check(data["freq"], direct.freq)
    if kind == "cross":
        _check(data["power"], abs(direct.power))
        _check(data["power_phase"], np.angle(cross))
        cs = state.get_spectrum_data(kind)
        for obj in (cs, cs.pds1, cs.pds2):
            np.testing.assert_array_equal(obj.gti, gtis)
        params = data["parameters"]
    else:
        p, q = [np.mean(abs(z) ** 2, axis=0) for z in (x, y)]
        bias = (p * q - (p - n1) * (q - n2)) / m
        coh = np.maximum(abs(cross) ** 2 - bias, 0) / (p * q)
        if kind == "coherence":
            _check(data["coherence"], coh)
            _check(
                data["coherence_err"],
                np.maximum(1 / m, np.sqrt(2 * coh / m) * (1 - coh)),
            )
        else:
            _check(data["time_lags"], np.angle(cross) / (2 * np.pi * direct.freq))
            valid = coh > 0
            errors = np.full_like(coh, np.nan)
            errors[valid] = np.sqrt((1 - coh[valid]) / (2 * coh[valid] * m))
            _check(data["phase_lags_err"], errors)
            _check(data["time_lags_err"], errors / (2 * np.pi * direct.freq))
        params = data["provenance"]["parameters"]
    assert params["fft_gti_guard"]["before_gti"] == [1]


def test_crab_deadtime_gap(gap):
    state, streams, dt, segment, rows, gtis = gap
    second = state.get_event_data("second").apply_mask(slice(None))
    second.gti = gtis.copy()
    state.add_event_data("pds_input", second)
    result = DeadtimeService(state).calculate_pds_correction(
        "pds_input",
        dt=dt,
        segment_size=segment,
        dead_time=4 * float(streams[1].dt),
        limit_k=12,
        output_name="pds",
    )
    assert result["success"], result["message"]
    direct = AveragedPowerspectrum.from_events(
        streams[1], dt=dt, segment_size=segment, norm="leahy"
    )
    data = result["data"]
    accepted = rows[1][rows[1].sum(axis=1) >= 2]
    assert data["n_events"] == accepted.sum()
    _check(data["power_uncorrected"], direct.power)
    _check(
        direct.power,
        2
        * np.mean(abs(np.fft.rfft(accepted)[:, 1:-1]) ** 2, axis=0)
        / accepted.sum(axis=1).mean(),
    )
    assert state.get_analysis_result("pds")["provenance"]["parameters"][
        "fft_gti_guard"
    ]["before_gti"] == [1]


def test_crab_fad_gap(gap):
    state, streams, dt, segment, rows, _ = gap
    result = DeadtimeService(state).calculate_fad_correction(
        "first", "second", dt, segment, smoothing_length=3, output_name="fad"
    )
    assert result["success"], result["message"]
    data = result["data"]
    direct = FAD(
        *streams, segment, dt=dt, norm="frac", smoothing_length=3, strict=False
    )
    independent = _fractional_fad_from_counts(rows.transpose(1, 0, 2), segment, 24, 3)
    assert data["n_segments"] == independent["n_segments"] == direct.meta["M"]
    _check(data["fad_delta"], independent["fad_delta"])
    for key in ("freq", "pds1", "pds2", "ptot", "cs", "cs_real"):
        expected = (
            direct[key]
            if key not in ("cs", "cs_real")
            else (abs(direct["cs"]) if key == "cs" else direct["cs"].real)
        )
        _check(data[key], expected)
        _check(data[key], independent[key])
    assert state.get_analysis_result("fad")["provenance"]["parameters"][
        "fft_gti_guard"
    ]["before_gti"] == [1]
