"""Independent numerical readback of genuine packaged Linux FAD/M82 artifacts."""

import argparse
import hashlib
import json
from pathlib import Path
from zipfile import ZipFile

from astropy import units as u
from astropy.table import Table
import numpy as np
import stingray
from stingray import Powerspectrum

from services.project_archive import ArrayReader, verify
from services.project_service import decode
from tests.extended_precision import rebuild_column
from tests.mission_rxte import SHA256 as M82_SHA256, reference_events
from tests.test_nustar_deadtime import CASES, NAS, _selected_reference

FIELDS = ("freq", "pds1", "pds2", "ptot", "cs", "cs_real")
OBSERVATION = "10002007001"


def digest(path):
    with path.open("rb") as stream:
        return hashlib.file_digest(stream, "sha256").hexdigest()


def read(path):
    with ZipFile(path) as archive:
        manifest = verify(archive, allocating=True)
        reader = ArrayReader(archive, manifest)
        state = decode(manifest["state"], arrays=reader)
        views = decode(manifest["renderer"], arrays=reader)
    return manifest, state, views


def compare(actual, expected, label, rtol=2e-12, atol=2e-14):
    np.testing.assert_allclose(actual, expected, rtol=rtol, atol=atol, err_msg=label)
    return float(np.max(np.abs(np.asarray(actual) - np.asarray(expected))))


def check_m82(directory, evidence):
    case = evidence["cases"]["bundled_m82"]
    path = directory / case["archive"]
    assert digest(path) == case["sha256"]
    manifest, state, views = read(path)
    raw = reference_events()
    events = state["event_data"]["m82_bundled"]
    for key in (
        "time",
        "energy",
        "pi",
        "detector_id",
        "gti",
        "mjdref",
        "dt",
        "timesys",
        "timeref",
        "ephem",
    ):
        np.testing.assert_array_equal(
            getattr(events, key), getattr(raw, key), err_msg=key
        )
    assert evidence["sample_sha256"] == M82_SHA256 and len(events.time) == 3518
    source_id = manifest["event_ids"]["m82_bundled"]
    lc = state["lightcurve_data"]["m82_bundled_lc"]
    direct_lc = raw.to_lc(dt=0.125)
    start = raw.gti[0, 0]
    edges = start + np.arange(793) * 0.125
    counts = np.diff(np.searchsorted(raw.time, edges))
    assert len(counts) == 792 and counts.sum() == 3415
    np.testing.assert_array_equal(lc.time, edges[:-1] + 0.0625)
    for key in ("time", "counts", "counts_err"):
        np.testing.assert_array_equal(
            getattr(lc, key), getattr(direct_lc, key), err_msg=key
        )
    np.testing.assert_array_equal(lc.counts, counts)
    np.testing.assert_array_equal(lc.gti, [[start, start + 99]])
    np.testing.assert_array_equal(
        case["lightcurve"]["time"], np.asarray(lc.time, dtype=np.float64)
    )
    np.testing.assert_array_equal(
        case["lightcurve"]["counts"], np.asarray(lc.counts, dtype=np.float64)
    )
    assert lc.result_identity["result_id"] == case["lightcurve"]["result_id"]
    assert lc.result_identity["inputs"][0]["dataset_id"] == source_id
    power = state["spectrum_data"]["m82_bundled_power"]
    # Explorer constructs a GTI-anchored Lightcurve before its periodogram.
    direct = Powerspectrum(direct_lc, norm="leahy")
    freq = np.fft.rfftfreq(len(counts), d=0.125)[1:-1]
    expected = 2 * np.abs(np.fft.rfft(counts)[1:-1]) ** 2 / counts.sum()
    errors = expected  # A single Leahy periodogram has power/sqrt(M), M=1.
    assert len(freq) == 395
    power_errors = {
        key: compare(getattr(power, key), value, "M82 independent " + key, atol=1e-12)
        for key, value in (("freq", freq), ("power", expected), ("power_err", errors))
    }
    for key in ("freq", "power", "power_err"):
        compare(
            getattr(power, key), getattr(direct, key), "M82 direct " + key, atol=1e-12
        )
    np.testing.assert_array_equal(
        case["power"]["freq"], np.asarray(power.freq, dtype=np.float64)
    )
    np.testing.assert_array_equal(
        case["power"]["power"], np.asarray(power.power, dtype=np.float64)
    )
    assert power.result_identity["result_id"] == case["power"]["result_id"]
    assert power.result_identity["inputs"][0]["dataset_id"] == source_id
    assert (
        views["Power Spectrum"]["resultIdentity"]["resultId"]
        == power.result_identity["result_id"]
    )
    return {
        "event_id": source_id,
        "lightcurve_id": lc.result_identity["result_id"],
        "power_id": power.result_identity["result_id"],
        "photons": len(events.time),
        "binned_photons": int(counts.sum()),
        "bins": len(counts),
        "frequencies": len(freq),
        "max_independent_error": power_errors,
        "saved_stingray": manifest["stingray_version"],
    }


