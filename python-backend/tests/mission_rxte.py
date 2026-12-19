"""Unmodified RXTE PCA GoodXenon observation excerpt shipped with Stingray."""

import hashlib
from pathlib import Path

import numpy as np
from astropy.io import fits
from stingray import EventList, Lightcurve
from stingray.io import FITSTimeseriesReader


OBSERVATION = Path(__file__).resolve().parents[2] / "files/data/xte_gx_test.evt.gz"
SHA256 = "34fe9cbfe71bf89b5bec24e93adc113557c3a09349e90f51476beb8a24bfbf6d"


def checked_observation():
    assert hashlib.sha256(OBSERVATION.read_bytes()).hexdigest() == SHA256
    with fits.open(OBSERVATION) as hdus:
        for hdu in hdus:
            assert hdu.verify_checksum() == hdu.verify_datasum() == 1
        events = hdus["XTE_SE"]
        assert events.header["OBJECT"] == "M82_ULX"
        assert events.header["DATAMODE"] == "GoodXenon_2s"
        assert events.header["DATE-OBS"] == "2009-12-18T23:51:44"
        assert events.header["TIMESYS"] == "TDB"
        assert events.header["TIMEREF"] == "SOLARSYSTEM"
        assert len(events.data) == 3518
        # The two GTI extensions explicitly set TIMEZERO=0. Unlike event
        # timestamps, these are interval bounds with no photon centering.
        intervals = [hdu.data for hdu in hdus if hdu.name == "GTI"]
        assert len(intervals) == 2 and all(len(table) == 1 for table in intervals)
        assert all(h.header["TIMEZERO"] == 0 for h in hdus if h.name == "GTI")
        start = max(table["START"][0] for table in intervals)
        stop = min(table["STOP"][0] for table in intervals)
        return np.array([[start, stop]], dtype=np.longdouble)


def reference_events(*, additional_columns=None):
    intervals = checked_observation()
    try:
        options = {"additional_columns": list(additional_columns)} if additional_columns else {}
        events = EventList.read(str(OBSERVATION), fmt="ogip", **options)
    except KeyError as error:
        if error.args != ("Keyword 'TELESCOP' not found.",):
            raise
        # Early Stingray probes only the empty primary header by default.
        events = FITSTimeseriesReader(
            str(OBSERVATION), output_class=EventList, force_hduname="XTE_SE",
            additional_columns=list(additional_columns) if additional_columns else None,
        )[:]
    with fits.open(OBSERVATION) as hdus:
        table = hdus["XTE_SE"]
        width = table.header["TIMEDEL"]
        assert width == 2**-20 and table.header["TIMEPIXR"] == 0
        measured = table.data["TIME"]
        if events.timezero == 0 and not events.dt:
            # Before TIMEPIXR support the returned values are left edges.
            np.testing.assert_array_equal(events.time, measured)
            events.time = events.time + width / 2
            events.timezero, events.dt = width / 2, width
        np.testing.assert_array_equal(events.time, measured + width / 2)
        assert events.dt == width
    events.gti = intervals
    return events


def local_epoch_events():
    """Rebase M82 onto an exact 1/4096 d step inside the common GTI."""
    events = reference_events()
    offset = np.ceil(events.gti[0, 0] * 4096 / 86400) / 4096
    rebased = events.change_mjdref(events.mjdref + offset)
    for field in ("time", "gti"):
        np.testing.assert_array_equal(getattr(rebased, field) + offset * 86400, getattr(events, field))
    assert rebased.gti[0, 0] < 0 and rebased.gti[0, 1] > 64
    return rebased


def observed_window(intervals=((0, 64),), *, pi=None):
    """Select measured photons and GTIs on the exactly rebased M82 clock."""
    events = local_epoch_events()
    gti = np.array(intervals, dtype=np.longdouble)
    assert events.gti[0, 0] <= gti[0, 0] < gti[-1, 1] <= events.gti[0, 1]
    keep = np.logical_or.reduce([
        (events.time >= lo) & (events.time < hi) for lo, hi in gti
    ])
    if pi is not None:
        keep &= (events.pi >= pi[0]) & (events.pi < pi[1])
    selected = events.apply_mask(keep)
    selected.gti = gti
    return selected


def empty_pi_band(intervals):
    """Native empty list from an unpopulated PI channel inside real exposure."""
    events = local_epoch_events()
    gti = np.array(intervals, dtype=np.longdouble)
    assert events.gti[0, 0] <= gti[0, 0] < gti[-1, 1] <= events.gti[0, 1]
    observed = np.zeros(len(events.time), dtype=bool)
    for start, stop in gti:
        observed |= (events.time >= start) & (events.time < stop)
    keep = observed & (events.pi < 2)
    assert observed.any() and not keep.any()
    return EventList(
        time=events.time[keep], gti=gti, mjdref=events.mjdref, dt=events.dt,
        mission=events.mission, instr=events.instr, timesys=events.timesys,
        timeref=events.timeref, ephem=events.ephem,
    )


