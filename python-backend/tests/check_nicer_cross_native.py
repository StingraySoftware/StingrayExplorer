"""Verify native NICER cross workflow against the independent mission references."""

import argparse
import hashlib
import json
from pathlib import Path
import zipfile

import numpy as np
import stingray

from services.project_archive import ArrayReader, verify
from services.project_service import decode
from services.spectrum_products import input_snapshot
from tests.test_mission_cross_reference import measured_cross_workflow


def close(actual, expected):
    np.testing.assert_allclose(actual, expected, rtol=2e-13, atol=1e-12, equal_nan=True)


def check_array_field(actual, expected, field):
    values, reference = actual[field], expected[field]
    if reference is None:
        assert values is None
        return
    np.testing.assert_array_equal([value is None for value in values], [value is None for value in reference])
    close(np.asarray(values, dtype=float), np.asarray(reference, dtype=float))


def check(directory, input_project=None):
    evidence = json.loads((directory / "evidence.json").read_bytes())
    responses = evidence["results"]
    path = directory / "nicer-cross-native.srproj"
    assert hashlib.sha256(path.read_bytes()).hexdigest() == evidence["projectHash"]
    with zipfile.ZipFile(path) as archive:
        manifest = verify(archive, allocating=True)
        arrays = ArrayReader(archive, manifest)
        state = decode(manifest["state"], arrays=arrays)
        views = decode(manifest["renderer"], arrays=arrays)
    assert manifest["stingray_version"] == stingray.__version__
    source_id = manifest["event_ids"]["nicer_native"]
    events = state["event_data"]["nicer_native"]
    original_events = None
    if input_project is not None:
        assert hashlib.sha256(input_project.read_bytes()).hexdigest() == evidence["sourceHash"]
        with zipfile.ZipFile(input_project) as archive:
            original_manifest = verify(archive, allocating=True)
            original = decode(original_manifest["state"], arrays=ArrayReader(archive, original_manifest))
        assert original_manifest["event_ids"]["nicer_native"] == source_id
        original_events = original["event_data"]["nicer_native"]
    reference = measured_cross_workflow("nicer", archived_source=original_events)
    expected_events = reference["source"]
    for field in ("time", "pi", "energy", "detector_id", "gti", "dt", "mjdref"):
        actual = getattr(events, field)
        expected = getattr(expected_events, field)
        if original_events is not None:
            original = getattr(original_events, field)
            assert np.asarray(actual).dtype == np.asarray(original).dtype
        np.testing.assert_array_equal(actual, expected)
    if original_events is not None:
        original_timing = input_snapshot("nicer_native", original_events, source_id)["timing"]
        print("Source identity and exact archived data preserved, time dtype:", np.asarray(events.time).dtype)
    for key, name, label in (("single", "single", "Cross Spectrum"), ("averaged", "avg", "Averaged Cross Spectrum")):
        expected = reference[name]
        data = responses[key]["payload"]["data"]
        saved = state["spectrum_data"][f"nicer_cross_{key}_native"]
        stored_identity = saved.result_identity
        assert stored_identity["result_id"] == data["result_id"] == views[label]["resultIdentity"]["resultId"]
        assert [item["dataset_id"] for item in stored_identity["inputs"]] == [source_id, source_id]
        assert stored_identity["parameters"]["dt"] == 0.0625 and stored_identity["parameters"]["norm"] == "leahy"
        for item, expected_item in zip(stored_identity["inputs"], expected["view"]["inputs"], strict=True):
            assert item["selection"] == expected_item["selection"]
            assert item["gti"] == expected_item["gti"]
            assert item["timing"] == (original_timing if original_events is not None else expected_item["timing"])
        for field in ("freq", "m", "gti"):
            np.testing.assert_array_equal(getattr(saved, field), getattr(expected["spectrum"], field))
        for field in ("power", "power_err", "unnorm_power"):
            close(getattr(saved, field), getattr(expected["spectrum"], field))
        for field in ("freq", "power", "power_phase"):
            check_array_field(data, expected["view"], field)
        assert data["metadata"]["units"] == expected["view"]["metadata"]["units"]
        lag = responses[key + "_lag"]["payload"]
        stored_lag = state["analysis_results"][f"nicer_lags_{key}_native"]
        assert stored_lag["provenance"]["result_id"] == lag["stored_result"]["result_id"]
        assert stored_lag["provenance"]["input_source"]["dataset_ids"] == [source_id, source_id]
        assert stored_lag["selections"] == expected["lag"]["selections"]
        for field in ("freq", "time_lags", "phase_lags", "time_lags_err", "phase_lags_err"):
            check_array_field(stored_lag, expected["lag"], field)
            check_array_field(lag["data"], stored_lag, field)
        assert stored_lag["metadata"]["units"] == expected["lag"]["metadata"]["units"]
        print(key, len(saved.freq), "complex powers, errors and lags match")

    fractional = responses["fractional"]["payload"]["data"]
    saved_fractional = state["spectrum_data"]["nicer_cross_frac_native"]
    average = reference["avg"]["spectrum"]
    assert saved_fractional.result_identity["provenance"]["parent_result"]["result_id"] == responses["averaged"]["payload"]["data"]["result_id"]
    assert [item["dataset_id"] for item in saved_fractional.result_identity["inputs"]] == [source_id, source_id]
    assert saved_fractional.norm == fractional["norm"] == "frac"
    assert saved_fractional.dt == average.dt
    for field in ("freq", "m", "gti"):
        np.testing.assert_array_equal(getattr(saved_fractional, field), getattr(average, field))
    close(saved_fractional.unnorm_power, average.unnorm_power)
    expected_fractional = average.to_norm("frac")
    ratio = average.n * average.dt / np.sqrt(average.nphots1 * average.nphots2)
    for field in ("power", "power_err"):
        close(getattr(saved_fractional, field), getattr(average, field) * ratio)
        close(getattr(saved_fractional, field), getattr(expected_fractional, field))
    close(fractional["power"], abs(expected_fractional.power))
    close(fractional["power_phase"], np.angle(expected_fractional.power))
    np.testing.assert_array_equal(fractional["freq"], np.asarray(average.freq, dtype=float))
    assert fractional["metadata"]["units"]["power"] == "1 / Hz"

    response = responses["coherence"]["payload"]
    coherence = state["analysis_results"]["nicer_coherence_native"]
    assert coherence["provenance"]["result_id"] == response["stored_result"]["result_id"]
    assert coherence["provenance"]["input_source"]["dataset_ids"] == [source_id, source_id]
    assert coherence["selections"] == reference["coherence"]["selections"]
    for field in ("freq", "coherence", "coherence_err", "intrinsic_coherence", "intrinsic_coherence_err"):
        check_array_field(coherence, reference["coherence"], field)
        check_array_field(response["data"], coherence, field)
    assert coherence["metadata"]["units"] == reference["coherence"]["metadata"]["units"]
    print("Fractional cross normalization, coherence, uncertainties, null masks and provenance match")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("directory", type=Path)
    parser.add_argument("--input-project", type=Path, help="Checksummed original, including cross-platform archives")
    args = parser.parse_args()
    check(args.directory, args.input_project)
