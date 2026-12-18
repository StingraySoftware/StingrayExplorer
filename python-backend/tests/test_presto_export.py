"""Reopen PRESTO X-ray count streams and verify the companion observation fields."""

from decimal import Decimal
import json
import struct
from zipfile import ZipFile

import numpy as np
import pytest

from services.io_utility_service import IOUtilityService
from services.lightcurve_service import LightcurveService
from services.state_manager import StateManager
from tests.test_io_utility_service import (
    file_grant_secret as file_grant_secret,
    make_grant,
)

FIELDS = dict(
    target="example",
    ra_deg=195.375,
    dec_deg=-0.25,
    energy_min=2.0,
    energy_max=8.0,
    diameter_arcsec=100.0,
)


def curve(n=16):
    state = StateManager()
    result = LightcurveService(state).create_lightcurve_from_arrays(
        (8.0 + (np.arange(n) + 0.5) / 8).tolist(), list(range(n)), 0.125, "test"
    )
    assert result["success"], result
    lc = state.get_lightcurve_data("test")
    lc.mission, lc.instr = "NICER", "XTI"
    lc.timesys, lc.timeref = "TT", "LOCAL"
    lc.mjdref = 58000.125
    lc.gti = np.array([[8.0, 8.0 + n / 8]])
    return IOUtilityService(state), lc


def write(service, lc, path, fields=FIELDS, expected=None):
    return service.export_object(
        "lightcurve",
        "test",
        "presto",
        str(path),
        make_grant(path, "write"),
        expected or lc.result_identity["result_id"],
        presto=fields,
    )


@pytest.mark.parametrize(
    "scale,frame,bary", [("TT", "LOCAL", 0), ("tdb", "solarsystem", 1)]
)
def test_presto_stream_and_epoch(tmp_path, scale, frame, bary):
    service, lc = curve()
    lc.timesys, lc.timeref = scale, frame
    assert (
        "presto" in service.list_exportable_objects()["data"]["objects"][0]["formats"]
    )
    path = tmp_path / "example.zip"
    result = write(service, lc, path)
    assert result["success"], result
    original = path.read_bytes()
    with ZipFile(path) as archive:
        assert set(archive.namelist()) == {
            "curve.dat",
            "curve.inf",
            "source.json",
            "observation.json",
        }
        assert struct.unpack("<16f", archive.read("curve.dat")) == tuple(range(16))
        lines = archive.read("curve.inf").decode("ascii").splitlines()
        assert all(line[40:41] == "=" for line in lines[:17])
        fields = [line[41:].strip() for line in lines[:17]]
        assert fields[:7] == [
            "curve",
            "NICER",
            "XTI",
            "example",
            "13:01:30.000000",
            "-00:15:00.000000",
            "Unspecified",
        ]
        assert abs(
            Decimal(fields[7]) - Decimal("58000.125") - Decimal(1) / 10800
        ) < Decimal("1e-14")
        assert int(fields[8]) == bary and int(fields[9]) == 16
        assert float(fields[10]) == 0.125 and fields[11:13] == ["0", "X-ray"]
        assert list(map(float, fields[13:16])) == [100.0, 5.0, 6.0]
        assert json.loads(archive.read("observation.json"))["parameters"] == FIELDS
        table = json.loads(archive.read("source.json"))
        assert (
            table["metadata"]["result_identity"]["result_id"]
            == lc.result_identity["result_id"]
        )
        assert table["metadata"]["timesys"] == scale
    assert not write(service, lc, path)["success"]
    assert path.read_bytes() == original


@pytest.mark.parametrize(
    "problem",
    ["odd", "gap", "clock", "exposure", "rounding", "target", "stale", "missing"],
)
def test_presto_rejects_bad_observations_without_truncating(tmp_path, problem):
    service, lc = curve(15 if problem == "odd" else 16)
    fields = FIELDS
    if problem == "gap":
        lc.gti = np.array([[8.0, 8.5], [9.0, 10.0]])
    if problem == "clock":
        lc.timeref = "SOLARSYSTEM"
    if problem == "exposure":
        lc.input_frac_exp = np.full(16, 0.5)
    if problem == "rounding":
        lc.counts[0] = 2**24 + 1
    if problem == "target":
        fields = {**FIELDS, "target": "x\n Barycentered? = 1"}
    if problem == "missing":
        fields = None
    path = tmp_path / "refused.zip"
    result = write(service, lc, path, fields, "old" if problem == "stale" else None)
    assert not result["success"] and not path.exists(), result


def test_missing_epoch_does_not_hide_unrelated_exports():
    service, lc = curve()
    lc.mjdref = None
    catalog = service.list_exportable_objects()
    assert catalog["success"], catalog
    entry = catalog["data"]["objects"][0]
    assert "json" in entry["formats"] and "presto" not in entry["formats"]
    assert "MJDREF" in entry["format_reasons"]["presto"]
