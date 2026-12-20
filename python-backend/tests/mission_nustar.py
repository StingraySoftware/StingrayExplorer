"""Official NuSTAR 4U 0142+61 observation 30001023002, UTC date 2014-03-27.

The HEASARC cleaned FPMA/B event files are unmodified. Their TT LOCAL
satellite clock explicitly declares CLOCKAPP=False; these are suitable
for local timing comparisons, not a barycentric frequency measurement.
The files are optional locally installed mission fixtures.
"""

import hashlib
from pathlib import Path

import numpy as np
import pytest
from astropy.io import fits
from stingray import EventList

from tests.mission_paths import MISSION_OBSERVATIONS


OBS_ID = "30001023002"
EPOCH = "133623621"
PERIOD = 8.689158  # Published approximate period, only a grid reference.
FREQUENCY = 1 / PERIOD
SHA256 = {
    "A": "16bb367ef24254782b87a1995da1d217be49ad0726f29d54d411467f9948c80a",
    "B": "1ce9a7e73f9f7a322cef97ebd8957f60578a9382a28d0aff97a56717b0f70496",
}
ROWS = {"A": 47410, "B": 44943}
SELECTED = {"A": 12637, "B": 11958}
SOURCE = "https://heasarc.gsfc.nasa.gov/FTP/nustar/data/obs/00/3/30001023002/event_cl"
NAS = MISSION_OBSERVATIONS / "nustar" / OBS_ID
FIXTURES = Path(__file__).resolve().parent / "fixtures"


def observation_path(module="A"):
    name = f"nu{OBS_ID}{module}01_cl.evt.gz"
    for path in (FIXTURES / name, NAS / name):
        if path.is_file():
            return path
    pytest.skip(f"Install the verified NuSTAR observation from {SOURCE}/{name}")


def reference_events(module="A"):
    path = observation_path(module)
    assert hashlib.sha256(path.read_bytes()).hexdigest() == SHA256[module]
    with fits.open(path) as hdus:
        assert len(hdus) == 7
        assert all(hdu.verify_checksum() == hdu.verify_datasum() == 1 for hdu in hdus)
        table, gti = hdus["EVENTS"], hdus["GTI"]
        header = table.header
        assert header["OBS_ID"] == OBS_ID
        assert header["OBJECT"] == "4U0142p61"
        assert header["INSTRUME"] == f"FPM{module}"
        assert header["TIMESYS"] == "TT" and header["TIMEREF"] == "LOCAL"
        assert not header["CLOCKAPP"] and header["TASSIGN"] == "SATELLITE"
        assert header["TIMEZERO"] == 0
        assert "TIMEDEL" not in header and "TIMEPIXR" not in header
        assert header["TSTART"] == int(EPOCH)
        assert header["TCRPX38"] == header["TCRPX39"] == 500.5
        assert abs(header["TCDLT38"]) == header["TCDLT39"] == 0.0006828076
        assert len(table.data) == ROWS[module] and len(gti.data) == 153
        expected = {
            key.lower(): table.data[key].copy()
            for key in ("TIME", "PI", "PRIOR", "X", "Y")
        }
        intervals = np.column_stack((gti.data["START"], gti.data["STOP"]))

    events = EventList.read(str(path), fmt="ogip", additional_columns=["PRIOR", "X", "Y"])
    for key, values in expected.items():
        np.testing.assert_array_equal(getattr(events, key), values)
    np.testing.assert_array_equal(events.gti, intervals)
    # NuSTAR PI describes 40 eV channels whose centre is offset by 1.62 keV.
    np.testing.assert_allclose(events.energy, 1.62 + 0.04 * events.pi, rtol=2e-15)
    assert events.dt == 0   # no declared resolution; no claim of an ideal clock
    return events


def selected_mask(events, gti):
    """60-arcsec on-source region, 3-79 keV and half-open recorded GTIs."""
    radius = 60 / (0.0006828076 * 3600)
    region = (events.x - 500.5)**2 + (events.y - 500.5)**2 <= radius**2
    band = (events.energy >= 3) & (events.energy < 79)
    index = np.searchsorted(gti[:, 0], events.time, side="right") - 1
    exposure = (index >= 0) & (events.time < gti[np.maximum(index, 0), 1])
    # DataService preserves FITS TNULL masks on X/Y, whereas the direct
    # Stingray reader returns the original negative sentinels. An undefined
    # sky coordinate cannot establish membership in the source region.
    return np.asarray(np.ma.filled(region & band & exposure, False), dtype=bool)


def magnetar_events(module="A", *, initial_gtis=None):
    """Measured photons with the recorded clock unchanged, inside user-selected GTIs."""
    raw = reference_events(module)
    gti = raw.gti if initial_gtis is None else raw.gti[:initial_gtis]
    keep = selected_mask(raw, gti)
    events = raw.apply_mask(keep, inplace=False)
    events.gti = gti.copy()
    if initial_gtis is None:
        assert len(events.time) == SELECTED[module]
    return events
