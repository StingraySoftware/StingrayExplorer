"""Verified source snapshots and physical timing settings for cross-spectrum handoffs."""

import argparse
import json
from pathlib import Path

import numpy as np
from stingray import AveragedCrossspectrum

from models.event_selection import EventSelection
from services.spectrum_service import SpectrumService
from services.state_manager import StateManager
from tests.mission_rxte import load_observation, reference_events
from tests.test_cross_products import source

CAPTURE = Path(__file__).parents[2] / "src/test/rxteCrossHandoff.json"


def reference():
    state = StateManager()
    load_observation(state)
    identity = state.get_event_identity("m82")
    bands = ((0, 64), (64, 256))
    request = dict(operation="averaged_cross_spectrum", event_list_1_name="m82", event_list_2_name="m82",
                   expected_dataset_ids=[identity, identity], dt=0.0625, segment_size=8.01,
                   norm="frac", output_name="rounded", selection_1=dict(pi_range=list(bands[0])),
                   selection_2=dict(pi_range=list(bands[1])))
    result = SpectrumService(state).create_averaged_cross_spectrum(
        **{k: v for k, v in request.items() if k not in ("operation", "selection_1", "selection_2")},
        selection_1=EventSelection(**request["selection_1"]), selection_2=EventSelection(**request["selection_2"]),
    )
    assert result["success"], result
    data = result["data"]
    params = data["parameters"]
    assert params["requested_dt"] == request["dt"] and params["dt"] == 0.0625
    assert params["requested_segment_size"] == request["segment_size"] and params["segment_size"] == 8
    assert params["n_segments"] == 12
    assert [row["dataset_id"] for row in data["inputs"]] == request["expected_dataset_ids"]
    raw = reference_events()
    photons = [raw.filter_energy_range(band, use_pi=True) for band in bands]
    for row, selected in zip(data["inputs"], photons, strict=True):
        np.testing.assert_array_equal(np.asarray(row["time_range"], dtype=np.longdouble),
                                      [selected.time.min(), selected.time.max()])
        np.testing.assert_array_equal(np.asarray(row["gti"], dtype=np.longdouble), selected.gti)
        np.testing.assert_array_equal(np.asarray(row["selection"]["effective_gti"], dtype=np.longdouble), selected.gti)
        assert np.longdouble(row["timing"]["mjdref"]) == selected.mjdref
    np.testing.assert_array_equal(np.asarray(params["analysis_gti"], dtype=np.longdouble), raw.gti)
    start = raw.gti[0, 0]
    edges = start + np.arange(12*128 + 1)/16
    direct = AveragedCrossspectrum.from_events(*photons, dt=0.0625, segment_size=8, norm="frac", gti=np.array([[start, edges[-1]]]), silent=True)
    spectrum = state.get_spectrum_data("rounded")
    for key in ("freq", "power", "power_err", "unnorm_power"):
        np.testing.assert_array_equal(getattr(spectrum, key), getattr(direct, key))
    a, b = [np.diff(np.searchsorted(ev.time, edges)).reshape(12, 128) for ev in photons]
    x, y = [np.fft.rfft(row, axis=1)[:, 1:-1] for row in (a, b)]
    expected = 16*np.mean(x.conj()*y, axis=0)/(a.sum(axis=1).mean()*b.sum(axis=1).mean())
    np.testing.assert_allclose(spectrum.power, expected, rtol=2e-13, atol=1e-12)
    averaged = {
        "request": request, "sources": data["inputs"], "parameters": params,
        "freq": data["freq"],
        "time_lags": (np.angle(expected) / (2 * np.pi * spectrum.freq)).tolist(),
    }
    x, y = [transformed * np.sqrt(2 / row.sum(axis=1).mean())
            for transformed, row in ((x, a), (y, b))]
    complex_power = np.mean(x.conj() * y, axis=0)
    px, py = [np.mean(abs(values)**2, axis=0) for values in (x, y)]
    averaged["coherence"] = (np.maximum(abs(complex_power)**2 - (2*px + 2*py - 4)/12, 0) / (px*py)).tolist()

    state = StateManager()
    source(state)
    pair = state.get_spectrum_data("pair").result_identity
    ids = [row["result_id"] for row in pair["inputs"]]
    names = [row["name"] for row in pair["inputs"]]
    assert len(set(ids)) == 2
    for row in pair["inputs"]:
        curve = state.get_lightcurve_data(row["name"])
        np.testing.assert_array_equal(np.asarray(row["time_range"], dtype=np.longdouble),
                                      [curve.time.min(), curve.time.max()])
        assert np.longdouble(row["mjdref"]) == curve.mjdref
    origin = raw.gti[0, 0]
    np.testing.assert_array_equal(np.asarray(pair["parameters"]["analysis_gti"], dtype=np.longdouble),
                                  origin + np.asarray([[1, 8], [12, 20]], dtype=np.longdouble))
    request = {"operation": "averaged_cross_spectrum", "segment_size": 2,
               "lightcurve_names": names, "expected_lightcurve_ids": ids}
    return {"rounded": averaged, "curve": {"request": request, "sources": pair["inputs"], "parameters": pair["parameters"]}}


def _capture_projection(value):
    """The committed renderer fixture was captured on a binary64 clock.

    Compare its decimal time fields at that historical measurement precision;
    native readback above independently checks every exact current time value.
    """
    if isinstance(value, dict):
        return {
            key: (np.asarray(item, dtype=float).tolist()
                  if key in {"time_range", "gti", "effective_gti", "analysis_gti", "mjdref"}
                  and item is not None else _capture_projection(item))
            for key, item in value.items()
        }
    if isinstance(value, list):
        return [_capture_projection(item) for item in value]
    return value


def test_cross_handoff_reference():
    recorded = json.loads(CAPTURE.read_bytes())
    for key, actual in reference().items():
        stable = "dataset_id" if key == "rounded" else "result_id"
        ids = "expected_dataset_ids" if key == "rounded" else "expected_lightcurve_ids"
        for item in (actual, recorded[key]):
            assert [row[stable] for row in item["sources"]] == item["request"][ids]
        # Per-session identifiers are intentionally preserved in the fixture
        # but are different for each independent real generation.
        for first, second in zip(actual["sources"], recorded[key]["sources"], strict=True):
            assert _capture_projection({k: v for k, v in first.items() if k != stable}) == _capture_projection({k: v for k, v in second.items() if k != stable})
        assert {k: v for k, v in actual["request"].items() if k != ids} == {k: v for k, v in recorded[key]["request"].items() if k != ids}
        assert _capture_projection(actual["parameters"]) == _capture_projection(recorded[key]["parameters"])
        if key == "rounded":
            np.testing.assert_array_equal(actual["freq"], recorded[key]["freq"])
            for field in ("time_lags", "coherence"):
                np.testing.assert_allclose(actual[field], recorded[key][field], rtol=2e-13, atol=1e-12)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--write-capture", action="store_true")
    if parser.parse_args().write_capture:
        CAPTURE.write_text(json.dumps(reference(), separators=(",", ":"), allow_nan=False) + "\n")
    else:
        test_cross_handoff_reference()
