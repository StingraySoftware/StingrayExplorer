"""Read light curves from mission FITS files (NICER, Swift-XRT, RXTE, OGIP tables).

Every supported Stingray release (2.2 - 2.3.2) provides
``stingray.io.lcurve_from_fits``, which is used whenever it can describe the
file: a one-dimensional RATE/RATE1/COUNTS column and a header stating
TIMEUNIT, TSTART/TSTOP and, for times in seconds, the reference epoch. Other
OGIP tables (multi-band rate columns, bare COUNTS tables, missing TSTART) use
an explicit reader following the same conventions. The reference epoch is
never guessed for times in seconds: a missing MJDREF is an error unless the
request supplies it or the header states the times are relative.

Times stay in extended precision (``np.longdouble``) wherever the installed
Stingray accepts them. Releases before 2.2.10 combined with a recent numba
reject 80-bit times (x86_64) in ``Lightcurve``'s checks; there times and GTIs
are built in float64 and the provenance records ``time_precision``.
"""

import os
import re
import tempfile
import warnings
from copy import deepcopy
from functools import lru_cache

import numpy as np
import stingray
from astropy.io import fits
from astropy.table import Table
from stingray import Lightcurve
from stingray.gti import create_gti_from_condition
from stingray.io import lcurve_from_fits

from .fits_nulls import check_gti_boundaries, missing_codes
from .lightcurve_fits_metadata import legacy_curve_cards, read_explorer_metadata

RATE_COLUMNS = ("RATE", "RATE1", "COUNTS")
ERROR_COLUMNS = {
    "RATE": ("ERROR", "RATE_ERR"),
    "RATE1": ("ERROR1",),
    "COUNTS": ("ERROR", "COUNTS_ERR"),
}
GTI_EXTENSIONS = ("GTI", "STDGTI")
SECONDS_PER = {"s": 1.0, "d": 86400.0}


@lru_cache(maxsize=1)
def lightcurve_accepts_longdouble():
    """Whether the installed Stingray builds a Lightcurve from longdouble times."""
    try:
        Lightcurve(
            np.array([0.5, 1.5], dtype=np.longdouble), [1.0, 1.0], dt=1.0, skip_checks=False
        )
    except Exception:  # numba typing errors escape older releases' checks
        return False
    return True


class LightcurveFileError(ValueError):
    """A FITS file that cannot be read as a light curve as requested."""


def _header_number(header, key):
    """Read KEY, or its KEYI + KEYF high-precision split, as a longdouble."""
    if header.get(key) is not None:
        return np.longdouble(header[key])
    integer, fraction = (
        ("TIMEZERI", "TIMEZERF") if key == "TIMEZERO" else (f"{key}I", f"{key}F")
    )
    if header.get(integer) is not None:
        return np.longdouble(header[integer]) + np.longdouble(header.get(fraction, 0))
    return None


def _column_names(hdu):
    """Match Astropy's case-insensitive field lookup for optional columns too."""
    return {name.upper() for name in hdu.columns.names}


def _rate_columns(hdu):
    names = _column_names(hdu)
    return [name for name in RATE_COLUMNS if name in names] if "TIME" in names else []


def _bands(hdu, column):
    shape = hdu.data[column].shape
    return shape[1] if len(shape) == 2 else 1


def _declared_bands(hdu, column):
    """Match FITS_rec field shape without reading, scaling or decoding the table."""
    field = hdu.columns[column]
    code = field.format.format
    if code in {"P", "Q"}:
        # The pair in the record dtype is a heap descriptor. The actual
        # variable-length field has one object per row.
        return 1
    if code == "X":
        return int(field.format.repeat)
    # ColDefs applies TDIM, including a shorter vector in a padded record.
    shape = hdu.columns.dtype.fields[field.name][0].shape
    return int(shape[0]) if len(shape) == 1 else 1


def _preserve_row_width(hdu):
    """Keep the original record stride if the last TDIM omits padding.

    Some Astropy releases give ColDefs.dtype the width up to the last
    *logical* value. The next row actually starts NAXIS1 bytes later.
    Only restore padding accounted for by the physical TFORM widths.
    """
    if not isinstance(hdu, fits.BinTableHDU):
        return False
    width = int(hdu.header["NAXIS1"])
    columns = hdu.columns
    dtype = columns.dtype
    if dtype.itemsize == width:
        return False
    if (
        dtype.itemsize > width
        or not columns[-1].dim
        or sum(fmt.dtype.itemsize for fmt in columns.formats) != width
    ):
        raise LightcurveFileError("FITS row size disagrees with the column layout")
    columns.dtype = np.dtype(
        {
            "names": dtype.names,
            "formats": [dtype.fields[name][0] for name in dtype.names],
            "offsets": [dtype.fields[name][1] for name in dtype.names],
            "itemsize": width,
        }
    )
    return True


