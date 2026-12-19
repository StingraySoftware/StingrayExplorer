"""Check both desktop snapshots of the RXTE M82 averaged spectrum example."""

import argparse
from hashlib import sha256
from pathlib import Path
from zipfile import ZipFile

import numpy as np
import stingray

from services.project_archive import ArrayReader, verify
from services.project_service import decode
from tests.mission_rxte import SHA256, reference_events
from tests.rxte_power_cases import averaged_request, toolkit_requests
from tests.test_rxte_power_view import verify as verify_results


def read(path):
    with ZipFile(path) as archive:
        manifest = verify(archive, allocating=True)
        reader = ArrayReader(archive, manifest)
        state = decode(manifest["state"], arrays=reader)
        views = decode(manifest["renderer"], arrays=reader)
    print(path.name, sha256(path.read_bytes()).hexdigest(), manifest["stingray_version"])
    events = reference_events()
    original = state["event_data"]["m82"]
    for field in ("time", "gti", "energy", "pi", "detector_id", "mjdref", "timesys",
                  "timeref", "ephem", "dt"):
        np.testing.assert_array_equal(getattr(original, field), getattr(events, field))
    dataset = manifest["event_ids"]["m82"]
    lc = state["lightcurve_data"]["m82_round"]
    snapshot = views["Light Curve"]
    assert snapshot["resultInputs"] == dict(
        operation="lightcurve_from_event_list", event_list_name="m82",
        expected_dataset_id=dataset, dt=0.3, output_name="m82_round",
    )
    assert snapshot["resultIdentity"]["resultId"] == lc.result_identity["result_id"]
    assert snapshot["warnings"] == lc.result_identity["warnings"]
    dt = 314573 * 2**-20
    direct = events.to_lc(dt)
    assert lc.dt == dt and len(lc.time) == 330
    for field in ("time", "counts", "counts_err"):
        np.testing.assert_array_equal(getattr(lc, field), getattr(direct, field))
    for field in ("time", "counts"):
        np.testing.assert_array_equal(getattr(lc, field), snapshot["result"][field])
    start = events.gti[0, 0]
    edges = start + np.arange(331) * dt
    np.testing.assert_array_equal(lc.gti, [[start, edges[-1]]])
    np.testing.assert_array_equal(lc.counts, np.diff(np.searchsorted(events.time, edges)))
    np.testing.assert_array_equal(lc.time, edges[:-1] + dt / 2)
    return dataset, state["spectrum_data"], views


def check(first, second):
    dataset, original, before = read(first)
    current, stored, after = read(second)
    assert dataset == current
    label = "Averaged Power Spectrum"
    parent = original["m82_aps"]
    child = stored["m82_aps_nsub"]
    assert "m82_aps_nsub" not in original
    assert stored["m82_aps"].result_identity == parent.result_identity
    for field in ("freq", "power", "power_err", "unnorm_power", "unnorm_power_err"):
        np.testing.assert_array_equal(getattr(stored["m82_aps"], field), getattr(parent, field))
    for view, spectrum in ((before[label], parent), (after[label], child)):
        identity = spectrum.result_identity
        assert view["resultIdentity"]["resultId"] == identity["result_id"]
        assert view["result"]["provenance"] == identity["provenance"]
        assert view["warnings"] == identity["warnings"] == view["result"]["warnings"]
        for field in ("freq", "power"):
            np.testing.assert_array_equal(view["result"][field], getattr(spectrum, field))
    request = averaged_request(dataset)
    assert before[label]["resultInputs"] == dict(operation="averaged_power_spectrum", **request)
    parent_id = parent.result_identity["result_id"]
    actions = toolkit_requests(parent_id)
    assert after[label]["resultInputs"] == dict(
        operation="subtract_white_noise", creation_inputs=before[label]["resultInputs"],
        **actions["subtract-white-noise"],
    )
    record = {
        "observation_sha256": SHA256, "request": request,
        "averaged": before[label]["result"], "errors": parent.power_err,
        "subtract-white-noise": after[label]["result"], "subtracted_errors": child.power_err,
    }
    for key, entry in before.items():
        if not key.startswith("__diagnostic__:"):
            continue
        result = entry["result"]
        if result["parentResultId"] != parent_id:
            continue
        assert entry == after[key]
        kind = result["kind"]
        assert entry["resultInputs"] == result["inputs"] == actions[kind]
        record[kind] = result["data"]
    verify_results(record)
    print("Direct Stingray", stingray.__version__, "rms", record["band-rms"]["rms"],
          "amplitude limit", record["modulation-upper-limit"]["amplitude_upper_limit"],
          "negative powers", np.count_nonzero(child.power < 0))


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("original", type=Path)
    parser.add_argument("subtracted", type=Path)
    args = parser.parse_args()
    check(args.original, args.subtracted)
