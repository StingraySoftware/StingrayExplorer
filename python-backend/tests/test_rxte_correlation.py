"""Lag ambiguity in observed RXTE PCA channels, including genuinely constant counts."""

import argparse
from hashlib import sha256
import json
from pathlib import Path
from zipfile import ZipFile

import numpy as np
import pytest
from stingray import Lightcurve
from stingray.crosscorrelation import AutoCorrelation, CrossCorrelation

from models.event_selection import EventSelection
from services.correlation_service import CorrelationService
from services.project_archive import ArrayReader, verify
from services.project_service import decode
from services.state_manager import StateManager
from tests.mission_rxte import load_observation, reference_events


@pytest.mark.parametrize("kind", ["constant", "tied", "unique"])
def test_peak_identifiability(kind):
    state = StateManager()
    load_observation(state)
    service = CorrelationService(state)
    verify_peak(kind, service=service, state=state)


def verify_peak(kind, *, service=None, state, event_ids=None):
    events = reference_events()
    dt, bands = {
        "constant": (32, [(197, 198)]),
        "tied": (24, [(25, 26), (26, 27)]),
        "unique": (0.125, [(0, 64), (64, 256)]),
    }[kind]
    start, stop = events.gti[0]
    n = int((stop - start) // dt)
    edges = start + np.arange(n + 1) * dt
    curves = []
    for lo, hi in bands:
        times = events.time[(events.pi >= lo) & (events.pi < hi)]
        counts = np.diff(np.searchsorted(times, edges))
        curves.append(Lightcurve(
            edges[:-1] + dt / 2, counts, dt=dt, mjdref=events.mjdref,
            gti=edges[[[0, -1]]],
        ))
    selections = [EventSelection(pi_range=band) for band in bands]
    if kind == "constant":
        np.testing.assert_array_equal(curves[0].counts, [1, 1, 1])
        direct = AutoCorrelation(curves[0], mode="full")
    else:
        direct = CrossCorrelation(*curves, mode="full", norm="none")
    if service is None:
        saved = data = state["analysis_results"][f"rxte_{kind}"]
        provenance = data["provenance"]
        assert provenance["result_id"]
        source = provenance["input_source"]
        inputs = ["a", "b"] if kind == "unique" else ["a", "a"]
        assert source["names"] == inputs
        assert source["dataset_ids"] == [event_ids[key] for key in inputs]
        assert saved["metadata"]["units"]["time_lags"] == "s"
        assert data["dt"] == dt and data["norm"] == "none" and data["mode"] == "full"
        if kind == "tied":
            np.testing.assert_array_equal([s["pi_range"] for s in source["selections"]], bands)
        else:
            assert source["selections"] == [None, None]
    else:
        if kind == "constant":
            response = service.auto_correlation(
                "m82", dt, mode="full", selection=selections[0], output_name=kind
            )
        else:
            response = service.cross_correlation(
                "m82", "m82", dt, mode="full", selection_1=selections[0],
                selection_2=selections[1], output_name=kind,
            )
        assert response["success"], response
        data = response["data"]
        saved = state.get_analysis_result(kind)
    assert saved["warnings"] == data["warnings"]
    assert saved["time_shift"] == data["time_shift"]
    lags = np.arange(1 - n, n)
    x, y = [curve.counts - curve.counts.mean() for curve in (curves[0], curves[-1])]
    independent = np.array([
        np.dot(x[max(0, lag):min(n, n + lag)], y[max(0, -lag):min(n, n - lag)])
        for lag in lags
    ])
    np.testing.assert_array_equal(data["time_lags"], direct.time_lags)
    np.testing.assert_array_equal(data["time_lags"], lags * dt)
    np.testing.assert_array_equal(data["corr"], direct.corr)
    np.testing.assert_allclose(data["corr"], independent, atol=1e-11, rtol=1e-13)
    peaks = lags[independent == independent.max()] * dt
    assert direct.time_shift == peaks[0]
    if kind == "unique":
        np.testing.assert_array_equal(peaks, [-11.875])
        assert data["time_shift"] == direct.time_shift
    else:
        np.testing.assert_array_equal(
            peaks, [-64, -32, 0, 32, 64] if kind == "constant" else [-48, 48]
        )
        assert data["time_shift"] is None, (kind, data["time_shift"])
        assert any("no unique" in w.lower() for w in saved["warnings"])
    assert saved["provenance"]["parameters"]["interval"] == [float(start), float(edges[-1])]
    if kind == "constant":
        assert saved["provenance"]["parameters"]["source_interval"] == [float(start), float(stop)]


@pytest.mark.parametrize("channel, dt, norm", [
    (67, 4, "none"), (67, 4, "variance"), (141, 1 / 32, "none"),
])
def test_peak_roundoff(channel, dt, norm):
    """Integer photon sums distinguish exact ties from close resolved peaks."""
    state = StateManager()
    load_observation(state)
    raw = reference_events()
    start, stop = raw.gti[0]
    n = int((stop - start) // dt)
    edges = start + np.arange(n + 1) * dt
    curves, centered, cuts = [], [], []
    for p in (channel, channel + 1):
        times = raw.time[raw.pi == p]
        counts = np.diff(np.searchsorted(times, edges))
        # n * (counts - mean) is exactly integral. Even the worst possible
        # product sum here is comfortably below int64 overflow.
        assert n <= 3168 and counts.sum() <= 30
        centered.append(counts * n - counts.sum())
        curves.append(Lightcurve(
            edges[:-1] + dt / 2, counts, dt=dt, mjdref=raw.mjdref,
            gti=[[start, edges[-1]]],
        ))
        cuts.append(EventSelection(pi_range=(p, p + 1)))
    scores = np.correlate(*centered, mode="full")
    direct = CrossCorrelation(*curves, mode="full", norm=norm)
    service = CorrelationService(state)
    result = service.cross_correlation(
        "m82", "m82", dt, mode="full", norm=norm, selection_1=cuts[0],
        selection_2=cuts[1], output_name="roundoff",
    )
    assert result["success"], result
    data = result["data"]
    np.testing.assert_array_equal(data["time_lags"], np.arange(1 - n, n) * dt)
    np.testing.assert_array_equal(data["time_lags"], direct.time_lags)
    np.testing.assert_array_equal(data["corr"], direct.corr)
    if norm == "none":
        np.testing.assert_allclose(data["corr"], scores / n**2, atol=1e-14, rtol=0)
    peaks = np.flatnonzero(scores == scores.max())
    saved = state.get_analysis_result("roundoff")
    view = service.inspect_stored("roundoff", result["stored_result"]["result_id"])
    assert view["success"], view
    for record in (data, saved, view["data"]):
        if channel == 67:
            np.testing.assert_array_equal(direct.time_lags[peaks], [16, 48])
            assert scores.max() == 4944
            assert np.isfinite(direct.corr).all()
            assert record["time_shift"] is None
            assert any("no unique" in warning for warning in record["warnings"])
        else:
            # A default np.isclose would falsely suppress this distinct maximum.
            np.testing.assert_array_equal(np.sort(scores)[-2:], [9975012, 9975086])
            assert len(peaks) == 1
            assert record["time_shift"] == direct.time_shift == -2761 * dt


def test_undefined_variance_shift_keeps_lags_and_warning():
    state = StateManager()
    load_observation(state)
    result = CorrelationService(state).cross_correlation(
        "m82", "m82", 32, norm="variance",
        selection_1=EventSelection(pi_range=(0, 64)),
        selection_2=EventSelection(pi_range=(64, 256)),
    )
    assert result["success"], result
    data = result["data"]
    # Measured 32 s bins [636,519,569] and [505,545,537] have opposite
    # signs of noise-subtracted variance, so their product has no real root.
    assert data["time_lags"] == [-32, 0, 32]
    assert data["corr"] == [None] * 3 and data["time_shift"] is None
    assert any("NaN" in warning for warning in data["warnings"])
    assert any("negative" in warning for warning in data["warnings"])


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("project")
    parser.add_argument("--history", type=Path)
    parser.add_argument("--export", type=Path)
    args = parser.parse_args()
    with ZipFile(args.project) as archive:
        manifest = verify(archive, allocating=True)
        state = decode(manifest["state"], arrays=ArrayReader(archive, manifest))
    if args.history:
        with ZipFile(args.history) as archive:
            later = verify(archive, allocating=True)
            reopened = decode(later["state"], arrays=ArrayReader(archive, later))
        assert manifest["event_ids"] == later["event_ids"]
        for name in ("rxte_unique", "rxte_tied"):
            assert reopened["analysis_results"][name] == state["analysis_results"][name]
    if args.export:
        payload = args.export.read_bytes()
        document = json.loads(payload)
        expected = state["analysis_results"]["rxte_unique"]
        assert document["object_name"] == "rxte_unique"
        assert document["row_count"] == expected["n"]
        assert document["column_units"] == {"time_lags": "s", "corr": "ct2"}
        assert document["columns"] == {key: expected[key] for key in ("time_lags", "corr")}
        for key in ("provenance", "selections", "warnings", "time_shift", "mode", "norm", "dt"):
            assert document["metadata"][key] == expected[key]
        print("Verified earlier result", sha256(payload).hexdigest())
    raw = reference_events()
    for name, mask in (("a", raw.pi < 64), ("b", raw.pi >= 64)):
        band = state["event_data"][name]
        np.testing.assert_array_equal(band.time, raw.time[mask])
        np.testing.assert_array_equal(band.pi, raw.pi[mask])
        np.testing.assert_array_equal(band.gti, raw.gti)
        assert band.mjdref == raw.mjdref and band.timesys.upper() == "TDB"
    identities = set()
    for kind in ("unique", "tied"):
        verify_peak(kind, state=state, event_ids=manifest["event_ids"])
        result = state["analysis_results"][f"rxte_{kind}"]
        identity = result["provenance"]["result_id"]
        identities.add(identity)
        print(kind, manifest["stingray_version"], identity, result["n"], result["time_shift"])
    assert len(identities) == 2
