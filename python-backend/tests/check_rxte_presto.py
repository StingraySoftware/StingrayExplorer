"""Verify the M82 PRESTO archive, desktop re-import and saved Poisson errors."""

import argparse
from decimal import Decimal
from hashlib import sha256
import json
from pathlib import Path
from zipfile import ZipFile

from astropy.io import fits
import numpy as np
from scipy.special import ndtr
from scipy.stats import chi2
import stingray

from services.project_service import ProjectService
from services.state_manager import StateManager
from tests.mission_rxte import OBSERVATION, reference_events
from tests.mission_session import _start_session, grant


def measured_curve():
    events = reference_events()
    photons = events.filter_energy_range([2, 8])
    start = events.gti[0, 0]
    edges = start + np.arange(793) / 8
    # Match the saved interval after the incomplete final bin is removed.
    photons.gti = np.array([[start, edges[-1]]])
    direct = photons.to_lc(0.125, tstart=start, tseg=99)
    with fits.open(OBSERVATION) as hdus:
        data = hdus["XTE_SE"].data
        # The reader calibration for this observation puts PHA channels
        # 5..18 in [2,8) keV. Count from the actual FITS rows independently.
        source = data["TIME"] + 2**-21
        selected = source[(data["PHA"] >= 5) & (data["PHA"] <= 18)]
    np.testing.assert_array_equal(selected, photons.time)
    counts = np.diff(np.searchsorted(selected, edges, side="left"))
    assert len(selected) == 700 and counts.sum() == 687
    np.testing.assert_array_equal(direct.counts, counts)
    np.testing.assert_array_equal(direct.time, edges[:-1] + 1 / 16)
    return events, direct, edges


def check(project, archive, exported):
    state = StateManager()
    opened = ProjectService(state).reopen(str(project), grant(project, "read"))
    assert opened["success"], opened["message"]
    events, direct, edges = measured_curve()
    curve = state.get_lightcurve_data("test")
    np.testing.assert_array_equal(state.get_event_data("m82").time, events.time)
    np.testing.assert_array_equal(curve.gti, [[edges[0], edges[-1]]])
    assert curve.dt == direct.dt == 0.125
    assert curve.err_dist.lower() == "poisson"
    np.testing.assert_array_equal(curve.counts_err, direct.counts_err)

    # Symmetric half-width of the central one-sigma Garwood interval.
    counts = direct.counts
    lower = np.zeros(len(counts))
    positive = counts > 0
    lower[positive] = chi2.ppf(ndtr(-1), 2 * counts[positive]) / 2
    upper = chi2.isf(ndtr(-1), 2 * (counts + 1)) / 2
    errors = (upper - lower) / 2
    np.testing.assert_allclose(curve.counts_err, errors, rtol=2e-14, atol=0)

    with ZipFile(archive) as bundle:
        raw = bundle.read("source.json")
        observation = json.loads(bundle.read("observation.json"))
        fields = [
            line[41:].strip()
            for line in bundle.read("curve.inf").decode("ascii").splitlines()
        ]
        np.testing.assert_array_equal(
            np.frombuffer(bundle.read("curve.dat"), "<f4"), counts
        )
    assert exported.read_bytes() == raw
    record = state.get_analysis_result("M82_readback")
    assert record["document"].encode() == raw
    provenance = record["provenance"]
    digest = sha256(raw).hexdigest()
    assert (
        provenance["input_source"]["sha256"] == digest == observation["source_sha256"]
    )
    table = json.loads(raw)
    metadata = table["metadata"]
    identity = metadata["result_identity"]
    assert identity == curve.result_identity
    assert (
        identity["result_id"]
        == observation["source_result_id"]
        != provenance["result_id"]
    )
    (parent,) = identity["inputs"]
    assert parent["dataset_id"] == state.get_event_identity("m82")
    assert parent["selection"]["energy_range_kev"] == [2, 8]
    assert parent["selection"]["n_events"] == 700
    assert table["column_units"] == {"counts": "ct", "time": "s"}
    for key in ("counts", "time"):
        expected = getattr(direct, key)
        np.testing.assert_array_equal(table["columns"][key], expected)
        np.testing.assert_array_equal(getattr(curve, key), expected)
    np.testing.assert_array_equal(metadata["gti"], curve.gti)
    assert metadata["dt"] == curve.dt and metadata["mjdref"] == curve.mjdref
    assert metadata["timesys"].upper() == observation["time_scale"] == "TDB"
    assert metadata["timeref"].upper() == observation["time_reference"] == "SOLARSYSTEM"
    assert observation["barycentered"] is True
    assert observation["parameters"] == {
        "target": "M82_ULX",
        "ra_deg": 148.958375,
        "dec_deg": 69.679444,
        "energy_min": 2,
        "energy_max": 8,
        "diameter_arcsec": 3600,
    }
    assert fields[1:6] == [
        "xte",
        "PCA",
        "M82_ULX",
        "09:55:50.010000",
        "+69:40:45.998400",
    ]
    epoch = (
        Decimal(np.format_float_positional(curve.mjdref, unique=False, precision=28))
        + Decimal(np.format_float_positional(edges[0], unique=False, precision=28))
        / 86400
    )
    assert fields[7] == observation["epoch_mjd"]
    assert abs(Decimal(fields[7]) - epoch) <= Decimal("5e-17")
    assert fields[8:13] == ["1", "792", "0.125", "0", "X-ray"]
    assert list(map(float, fields[13:16])) == [3600, 5, 6]
    print(
        "M82 PRESTO verified",
        identity["provenance"]["stingray_version"],
        "reference",
        stingray.__version__,
        digest,
        "max error difference",
        np.max(np.abs(errors - curve.counts_err)),
    )


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("project", type=Path)
    parser.add_argument("archive", type=Path)
    parser.add_argument("exported", type=Path)
    args = parser.parse_args()
    _start_session()
    check(args.project.resolve(), args.archive, args.exported)
