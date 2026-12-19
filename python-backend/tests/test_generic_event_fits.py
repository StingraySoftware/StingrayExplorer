"""Generic event FITS must round-trip real photon data and their exposure."""

from hashlib import sha256
import warnings

from astropy.io import fits
from astropy.table import Table
import numpy as np
import pytest
from stingray import EventList

from services.data_service import DataService
from services.io_utility_service import IOUtilityService
from services.project_service import decode, encode
from services.state_manager import StateManager
from tests.mission_rxte import load_observation
from tests.mission_session import grant, grant_session as grant_session


def _load(state, path, name="read"):
    return DataService(state).load_event_list(
        str(path), name, fmt="fits", file_grant=grant(path, "read")
    )


def _export(state, path):
    original = load_observation(state)
    identity = state.get_event_identity("m82")
    result = IOUtilityService(state).export_object(
        "event_list",
        "m82",
        "fits",
        str(path),
        grant(path, "write"),
        expected_result_id=identity,
    )
    assert result["success"], result["message"]
    return original, identity


def _roundtrip(root):
    state = StateManager()
    path = root / "m82.fits"
    raw, identity = _export(state, path)
    digest = sha256(path.read_bytes()).digest()
    with fits.open(path) as hdus:
        assert all(h.verify_checksum() == h.verify_datasum() == 1 for h in hdus)
        assert hdus["EVENTS"].header["HDUCLAS1"] == "GENERIC"
        gti = np.column_stack([hdus["GTI"].data[key] for key in ("START", "STOP")])
        np.testing.assert_array_equal(gti, raw.gti)
    with warnings.catch_warnings():
        warnings.filterwarnings("ignore", message=".*multiple tables.*")
        direct = EventList.read(str(path), fmt="fits")
    for field in ("time", "energy", "pi", "detector_id"):
        np.testing.assert_array_equal(getattr(direct, field), getattr(raw, field))
    result = _load(state, path)
    assert result["success"], result["message"]
    restored = state.get_event_data("read")
    assert result["data"]["gti_count"] == 1
    assert state.get_event_identity("read") != identity
    for events in (restored, decode(encode(restored))):
        for field in (
            "time",
            "energy",
            "pi",
            "detector_id",
            "gti",
            "dt",
            "mjdref",
            "timesys",
            "timeref",
            "ephem",
            "mission",
            "instr",
        ):
            np.testing.assert_array_equal(getattr(events, field), getattr(raw, field))
        assert events.event_export_history[-1]["result_id"] == identity
        assert events.energy_calibration["method"] == "reader_derived"
        assert events.energy_unit == "keV" and events.time_unit == "s"
    edges = gti[0, 0] + np.arange(793) / 8
    counts = np.diff(np.searchsorted(raw.time, edges))
    assert counts.sum() == 3415
    np.testing.assert_array_equal(restored.to_lc(dt=0.125).counts, counts)
    assert sha256(path.read_bytes()).digest() == digest


def test_rxte_generic_fits_restores_photons_gti_clock_and_history(
    tmp_path, grant_session
):
    grant_session.submit(_roundtrip, tmp_path).result()


def _conflict(root, problem):
    state = StateManager()
    path = root / "export.fits"
    raw, identity = _export(state, path)
    changed = root / "changed.fits"
    with fits.open(path) as hdus:
        if problem == "missing":
            del hdus["GTI"]
        elif problem == "shortened":
            hdus["GTI"].data["STOP"][0] = raw.time[len(raw.time) // 2]
        elif problem == "checksum":
            hdus["EVENTS"].data["pi"][:] = raw.pi[::-1]
        hdus.writeto(changed, checksum=problem != "checksum")
    result = _load(state, changed)
    assert not result["success"]
    assert ("checksum" if problem == "checksum" else "GTI") in result["message"]
    assert state.list_event_names() == ["m82"]
    assert state.get_event_identity("m82") == identity


@pytest.mark.parametrize("problem", ["missing", "shortened", "checksum"])
def test_conflicting_export_is_not_published(tmp_path, grant_session, problem):
    grant_session.submit(_conflict, tmp_path, problem).result()


def _plain(root):
    state = StateManager()
    raw = load_observation(state)
    table = Table({"TIME": raw.time, "ENERGY": raw.energy * 1000, "PI": raw.pi})
    table["TIME"].unit = "s"
    table["ENERGY"].unit = "eV"
    table.meta.update(
        MJDREF=float(raw.mjdref), TIMESYS=raw.timesys, TIMEDEL=float(raw.dt)
    )
    path = root / "plain.fits"
    table.write(path)
    result = _load(state, path)
    assert result["success"], result["message"]
    events = state.get_event_data("read")
    assert events._gti is None
    assert events.dt == raw.dt and events.mjdref == raw.mjdref
    np.testing.assert_array_equal(events.time, raw.time)
    np.testing.assert_allclose(events.energy, raw.energy, rtol=2e-15)
    np.testing.assert_array_equal(events.pi, raw.pi)


def test_generic_fits_column_units_without_gti(tmp_path, grant_session):
    grant_session.submit(_plain, tmp_path).result()
