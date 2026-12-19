"""Validate tabular measurements before Stingray turns columns into plain arrays."""

import warnings

import numpy as np
from stingray import EventList

from .event_gti_clock import EventTableError, _seconds_per


def _factor(unit, kind):
    if kind == "energy":
        ratio = {"keV": (1, 1), "eV": (1, 1000), "MeV": (1000, 1)}.get(
            str(unit).strip()
        )
    else:
        ratio = _seconds_per(unit)
    if ratio is None:
        raise EventTableError(
            "Unsupported event table time or energy unit. Use seconds and keV."
        )
    return ratio


def _rescale(values, ratio, *, time_coordinate=False):
    data = np.asarray(values)
    if data.dtype.kind not in "iuf" or np.any(np.ma.getmaskarray(values)):
        raise EventTableError("Event table measurements must be real and unmasked.")
    if ratio == (1, 1):
        return data
    # Match the FITS selection clock when converting time coordinates.
    # Integer ticks can exceed binary64's exact range even when the
    # resulting seconds are well within the extended-precision range.
    result = data.astype(
        np.longdouble if time_coordinate or data.dtype.itemsize > 8 else float
    )
    with np.errstate(over="raise", invalid="raise"):
        result *= ratio[0]
        result /= ratio[1]
    return result


def _axis(table, key, standard):
    column = table[key]
    if column.ndim != 1:
        raise EventTableError("Expected scalar photon times and energies.")
    declared = table.meta.get(key + "_unit")
    ratio = _factor(column.unit or declared or standard, key)
    if declared and _factor(declared, key) != ratio:
        raise EventTableError("Conflicting event column and metadata units.")
    # Channel masks are retained separately through Stingray's plain-array
    # conversion. Avoid scaling any hidden payload as a measurement.
    values = column.filled(0) if np.ma.is_masked(column) else column
    converted = _rescale(values, ratio, time_coordinate=key == "time")
    if ratio != (1, 1):
        table.meta.setdefault(key + "_input_unit", str(column.unit or declared))
        table[key] = converted
        warnings.warn(f"Converted event table {key} values to {standard}.", UserWarning)
    table.meta[key + "_unit"] = standard
    return ratio


class EventTableReader(EventList):
    """Keep Stingray's table handling with a typed hook for physical columns."""

    @classmethod
    def read_hdf5_events(cls, handle, h5py_module):
        from .io_utility_service import HDF5_GROUP_PATH, _read_hdf5_table

        if HDF5_GROUP_PATH not in handle:
            return cls.read(handle, fmt="hdf5")
        # An Explorer export also contains a manifest. Never let a generic
        # reader pick an arbitrary dataset or discard its mask declarations.
        table, _ = _read_hdf5_table(
            handle, h5py_module, object_type="event_list", object_name=None
        )
        for name in table.colnames:
            if name != name.lower():
                table.rename_column(name, name.lower())
        return cls.from_astropy_table(table)

    @classmethod
    def from_astropy_table(cls, ts):
        meta = ts.meta
        if not len(ts) or "time" not in ts.colnames:
            raise EventTableError(
                "Choose a nonempty event table with a time column."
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
                "A table field conflicts with a reserved event attribute."
            )
        if meta.get("extended_precision"):
            raise EventTableError(
                "This table contains split precision values. Use the original project for analysis."
            )
        masks = {}
        # Allow scalar auxiliary measurements (for example event weights),
        # while keeping timing, detector identity and metadata mandatory
        # wherever supplied. Include this version's native instance fields.
        reserved = set(dir(EventList())) | {
            "time", "gti", "dt", "detector_id", "event_lineage", "energy_origin",
            "energy_calibration", "result_identity", "time_unit", "energy_unit",
        }
        for column in ts.itercols():
            if np.ma.is_masked(column):
                if column.name in reserved and column.name not in ("energy", "pi"):
                    raise EventTableError(
                        "Only energy, PI and additional measurement columns may be masked."
                    )
                if column.ndim != 1 or column.dtype.kind not in "iuf":
                    raise EventTableError("Masked channels must be scalar numeric measurements.")
                masks[column.name] = np.ma.getmaskarray(column).copy()
        scale = _axis(ts, "time", "s")
        if "energy" in ts.colnames:
            _axis(ts, "energy", "keV")
        for field, key in (("gti", "gti_time_unit"), ("dt", "dt_unit")):
            if meta.get(field) is None:
                continue
            ratio = _factor(meta[key], field) if meta.get(key) else scale
            values = _rescale(meta[field], ratio, time_coordinate=True)
            if field == "gti" and (values.ndim != 2 or values.shape[1] != 2):
                raise EventTableError("GTIs must be pairs of time bounds.")
            if field == "dt" and values.ndim:
                raise EventTableError("Event resolution must be a scalar.")
            meta[field] = values[()] if values.ndim == 0 else values
            meta[key] = "s"
        events = EventList.from_astropy_table(ts)
        for field, mask in masks.items():
            setattr(events, field, np.ma.array(getattr(events, field), mask=mask, copy=False))
        return events