def describe_lightcurve_hdus(hdul):
    """List table HDUs that look like light curves, for the HDU/band chooser."""
    found = []
    for index, hdu in enumerate(hdul):
        if not isinstance(hdu, fits.BinTableHDU):
            continue
        columns = _rate_columns(hdu)
        if not columns:
            continue
        header = hdu.header
        bands = {name: _declared_bands(hdu, name) for name in columns}
        found.append(
            {
                "index": index,
                "name": hdu.name,
                "rate_columns": columns,
                "n_rows": int(header["NAXIS2"]),
                "n_bands": bands[columns[0]],
                **({"has_fracexp": True} if "FRACEXP" in _column_names(hdu) else {}),
                **({"bands_by_column": bands} if len(set(bands.values())) > 1 else {}),
                "timeunit": header.get("TIMEUNIT"),
                "has_mjdref": _header_number(header, "MJDREF") is not None,
                "telescope": header.get("TELESCOP"),
                "instrument": header.get("INSTRUME"),
            }
        )
    return found


def _choose_hdu(hdul, hdu):
    candidates = describe_lightcurve_hdus(hdul)
    if hdu is None:
        if not candidates:
            raise LightcurveFileError(
                "This file has no light-curve table: no extension has a TIME "
                "column and a RATE, RATE1 or COUNTS column."
            )
        return candidates[0]
    for candidate in candidates:
        if hdu in (candidate["index"], candidate["name"]):
            return candidate
    raise LightcurveFileError(f"Extension {hdu!r} is not a light-curve table")


def _time_table_reference(header):
    """Resolve FITS data-subspace links on the selected rate HDU only.

    https://heasarc.gsfc.nasa.gov/docs/journal/axaf7.html describes the
    leading colon for a local table and numbered alternatives per detector.
    """
    axes = {
        key[5:] for key, value in header.items()
        if re.fullmatch(r"DSTYP[0-9]+", key) and str(value).strip().upper() == "TIME"
    }
    references = set()
    for key, value in header.items():
        match = re.fullmatch(r"([0-9]*)DSVAL([0-9]+)", key)
        if not match or match[2] not in axes or str(value).strip().upper() != "TABLE":
            continue
        reference = str(header.get(f"{match[1]}DSREF{match[2]}", "")).strip()
        if not re.fullmatch(r":[^:/\\]+", reference) or not reference[1:].strip():
            raise LightcurveFileError("The TIME filter must identify a local GTI table.")
        references.add(reference[1:].strip().upper())
    if len(references) > 1:
        raise LightcurveFileError("Multiple TIME filters refer to different GTI tables.")
    return next(iter(references), None)


def _gti_extension(hdul, rate, reference):
    if reference is not None:
        matches = [hdu for hdu in hdul if hdu.name.upper() == reference]
        if len(matches) != 1 or not isinstance(matches[0], fits.BinTableHDU):
            raise LightcurveFileError("The referenced GTI table is missing or ambiguous.")
        table = matches[0]
        if not {"START", "STOP"}.issubset(_column_names(table)) or not table.header["NAXIS2"]:
            raise LightcurveFileError("The referenced GTI needs START and STOP intervals.")
        for key in ("TIMESYS", "TIMEREF"):
            first, second = rate.header.get(key), table.header.get(key)
            if first and second and str(first).strip().upper() != str(second).strip().upper():
                raise LightcurveFileError(f"The referenced GTI has a different {key}.")
        epochs = [_header_number(hdu.header, "MJDREF") for hdu in (rate, table)]
        if None not in epochs and epochs[0] != epochs[1]:
            raise LightcurveFileError("The referenced GTI has a different MJDREF.")
        unit = table.header.get("TIMEUNIT", rate.header.get("TIMEUNIT", "s"))
        if any(str(table.columns[k].unit or unit).strip().lower() != "s" for k in ("START", "STOP")):
            raise LightcurveFileError("The referenced GTI must use seconds for START and STOP.")
        if _header_number(table.header, "TIMEZERO"):
            raise LightcurveFileError("The referenced GTI has an unsupported nonzero TIMEZERO.")
        return reference
    names = {hdu.name.upper() for hdu in hdul}
    return next((name for name in GTI_EXTENSIONS if name in names), None)


