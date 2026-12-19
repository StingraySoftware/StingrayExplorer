"""Reopen PRESTO X-ray count streams and verify the companion observation fields."""

from decimal import Decimal
from hashlib import sha256
import json
import struct
from zipfile import ZipFile

from astropy.io import fits
import numpy as np
import pytest

from models.event_selection import EventSelection
from services.io_utility_service import IOUtilityService
from services.lightcurve_service import LightcurveService
from services.state_manager import StateManager
from tests.mission_rxte import OBSERVATION, load_observation, reference_events
from tests.mission_session import grant, grant_session as grant_session

# PCA nominal energy range and collimator FWHM from
# https://heasarc.gsfc.nasa.gov/docs/xte/learning_center/pca.html
# M82 uses an explicit energy filter. Std1 uses total counts and the
# nominal instrument band, without claiming a response-based energy cut.
FIELDS = dict(
    target="M82_ULX",
    ra_deg=148.958375,
    dec_deg=69.679444,
    energy_min=2.0,
    energy_max=8.0,
    diameter_arcsec=3600.0,
)
CYG = dict(
    target="CYG_X-2",
    ra_deg=326.171692,
    dec_deg=38.321701,
    energy_min=2.0,
    energy_max=60.0,
    diameter_arcsec=3600.0,
)
# First GTI, 16 complete 128 s integrations of std1_ao9_01_01.lc.
# Recheck against the original via tests.check_rxte_red_noise.
START = 359326073.37843037
TOTALS = (
    481236,
    480728,
    484785,
    498051,
    520735,
    516984,
    516033,
    533784,
    556085,
    556376,
    560902,
    558610,
    571675,
    560767,
    576632,
    571276,
)
HIGH_COUNT = 16782483  # First 3985 live seconds, used only for the float32 refusal.


def curve(problem=None):
    state = StateManager()
    events = load_observation(state)
    start = float(events.gti[0, 0])
    intervals = None
    if problem == "odd":
        intervals = [[start, start + 15 / 8]]
    elif problem == "gap":
        intervals = [[start, start + 0.5], [start + 1, start + 2]]
    result = LightcurveService(state).create_lightcurve_from_event_list(
        "m82",
        0.125,
        "test",
        gti=intervals,
        selection=EventSelection(energy_range=[2, 8]),
    )
    assert result["success"], result
    return IOUtilityService(state), state.get_lightcurve_data("test")


def cyg():
    state = StateManager()
    times = START + (np.arange(16) + 0.5) * 128
    result = LightcurveService(state).create_lightcurve_from_arrays(
        times.tolist(), list(TOTALS), 128, "test"
    )
    assert result["success"], result
    lc = state.get_lightcurve_data("test")
    lc.mission, lc.instr = "XTE", "PCA"
    lc.timesys, lc.timeref = "TT", "LOCAL"
    lc.mjdref = 49353.000696574076
    lc.gti = np.array([[START, START + 2048]])
    return IOUtilityService(state), lc


def entry(service):
    catalog = service.list_exportable_objects()
    assert catalog["success"], catalog
    return next(row for row in catalog["data"]["objects"] if row["name"] == "test")


def write(service, lc, path, fields=FIELDS, expected=None):
    return service.export_object(
        "lightcurve",
        "test",
        "presto",
        str(path),
        grant(path, "write"),
        expected or lc.result_identity["result_id"],
        presto=fields,
    )


@pytest.mark.parametrize("target", ["m82", "cyg"])
def test_presto_stream_and_epoch(tmp_path, target, grant_session):
    grant_session.submit(_stream_and_epoch, tmp_path, target).result()


