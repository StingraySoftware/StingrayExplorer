"""Replay both desktop Z² grids. Use --prepare to create the RXTE input.

Use --catalog with the verified output project to capture renderer inputs.
"""

import argparse
from decimal import Decimal, localcontext
import json
from pathlib import Path
import zipfile

from astropy import units as u
from astropy.table import Table
import numpy as np
import stingray
from stingray.pulse.pulsar import pulse_phase, z_n_events

from services.project_archive import ArrayReader, verify
from services.project_service import ProjectService, decode
from services.state_manager import StateManager
from tests.mission_rxte import SHA256, reference_events
from tests.mission_session import _start_session, grant


def observation():
    raw = reference_events()
    origin = raw.gti[0, 0]
    t = raw.time - origin
    # Conditional phase cut for sign and coherence tests only.
    take = (t >= 0) & (t < 64) & (abs((8 * t - .0005 * t**2) % 1 - .125) < .01)
    coherent = raw.apply_mask(take)
    coherent.gti = origin + np.array([[0, 64]])
    assert len(coherent.time) == 44
    # The 21st photon lies exactly on the excluded boundary.
    end = float(raw.time[20])
    with localcontext() as context:
        context.prec = 60
        start = float(Decimal.from_float(end) - Decimal("0.9"))
        edges = [float(Decimal.from_float(start) + Decimal("0.3") * i) for i in range(4)]
    assert edges[-1] == end and edges[0] > origin
    raw.gti = np.array([[start, end]])
    return {"m82_window": raw, "m82_phase": coherent}, edges


def prepare(destination):
    _start_session()
    state = StateManager()
    sources, _ = observation()
    for name, events in sources.items():
        state.add_event_data(name, events)
    saved = ProjectService(state).save(str(destination), grant(destination, "write"), {})
    assert saved["success"], saved["message"]


def check(project, exported, catalog=None):
    with zipfile.ZipFile(project) as archive:
        manifest = verify(archive, allocating=True)
        state = decode(manifest["state"], arrays=ArrayReader(archive, manifest))
    sources, edges = observation()
    grids = {"observation_sha256": SHA256}
    print("Archive", manifest["stingray_version"], "direct", stingray.__version__)
    for name, events in sources.items():
        saved = state["event_data"][name]
        for attr in ("time", "gti", "energy", "pi", "detector_id", "mjdref", "timesys", "timeref", "dt"):
            np.testing.assert_array_equal(getattr(saved, attr), getattr(events, attr))
        moving = name == "m82_phase"
        mode = "acceleration" if moving else "transient"
        data = state["analysis_results"]["m82_" + mode]
        assert data["dataset_id"] == manifest["event_ids"][name]
        assert data["mode"] == mode and data["nharm"] == 2
        params = data["provenance"]["parameters"]
        assert params["window_convention"] == "[start, stop)"
        assert params["expected_event_list_id"] == data["dataset_id"]
        frequency = np.linspace(7.95, 8.05, 5)
        if moving:
            accelerations = np.linspace(-37474.05725, 74948.1145, 7)
            assert Decimal(data["reference_time"]) == Decimal.from_float(float(events.gti[0, 0]))
            np.testing.assert_array_equal(data["acceleration"], np.repeat(accelerations, 5))
            assert data["best_index"] == 22
            assert data["metadata"]["units"]["fdot"] == "Hz / s"
        else:
            assert params["window_s"] == .3
            accelerations = np.zeros(3)
            np.testing.assert_array_equal(np.array(data["windows"], float),
                                          np.column_stack((edges[:-1], edges[1:])))
            assert data["photons"][::5] == [13, 0, 7]
            table = Table.read(exported, format="ascii.ecsv")
            assert table.meta["windows"] == data["windows"]
            assert table.meta["provenance"] == data["provenance"]
            assert table["freq"].unit == u.Hz and table["photons"].unit == u.ct
            for key in ("freq", "row", "photons"):
                np.testing.assert_array_equal(table[key], data[key])
            np.testing.assert_array_equal(np.ma.getmaskarray(table["statistic"]),
                                          [v is None for v in data["statistic"]])
            np.testing.assert_array_equal(table["statistic"].compressed(),
                                          [v for v in data["statistic"] if v is not None])
        np.testing.assert_array_equal(data["row"], np.repeat(np.arange(len(accelerations)), 5))
        np.testing.assert_array_equal(data["freq"], np.tile(frequency, len(accelerations)))
        error = 0.
        for row, acceleration in enumerate(accelerations):
            lo, hi = events.gti[0] if moving else edges[row:row+2]
            times = events.time[(events.time >= lo) & (events.time < hi)] - lo
            for col, f in enumerate(frequency):
                idx = row * 5 + col
                assert data["photons"][idx] == len(times)
                actual = data["statistic"][idx]
                if len(times) < 2:
                    assert actual is None
                    continue
                drift = -float(f) * (float(acceleration) / 299792458)
                if moving:
                    assert data["fdot"][idx] == drift
                direct = pulse_phase(times.astype(float), float(f), drift)
                assert actual == z_n_events(direct, 2)
                phase = times * f - .5 * f * acceleration * times**2 / 299792458
                score = sum(abs(np.exp(2j * np.pi * h * phase).sum())**2 for h in (1, 2))
                error = max(error, abs(actual - 2 * score / len(times)))
        assert error < 1e-9
        best = data["best_index"]
        assert best == np.nanargmax(np.array(data["statistic"], float))
        print(mode, data["provenance"]["result_id"], best, data["statistic"][best], "error", error)
        grids[mode] = {k: data[k] for k in ("freq", "statistic", "row", "windows")}
        if moving:
            grids[mode].update(acceleration=data["acceleration"], epoch=data["reference_time"])
    if catalog:
        with catalog.open("x") as stream:
            json.dump(grids, stream, indent=2, allow_nan=False)
            stream.write("\n")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("project", type=Path)
    parser.add_argument("exported", type=Path, nargs="?")
    parser.add_argument("--prepare", action="store_true")
    parser.add_argument("--catalog", type=Path)
    args = parser.parse_args()
    if args.prepare:
        prepare(args.project)
    elif args.exported:
        check(args.project, args.exported, args.catalog)
    else:
        parser.error("Pass the transient ECSV or use --prepare")
