"""Prepare an observation-only project for native mission-clock qualification."""

import argparse
import json
from hashlib import sha256
from pathlib import Path
from zipfile import ZipFile

from astropy import units as u
from astropy.table import Table
import numpy as np
from stingray import AveragedCrossspectrum, AveragedPowerspectrum
from stingray.deadtime.fad import FAD
from stingray.varenergyspectrum import CountSpectrum, CovarianceSpectrum, LagSpectrum, RmsSpectrum

from models.event_selection import EventSelection
from services.data_service import DataService
from services.derived_events import DerivedEventService
from services.project_archive import ArrayReader, verify
from services.project_service import ProjectService, decode
from services.state_manager import StateManager
from services.stored_results import list_stored_records
from tests.mission_astrosat import SHA256, detector_pair
from tests.mission_rxte import observed_window, reference_events
from tests.mission_session import _start_session, grant
from tests.test_deadtime_mission_clock import _independent_fractional_fad, _relative
from tests.test_energy_mission_clock import BANDS, DT, DURATION, FREQUENCIES, _independent


def sources():
    state = StateManager()
    for name, stream in zip(("laxpc_1", "laxpc_2"), detector_pair(), strict=True):
        state.add_event_data(name, stream)
    events = reference_events()
    start = events.gti[0, 0]
    selected = events.apply_mask((events.time >= start) & (events.time < start + 96))
    selected.gti = np.array([[start, start + 96]])
    state.add_event_data("m82_96s", selected)
    state.add_event_data("m82_64s", observed_window())
    for name, band in (("soft_pcu2", (0, 64)), ("hard_pcu2", (64, 256))):
        result = DerivedEventService(state).derive_filtered(
            "m82_64s", EventSelection(pi_range=band), name
        )
        assert result["success"], result["message"]
    return state


def prepare(destination):
    _start_session()
    result = ProjectService(sources()).save(
        str(destination), grant(destination, "write"), {}
    )
    assert result["success"], result["message"]
    print(destination)


def read(path):
    with ZipFile(path) as archive:
        manifest = verify(archive, allocating=True)
        reader = ArrayReader(archive, manifest)
        state = decode(manifest["state"], arrays=reader)
        views = decode(manifest["renderer"], arrays=reader)
    print(path.name, sha256(path.read_bytes()).hexdigest(), manifest["stingray_version"])
    return manifest["event_ids"], state, views


def compare(actual, expected):
    np.testing.assert_allclose(
        np.asarray(actual, dtype=float), expected, rtol=2e-12, atol=2e-14, equal_nan=True
    )