def _stream_and_epoch(tmp_path, target):
    if target == "m82":
        service, lc = curve()
        params = FIELDS
        with fits.open(OBSERVATION) as hdus:
            hdr = hdus["XTE_SE"].header
            assert (hdr["OBJECT"], hdr["RA_OBJ"], hdr["DEC_OBJ"]) == (
                params["target"],
                params["ra_deg"],
                params["dec_deg"],
            )
        coords = ["09:55:50.010000", "+69:40:45.998400"]
        scale, frame, bary = "tdb", "solarsystem", 1
        events = reference_events()
        first = events.gti[0, 0]
        selected = events.time[(events.energy >= 2) & (events.energy < 8)]
        counts = np.diff(np.searchsorted(selected, first + np.arange(793) / 8))
        assert counts.sum() == 687
        dt = 0.125
    else:
        service, lc = cyg()
        params = CYG
        coords = ["21:44:41.206080", "+38:19:18.123600"]
        scale, frame, bary = "TT", "LOCAL", 0
        first, counts, dt = START, TOTALS, 128
    assert "presto" in entry(service)["formats"]
    path = tmp_path / (target + ".zip")
    result = write(service, lc, path, params)
    assert result["success"], result
    assert result["message"] == "Exported verified PRESTO time series"
    original = path.read_bytes()
    with ZipFile(path) as archive:
        assert set(archive.namelist()) == {
            "curve.dat",
            "curve.inf",
            "source.json",
            "observation.json",
        }
        assert struct.unpack(f"<{len(counts)}f", archive.read("curve.dat")) == tuple(
            counts
        )
        lines = archive.read("curve.inf").decode("ascii").splitlines()
        assert all(line[40:41] == "=" for line in lines[:17])
        fields = [line[41:].strip() for line in lines[:17]]
        assert fields[:7] == [
            "curve",
            "xte" if target == "m82" else "XTE",
            "PCA",
            params["target"],
            *coords,
            "Unspecified",
        ]
        # Compare with the stored binary clock, independently of its display
        # precision. This is not a measurement of absolute timing accuracy.
        # Include the extended mantissa on systems where longdouble is wider.
        epoch = Decimal(
            np.format_float_positional(lc.mjdref, unique=False, precision=28)
        )
        epoch += (
            Decimal(np.format_float_positional(first, unique=False, precision=28))
            / 86400
        )
        assert abs(Decimal(fields[7]) - epoch) <= Decimal("5e-17")
        assert int(fields[8]) == bary and int(fields[9]) == len(counts)
        assert float(fields[10]) == dt and fields[11:13] == ["0", "X-ray"]
        band = [5.0, 6.0] if bary else [31.0, 58.0]
        assert list(map(float, fields[13:16])) == [3600.0, *band]
        observation = json.loads(archive.read("observation.json"))
        assert observation["parameters"] == params
        assert observation["epoch_mjd"] == fields[7]
        assert (
            observation["source_sha256"]
            == sha256(archive.read("source.json")).hexdigest()
        )
        table = json.loads(archive.read("source.json"))
        assert (
            table["metadata"]["result_identity"]["result_id"]
            == lc.result_identity["result_id"]
        )
        assert table["metadata"]["timesys"] == scale
        assert table["metadata"]["timeref"] == frame
    assert not write(service, lc, path, params)["success"]
    assert path.read_bytes() == original


@pytest.mark.parametrize(
    "problem",
    ["odd", "gap", "clock", "exposure", "rounding", "target", "stale", "missing"],
)
def test_presto_rejects_bad_observations_without_truncating(
    tmp_path, problem, grant_session
):
    grant_session.submit(_refuse, tmp_path, problem).result()


def _refuse(tmp_path, problem):
    service, lc = curve(problem)
    fields = FIELDS
    if problem == "clock":
        lc.timeref = "LOCAL"
    if problem == "exposure":
        lc.input_frac_exp = np.ones_like(lc.counts)
        lc.input_frac_exp[0] = 0.5
    if problem == "rounding":
        lc.counts[0] = HIGH_COUNT
    if problem == "target":
        fields = {**FIELDS, "target": "x\n Barycentered? = 1"}
    if problem == "missing":
        fields = None
    path = tmp_path / "refused.zip"
    result = write(
        service,
        lc,
        path,
        fields,
        lc.result_identity["inputs"][0]["dataset_id"] if problem == "stale" else None,
    )
    assert not result["success"] and not path.exists(), result


def test_missing_epoch_does_not_hide_unrelated_exports():
    service, lc = curve()
    lc.mjdref = None
    item = entry(service)
    assert "json" in item["formats"] and "presto" not in item["formats"]
    assert "MJDREF" in item["format_reasons"]["presto"]
