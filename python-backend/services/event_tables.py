"""Validate ECSV measurements before Stingray turns columns into plain arrays."""

import warnings

import numpy as np
from stingray import EventList

from .event_gti_clock import _seconds_per


class EventTableError(ValueError):
    """Fixed, user-facing guidance without paths or input values."""


def _factor(unit, kind):
    if kind == "energy":
        ratio = {"keV": (1, 1), "eV": (1, 1000), "MeV": (1000, 1)}.get(
            str(unit).strip()
        )
    else:
        ratio = _seconds_per(unit)
    if ratio is None:
        raise EventTableError(
            "Unsupported ECSV time or energy unit. Use seconds and keV."
        )
    return ratio


def _rescale(values, ratio):
    data = np.asarray(values)
    if data.dtype.kind not in "iuf" or np.any(np.ma.getmaskarray(values)):
        raise EventTableError("ECSV measurements must be real and unmasked.")
    if ratio == (1, 1):
        return data
    result = data.astype(np.longdouble if data.dtype.itemsize > 8 else float)
    with np.errstate(over="raise", invalid="raise"):
        result *= ratio[0]
        result /= ratio[1]
    return result


def _axis(table, key, standard):
    column = table[key]
    if column.ndim != 1:
        raise EventTableError("Expected scalar ECSV photon times and energies.")
    declared = table.meta.get(key + "_unit")
    ratio = _factor(column.unit or declared or standard, key)
    if declared and _factor(declared, key) != ratio:
        raise EventTableError("Conflicting ECSV column and metadata units.")
    converted = _rescale(column, ratio)
    if ratio != (1, 1):
        table[key] = converted
        warnings.warn(f"Converted ECSV {key} values to {standard}.", UserWarning)
    table.meta[key + "_unit"] = standard
    return ratio


class EventTableReader(EventList):
    """Use Stingray's ECSV, case and complex-column handling with a typed table hook."""

    @classmethod
    def from_astropy_table(cls, ts):
        meta = ts.meta
        if not len(ts) or "time" not in ts.colnames:
            raise EventTableError(
                "Choose a nonempty ECSV event table with a time column."
            )
        if {"counts", "countrate"}.intersection(ts.colnames) and (
            "err_dist" in meta or "count_unit" in meta
        ):
            raise EventTableError(
                "This is a binned light curve. Choose individual event times."
            )
        if set(ts.colnames).intersection(meta) or any(
            key.startswith("_")
            or callable(getattr(EventList, key, None))
            or key in ("main_array_attr", "not_array_attr")
            for key in (*ts.colnames, *meta)
        ):
            raise EventTableError(
                "An ECSV field conflicts with a reserved event attribute."
            )
        if meta.get("extended_precision"):
            raise EventTableError(
                "This table contains split precision values. Use the original project for analysis."
            )
        for column in ts.itercols():
            if np.any(np.ma.getmaskarray(column)):
                raise EventTableError("ECSV event columns must be unmasked.")
        scale = _axis(ts, "time", "s")
        if "energy" in ts.colnames:
            _axis(ts, "energy", "keV")
        for field, key in (("gti", "gti_time_unit"), ("dt", "dt_unit")):
            if meta.get(field) is None:
                continue
            ratio = _factor(meta[key], field) if meta.get(key) else scale
            values = _rescale(meta[field], ratio)
            if field == "gti" and (values.ndim != 2 or values.shape[1] != 2):
                raise EventTableError("ECSV GTIs must be pairs of time bounds.")
            if field == "dt" and values.ndim:
                raise EventTableError("ECSV event resolution must be a scalar.")
            meta[field] = values[()] if values.ndim == 0 else values
            meta[key] = "s"
        return EventList.from_astropy_table(ts)
