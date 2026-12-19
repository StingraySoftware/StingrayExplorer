"""Crab detector rows from Stingray's processed AstroSat LAXPC excerpt.

The observation log at https://web.iucaa.in/~astrosat/czti_dqr/merged.html
confirms the ID, target and date. The installed 2.3.2 wheel RECORD pins the
excerpt below. No FITS checksums or GTI table are present. The parent TSTOP
does not describe this cutout. Use these rows for detector and column checks,
never to establish absolute exposure, source rates or response calibration.
"""

from hashlib import sha256
from importlib.metadata import distribution
from pathlib import Path

from astropy.io import fits
import numpy as np
from stingray import EventList

OBSERVATION = Path(
    distribution("stingray").locate_file("stingray/tests/data/laxpc_file_read.fits")
)
SHA256 = "c8b71a5caf767852d31cadec887d6cc70d63344d6fcf598ba7fd7d77553d9fe4"


def checked_rows():
    assert sha256(OBSERVATION.read_bytes()).hexdigest() == SHA256
    with fits.open(OBSERVATION) as hdus:
        hdus.verify("exception")
        header = hdus[0].header
        assert header["TELESCOP"] == "ASTROSAT" and header["INSTRUME"] == "LAXPC3"
        assert header["OBS_ID"] == "C07_014T01_9000005314"
        assert header["OBJECT"] == "Crab" and header["DATE-OBS"] == "2022-08-25"
        assert header["TIMESYS"] == "UTC" and header["TIMEUNIT"] == "s"
        assert header["MJDREFI"] == 55197 and header["MJDREFF"] == 0
        events = hdus["event file"]
        assert events.columns["Energy"].unit == "keV"
        data = events.data
        ids = data["LAXPC_No."]
        assert len(ids) == 1000 and np.flatnonzero(ids == 2)[0] == 313
        np.testing.assert_array_equal(
            np.unique(ids, return_counts=True), [[1, 2], [453, 547]]
        )
        return data["TIME"].copy(), data["Energy"].copy(), ids.copy()


def crab_events():
    time, energy, detectors = checked_rows()
    events = EventList.read(str(OBSERVATION), fmt="ogip")
    np.testing.assert_array_equal(events.time, time)
    np.testing.assert_array_equal(events.energy, energy)
    np.testing.assert_array_equal(events.detector_id, detectors)
    return events