def _referenced_intervals(table):
    """Keep the original bounds to detect silent inference in lcurve_from_fits."""
    start, stop = table.data["START"], table.data["STOP"]
    if any(
        values.ndim != 1 or values.dtype.kind not in "iuf" or not np.isfinite(values).all()
        for values in (start, stop)
    ):
        raise LightcurveFileError("The referenced GTI needs finite scalar START and STOP values.")
    if np.any(stop <= start) or np.any(start[1:] < stop[:-1]):
        raise LightcurveFileError("Referenced GTI rows must be positive, ordered and nonoverlapping.")
    return start, stop


def _epoch(header, timeunit, mjdref):
    """(mjdref, source) for the explicit reader, or a clear error."""
    if mjdref is not None:
        return float(mjdref), "request"
    in_header = _header_number(header, "MJDREF")
    if in_header is not None:
        return float(in_header), "header"
    if str(header.get("TIMESYS", "")).strip().upper() == "RELATIVE":
        return 0.0, "relative_time"
    raise LightcurveFileError(
        "The light-curve header has no MJDREF (or MJDREFI/MJDREFF), so its "
        f"times in {'seconds' if timeunit != 'd' else 'days'} have no known "
        "reference epoch. Enter the mission's reference MJD to load it."
    )


def _from_stingray(stream, candidate, column, gti_extension, fracexp_limit):
    stream.seek(0)
    data = lcurve_from_fits(
        stream,
        gtistring=gti_extension or "GTI",
        ratecolumn=column,
        ratehdu=candidate["index"],
        fracexp_limit=fracexp_limit,
    )
    errors = np.asarray(data["err"], dtype=float)
    return {
        "time": np.asarray(data["time"]),
        "counts": np.asarray(data["counts"], dtype=float),
        "err": errors,
        "gti": np.asarray(data["gti"]),
        "mjdref": float(data["mjdref"]),
        "dt": float(data["dt"]),
    }


def _bin_values(hdu, name, band=None):
    """Treat TDIM=(1) as one shared value even for a multi-band rate."""
    values = np.asarray(hdu.data[name])
    missing = missing_codes(hdu, name, slice(None), None)
    if values.ndim == 2:
        index = 0 if values.shape[1] == 1 else band
        if index is None or index >= values.shape[1]:
            raise LightcurveFileError(f"{name} cannot be aligned to the selected band")
        values = values[:, index]
        if missing is not None:
            missing = missing[:, index]
    if values.ndim != 1 or len(values) != len(hdu.data):
        raise LightcurveFileError(f"{name} must supply one value per selected bin")
    # Use the same rejected-bin and uncertainty checks as floating-point
    # nulls. Never alter the original FITS data or another selected band.
    if missing is not None and missing.any():
        values = values.astype(float)
        values[missing] = np.nan
    return values


def _read_projected_scalar(hdul, candidate, column, gti_extension, fracexp_limit):
    """Give Stingray correctly aligned columns when it must reopen a table."""
    def projected(hdu, names):
        # Values have already been scaled by Astropy. Preserve the physical
        # timing metadata without applying structural or scaling cards twice.
        arrays = [_bin_values(hdu, name) for name in names]
        header = hdu.header.copy(strip=True)
        for key in ("CHECKSUM", "DATASUM", "THEAP"):
            header.remove(key, ignore_missing=True)
        return fits.BinTableHDU(np.rec.fromarrays(arrays, names=names), header=header)

    rate = hdul[candidate["index"]]
    names = ["TIME", column]
    for name in ("ERROR1" if column == "RATE1" else "ERROR", "FRACEXP"):
        if name in _column_names(rate):
            names.append(name)
    tables = [fits.PrimaryHDU(), projected(rate, names)]
    if gti_extension:
        tables.append(projected(hdul[gti_extension], ["START", "STOP"]))
    with tempfile.TemporaryFile(mode="w+b") as snapshot:
        fits.HDUList(tables).writeto(snapshot)
        snapshot.flush()
        with os.fdopen(os.dup(snapshot.fileno()), "rb") as source:
            return _from_stingray(source, {"index": 1}, column, gti_extension, fracexp_limit)