def check(path, *, deadtime_capture=None):
    ids, state, views = read(path)
    original, _, _ = read(path.with_name("fft-input.srproj"))
    assert ids == original
    expected = sources()
    for name in ids:
        for field in ("time", "energy", "detector_id", "gti", "timesys", "mjdref", "dt", "pi"):
            np.testing.assert_array_equal(
                getattr(state["event_data"][name], field), getattr(expected.get_event_data(name), field)
            )
    records = state["analysis_results"]
    pair = [ids["laxpc_1"], ids["laxpc_2"]]
    a, b = detector_pair()
    origin = a.gti[0, 0]
    dt = float(20 * a.dt)
    segment = 24 * dt
    local = [_relative(stream, origin) for stream in (a, b)]
    independent = _independent_fractional_fad(a, b, dt, 24, 3)
    direct = FAD(*local, segment, dt=dt, norm="frac", smoothing_length=3, strict=False)
    direct_model = AveragedPowerspectrum.from_events(
        local[1], dt=dt, segment_size=segment, norm="leahy"
    )
    corrected = direct_model.deadtime_correct(
        dead_time=4 * a.dt, rate=537 / (39 * segment), limit_k=12
    )
    for name, label in (("crab_model", "Dead-time PDS Correction"), ("crab_fad", "FAD Correction")):
        record, view = records[name], views[label]
        provenance = record["provenance"]
        assert view["resultIdentity"]["resultId"] == provenance["result_id"]
        source = provenance["input_source"]
        params = provenance["parameters"]
        request = view["resultInputs"]
        assert record["metadata"]["units"]["freq"] == "Hz"
        assert float(params["fft_origin_s"]) == origin
        assert request["dt"] == params["dt"] == dt
        compare([request["segment_size"], params["segment_size"]], segment)
        assert request["output_name"] == params["output_name"] == name
        if name == "crab_fad":
            assert request["expected_dataset_ids"] == source["dataset_ids"] == pair
            assert params["norm"] == "frac" and params["smoothing_length"] == 3
            assert record["n_segments"] == 34 and record["is_compliant"] is False
            for key, value in independent.items():
                compare(record[key], value)
                compare(view["result"][key], value)
            for key in ("freq", "pds1", "pds2", "ptot"):
                compare(record[key], direct[key])
            compare(record["cs"], abs(direct["cs"]))
            compare(record["cs_real"], direct["cs"].real)
            compare(record["fad_delta"], direct.meta["fad_delta"])
        else:
            assert request["expected_dataset_id"] == source["dataset_id"] == pair[1]
            assert params["norm"] == "leahy" and params["limit_k"] == 12
            assert params["dead_time"] == 4 * a.dt and params["background_rate"] == 0
            assert record["n_events"] == 537 and record["n_segments"] == 39
            compare(record["rate"], 537 / (39 * segment))
            for item in (record, view["result"]):
                compare(item["freq"], direct_model.freq)
                compare(item["power_uncorrected"], direct_model.power)
                compare(item["power_corrected"], corrected.power)
                compare(item["power_model"], 2 * direct_model.power / corrected.power)
        print(name, provenance["result_id"], len(record["freq"]), "bins")


    if deadtime_capture:
        # Keep only verified native views and their actual selector entries.
        _start_session()
        reopened = StateManager()
        loaded = ProjectService(reopened).reopen(str(path), grant(path, "read"))
        assert loaded["success"], loaded["message"]
        events = DataService(reopened).list_event_lists()["data"]
        events = [row for row in events if row["dataset_id"] in pair]
        assert {row["dataset_id"] for row in events} == set(pair)
        labels = ("Dead-time PDS Correction", "FAD Correction")
        assert records["crab_fad"]["provenance"]["parameters"]["fad_tolerance"] == 0.05
        capture = {
            "observation_sha256": SHA256,
            "events": events,
            "views": {label: views[label] for label in labels},
            "listing": list_stored_records(reopened),
        }
        # The reopened workspace here is a separate in-memory copy.
        assert reopened.remove_analysis_result("crab_model")
        capture["after_removal"] = list_stored_records(reopened)
        with deadtime_capture.open("x", encoding="utf-8") as output:
            json.dump(capture, output, allow_nan=False, indent=2)
            output.write("\n")
        return

    check_pair(state, views, pair, local, origin, dt, segment)
    check_energy(state, views, ids["m82_96s"])


def check_pair(state, views, pair, local, origin, dt, segment):
    direct = AveragedCrossspectrum.from_events(
        *local, dt=dt, segment_size=segment, norm="leahy", silent=True
    )
    stored = state["spectrum_data"]["crab_cross"]
    np.testing.assert_allclose(stored.power, direct.power, rtol=2e-12, atol=2e-14)
    np.testing.assert_array_equal(stored.gti, state["event_data"]["laxpc_1"].gti)
    for label, name in (("Averaged Cross Spectrum", "crab_cross"),
                        ("Time Lags", "crab_lags"), ("Coherence", "crab_coh")):
        view = views[label]
        request = view["resultInputs"]
        assert request["output_name"] == name
        assert request["expected_dataset_ids"] == pair
        assert request["dt"] == dt
        compare(request["segment_size"], segment)
        if name == "crab_cross":
            identity = stored.result_identity
            compare(view["result"]["power"], np.abs(direct.power))
            compare(view["result"]["power_phase"], np.angle(direct.power))
            compare(view["result"]["freq"], direct.freq)
        else:
            rec = state["analysis_results"][name]
            identity = rec["provenance"]
            assert identity["input_source"]["dataset_ids"] == pair
            if name == "crab_lags":
                first, second = direct.time_lag(), direct.phase_lag()
                fields = ("time_lags", "phase_lags")
            else:
                first, second = direct.raw_coherence(), direct.intrinsic_coherence()
                fields = ("coherence", "intrinsic_coherence")
            for obj in (rec, view["result"]):
                compare(obj["freq"], direct.freq)
                assert obj["n_segments"] == direct.m == 34
                for field, (v, err) in zip(fields, (first, second), strict=True):
                    compare(obj[field], np.where(np.isfinite(v), v, np.nan))
                    compare(obj[field + "_err"], np.where(np.isfinite(err), err, np.nan))
        assert float(identity["parameters"]["fft_origin_s"]) == origin
        assert identity["result_id"] == view["resultIdentity"]["resultId"]
        print(name, identity["result_id"], len(direct.freq), "bins")


