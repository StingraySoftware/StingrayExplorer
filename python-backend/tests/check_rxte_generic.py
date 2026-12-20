"""Prepare and verify the desktop generic FITS workflow in qualification.rst."""

import argparse
from hashlib import sha256
import json
from pathlib import Path

from astropy.io import fits
import numpy as np
from scipy.special import gammaincinv, ndtr

from services.state_manager import StateManager
from tests.check_mission_fft import read
from tests.mission_rxte import OBSERVATION, reference_events
from tests.mission_session import _start_session
from tests.test_generic_event_fits import _export, _standard_fits_epoch


def prepare(path):
    _start_session()
    _, identity = _export(StateManager(), path)
    print("M82", identity, sha256(path.read_bytes()).hexdigest())


def check(project, *, partial=False):
    exported = project.with_name("m82.fits")
    print(exported.name, sha256(exported.read_bytes()).hexdigest())
    with fits.open(exported) as hdus:
        assert all(h.verify_checksum() == h.verify_datasum() == 1 for h in hdus)
        history = json.loads(hdus["METADATA"].data["JSON"][0])["event_export_history"]
    ids, state, views = read(project)
    check_products(
        ids["m82"],
        state["event_data"]["m82"],
        state["lightcurve_data"]["fits_counts"],
        views["Light Curve"]["result"],
        history,
        partial=partial,
    )


def check_products(identity, source, curve, view, history, *, partial):
    original = reference_events()
    # The standard generic FITS fixture deliberately uses the binary64
    # epoch projection of the verified original split reference words.
    # Its measured photon coordinates and GTIs remain unchanged.
    original.mjdref = _standard_fits_epoch()
    if partial:
        limits = original.gti[0, 0] + np.array([2, 18])
        keep = (original.time >= limits[0]) & (original.time < limits[1])
        np.testing.assert_array_equal(np.flatnonzero(keep), np.arange(102, 686))
        original = original.apply_mask(keep)
        original.gti = np.array([limits])
        assert source.gti_selection["time_origin"] == "gti_start"
        np.testing.assert_array_equal(source.gti_selection["requested_range"], [2, 18])
        np.testing.assert_array_equal(source.gti_selection["actual_range"], limits)
    for field in (
        "time",
        "energy",
        "pi",
        "detector_id",
        "gti",
        "mjdref",
        "ephem",
        "timeref",
        "timesys",
        "instr",
        "mission",
        "dt",
    ):
        np.testing.assert_array_equal(getattr(source, field), getattr(original, field))
    assert source.event_export_history == history
    assert history[-1]["result_id"] != identity
    assert curve.result_identity["result_id"] == view["result_id"]
    assert view["inputs"][0]["dataset_id"] == identity
    assert curve.dt == view["dt"] == 0.125
    direct = original.to_lc(dt=curve.dt)
    bins = 128 if partial else 792
    edges = original.gti[0, 0] + np.arange(bins + 1) / 8
    with fits.open(OBSERVATION) as hdus:
        times = hdus["XTE_SE"].data["TIME"] + 2**-21
        counts = np.diff(np.searchsorted(times, edges))
    assert counts.sum() == (584 if partial else 3415)
    for field, expected in (("time", edges[:-1] + 1 / 16), ("counts", counts)):
        np.testing.assert_array_equal(getattr(curve, field), getattr(direct, field))
        np.testing.assert_array_equal(view[field], expected)
        np.testing.assert_array_equal(getattr(curve, field), expected)
    assert view["count_rate_mean"] == counts.sum() / (bins / 8)
    np.testing.assert_array_equal(direct.gti, original.gti)
    np.testing.assert_array_equal(curve.gti, [[edges[0], edges[-1]]])
    np.testing.assert_array_equal(
        np.asarray(curve.gti_selection["intersected_gti"], np.longdouble), direct.gti
    )
    assert curve.gti_selection["bin_policy"] == "retain_complete_original_grid_bins"
    np.testing.assert_array_equal(curve.counts_err, direct.counts_err)
    # Exact central one-sigma Poisson limits, using the gamma quantiles.
    low = np.zeros(counts.shape)
    low[counts > 0] = gammaincinv(counts[counts > 0], ndtr(-1))
    errors = (gammaincinv(counts + 1, ndtr(1)) - low) / 2
    np.testing.assert_allclose(curve.counts_err, errors, rtol=2e-14)
    print(
        identity,
        view["result_id"],
        len(counts),
        counts.sum(),
        view["count_rate_mean"],
    )
    print("Maximum uncertainty difference", np.max(abs(curve.counts_err - errors)))
    print("Unbinned GTI tail (s)", direct.gti[0, 1] - edges[-1])


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    action = parser.add_mutually_exclusive_group(required=True)
    action.add_argument("--prepare", type=Path)
    action.add_argument("--check", type=Path)
    action.add_argument("--check-partial", type=Path)
    args = parser.parse_args()
    if args.prepare:
        prepare(args.prepare.resolve())
    elif args.check_partial:
        check(args.check_partial.resolve(), partial=True)
    else:
        check(args.check.resolve())