def _explicit(hdul, candidate, column, band, gti_extension, fracexp_limit, mjdref):
    hdu = hdul[candidate["index"]]
    header = hdu.header
    timeunit = str(header.get("TIMEUNIT", "s")).strip().lower()
    if timeunit not in SECONDS_PER:
        raise LightcurveFileError(f"Unsupported TIMEUNIT {timeunit!r}")
    if timeunit == "d":
        raise LightcurveFileError(
            "Light curves with times in days need TSTART, TSTOP and MJDREF in "
            "the header to be read"
        )
    epoch, epoch_source = _epoch(header, timeunit, mjdref)

    def column_values(name):
        return np.asarray(_bin_values(hdu, name, band), dtype=float)

    time = np.asarray(_bin_values(hdu, "TIME"), dtype=np.longdouble)
    timezero = _header_number(header, "TIMEZERO") or np.longdouble(0)
    tstart = _header_number(header, "TSTART")
    # Same convention as stingray.io.lcurve_from_fits: TIME is relative to
    # TSTART when every time precedes it.
    if tstart is not None and time[-1] < tstart:
        time = time + timezero + tstart
    else:
        time = time + timezero
    timedel = _header_number(header, "TIMEDEL")
    dt = float(timedel) if timedel is not None else float(np.median(np.diff(time)))

    values = column_values(column)
    names = _column_names(hdu)
    error_name = next((name for name in ERROR_COLUMNS[column] if name in names), None)
    errors = column_values(error_name) if error_name else None
    if column.startswith("RATE"):
        values = values * dt
        errors = errors * dt if errors is not None else None
    fracexp = (
        column_values("FRACEXP") if "FRACEXP" in names else np.ones_like(values)
    )
    good = np.isfinite(values) & (fracexp >= fracexp_limit)
    values = np.where(good, values / np.where(good, fracexp, 1), 0.0)
    if errors is not None:
        errors = np.where(good, errors / np.where(good, fracexp, 1), 0.0)

    if gti_extension:
        table = hdul[gti_extension].data
        gti = np.column_stack([table["START"], table["STOP"]]).astype(np.longdouble)
    else:
        # Bin-centred times: each good bin spans time +/- dt / 2.
        gti = create_gti_from_condition(time, good, dt=np.full(len(time), dt / 2))
    return {
        "time": time,
        "counts": values,
        "err": errors,
        "gti": gti,
        "mjdref": epoch,
        "dt": dt,
    }, epoch_source


def _sampling_columns(hdu, column, band, limit):
    """Retain the original exposure before the FITS reader scales accepted bins."""
    def selected(name):
        return np.asarray(_bin_values(hdu, name, band), dtype=float)

    names = _column_names(hdu)
    error = next((name for name in ERROR_COLUMNS[column] if name in names), None)
    fractions = selected("FRACEXP").copy() if "FRACEXP" in names else None
    good = np.isfinite(selected(column))
    if fractions is not None:
        good &= np.isfinite(fractions) & (fractions >= limit) & (fractions > 0) & (fractions <= 1)
    # Stingray falls back to zeros for absent or unreadable ERROR fields.
    # Validate a declared field before interpreting its returned zeros.
    supplied = selected(error) if error else None
    alternate = supplied.copy() if error in ("RATE_ERR", "COUNTS_ERR") else None
    return fractions, good, error, alternate


def _is_explorer_curve(hdul, hdu, column):
    return (
        column == "COUNTS"
        and hdul[0].header.get("CREATOR") == "Stingray Explorer"
        and hdu.name == "DATA"
        and hdu.header.get("HDUCLASS") == "STINGRAY"
        and hdu.header.get("HDUCLAS1") == "GENERIC"
    )