def geocentric_input(events):
    """Express measured TDB arrivals as geocentric TT under the EPV00 model.

    Invert the geometric delay at the FITS ICRS direction with Astropy.
    This is a derived coordinate representation of these same photons,
    not a reconstruction of RXTE's original spacecraft clock.
    """
    from astropy import units as u
    from astropy.coordinates import EarthLocation, SkyCoord
    from astropy.time import Time, TimeDelta
    from astropy.utils import iers

    with fits.open(OBSERVATION) as hdus:
        header = hdus["XTE_SE"].header
        assert header["RADECSYS"] == "ICRS"
        direction = dict(ra_deg=header["RA_OBJ"], dec_deg=header["DEC_OBJ"])
    sky = SkyCoord(direction["ra_deg"] * u.deg, direction["dec_deg"] * u.deg)
    centre = EarthLocation.from_geocentric(0, 0, 0, unit=u.m)
    day = int(events.mjdref)
    epoch = Time(day, events.mjdref - day, format="mjd", scale="tdb")
    tt = Time(day, events.mjdref - day, format="mjd", scale="tt")
    values = np.concatenate([events.time, events.gti.ravel()])
    arrival = epoch + TimeDelta(values, format="sec")
    estimate = arrival
    with iers.conf.set_temp("auto_download", False):
        for _ in range(5):
            delay = estimate.light_travel_time(sky, location=centre, ephemeris="builtin")
            estimate = arrival - delay
    seconds = (estimate.tt - tt).to_value("sec", subfmt="long")
    source = events.apply_mask(np.ones(len(events.time), dtype=bool), inplace=False)
    source.time = seconds[:len(events.time)]
    source.gti = seconds[len(events.time):].reshape(events.gti.shape)
    source.timesys, source.timeref, source.ephem = "tt", "geocenter", None
    return source, direction


def selected_clock(path, offset, gti_offset, unit="s", *, split=False, mixed=False):
    """Re-encode the same centered arrivals. Exclude one of 16 six-second spans."""
    raw = reference_events()
    origin = raw.gti[0, 0]
    intervals = origin + np.array([[0, 36], [42, 96]])
    assert intervals[-1, 1] < raw.gti[0, 1]
    raw.gti = intervals
    with fits.open(OBSERVATION) as hdus:
        table = hdus[1]
        # Centering was already applied by the original OGIP read.
        table.header.update(TIMEZERO=offset, TIMEPIXR=0.5)
        table.columns["TIME"].unit = unit
        table.data["TIME"] = (raw.time - offset) * (1_000_000 if unit == "us" else 1)
        # One table records the selection inside the original common GTI.
        selection = fits.BinTableHDU.from_columns(
            hdus[2].columns, header=hdus[2].header, nrows=len(intervals)
        )
        header = selection.header
        if gti_offset is None:
            del header["TIMEZERO"]
            gti_offset = offset
        elif split:
            del header["TIMEZERO"]
            header.update(TIMEZERI=int(gti_offset), TIMEZERF=gti_offset - int(gti_offset))
        elif mixed:
            header.update(TIMEUNIT="ms", TIMEZERO=gti_offset * 1000)
            selection.columns["START"].unit = "ms"
        else:
            header["TIMEZERO"] = gti_offset
        selection.data["START"] = (intervals[:, 0] - gti_offset) * (1000 if mixed else 1)
        selection.data["STOP"] = intervals[:, 1] - gti_offset
        fits.HDUList([hdus[0], table, selection]).writeto(path, checksum=True)
    return raw


def load_observation(state, name="m82"):
    from services.data_service import DataService
    from services.utility_helpers import GrantedReadFile

    intervals = checked_observation()
    with OBSERVATION.open("rb") as stream:
        file = GrantedReadFile(OBSERVATION, stream, OBSERVATION.stat().st_size)
        response = DataService(state).load_event_list(
            str(OBSERVATION), name, _file_source=file
        )
    assert response["success"], response["message"]
    events = state.get_event_data(name)
    np.testing.assert_array_equal(events.gti, intervals)
    return events


def partial_first_bin(dt=0.25, bins=32):
    """Bin from half a bin before GTI start. Only count observed photons.

    As in binned FITS input, the time grid spans the full bin boundaries,
    while the exposure column records the actual overlap with the GTI.
    """
    events = reference_events()
    start, stop = events.gti[0]
    edges = start + (np.arange(bins + 1) - 0.5) * dt
    assert edges[-1] < stop
    observed = events.time[(events.time >= start) & (events.time < edges[-1])]
    counts = np.histogram(observed, edges)[0]
    curve = Lightcurve(
        edges[:-1] + dt / 2,
        counts,
        dt=dt,
        mjdref=events.mjdref,
        gti=[[edges[0], edges[-1]]],
        skip_checks=True,
    )
    curve.frac_exp = (edges[1:] - np.maximum(start, edges[:-1])) / dt
    assert curve.frac_exp[0] == 0.5 and np.all(curve.frac_exp[1:] == 1)
    return curve
