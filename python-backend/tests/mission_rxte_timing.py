"""Measured 4U 1636−53 PCA event timing on a rebased TT local clock."""

import numpy as np
from astropy.io import fits
from stingray import EventList

from tests.mission_rxte_compressed import LARGE, checked_channels


def timing_events():
    """Verify native arrivals, detector IDs, channel decode and common GTIs."""
    _, channels = checked_channels(LARGE)
    with fits.open(LARGE, memmap=False) as hdus:
        table = hdus["XTE_SE"]
        header = table.header
        width = header["TIMEDEL"]
        assert width == 2**-13 and header["TIMEPIXR"] == 0
        original = np.asarray(table.data["TIME"], dtype=np.longdouble)
        origin_shift = np.longdouble(header["TIMEZERO"])
        photons = original + (origin_shift + width / 2)
        detectors = table.data["PCUID"].copy()
        intervals = [hdu.data for hdu in hdus if hdu.name == "GTI"]
        assert len(intervals) == 2 and all(len(table) == 1 for table in intervals)
        assert all(h.header["TIMEZERO"] == header["TIMEZERO"] for h in hdus if h.name == "GTI")
        gti = np.array([[max(row["START"][0] for row in intervals),
                         min(row["STOP"][0] for row in intervals)]], dtype=np.longdouble)
        gti += origin_shift
        mjdref = np.longdouble(header["MJDREFI"]) + np.longdouble(header["MJDREFF"])
    # The source contains two independent PCUs. The clock rebase uses an exact
    # binary fraction of a day, as for the other measured RXTE fixture.
    offset = np.ceil(gti[0, 0] * 4096 / 86400) / 4096
    shift = offset * 86400
    events = EventList(
        time=photons - shift, pi=channels, detector_id=detectors, gti=gti - shift,
        mjdref=mjdref + offset, dt=width, mission="XTE", instr="PCA",
        timesys="TT", timeref="LOCAL",
    )
    events.obsid = "93087-01-02-11"
    assert len(events.time) == 400189
    assert set(events.detector_id) == {2, 4}
    np.testing.assert_array_equal(events.time + shift, photons)
    np.testing.assert_array_equal(events.gti + shift, gti)
    return events


def timing_window(intervals=((0, 512),), *, detector=None):
    """Select unchanged measured photon arrivals and contained GTI intervals."""
    events = timing_events()
    gti = np.asarray(intervals, dtype=np.longdouble)
    assert events.gti[0, 0] <= gti[0, 0] < gti[-1, 1] <= events.gti[0, 1]
    keep = np.logical_or.reduce([
        (events.time >= lo) & (events.time < hi) for lo, hi in gti
    ])
    if detector is not None:
        keep &= events.detector_id == detector
    selected = events.apply_mask(keep)
    selected.gti = gti
    return selected


def nicer_tutorial_pair():
    """Independent physical detector groups of the verified tutorial selection."""
    import hashlib
    import pytest
    from tests.test_io_utility_service import NICER_TUTORIAL as SOURCE
    from tests.check_nicer_psd import load_reference

    if not SOURCE.is_file():
        pytest.skip("Optional verified NICER spectral timing tutorial observation unavailable")
    record = load_reference()
    selection = record["selection"]
    origin = selection["origin_seconds"]
    length = selection["time_range_relative_seconds"][1]
    lo, hi = selection["native_row_slice"]
    assert SOURCE.stat().st_size == record["source"]["source_file_bytes"]
    with fits.open(SOURCE, memmap=True, lazy_load_hdus=True) as hdus:
        hdu, good = hdus["EVENTS"], hdus["GTI"]
        header = hdu.header
        assert header["OBS_ID"] == "1200120106"
        assert header["CHECKSUM"] == "5hUIAhRI6hRIAhRI" and good.header["CHECKSUM"] == "GVcFGSZDGSbDGSZD"
        assert header["TIMEZERO"] == header["TIMEPIXR"] == 0
        assert header["TIMESYS"] == "TDB" and header["TIMEREF"] == "SOLARSYSTEM"
        assert np.any((good.data["START"] <= origin) & (good.data["STOP"] >= origin + length))
        local = np.array(hdu.data["TIME"][lo:hi], dtype=float) - origin + header["TIMEDEL"] / 2
        pi = np.array(hdu.data["PI"][lo:hi])
        detector = np.array(hdu.data["DET_ID"][lo:hi])
        native_resolution = header["TIMEDEL"]
        epoch = np.longdouble(header["MJDREFI"]) + np.longdouble(header["MJDREFF"]) + np.longdouble(origin) / 86400
    band = selection["pi_range_half_open"]
    keep = (pi >= band[0]) & (pi < band[1]) & (local >= 0) & (local < length)
    selected = local[keep]
    assert len(selected) == selection["n_photons"]
    assert hashlib.sha256(selected.astype("<f8").tobytes()).hexdigest() == selection["selection_time_sha256_little_endian_float64"]
    pi, detector = pi[keep], detector[keep]
    # Detector IDs are recorded mission data, not any generated partition of
    # one stream. Both groups share the identical original barycentric GTI.
    streams = []
    for group in (0, 1):
        select = detector % 2 == group
        streams.append(EventList(time=selected[select], pi=pi[select], detector_id=detector[select],
                                 dt=native_resolution, gti=[[0, length]], mjdref=epoch,
                                 timesys="TDB", timeref="SOLARSYSTEM", mission="NICER", instr="XTI"))
        streams[-1].obsid = "1200120106"
    assert sum(len(s.time) for s in streams) == len(selected)
    assert not set(streams[0].detector_id) & set(streams[1].detector_id)
    return streams
