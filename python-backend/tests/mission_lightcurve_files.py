"""OGIP representations of measured NICER and RXTE photon histograms.

These are derived photometry products, not archive light-curve files. Exposure
cuts, binning, energy selections and FITS encodings below retain the original
measured photons and reference clocks. Original observation digests are recorded
in the FITS headers and verified by the mission helpers before each source is used.
"""

from functools import lru_cache

from astropy.io import fits
import numpy as np

from tests import mission_nicer, mission_rxte


NICER_START = 187470884.0
NICER_MJDREF = 56658.000777592592592593
PI_BANDS = ((20, 200), (200, 500), (500, 1500))


@lru_cache(maxsize=1)
def _nicer_observation():
    return mission_nicer.checked_observation()


def nicer_bins(dt=1.0, count=100, fractions=None, bands=None):
    """Histogram actual arrivals over selected live fractions of complete bins."""
    times, pi, _, gtis = _nicer_observation()
    edges = NICER_START + np.arange(count + 1) * dt
    assert np.any((gtis[:, 0] <= edges[0]) & (edges[-1] <= gtis[:, 1]))
    live = np.ones(count) if fractions is None else np.asarray(fractions, dtype=float)
    assert live.shape == (count,) and np.all((0 < live) & (live <= 1))
    stops = edges[:-1] + dt * live

    def histogram(arrivals):
        return np.searchsorted(arrivals, stops) - np.searchsorted(arrivals, edges[:-1])

    assert np.all(np.diff(times) >= 0)
    if bands is None:
        counts = histogram(times)
    else:
        counts = np.column_stack([
            histogram(times[(pi >= low) & (pi < high)]) for low, high in bands
        ])
    return edges[:-1] + dt / 2, counts, np.sqrt(counts), live, (edges[0], edges[-1])


def rates_hdu(columns, *, name="RATE", **header):
    hdu = fits.BinTableHDU.from_columns(columns, name=name)
    hdu.header.update(header)
    return hdu


def write_tables(path, tables, gti=None, gti_name="GTI"):
    hdus = [fits.PrimaryHDU(), *tables]
    if gti is not None:
        intervals = np.asarray(gti).reshape(-1, 2)
        hdus.append(fits.BinTableHDU.from_columns([
            fits.Column("START", "D", array=intervals[:, 0]),
            fits.Column("STOP", "D", array=intervals[:, 1]),
        ], name=gti_name))
    fits.HDUList(hdus).writeto(path, checksum=True)
    return path


def nicer_header(dt, bounds, *, split=True, timezero=-1.0):
    header = dict(
        TELESCOP="NICER", INSTRUME="XTI", OBJECT="kap01_Cet",
        OBS_ID="2300020114", TIMEUNIT="s", TIMESYS="TT", TIMEREF="LOCAL",
        TIMEZERO=timezero, TSTART=bounds[0] - timezero, TSTOP=bounds[1] - timezero,
        TIMEDEL=dt, TIMEPIXR=0.5, SRC_SHA=mission_nicer.SHA256,
    )
    if split:
        header.update(MJDREFI=56658, MJDREFF=0.000777592592592593)
    else:
        header["MJDREF"] = NICER_MJDREF
    return header


def selection_fractions(count=100):
    # Retain only the first half of the 11th observed bin. The remaining
    # bins retain every observed photon in the selected good-time interval.
    live = np.ones(count)
    live[10] = .5
    return live


def nicer_rate_file(path, *, dt=1.0, count=100, split=True, partial=True):
    live = selection_fractions(count) if partial else None
    time, counts, errors, fractions, bounds = nicer_bins(dt, count, live)
    columns = [
        fits.Column("TIME", "D", array=time + 1),
        fits.Column("RATE", "D", array=counts / dt),
        fits.Column("ERROR", "D", array=errors / dt),
        fits.Column("FRACEXP", "D", array=fractions),
    ]
    return write_tables(path, [rates_hdu(columns, **nicer_header(dt, bounds, split=split))], bounds)


def multiband_rate_file(path, *, missing_epoch=False):
    dt = 2.0
    time, counts, errors, _, bounds = nicer_bins(dt, 30, bands=PI_BANDS)
    header = nicer_header(dt, bounds, split=False, timezero=0)
    if missing_epoch:
        del header["MJDREF"]
    columns = [
        fits.Column("TIME", "D", array=time),
        fits.Column("RATE", "3D", array=counts / dt),
        fits.Column("RATE_ERR", "3D", array=errors / dt),
    ]
    return write_tables(path, [rates_hdu(columns, **header)], bounds)


def generic_counts_file(path, *, relative=False):
    time, counts, _, _, bounds = nicer_bins(2., 20)
    header = {"SRC_SHA": mission_nicer.SHA256, "OBS_ID": "2300020114"}
    if relative:
        header["TIMESYS"] = "RELATIVE"
        time = time - bounds[0]
    return write_tables(path, [rates_hdu([
        fits.Column("TIME", "D", array=time),
        fits.Column("COUNTS", "J", array=counts),
    ], name="LIGHTCURVE", **header)])


def rxte_bins(dt=.125, count=64, fractions=None):
    events = mission_rxte.observed_window(((0, count * dt),))
    edges = np.arange(count + 1) * dt
    live = np.ones(count) if fractions is None else np.asarray(fractions, dtype=float)
    counts = np.searchsorted(events.time, edges[:-1] + dt * live) - np.searchsorted(
        events.time, edges[:-1]
    )
    return edges[:-1] + dt / 2, counts, np.sqrt(counts), events


def rxte_rate_file(path, *, days=False):
    time, counts, errors, events = rxte_bins()
    dt = .125
    # Re-encode the same centered arrivals with a nonzero offset or OGIP
    # absolute truncated Julian day convention, without changing the counts.
    header = dict(
        TELESCOP="XTE", INSTRUME="PCA", OBJECT="M82_ULX", TIMESYS="TDB",
        TIMEREF="SOLARSYSTEM", PLEPHEM="JPL-DE430", TIMEPIXR=.5,
        SRC_SHA=mission_rxte.SHA256,
    )
    if days:
        absolute_day = float(events.mjdref) - 40000
        header.update(TIMEUNIT="d", TIMEZERO=absolute_day, TSTART=absolute_day,
                      TSTOP=absolute_day + 8 / 86400, TIMEDEL=dt / 86400)
        encoded = time
        intervals = None  # The absolute-day reader infers GTIs from time tags.
    else:
        offset = 3.0
        encoded = time - offset
        header.update(TIMEUNIT="s", MJDREF=float(events.mjdref), TIMEZERO=offset,
                      TSTART=0.0, TSTOP=8.0, TIMEDEL=dt)
        intervals = events.gti
    return write_tables(path, [rates_hdu([
        fits.Column("TIME", "D", array=encoded),
        fits.Column("RATE", "D", array=counts / dt),
        fits.Column("ERROR", "D", array=errors / dt),
    ], **header)], intervals, gti_name="STDGTI")
