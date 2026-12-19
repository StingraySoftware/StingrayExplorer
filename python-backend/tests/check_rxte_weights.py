"""Check a desktop weighted M82 curve against Stingray and direct histograms."""

import argparse
import json
from hashlib import sha256
from pathlib import Path

import numpy as np

from tests.mission_rxte import reference_events


def prepare(directory):
    from tests.mission_session import _start_session
    from tests.test_ecsv_events import _weights_round_trip

    _start_session()
    _weights_round_trip(directory, "ecsv")
    path = directory / "weighted.ecsv"
    print(path, sha256(path.read_bytes()).hexdigest())


def reference():
    raw = reference_events()
    rejected = raw.pi >= 64
    start, stop = raw.gti[0]
    dt = 0.25
    bins = int((stop - start) // dt)
    assert bins == 396
    edges = start + np.arange(bins + 1) * dt
    valid = ~rejected & (raw.time >= start) & (raw.time < edges[-1])
    selected = raw.apply_mask(valid)
    selected.gti = raw.gti.copy()
    selected.contrast = (selected.pi.astype(float) - 32) / 4
    selected.squared = selected.contrast**2
    direct = selected.to_binned_timeseries(dt, array_attrs=["contrast", "squared"])
    independent = np.histogram(raw.time[valid], edges, weights=selected.contrast)[0]
    variance = np.histogram(raw.time[valid], edges, weights=selected.squared)[0]
    np.testing.assert_array_equal(direct.time, edges[:-1] + dt / 2)
    np.testing.assert_array_equal(direct.contrast, independent)
    np.testing.assert_array_equal(direct.squared, variance)
    print("Selected, contributing, sum, variance", (~rejected).sum(), valid.sum(),
          independent.sum(), variance.sum())
    return raw, direct, int(valid.sum())


def check(path, rebinned=None, capture=None):
    from tests.check_mission_fft import read

    ids, state, views = read(path)
    raw, direct, n = reference()
    source = state["event_data"]["weighted"]
    for field in ("time", "pi", "energy", "detector_id", "gti", "dt", "mjdref", "timesys", "timeref"):
        np.testing.assert_array_equal(getattr(source, field), getattr(raw, field))
    keep = raw.pi < 64
    weights = (raw.pi[keep].astype(float) - 32) / 4
    np.testing.assert_array_equal(np.ma.getmaskarray(source.pi_contrast), ~keep)
    np.testing.assert_array_equal(source.pi_contrast[keep], weights)
    assert list(state["lightcurve_data"]) == ["weighted_lc"]
    curve = state["lightcurve_data"]["weighted_lc"]
    identity = curve.result_identity
    assert identity["operation"] == "weighted_lightcurve"
    parent, = identity["inputs"]
    assert parent["dataset_id"] == ids["weighted"]
    assert parent["selection"]["pi_range"] == [0, 64]
    params = identity["parameters"]
    assert params["weight_column"] == "pi_contrast" and params["contributing_events"] == n
    assert params["weight_sha256_float64_le"] == sha256(weights.astype("<f8").tobytes()).hexdigest()
    assert curve.err_dist == "gauss" and curve.dt == 0.25
    assert (curve.timesys, curve.timeref, curve.mjdref) == (raw.timesys, raw.timeref, raw.mjdref)
    np.testing.assert_array_equal(curve.gti, [[raw.gti[0, 0], raw.gti[0, 0] + 99]])
    np.testing.assert_array_equal(curve.time, direct.time)
    np.testing.assert_array_equal(curve.counts, direct.contrast)
    np.testing.assert_allclose(curve.counts_err, np.sqrt(direct.squared), rtol=2e-14)
    def verify_view(item, view):
        result = view["result"]
        assert result["result_id"] == item.result_identity["result_id"]
        assert result["provenance"] == item.result_identity["provenance"]
        np.testing.assert_array_equal(result["time"], item.time)
        np.testing.assert_array_equal(result["counts"], item.counts)
        assert result["count_rate_mean"] == np.mean(item.counts) / item.dt
        print(result["result_id"], len(item.time), result["count_rate_mean"])

    original = views["Light Curve"]
    verify_view(curve, original)
    if rebinned is None:
        return
    other_ids, other, other_views = read(rebinned)
    assert ids == other_ids
    child = other["lightcurve_data"]["weighted_lc_r2"]
    provenance = child.result_identity["provenance"]
    assert provenance["parent_result"]["result_id"] == identity["result_id"]
    assert provenance["original_parameters"] == params
    assert child.err_dist == curve.err_dist and child.dt == 0.5
    for field in ("timesys", "timeref", "mjdref", "gti"):
        np.testing.assert_array_equal(getattr(child, field), getattr(curve, field))
    np.testing.assert_array_equal(child.time, direct.time.reshape(-1, 2).mean(axis=1))
    np.testing.assert_array_equal(child.counts, direct.contrast.reshape(-1, 2).sum(axis=1))
    expected = np.sqrt(direct.squared.reshape(-1, 2).sum(axis=1))
    np.testing.assert_allclose(child.counts_err, expected, rtol=2e-14)
    second = other_views["Light Curve"]
    verify_view(child, second)
    if capture:
        with capture.open("x", encoding="utf-8") as output:
            json.dump({"original": original, "rebinned": second}, output, allow_nan=False)
            output.write("\n")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    action = parser.add_mutually_exclusive_group(required=True)
    action.add_argument("--prepare", type=Path)
    action.add_argument("--check", type=Path)
    parser.add_argument("--rebinned", type=Path)
    parser.add_argument("--capture", type=Path)
    args = parser.parse_args()
    if args.rebinned and not args.check or args.capture and not args.rebinned:
        parser.error("--capture requires --rebinned and --rebinned requires --check")
    if args.prepare:
        prepare(args.prepare.resolve())
    else:
        check(args.check.resolve(), args.rebinned, args.capture)