def check_vela(folder, directory, evidence, reference_path):
    receipt = json.loads((folder / "source-project-receipt.json").read_text())
    original = folder / "vela-measured-input.srproj"
    assert (
        digest(original)
        == receipt["project_sha256"]
        == evidence["source_project_sha256"]
    )
    initial, state_in, _ = read(original)
    case = CASES[OBSERVATION]
    reference = json.loads(reference_path.read_text())
    names = ("FPA-aperture", "FPB-aperture")
    inputs = [state_in["event_data"][name] for name in names]
    expected, direct, selected = _selected_reference(inputs, case)
    for field in FIELDS:
        compare(expected[field], reference["data"][field], "NAS reference " + field)
    capture = evidence["cases"]["vela_fad"]
    data = capture["data"]
    identity = capture["result_id"]
    pair = [initial["event_ids"][name] for name in names]
    assert capture["request"]["expected_dataset_ids"] == pair
    assert data["n_segments"] == case["segments"] == 32 and data["is_compliant"]
    assert (
        len(data["freq"]) == 8191
        and tuple(len(times) for times in selected) == case["counts"]
    )
    assert (
        data["dt"] == case["dt"]
        and data["segment_size"] == case["segment"]
        and data["norm"] == "frac"
    )
    assert (
        data["smoothing_length"] == case["sigma"]
        and abs(data["fad_delta"] - reference["fad_delta"]) < 2e-14
    )
    assert not any(
        key in data
        for key in ("pds1_err", "pds2_err", "ptot_err", "cs_err", "cs_real_err")
    )
    maxima = {}
    for field in FIELDS:
        direct_field = (
            direct["cs"].real
            if field == "cs_real"
            else (np.abs(direct["cs"]) if field == "cs" else direct[field])
        )
        compare(data[field], direct_field, "native/direct " + field)
        maxima[field] = compare(
            data[field], expected[field], "native/independent " + field
        )
    for record, len_times in zip(data["selections"], case["counts"], strict=True):
        assert record["n_events"] == len_times and record["energy_range_kev"] == [3, 79]
        np.testing.assert_array_equal(
            np.asarray(record["effective_gti"], dtype=np.longdouble), [case["gti"]]
        )
    assert any("TT LOCAL" in line for line in data["warnings"]) and any(
        "livetime" in line for line in data["warnings"]
    )
    saved, reopened = (
        evidence["cases"][key] for key in ("vela_archive", "vela_reopened")
    )
    expected_ids = dict(initial["event_ids"])
    expected_events = dict(state_in["event_data"])
    sample_state = None
    if "bundled_m82" in evidence["cases"]:
        # Open Project intentionally merges the current scientific workspace.
        # The first-run sample was saved before opening the Vela source, and
        # both sources must remain present with exact original identities.
        sample_manifest, sample_state, _ = read(
            directory / evidence["cases"]["bundled_m82"]["archive"]
        )
        expected_ids.update(sample_manifest["event_ids"])
        expected_events.update(sample_state["event_data"])
    records = []
    for item in (saved, reopened):
        path = directory / item["archive"]
        assert digest(path) == item["sha256"]
        manifest, state, views = read(path)
        assert manifest["event_ids"] == expected_ids
        assert state["event_data"].keys() == expected_events.keys()
        for name, actual in state["event_data"].items():
            before = expected_events[name]
            for field in (
                "time",
                "pi",
                "energy",
                "detector_id",
                "gti",
                "x",
                "y",
                "prior",
                "mjdref",
                "timesys",
                "timeref",
                "mission",
                "instr",
            ):
                np.testing.assert_array_equal(
                    getattr(actual, field, None),
                    getattr(before, field, None),
                    err_msg=name + " " + field,
                )
            assert getattr(actual, "event_lineage", None) == getattr(
                before, "event_lineage", None
            )
        if sample_state is not None:
            for catalogue, name, fields in (
                (
                    "lightcurve_data",
                    "m82_bundled_lc",
                    ("time", "counts", "counts_err", "gti", "mjdref", "dt"),
                ),
                (
                    "spectrum_data",
                    "m82_bundled_power",
                    ("freq", "power", "power_err", "df"),
                ),
            ):
                before = sample_state[catalogue][name]
                after = state[catalogue][name]
                for field in fields:
                    np.testing.assert_array_equal(
                        getattr(after, field), getattr(before, field)
                    )
                assert after.result_identity == before.result_identity
        record = state["analysis_results"]["vela_measured_fad"]
        records.append(record)
        provenance = record["provenance"]
        source = provenance["input_source"]
        params = provenance["parameters"]
        assert provenance["result_id"] == identity == item["result_id"]
        assert (
            source["dataset_ids"] == pair and source["selections"] == data["selections"]
        )
        assert (
            source["names"] == list(names)
            and params["norm"] == "frac"
            and params["smoothing_length"] == case["sigma"]
        )
        # The stable native mission clock keeps zero origin; the independent
        # reference translates both arrays and their GTI to the common start.
        assert float(params["fft_origin_s"]) == 0
        for snapshot, name, module in zip(
            source["inputs"], names, ("A", "B"), strict=True
        ):
            assert snapshot["dataset_id"] == initial["event_ids"][name]
            assert snapshot["timing"]["mission"].lower() == "nustar"
            assert snapshot["timing"]["instr"].upper() == "FPM" + module
            assert (
                snapshot["timing"]["timesys"].upper() == "TT"
                and snapshot["timing"]["timeref"].upper() == "LOCAL"
            )
            lineage = snapshot["lineage"]
            assert lineage["operation"] == "external_sky_aperture"
            assert lineage["parameters"]["observation_id"] == OBSERVATION
            assert lineage["parameters"]["radius_arcsec"] == 120
            assert (
                lineage["parents"][0]["dataset_id"]
                == initial["event_ids"]["FP" + module + "-original"]
            )
        view = views["FAD Correction"]
        assert view["resultIdentity"]["resultId"] == identity
        assert view["resultInputs"]["output_name"] == "vela_measured_fad"
        for field in FIELDS:
            np.testing.assert_array_equal(record[field], data[field])
            np.testing.assert_array_equal(view["result"][field], data[field])
            assert u.Unit(record["metadata"]["units"][field]) == (
                u.Hz if field == "freq" else 1 / u.Hz
            )
    assert records[0]["provenance"] == records[1]["provenance"]
    exported = evidence["cases"]["vela_export"]
    path = directory / exported["filename"]
    assert digest(path) == exported["sha256"] and exported["receipt"]["verified"]
    table = Table.read(path, format="ascii.ecsv")
    assert table.meta["provenance"]["result_id"] == identity
    assert len(table) == 8191
    for field in FIELDS:
        np.testing.assert_array_equal(rebuild_column(table, field), data[field])
        assert table[field].unit == (u.Hz if field == "freq" else 1 / u.Hz)
    assert (
        exported["receipt"]["result_id"] == identity and reopened["recomputations"] == 0
    )
    return {
        "result_id": identity,
        "detector_ids": pair,
        "source_ids_unchanged": True,
        "selected_counts": list(case["counts"]),
        "segments": 32,
        "frequencies": 8191,
        "fad_delta": data["fad_delta"],
        "is_compliant": data["is_compliant"],
        "max_independent_error": maxima,
        "uncertainties": "FAD does not return uncertainty arrays",
        "exact_saved_reopened_export_arrays": True,
        "exact_wire_plot_arrays": True,
        "retained_bundled_sample_via_documented_merge": sample_state is not None,
    }


def check(folder, directory, reference_path, receipt_name):
    evidence = json.loads((directory / "evidence.json").read_text())
    assert evidence["complete"] and evidence["renderer_errors"] == []
    summary = {
        "package_version": evidence["application_version"],
        "direct_stingray_version": stingray.__version__,
    }
    if "bundled_m82" in evidence["cases"]:
        summary["sample"] = check_m82(directory, evidence)
    summary["vela"] = check_vela(folder, directory, evidence, reference_path)
    with (directory / receipt_name).open("x") as out:
        json.dump(summary, out, indent=2, allow_nan=False)
    print(json.dumps(summary, indent=2))


if __name__ == "__main__":
    args = argparse.ArgumentParser(description=__doc__)
    args.add_argument("folder", type=Path)
    args.add_argument("--native-output", type=Path)
    args.add_argument("--reference", type=Path)
    args.add_argument("--receipt-name", default="independent-verification.json")
    options = args.parse_args()
    check(
        options.folder,
        options.native_output or options.folder / "native-output",
        options.reference or NAS / OBSERVATION / "fad-reference.json",
        options.receipt_name,
    )
