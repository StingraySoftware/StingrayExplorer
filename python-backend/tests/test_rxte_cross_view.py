"""Independent numerical references for the two real RXTE cross-spectrum pages."""

import argparse
import json
from pathlib import Path

import numpy as np
from stingray import AveragedCrossspectrum, Crossspectrum

from models.event_selection import EventSelection
from services.spectrum_service import SpectrumService
from services.state_manager import StateManager
from tests.mission_rxte import load_observation, reference_events

CAPTURE = Path(__file__).parents[2] / "src/test/rxteCrossSpectrum.json"


def reference():
    state = StateManager()
    load_observation(state)
    identity = state.get_event_identity("m82")
    events = reference_events()
    start = events.gti[0, 0]
    bands = [(0, 64), (64, 256)]
    photons = [events.filter_energy_range(band, use_pi=True) for band in bands]
    service = SpectrumService(state)
    capture = {}
    for key, duration, segments, norm in (("single", 99, 1, "frac"), ("averaged", 8, 12, "abs")):
        opts = dict(event_list_1_name="m82", event_list_2_name="m82", dt=0.125, norm=norm,
                    output_name="m82_cross_"+key, selection_1=dict(pi_range=list(bands[0])),
                    selection_2=dict(pi_range=list(bands[1])))
        if key == "averaged":
            opts["segment_size"] = duration
        method = service.create_averaged_cross_spectrum if segments > 1 else service.create_cross_spectrum
        response = method(**dict(opts, expected_dataset_ids=(identity, identity),
                                 selection_1=EventSelection(**opts["selection_1"]),
                                 selection_2=EventSelection(**opts["selection_2"])))
        assert response["success"], response
        data = response["data"]
        saved = state.get_spectrum_data(opts["output_name"])
        n = duration * 8
        edges = start + np.arange(n * segments + 1) / 8
        used = np.array([[start, edges[-1]]])
        selected = [p.apply_mask((p.time >= start) & (p.time < edges[-1])) for p in photons]
        if segments > 1:
            direct = AveragedCrossspectrum.from_events(*selected, dt=0.125, norm=norm, segment_size=duration, gti=used, silent=True)
        else:
            direct = Crossspectrum.from_events(*selected, dt=0.125, gti=used, norm=norm)
        for field in ("freq", "power", "power_err", "unnorm_power"):
            np.testing.assert_array_equal(getattr(saved, field), getattr(direct, field))
        first, second = [np.diff(np.searchsorted(p.time, edges)).reshape(segments, n) for p in photons]
        counts = np.sqrt(first.sum(axis=1).mean() * second.sum(axis=1).mean())
        scale = 2 * duration / counts**2 if norm == "frac" else 2 / duration
        a, b = [np.fft.rfft(row, axis=1)[:, 1:-1] for row in (first, second)]
        expected = np.mean(a.conj() * b, axis=0) * scale
        np.testing.assert_allclose(saved.power, expected, rtol=2e-13, atol=1e-12)
        np.testing.assert_array_equal(saved.freq, np.fft.rfftfreq(n, saved.dt)[1:-1])
        np.testing.assert_allclose(data["power"], abs(expected), rtol=2e-13, atol=1e-12)
        np.testing.assert_allclose(np.exp(1j*np.asarray(data["power_phase"])), np.exp(1j*np.angle(expected)), rtol=0, atol=1e-12)
        direct_lag = direct.time_lag()
        if segments > 1:
            direct_lag = direct_lag[0]
        np.testing.assert_allclose(direct_lag, np.angle(expected)/(2*np.pi*saved.freq), rtol=2e-13, atol=1e-12)
        capture[key] = {"request": opts, **{field: data[field] for field in ("freq", "power", "power_phase", "metadata", "norm", "n_freq")},
                        "counts": [int(first.sum()), int(second.sum())],
                        "time_lags": (np.angle(expected)/(2*np.pi*saved.freq)).tolist()}
        if segments > 1:
            x, y = [transformed * np.sqrt(2 / row.sum(axis=1).mean())
                    for transformed, row in ((a, first), (b, second))]
            z = np.mean(x.conj() * y, axis=0)
            px, py = [np.mean(abs(values)**2, axis=0) for values in (x, y)]
            capture[key]["coherence"] = (np.maximum(abs(z)**2 - (2*px + 2*py - 4)/segments, 0) / (px*py)).tolist()
    return capture


def test_cross_spectrum_renderer_reference():
    recorded = json.loads(CAPTURE.read_bytes())
    for key, data in reference().items():
        fields = {"freq", "power", "power_phase", "time_lags"} | ({"coherence"} if key == "averaged" else set())
        for field in fields:
            np.testing.assert_allclose(recorded[key][field], data[field], rtol=2e-13, atol=1e-12)
        for field in set(data) - fields:
            assert recorded[key][field] == data[field]


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--write-capture", action="store_true")
    if parser.parse_args().write_capture:
        CAPTURE.write_text(json.dumps(reference(), separators=(",", ":"), allow_nan=False) + "\n")
    else:
        test_cross_spectrum_renderer_reference()
