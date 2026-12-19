"""Resolve one PCA bin in the desktop. Three photons test precision, not significance."""

import argparse
from hashlib import sha256
from pathlib import Path
from zipfile import ZipFile

import numpy as np
from stingray import Lightcurve
from stingray.crosscorrelation import CrossCorrelation

from models.event_selection import EventSelection
from services.correlation_service import CorrelationService
from services.project_archive import ArrayReader, verify
from services.project_service import decode
from services.state_manager import StateManager
from tests.mission_rxte import load_observation, reference_events


START, STOP = 503797855.03125, 503797855.0625
DT = 2**-15
NAME = "fine_shift"


def check(record, events, ids):
    source = record["provenance"]["input_source"]
    assert source["names"] == ["a", "b"]
    assert source["dataset_ids"] == [ids["a"], ids["b"]]
    assert record["metadata"]["units"] == {"time_lags": "s", "corr": "ct2"}
    assert record["n"] == 1024 and record["dt"] == DT
    assert record["mode"] == "same" and record["norm"] == "none"
    assert record["provenance"]["parameters"]["interval"] == [START, STOP]
    raw = reference_events()
    assert DT == 32 * raw.dt
    curves = []
    for i, (name, mask) in enumerate((("a", raw.pi < 64), ("b", raw.pi >= 64))):
        np.testing.assert_array_equal(events[name].time, raw.time[mask])
        np.testing.assert_array_equal(events[name].pi, raw.pi[mask])
        np.testing.assert_array_equal(events[name].gti, raw.gti)
        assert events[name].mjdref == raw.mjdref
        cut = source["selections"][i]
        assert cut["time_intervals"] == [[START, STOP]]
        times = raw.time[mask & (raw.time >= START) & (raw.time < STOP)]
        assert len(times) == cut["n_events"] == 2 - i
        cells = ((times - START) / DT).astype(int)
        counts = np.bincount(cells, minlength=1024)
        curves.append(Lightcurve(
            START + (np.arange(1024) + 0.5) * DT,
            counts, dt=DT, gti=[[START, STOP]], mjdref=raw.mjdref,
        ))

    direct = CrossCorrelation(*curves, mode="same", norm="none")
    independent = np.correlate(
        *(curve.counts - curve.counts.mean() for curve in curves), mode="same"
    )
    lags = np.arange(-512, 512) * DT
    np.testing.assert_array_equal(direct.time_lags, lags)
    np.testing.assert_array_equal(record["time_lags"], lags)
    # The FFT path and direct sums differ only at floating-point roundoff.
    for values in (direct.corr, record["corr"]):
        np.testing.assert_allclose(values, independent, rtol=0, atol=2e-15)
    np.testing.assert_array_equal(lags[independent == independent.max()], [-DT])
    assert record["time_shift"] == direct.time_shift == -DT


def check_controls(records, ids):
    raw = reference_events()
    start = raw.gti[0, 0]
    for name, dt, norm, names in (
        ("undefined_shift", 32, "variance", ["a", "b"]),
        ("energy_shift", 0.125, "none", ["a", "a"]),
    ):
        record = records[name]
        source = record["provenance"]["input_source"]
        assert source["names"] == names
        assert source["dataset_ids"] == [ids[key] for key in names]
        assert record["mode"] == "same" and record["norm"] == norm and record["dt"] == dt
        normalized = norm == "variance"
        assert record["metadata"]["units"] == {
            "time_lags": "s", "corr": "" if normalized else "ct2"
        }
        low = raw.pi < 64
        if normalized:
            assert source["selections"] == [None, None]
            masks = [low, ~low]
        else:
            masks = []
            for cut, band, n in zip(source["selections"], ([0.5, 2], [2, 10]), (28, 844)):
                assert cut["energy_range_kev"] == band
                mask = low & (raw.energy >= band[0]) & (raw.energy < band[1])
                assert np.count_nonzero(mask) == cut["n_events"] == n
                masks.append(mask)
        size = int((raw.gti[0, 1] - start) // dt)
        edges = start + np.arange(size + 1) * dt
        assert record["provenance"]["parameters"]["interval"] == [start, edges[-1]]
        curves = [
            Lightcurve(
                edges[:-1] + dt / 2, np.diff(np.searchsorted(raw.time[mask], edges)),
                dt=dt, mjdref=raw.mjdref, gti=[[start, edges[-1]]],
            )
            for mask in masks
        ]
        with np.errstate(invalid="ignore"):
            direct = CrossCorrelation(*curves, mode="same", norm=norm)
        np.testing.assert_array_equal(record["time_lags"], direct.time_lags)
        np.testing.assert_array_equal(record["time_lags"], (np.arange(size) - size // 2) * dt)
        if normalized:
            v1, v2 = (np.var(lc.counts) - np.mean(lc.counts_err) ** 2 for lc in curves)
            assert v2 < 0 < v1
            assert np.isnan(direct.corr).all() and record["corr"] == [None] * size
            assert record["time_shift"] is None
            assert any("NaN" in warning for warning in record["warnings"])
        else:
            independent = np.correlate(
                *(lc.counts - lc.counts.mean() for lc in curves), mode="same"
            )
            np.testing.assert_allclose(record["corr"], independent, rtol=0, atol=1e-12)
            np.testing.assert_array_equal(record["corr"], direct.corr)
            assert record["time_shift"] == direct.time_shift == 0


def test_measured_one_bin_shift():
    state = StateManager()
    raw = load_observation(state)
    for name, mask in (("a", raw.pi < 64), ("b", raw.pi >= 64)):
        state.add_event_data(name, raw.apply_mask(mask))
    cut = EventSelection(time_intervals=[[START, STOP]])
    result = CorrelationService(state).cross_correlation(
        "a", "b", DT, selection_1=cut, selection_2=cut, output_name=NAME,
    )
    assert result["success"], result
    assert result["data"]["time_shift"] == -DT
    check(
        state.get_analysis_result(NAME),
        {name: state.get_event_data(name) for name in ("a", "b")},
        {name: state.get_event_identity(name) for name in ("a", "b")},
    )


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("projects", nargs="+", type=Path)
    parser.add_argument("--controls", action="store_true", help="Check both controls in the last project")
    args = parser.parse_args()
    for path in args.projects:
        with ZipFile(path) as archive:
            manifest = verify(archive, allocating=True)
            state = decode(manifest["state"], arrays=ArrayReader(archive, manifest))
        record = state["analysis_results"][NAME]
        check(record, state["event_data"], manifest["event_ids"])
        print(sha256(path.read_bytes()).hexdigest(), record["time_shift"], record["n"])
    if args.controls:
        check_controls(state["analysis_results"], manifest["event_ids"])
        print("Checked normalized and energy-selected results")