def _restore_exported_precision(hdul, rate_hdu, gti_extension):
    """Restore the exporter’s exact float64 parts, or refuse a lossy import."""
    from .event_precision import EventTableError, restore_event_precision

    metadata = read_explorer_metadata(hdul)
    gti_hdu = hdul[gti_extension] if gti_extension else None
    data_names = _column_names(rate_hdu)
    gti_names = _column_names(gti_hdu) if gti_hdu is not None else set()
    residuals = {name for name in data_names | gti_names
                 if name.endswith(("_RESIDUAL1", "_RESIDUAL2"))}
    if not metadata or "extended_precision" not in metadata:
        if residuals:
            raise LightcurveFileError("The exported light curve is missing split precision metadata.")
        return {}, {}

    schema = metadata["extended_precision"]
    try:
        table = Table(rate_hdu.data, copy=False)
        for column in rate_hdu.columns:
            if column.unit:
                table[column.name].unit = column.unit
        table.meta = deepcopy(metadata)
        restore_event_precision(table)
        names = {name.lower(): name for name in table.colnames}
        values = {name.lower(): np.asarray(table[names[name.lower()]])
                  for name in schema["columns"]}
        declared = {part.upper() for record in schema["columns"].values()
                    for part in record["parts"][1:]}
        records = {tuple(record["path"]): record for record in schema["metadata"]}
        if (data_names & residuals) != declared:
            raise LightcurveFileError("Unexpected split precision data columns.")
        restored = {}
        for key in ("mjdref", "dt"):
            if (key,) not in records:
                continue
            card = "MJDREF" if key == "mjdref" else "TIMEDEL"
            if rate_hdu.header.get(card) != metadata[key]:
                raise LightcurveFileError(f"Split precision {key} disagrees with the FITS header.")
            if key == "mjdref" and gti_hdu is not None:
                if gti_hdu.header.get(card) != metadata[key]:
                    raise LightcurveFileError("Split precision MJDREF disagrees with the FITS GTI header.")
            restored[key] = table.meta[key]
        if ("gti",) in records:
            if gti_hdu is None:
                raise LightcurveFileError("The split precision light curve has no GTI table.")
            parts = [metadata["gti"], *records[("gti",)]["residuals"]]
            expected_names = set()
            for index, part in enumerate(parts):
                for i, key in enumerate(("START", "STOP")):
                    name = f"{key}_residual{index}" if index else key
                    expected_names.add(name.upper())
                    if (name.upper() not in gti_names or gti_hdu.columns[name].unit != "s"
                            or not np.array_equal(gti_hdu.data[name], np.asarray(part)[:, i])):
                        raise LightcurveFileError("Split precision GTI parts disagree with the FITS table.")
            if (gti_names & residuals) != (expected_names - {"START", "STOP"}):
                raise LightcurveFileError("Unexpected split precision GTI columns.")
            restored["gti"] = table.meta["gti"]
        elif gti_names & residuals:
            raise LightcurveFileError("The GTI split precision metadata is missing.")
    except (EventTableError, KeyError, TypeError, IndexError, ValueError) as error:
        if isinstance(error, LightcurveFileError):
            raise
        raise LightcurveFileError(f"Cannot restore the exported light curve split precision: {error}") from error
    return values, restored


def _exported_sampling(hdu, accepted, split):
    """Recover Explorer grid flags separately from raw or applied live times."""
    names = _column_names(hdu)
    if "FRACEXP" in names or {"FRAC_EXP", "INPUT_FRAC_EXP"} <= names:
        raise LightcurveFileError("Ambiguous exposure columns in the exported light curve.")
    saved = {}
    for key in ("exposure_accepted", "input_frac_exp", "frac_exp"):
        if key.upper() not in names:
            continue
        data = np.asarray(hdu.data[key])
        flags = key == "exposure_accepted"
        if data.shape != accepted.shape or data.dtype.kind not in ("b" if flags else "iuf"):
            raise LightcurveFileError(f"Invalid exported {key} column.")
        if flags:
            accepted = accepted & data
            saved[key] = accepted
        else:
            # FITS integer nulls are raw stored codes, not valid measured
            # fractions after scaling. Apply the same null policy as RATE.
            data = split[key] if key in split else _bin_values(hdu, key)
            values = data[accepted]
            if (
                not np.isfinite(values).all()
                or np.any((values < 0) | (values > 1))
                or (key == "input_frac_exp" and np.any(values == 0))
            ):
                raise LightcurveFileError(f"Invalid exported {key} for accepted bins.")
            saved[key] = data.copy()
    return saved


def _exported_corrections(hdu, shape, split):
    """Retain measured controls and the columns guarding repeated corrections."""
    names = _column_names(hdu)
    if ("BACKGROUND_ESTIMATE" in names) != ("BACKGROUND_ERROR" in names):
        raise LightcurveFileError("Incomplete exported background correction.")
    corrections = {}
    for key in ("bg_counts", "bg_ratio", "baseline_counts", "background_estimate", "background_error"):
        if key.upper() not in names:
            continue
        data = np.asarray(hdu.data[key])
        if data.shape != shape or data.dtype.kind not in "iuf":
            raise LightcurveFileError(f"Invalid exported {key} column.")
        corrections[key] = (split[key] if key in split else _bin_values(hdu, key)).copy()
    return corrections