def check_energy(state, views, dataset):
    events = state["event_data"]["m82_96s"]
    origin = events.gti[0, 0]
    local = _relative(events, origin)
    independent = _independent(local)
    for label, name in (("Variable Energy Spectrum", "m82_energy"),
                        ("Averaged Covariance Spectrum", "m82_avgcov")):
        view = views[label]
        record = state["analysis_results"][name]
        identity = record["provenance"]
        assert identity["result_id"] == view["resultIdentity"]["resultId"]
        assert identity["input_source"]["dataset_id"] == dataset
        assert view["resultInputs"]["expected_dataset_id"] == dataset
        params = identity["parameters"]
        assert float(params["fft_origin_s"]) == origin
        assert params["bin_time"] == DT and params["segment_size"] == DURATION
        assert [params["freq_min"], params["freq_max"]] == FREQUENCIES
        assert (params["energy_min"], params["energy_max"], params["n_bands"]) == BANDS[:3]
        assert not params["log_bands"] and params["ref_band"] is None
        assert record["n_segments_hint"] == 40
        options = dict(energy_spec=BANDS, bin_time=DT, segment_size=DURATION,
                       freq_interval=FREQUENCIES)
        if name == "m82_energy":
            for key, direct in (("counts", CountSpectrum(local, BANDS)),
                                ("rms", RmsSpectrum(local, **options)),
                                ("lag", LagSpectrum(local, **options))):
                compare(record[key], independent[key])
                compare(record["energy"], direct.energy)
                compare(record[key], direct.spectrum)
                compare(record[key + "_error"], direct.spectrum_error)
                compare(view["result"][key]["spectrum"], direct.spectrum)
                compare(view["result"][key]["error"], direct.spectrum_error)
        else:
            direct = CovarianceSpectrum(local, norm="abs", **options)
            assert record["metadata"]["units"]["spectrum"] == "ct / s"
            compare(record["spectrum"], independent["covariance"])
            for obj in (record, view["result"]):
                compare(obj["energy"], direct.energy)
                compare(obj["spectrum"], direct.spectrum)
                compare(obj["spectrum_error"], direct.spectrum_error)
        print(name, identity["result_id"], "2 bands")


def check_reopened(path):
    """Compare new results with the preserved native project and ECSV."""
    ids, state, views = read(path)
    old_ids, previous, _ = read(path.with_name("fft-combined.srproj"))
    assert ids == old_ids
    records = state["analysis_results"]
    for name, old in previous["analysis_results"].items():
        assert records[name] == old
    for name, label, fields in (
        ("crab_fad", "FAD Correction", ("freq", "pds1", "pds2", "ptot", "cs", "cs_real")),
        ("crab_model", "Dead-time PDS Correction",
         ("freq", "power_uncorrected", "power_model", "power_corrected")),
        ("m82_energy", "Variable Energy Spectrum",
         ("energy", "rms", "rms_error", "counts", "counts_error", "lag", "lag_error")),
    ):
        new_name = name + ("_rechecked" if name == "m82_energy" else "_units")
        new, old = records[new_name], records[name]
        identity = new["provenance"]["result_id"]
        assert identity == views[label]["resultIdentity"]["resultId"]
        assert identity != old["provenance"]["result_id"]
        assert new["provenance"]["input_source"] == old["provenance"]["input_source"]
        for field in fields:
            np.testing.assert_array_equal(new[field], old[field])
        if name == "m82_energy":
            assert any("overlap the reference" in w for w in new["warnings"])
            assert not any("coherence is zero" in w for w in new["warnings"])
        else:
            power_unit = u.one if name == "crab_model" else u.Hz**-1
            for field in fields:
                assert u.Unit(new["metadata"]["units"][field]) == (
                    u.Hz if field == "freq" else power_unit
                )
        print(new_name, identity)
    table = Table.read(path.with_name("crab_fad_units.ecsv"))
    fad = records["crab_fad_units"]
    assert table.colnames == ["freq", "pds1", "pds2", "ptot", "cs", "cs_real"]
    for field in table.colnames:
        assert table[field].unit == (u.Hz if field == "freq" else u.Hz**-1)
        np.testing.assert_array_equal(table[field], fad[field])
    assert table.meta["provenance"]["result_id"] == fad["provenance"]["result_id"]
    print("All saved values and ECSV units match")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    action = parser.add_mutually_exclusive_group(required=True)
    action.add_argument("--prepare", type=Path)
    action.add_argument("--check", type=Path)
    action.add_argument("--reopened", type=Path)
    parser.add_argument("--deadtime-capture", type=Path,
                        help="With --check, verify only the two dead-time views and save new JSON")
    args = parser.parse_args()
    if args.deadtime_capture and not args.check:
        parser.error("--deadtime-capture requires --check")
    if args.prepare:
        prepare(args.prepare.resolve())
    elif args.reopened:
        check_reopened(args.reopened.resolve())
    else:
        check(args.check.resolve(), deadtime_capture=args.deadtime_capture)
