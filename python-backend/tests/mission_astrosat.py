"""Crab detector rows from Stingray's processed AstroSat LAXPC excerpt.

The observation log at https://web.iucaa.in/~astrosat/czti_dqr/merged.html
confirms the ID, target and date. The test-only copy is byte-for-byte from
stingray/tests/data/laxpc_file_read.fits in the 2.3.2 wheel, with its notice
in fixtures/Stingray-LICENSE.rst. Early wheels omit this file.
No FITS checksums or GTI table are present. The parent TSTOP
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
if not OBSERVATION.exists():
    OBSERVATION = Path(__file__).parent / "fixtures" / "laxpc_file_read.fits"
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
    if events.energy is None or events.detector_id is None:
        # Early readers lack the LAXPC field mapping. Request the measured
        # fields directly and compare them with Astropy before using them.
        events = EventList.read(
            str(OBSERVATION), fmt="ogip", additional_columns=["Energy", "LAXPC_No."]
        )
        if events.detector_id is None:
            column = next(k for k in ("laxpc_no.", "laxpc_no_") if hasattr(events, k))
            events.detector_id = vars(events).pop(column)
    np.testing.assert_array_equal(events.time, time)
    np.testing.assert_array_equal(events.energy, energy)
    np.testing.assert_array_equal(events.detector_id, detectors)
    return events
