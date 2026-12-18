"""A synthetic geocentre clock with a gap and a coincident photon pair."""

from pathlib import Path
import sys

from astropy.io import fits
import numpy as np


def write_observation(destination):
    times = np.r_[np.arange(500) / 8, 80 + np.arange(500) / 8]
    times[701] = times[700]
    events = fits.BinTableHDU.from_columns([
        fits.Column(name="TIME", format="D", unit="s", array=times),
        fits.Column(name="PI", format="J", array=np.arange(1000) + 10),
    ], name="EVENTS")
    gti = fits.BinTableHDU.from_columns([
        fits.Column(name="START", format="D", unit="s", array=[0, 80]),
        fits.Column(name="STOP", format="D", unit="s", array=[62.5, 142.5]),
    ], name="GTI")
    primary = fits.PrimaryHDU()
    primary.header.update(TELESCOP="NICER", INSTRUME="XTI", OBJECT="SYNTHETIC-GEOCENTRE")
    for hdu in (events, gti):
        hdu.header.update(
            TELESCOP="NICER", INSTRUME="XTI", MJDREFI=58000, MJDREFF=0.125,
            TIMESYS="TT", TIMEREF="GEOCENTER", TIMEUNIT="s", TIMEZERO=0.0,
            TIMEDEL=0.0, TSTART=0.0, TSTOP=142.5,
        )
    fits.HDUList([primary, events, gti]).writeto(destination, checksum=True)


if __name__ == "__main__":
    write_observation(Path(sys.argv[1]))
