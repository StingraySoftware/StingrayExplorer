"""Clock advice shared by the event catalogue and captured timing products."""

from decimal import Decimal, InvalidOperation

import numpy as np


def masked_pulsar_column(values):
    """Reject masked timing inputs before ndarray conversion loses their mask."""
    # Keep the existing NumPy masked-array restriction. Astropy Masked
    # arrays expose masked rows without subclassing np.ma.MaskedArray.
    return np.ma.isMaskedArray(values) or np.ma.is_masked(values)


def clock_warnings(source, *, policy="v2"):
    """Report declarations only. Never infer a correction from a clock label."""

    def value(key):
        if isinstance(source, dict):
            return source.get(key)
        return getattr(source, key, None)

    def label(key):
        raw = value(key)
        if not isinstance(raw, str):
            return ""
        text = raw.strip().upper()
        return "" if text in {"NONE", "UNKNOWN", "UNDEFINED", "N/A"} else text

    reference, scale = label("timeref"), label("timesys")
    if policy == "v2":
        reference = {
            "SSB": "SOLARSYSTEM",
            "BARYCENTRE": "BARYCENTER",
            "GEOCENTRE": "GEOCENTER",
            "TOPOCENTRE": "TOPOCENTER",
        }.get(reference, reference)
    messages = []
    if reference in {"LOCAL", "TOPOCENTER", "GEOCENTER", "GEOCENTRIC"}:
        messages.append(
            "TIMEREF places times at the observer or Earth. Check barycentric "
            "delays before comparing with a Solar System ephemeris."
        )
    elif reference == "SOURCE" and policy == "v2":
        messages.append(
            "TIMEREF indicates source emission times. Verify the binary model and avoid applying the same orbital correction twice."
        )
    elif reference not in {"SOLARSYSTEM", "BARYCENTER", "BARYCENTRIC"}:
        messages.append(
            "TIMEREF is absent or unrecognized. Verify the input time reference "
            "before interpreting pulse phases."
        )
    if not scale:
        messages.append(
            "TIMESYS is unknown. Check the time scale of the timing solution."
        )
    elif scale not in {"TDB", "TCB"}:
        messages.append(
            "TIMESYS differs from TDB and TCB. Check the ephemeris time scale "
            "before comparing frequencies or arrival times."
        )
    elif scale == "TCB":
        messages.append("TIMESYS is TCB. A timing solution in TDB requires conversion.")
    if (
        reference in {"SOLARSYSTEM", "BARYCENTER", "BARYCENTRIC"}
        or scale in {"TDB", "TCB"}
    ) and not label("ephem"):
        messages.append(
            "The Solar System ephemeris is unspecified. Verify which ephemeris was used."
        )
    try:
        epoch = Decimal(str(value("mjdref")))
        missing = not epoch.is_finite() or epoch.is_zero()
    except InvalidOperation:
        missing = True
    if missing:
        messages.append(
            "MJDREF is missing, invalid or zero. Confirm the absolute epoch "
            "before comparing observations."
        )
    return messages
