"""Regenerate and independently verify the measured RXTE cross-map view data."""

import argparse
import json
from pathlib import Path

import numpy as np

from services.curve_pairs import CurvePairRequest, CurvePairService
from services.state_manager import StateManager
from tests.mission_rxte import reference_events

CAPTURE = Path(__file__).parents[2] / "src/test/rxteCrossMap.json"


def measured_map(intervals, dt, size):
    events = reference_events()
    start = events.gti[0, 0]
    gti = start + np.array(intervals, dtype=np.longdouble)
    edges = np.arange(round((gti[-1, 1] - gti[0, 0]) / dt) + 1) * dt + gti[0, 0]
    bins = round(size / dt)
    state = StateManager()
    counts = []
    for name, band in (("soft", (0, 32)), ("hard", (32, 256))):
        photons = events.filter_energy_range(band, use_pi=True)
        photons.gti = np.array([[gti[0, 0], gti[-1, 1]]])
        curve = photons.to_lc(dt=dt)
        measured = np.diff(np.searchsorted(photons.time, edges))
        np.testing.assert_array_equal(curve.counts, measured)
        curve.gti = gti.copy()
        for field in ("timesys", "timeref", "ephem", "mission", "instr"):
            setattr(curve, field, getattr(events, field))
        state.add_lightcurve_data(name, curve)
        counts.append(measured)
    request = CurvePairRequest(
        lightcurve_names=("soft", "hard"),
        expected_lightcurve_ids=tuple(state.get_lightcurve_identity(name) for name in ("soft", "hard")),
        segment_size=size,
        operation="dynamical_cross_spectrum",
        norm="none",
        output_name="map",
    )
    result = CurvePairService(state).run(request)
    assert result["success"], result
    stored = state.get_analysis_result("map")
    data = {key: stored[key] for key in (
        "time", "freq", "power_real", "power_imag", "phase", "norm", "n_segments",
        "n_freq", "dt", "segment_size", "warnings", "empty_segments",
    )}
    data["metadata"] = {"units": stored["metadata"]["units"]}
    assert result["data"]["metadata"] == data["metadata"]
    # Independently enumerate the complete, nonempty windows and compute
    # complex powers from the original photon histogram by NumPy FFT.
    offsets = np.concatenate([
        np.arange(round((lo - gti[0, 0]) / dt), round((hi - gti[0, 0]) / dt) - bins + 1, bins)
        for lo, hi in gti
    ])
    indices = offsets[:, None] + np.arange(bins)
    first, second = [channel[indices] for channel in counts]
    mask = (first.sum(axis=1) > 0) & (second.sum(axis=1) > 0)
    assert data["empty_segments"] == int((~mask).sum())
    n_freq = (bins - 1) // 2
    a, b = [np.fft.rfft(channel[mask], axis=1)[:, 1:1+n_freq] for channel in (first, second)]
    expected = a.conj() * b
    measured = np.asarray(data["power_real"]) + 1j * np.asarray(data["power_imag"])
    np.testing.assert_allclose(measured, expected.ravel(), rtol=2e-13, atol=1e-12)
    np.testing.assert_array_equal(data["freq"], np.tile(np.fft.rfftfreq(bins, dt)[1:1+n_freq], mask.sum()))
    np.testing.assert_array_equal(data["time"], np.repeat(edges[offsets[mask]] + size / 2, n_freq))
    good = np.asarray(data["phase"], dtype=object) != None  # noqa: E711
    np.testing.assert_allclose(np.exp(1j * np.array(data["phase"], dtype=float)[good]),
                               np.exp(1j * np.angle(expected.ravel())[good]), rtol=0, atol=1e-12)
    assert np.allclose(expected.ravel()[~good], 0, atol=1e-12)
    return data


def reference():
    start = 39 * 15 / 128
    return {
        "gapped": measured_map(((0, 4), (8, 12)), 0.125, 2),
        "single_bin_gap": measured_map(((0, 4), (4.125, 8.125)), 0.125, 2),
        "zero_phase": measured_map(((start, start + 30 / 128),), 1 / 128, 15 / 128),
    }


def test_rxte_cross_map_capture():
    expected = reference()
    capture = json.loads(CAPTURE.read_bytes())
    for key, data in expected.items():
        for field in ("power_real", "power_imag"):
            np.testing.assert_allclose(np.asarray(capture[key][field], dtype=float), np.asarray(data[field], dtype=float),
                                       rtol=2e-13, atol=1e-12, equal_nan=True)
        actual_phase = np.asarray(data["phase"], dtype=float)
        captured_phase = np.asarray(capture[key]["phase"], dtype=float)
        np.testing.assert_array_equal(np.isnan(actual_phase), np.isnan(captured_phase))
        defined = np.isfinite(actual_phase)
        # The same negative real amplitude may be reported at +pi or -pi.
        np.testing.assert_allclose(np.exp(1j * actual_phase[defined]),
                                   np.exp(1j * captured_phase[defined]), rtol=0, atol=1e-12)
        for field in set(data) - {"power_real", "power_imag", "phase", "warnings"}:
            assert capture[key][field] == data[field]
    assert capture["zero_phase"]["phase"][4] is None


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--write-capture", action="store_true")
    if parser.parse_args().write_capture:
        CAPTURE.write_text(json.dumps(reference(), separators=(",", ":"), allow_nan=False) + "\n")
    else:
        test_rxte_cross_map_capture()