def _center_time_bins(fields, header, gti_extension):
    """Convert FITS time tags to the bin centers required by Lightcurve."""
    pixel = header.get("TIMEPIXR")
    if pixel is None:
        return None, 0.0
    if isinstance(pixel, bool) or not isinstance(pixel, (float, int)) or not 0 <= pixel <= 1:
        raise LightcurveFileError("TIMEPIXR must be a number from 0 to 1")
    offset = (0.5 - pixel) * fields["dt"]
    if offset:
        # Both supported readers return TIME at the reported pixel position.
        # Only inferred GTIs were constructed from those same time tags.
        fields["time"] = fields["time"] + np.longdouble(offset)
        if gti_extension is None:
            fields["gti"] = fields["gti"] + np.longdouble(offset)
    return float(pixel), float(offset)


def read_lightcurve_fits(
    stream,
    *,
    hdu=None,
    rate_column=None,
    band=None,
    mjdref=None,
    fracexp_limit=0.9,
):
    """Return (Lightcurve, provenance, warnings) read from an open FITS stream."""
    if isinstance(fracexp_limit, bool) or not 0 < fracexp_limit <= 1:
        raise LightcurveFileError("Minimum exposure must be positive and at most one")
    stream.seek(0)
    with fits.open(stream, memmap=False) as hdul:
        candidate = _choose_hdu(hdul, hdu)
        header = hdul[candidate["index"]].header
        column = (rate_column or candidate["rate_columns"][0]).upper()
        if column not in candidate["rate_columns"]:
            raise LightcurveFileError(
                f"Column {column!r} is not a rate column of extension "
                f"{candidate['name']!r}; choose one of "
                + ", ".join(candidate["rate_columns"])
            )
        rate_hdu = hdul[candidate["index"]]
        padded = _preserve_row_width(rate_hdu)
        missing_codes(
            rate_hdu, "TIME", slice(None), None,
            required=LightcurveFileError("The light curve has a missing TIME value."),
        )
        n_bands = _bands(rate_hdu, column)
        if n_bands > 1 and band is None:
            raise LightcurveFileError(
                f"Column {column!r} holds {n_bands} energy bands; choose a band "
                f"from 0 to {n_bands - 1}"
            )
        if n_bands > 1 and not 0 <= band < n_bands:
            raise LightcurveFileError(f"Band must be between 0 and {n_bands - 1}")
        if n_bands == 1:
            band = None
        fractions, accepted, error_column, alternate = _sampling_columns(
            rate_hdu, column, band, fracexp_limit
        )
        exported = _is_explorer_curve(hdul, rate_hdu, column)
        reference = _time_table_reference(header)
        gti_extension = _gti_extension(hdul, rate_hdu, reference)
        if gti_extension:
            gti_hdu = hdul[gti_extension]
            padded = _preserve_row_width(gti_hdu) or padded
            if isinstance(gti_hdu, fits.BinTableHDU) and {"START", "STOP"} <= _column_names(gti_hdu):
                check_gti_boundaries(gti_hdu, LightcurveFileError)
        split, restored = _restore_exported_precision(hdul, rate_hdu, gti_extension) if exported else ({}, {})
        sampling = _exported_sampling(rate_hdu, accepted, split) if exported else {}
        corrections = _exported_corrections(rate_hdu, accepted.shape, split) if exported else {}
        bounds = _referenced_intervals(hdul[reference]) if reference else None
        timeunit = str(header.get("TIMEUNIT", "")).strip().lower() or None
        has_epoch = _header_number(header, "MJDREF") is not None
        # Days-unit files state absolute times, so Stingray derives seconds
        # against its own epoch; times in seconds need the file's epoch.
        stingray_can_read = (
            n_bands == 1
            and mjdref is None
            and _header_number(header, "TSTART") is not None
            and _header_number(header, "TSTOP") is not None
            and (timeunit == "d" or (timeunit == "s" and has_epoch))
        )

        captured = []
        if exported and "ERR_DIST" not in header:
            # Older generic tables record the model alongside mission labels.
            # Keep the original header intact and prefer its explicit cards.
            header = header.copy()
            for keyword, value in legacy_curve_cards(hdul, captured).items():
                header.setdefault(keyword, value)
        with warnings.catch_warnings(record=True) as caught:
            warnings.simplefilter("always")
            if stingray_can_read:
                # A one-element vector is a scalar measurement. Leaving a
                # (rows, 1) field in place can broadcast it across all rows.
                # A FITS_rec exposes integer nulls as normal values. Project
                # them to floating nulls before Stingray infers any GTIs.
                needs_projection = any(
                    rate_hdu.data[name].ndim != 1 or rate_hdu.columns[name].null is not None
                    for name in ("TIME", column, error_column, "FRACEXP")
                    if name and name in _column_names(rate_hdu)
                )
                if padded or needs_projection:
                    fields = _read_projected_scalar(
                        hdul, candidate, column, gti_extension, fracexp_limit
                    )
                else:
                    fields = _from_stingray(
                        stream, candidate, column, gti_extension, fracexp_limit
                    )
                reader = "stingray.io.lcurve_from_fits"
                epoch_source = "header" if has_epoch else "absolute_days"
            else:
                fields, epoch_source = _explicit(
                    hdul, candidate, column, band, gti_extension, fracexp_limit, mjdref
                )
                reader = "application_ogip"
            if bounds is not None and (
                fields["gti"].shape != (len(bounds[0]), 2)
                or not all(np.array_equal(fields["gti"][:, i], column) for i, column in enumerate(bounds))
            ):
                raise LightcurveFileError("The reader did not preserve the referenced GTI table.")
            if "time" in split:
                if not np.array_equal(fields["time"], rate_hdu.data["TIME"]):
                    raise LightcurveFileError("Split precision TIME conflicts with the FITS clock.")
                fields["time"] = split["time"].copy()
            if "counts" in split:
                fields["counts"] = split["counts"].copy()
            for key, value in restored.items():
                if key != "mjdref" or mjdref is None:
                    fields[key] = value
                    if key == "mjdref":
                        epoch_source = "exported_split_precision"
            timepixr, center_offset = _center_time_bins(fields, header, gti_extension)
            errors = fields.pop("err")
            if error_column is None:
                errors = None
            # lcurve_from_fits reads ERROR/ERROR1 only. Apply the same unit
            # and exposure factors to supported alternative error columns.
            if stingray_can_read and alternate is not None:
                errors = np.zeros_like(alternate)
                scale = fields["dt"] if column.startswith("RATE") else 1.0
                errors[accepted] = alternate[accepted] * scale
                if fractions is not None:
                    errors[accepted] /= fractions[accepted]
            if error_column and error_column.lower() in split:
                errors = split[error_column.lower()].copy()
            if not accepted.all():
                fields["counts"][~accepted] = 0
                if errors is not None:
                    errors[~accepted] = 0
            if errors is not None and (not np.isfinite(errors).all() or np.any(errors < 0)):
                raise LightcurveFileError("Accepted bin uncertainties must be finite and nonnegative")
            time_precision = None
            if not lightcurve_accepts_longdouble():
                for key in ("time", "gti"):
                    narrowed = np.asarray(fields[key], dtype=np.float64)
                    if (key in split or key in restored) and not np.array_equal(narrowed, fields[key]):
                        raise LightcurveFileError("Installed Stingray cannot retain the exported split precision clock.")
                    fields[key] = narrowed
                time_precision = "float64"
            model = "gauss" if errors is not None else "poisson"
            if exported:
                declared = str(header.get("ERR_DIST", "")).strip().lower()
                if declared == "poisson":
                    # Viewing a Poisson curve can cache its display intervals.
                    # They do not change the counting model.
                    model = "poisson"
                elif declared == "gauss" and errors is None:
                    raise LightcurveFileError("Exported Gaussian curve has no uncertainty column.")
                elif declared and declared != "gauss":
                    raise LightcurveFileError("Unrecognized exported light curve error model.")
            lightcurve = Lightcurve(
                **fields,
                err=errors,
                input_counts=True,
                err_dist=model,
                skip_checks=False,
            )
            for key in ("time", "counts", "gti", "dt", "mjdref"):
                if key in split or key in restored:
                    if not np.array_equal(getattr(lightcurve, key), fields[key]):
                        raise LightcurveFileError(f"Installed Stingray cannot retain the split precision {key}.")
            if model == "gauss" and error_column and error_column.lower() in split:
                if not np.array_equal(lightcurve.counts_err, errors):
                    raise LightcurveFileError("Installed Stingray cannot retain the split precision uncertainties.")
        captured.extend(
            str(item.message)
            for item in caught
            if "still under testing" not in str(item.message)
            and "Absolute times might be incorrect" not in str(item.message)
        )

        if center_offset:
            captured.append(
                f"TIMEPIXR={timepixr:g}. Shifted light-curve timestamps by "
                f"{center_offset:+.12g} s to bin centers. Explicit GTI boundaries are unchanged."
            )
        # The generic exporter preserves measurements on the original grid.
        # Apply its flags after reading, without rescaling or erasing rows.
        for key, values in {**sampling, **corrections}.items():
            setattr(lightcurve, key, values)
        for key, values in corrections.items():
            missing = int(np.count_nonzero(~np.isfinite(values)))
            if missing:
                captured.append(
                    f"Exported {key} has {missing:,} unavailable "
                    f"{'value' if missing == 1 else 'values'}; these remain missing."
                )
        accepted = sampling.get("exposure_accepted", accepted)
        excluded = int(np.count_nonzero(~accepted))
        if fractions is not None:
            # A separate column distinguishes values already divided by
            # FRACEXP from raw counts with untreated fractional exposure.
            lightcurve.input_frac_exp = fractions
        if fractions is not None or excluded:
            lightcurve.exposure_accepted = accepted
        if excluded:
            retained = "bins" if sampling else "zeros"
            captured.append(
                f"{excluded:,} {'bin' if excluded == 1 else 'bins'} failed exposure or value checks. "
                f"The original grid retains flagged {retained}. Use Correct exposure before analysis."
            )
        span = np.asarray(lightcurve.gti, dtype=float)
        times = np.asarray(lightcurve.time, dtype=float)
        if gti_extension and span.size and np.all(span[:, 1] - span[:, 0] < lightcurve.dt):
            captured.append(
                f"Every interval in {gti_extension} is shorter than one light-curve bin. "
                "Check exposure before analysis. No single GTI contains a complete bin."
            )
        if span.size and (times[0] > span[-1, 1] or times[-1] < span[0, 0]):
            captured.append(
                "The light-curve times do not overlap the file's GTIs; check the "
                "file's TIMEZERO/TSTART convention."
            )
        provenance = {
            "reader": reader,
            "hdu": {"index": int(candidate["index"]), "name": candidate["name"]},
            "rate_column": column,
            "band": band,
            "gti_extension": gti_extension,
            "timeunit": timeunit or "s",
            "timezero": float(_header_number(header, "TIMEZERO") or 0.0),
            "mjdref": float(lightcurve.mjdref),
            "mjdref_source": epoch_source,
            "fracexp_limit": float(fracexp_limit),
            "excluded_bins": excluded,
            "exposure_scaled": fractions is not None or "input_frac_exp" in sampling,
            "error_column": error_column,
            "timeref": header.get("TIMEREF"),
            "ephem": header.get("PLEPHEM"),
            "telescope": header.get("TELESCOP"),
            "instrument": header.get("INSTRUME"),
            "timesys": header.get("TIMESYS"),
            "stingray_version": stingray.__version__,
        }
        if exported:
            provenance["err_dist"] = model
        if split or restored:
            provenance["split_precision_columns"] = sorted(split.keys() & (
                {"time", "counts", "counts_err", "error"} | sampling.keys() | corrections.keys()
            ))
            provenance["split_precision_metadata"] = sorted(
                key for key in restored if key != "mjdref" or mjdref is None
            )
        if sampling:
            provenance["exported_sampling_columns"] = sorted(sampling)
        if corrections:
            provenance["exported_correction_columns"] = sorted(corrections)
        if padded:
            provenance["padded_rows"] = True
        if timepixr is not None:
            provenance.update(timepixr=timepixr, bin_center_offset_s=center_offset)
        if time_precision is not None:
            provenance["time_precision"] = time_precision
    for attribute, key in (("mission", "TELESCOP"), ("instr", "INSTRUME"), ("timesys", "TIMESYS"),
                           ("timeref", "TIMEREF"), ("ephem", "PLEPHEM")):
        if header.get(key) is not None:
            setattr(lightcurve, attribute, str(header.get(key)))
    return lightcurve, deepcopy(provenance), captured
