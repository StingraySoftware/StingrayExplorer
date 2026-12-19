"""Safe file inspection, RMF calibration, and tabular export utilities.

The existing data-ingestion service remains the only way to load arbitrary
files into application state.  This service only inspects explicitly selected
files, derives calibrated copies of loaded EventLists, and exports objects that
are already in state.
"""

from __future__ import annotations

import copy
import hashlib
import importlib
import json
import math
import os
from collections.abc import Iterable, Mapping, Sized
from contextlib import ExitStack, contextmanager, nullcontext
from decimal import Decimal, InvalidOperation
from itertools import islice
from numbers import Integral, Real
from typing import Any, BinaryIO, Generator, NamedTuple

import numpy as np
from astropy import units as u
from astropy.io import fits
from astropy.table import Column, MaskedColumn, Table
from astropy.table import meta as astropy_table_meta
from astropy.table import serialize as astropy_table_serialize
from astropy.utils.data_info import serialize_context_as
from astropy.utils.masked import Masked
from stingray.bispectrum import Bispectrum
from stingray.io import high_precision_keyword_read, pi_to_energy, read_rmf

from .ecsv_header import EcsvTextWriter
from .lightcurve_fits_metadata import curve_cards
from .event_calibration import IncompatibleResponse, check_response_identity, response_identity
from .result_registry import REGISTRY, kind_of
from . import presto_export, spectral_exchange, verified_table, xspec_export
from .fit_products import claims_psd_fit, fit_identity, fit_table, validate_psd_fit
from .posterior_products import (
    claims_psd_posterior,
    posterior_identity,
    posterior_table,
    validate_psd_posterior,
)
from .assessment_products import (
    assessment_identity,
    assessment_table,
    claims_psd_assessment,
    validate_psd_assessment,
)
from .simulator_products import (
    claims_simulator_product,
    simulation_identity,
    simulator_table,
    validate_simulator_product,
)
from .pulsar_products import (
    claims_pulsar_product,
    pulsar_identity,
    pulsar_table,
    validate_pulsar_product,
)
from .derived_events import make_lineage, parent_record
from .analysis_helpers import collect_warnings
from .base_service import BaseService
from .scientific_compatibility import stored_gti
from .secure_publication import open_secure_publication
from .spectrum_products import (
    _public_lineage,
    dynamical_spectrum_geometry,
    dynamical_spectrum_table,
    spectrum_table,
)
from .stored_results import (
    correlation_units,
    deadtime_units,
    energy_amplitude_units,
    stored_identity,
    variable_energy_units,
)
from .state_manager import _enforce_precopy_caps
from .utility_helpers import (
    MAX_ARRAY_INPUT,
    MAX_EXPORT_ROWS,
    MAX_FITS_INSPECT_BYTES,
    MAX_RMF_BYTES,
    GrantedReadFile,
    bounded_plot_preview,
    duplicate_binary_stream,
    json_safe,
    open_verified_read_grant,
    operation_provenance,
    validate_derived_name,
    validate_file_size,
)

MAX_INSPECT_HDUS = 512
MAX_COLUMNS_PER_HDU = 1_024
MAX_RMF_ROWS = 1_000_000
MAX_RMF_PI_WORK = 20_000_000
MAX_EXACT_CHANNEL = 2**53 - 1
MAX_EVENT_PREVIEW_ROWS = 500
MAX_EXPORT_COLUMNS = 1_024
MAX_EXPORT_CELLS = 20_000_000
MAX_EXPORT_ESTIMATED_BYTES = 512 * 1024**2

FITS_EXTENSIONS = {".fits", ".fit", ".fts", ".evt", ".rmf", ".rsp"}
EXPORT_EXTENSIONS = {
    "csv": ".csv",
    "ecsv": ".ecsv",
    "json": ".json",
    "fits": ".fits",
    "hdf5": ".hdf5",
    "qdp": ".qdp",
    "xspec": ".zip",
    "presto": ".zip",
}
EXPORT_OBJECT_TYPES = {kind.export_object_type for kind in REGISTRY}
STORE_FOR_OBJECT_TYPE = {kind.export_object_type: kind.store for kind in REGISTRY}

HDF5_SCHEMA = "stingray-explorer.hdf5.v1"
HDF5_GROUP_PATH = "stingray_explorer"
HDF5_TABLE_PATH = f"{HDF5_GROUP_PATH}/table"
HDF5_MANIFEST_PATH = f"{HDF5_GROUP_PATH}/column_manifest"
HDF5_ASTROPY_METADATA_PATH = f"{HDF5_TABLE_PATH}.__table_column_meta__"
HDF5_EXTENSION = ".hdf5"
HDF5_MANIFEST_MAX_BYTES = 2 * 1024**2
HDF5_UNAVAILABLE_REASON = (
    "HDF5 export requires the optional 'h5py' runtime dependency, which is not "
    "available."
)
HDF5_SUPPORTED_COLUMN_KINDS = {"b", "i", "u", "f", "U"}
HDF5_SUPPORTED_ITEM_SIZES = {
    "b": {1},
    "i": {1, 2, 4, 8},
    "u": {1, 2, 4, 8},
    "f": {2, 4, 8},
}
HDF5_VERIFICATION_CHECKS = [
    "schema_and_layout",
    "row_count",
    "ordered_columns",
    "logical_dtypes",
    "masks_and_values",
    "units",
    "column_metadata_and_fill_values",
    "object_metadata_gti_and_provenance",
]

TIMING_KEYWORDS = (
    "MJDREF",
    "MJDREFI",
    "MJDREFF",
    "MJD-OBS",
    "MJD-END",
    "TIMESYS",
    "TIMEREF",
    "TREFPOS",
    "TIMEUNIT",
    "TIMEZERO",
    "TIMEZERI",
    "TIMEZERF",
    "TSTART",
    "TSTARTI",
    "TSTARTF",
    "TSTOP",
    "TSTOPI",
    "TSTOPF",
    "TIMEDEL",
    "TIMEPIXR",
    "DATE-OBS",
    "DATE-END",
    "CLOCKAPP",
)

NUMERIC_TIMING_KEYWORDS = {
    "MJDREF",
    "MJDREFI",
    "MJDREFF",
    "MJD-OBS",
    "MJD-END",
    "TIMEZERO",
    "TIMEZERI",
    "TIMEZERF",
    "TSTART",
    "TSTARTI",
    "TSTARTF",
    "TSTOP",
    "TSTOPI",
    "TSTOPF",
    "TIMEDEL",
    "TIMEPIXR",
}

SPLIT_HIGH_PRECISION_TIMING_KEYWORDS = {
    "TSTART": ("TSTARTI", "TSTARTF"),
    "TSTOP": ("TSTOPI", "TSTOPF"),
    # high_precision_keyword_read truncates an eight-character keyword before
    # adding I/F so the FITS-compatible split spelling is TIMEZERI/TIMEZERF.
    "TIMEZERO": ("TIMEZERI", "TIMEZERF"),
}

# Lineage published with every analysis result; exported as metadata, not columns.
ANALYSIS_RESERVED_FIELDS = {
    "warnings",
    "provenance",
    "parameters",
    "metadata",
    "selection",
    "selections",
}
ANALYSIS_HDF5_FILL_REASON_ATTRIBUTE = "_stingray_hdf5_fill_reason"

# Stingray keeps times (and quantities derived from them) in np.longdouble.
# That is float64 on macOS arm64 and Windows but wider on Linux, and none of
# the export formats can portably store the wider type.  Every export writes
# such a value as float64 parts whose exact sum is the source value.
EXTENDED_PRECISION_SCHEMA = "stingray-explorer.extended-precision.v1"
EXTENDED_PRECISION_META_KEY = "extended_precision"
EXTENDED_PRECISION_RESIDUAL_SUFFIX = "_residual"
# x87 80-bit values need two parts; IEEE binary128 (113-bit) values need three.
MAX_EXTENDED_PRECISION_PARTS = 3
EXTENDED_PRECISION_RECONSTRUCTION = (
    "value = part[0] + part[1] + ..., added in order at the source precision; "
    "part[0] alone is the source value correctly rounded to float64"
)


def _display_fits_value(value: Any) -> Any:
    """Return one FITS scalar without introducing non-JSON numeric values."""
    if value is None or isinstance(value, (str, bool, int)):
        return value
    if isinstance(value, (float, np.floating, np.integer)):
        converted = float(value)
        return converted if math.isfinite(converted) else str(value)
    return str(value)


def _raw_decimal_card_value(header: fits.Header, keyword: str) -> str:
    """Return the numeric value field from the original 80-byte FITS card.

    Astropy normally exposes FITS numeric cards as binary64 values.  The card
    image still retains the decimal token that was actually written, which is
    important for split MJD reference epochs that intentionally carry more
    digits than binary64 can round-trip.
    """
    card = header.cards[keyword]
    image = card.image[:80]
    if image[8:10] != "= ":
        return str(card.value)
    value_field = image[10:].split("/", 1)[0].strip()
    if value_field.startswith("'"):
        return str(card.value)
    # FITS permits Fortran-style D exponents, while Decimal accepts E.
    return value_field.replace("D", "E").replace("d", "e")


def _decimal_mjdref(header: fits.Header) -> dict[str, Any] | None:
    """Read MJDREF with Stingray and retain the original FITS components.

    ``high_precision_keyword_read`` is the installed public Stingray helper.
    Its numeric precision is platform-dependent, so the API also returns an
    exact decimal sum constructed from the original FITS card text.
    """
    has_direct = "MJDREF" in header
    has_integer = "MJDREFI" in header
    has_fraction = "MJDREFF" in header
    if not has_direct and has_integer != has_fraction:
        raise ValueError("MJDREFI/MJDREFF split reference is incomplete")

    stingray_value = high_precision_keyword_read(header, "MJDREF")
    if stingray_value is None:
        return None

    components: dict[str, str] = {}
    try:
        if "MJDREF" in header:
            components["MJDREF"] = _raw_decimal_card_value(header, "MJDREF")
            exact = Decimal(components["MJDREF"])
        else:
            components["MJDREFI"] = _raw_decimal_card_value(header, "MJDREFI")
            components["MJDREFF"] = _raw_decimal_card_value(header, "MJDREFF")
            exact = Decimal(components["MJDREFI"]) + Decimal(components["MJDREFF"])
    except (InvalidOperation, KeyError, TypeError, ValueError):
        exact = Decimal(str(stingray_value))

    if not exact.is_finite() or not np.isfinite(np.longdouble(stingray_value)):
        raise ValueError("MJDREF is non-finite")

    return {
        "decimal": format(exact, "f"),
        "stingray_value": np.format_float_positional(
            np.longdouble(stingray_value), unique=True, trim="-"
        ),
        "source_keywords": components,
    }


def _timing_metadata(
    header: fits.Header, warning_messages: list[str], hdu_label: str
) -> dict[str, Any]:
    raw: dict[str, Any] = {}
    invalid_timing = False
    for keyword in TIMING_KEYWORDS:
        if keyword not in header:
            continue
        value = header[keyword]
        if keyword in NUMERIC_TIMING_KEYWORDS:
            try:
                decimal_value = Decimal(str(value).strip())
            except (InvalidOperation, TypeError, ValueError):
                raw[keyword] = None
                invalid_timing = True
                warning_messages.append(
                    f"{hdu_label} timing keyword {keyword} is not numeric and is "
                    "represented as null."
                )
                continue
            else:
                if not decimal_value.is_finite():
                    raw[keyword] = None
                    invalid_timing = True
                    warning_messages.append(
                        f"{hdu_label} timing keyword {keyword} is non-finite and is "
                        "represented as null."
                    )
                    continue
                if keyword == "TIMEDEL" and decimal_value <= 0:
                    raw[keyword] = None
                    invalid_timing = True
                    warning_messages.append(
                        f"{hdu_label} timing keyword TIMEDEL must be greater than zero "
                        "and is represented as null."
                    )
                    continue
                if keyword == "TIMEPIXR" and not Decimal(0) <= decimal_value <= Decimal(
                    1
                ):
                    raw[keyword] = None
                    invalid_timing = True
                    warning_messages.append(
                        f"{hdu_label} timing keyword TIMEPIXR must be between 0 and 1 "
                        "and is represented as null."
                    )
                    continue
        raw[keyword] = _display_fits_value(value)

    high_precision: dict[str, dict[str, Any]] = {}
    for keyword, (
        integer_keyword,
        fraction_keyword,
    ) in SPLIT_HIGH_PRECISION_TIMING_KEYWORDS.items():
        has_direct = keyword in header
        has_integer = integer_keyword in header
        has_fraction = fraction_keyword in header
        if not has_direct and not has_integer and not has_fraction:
            continue
        if not has_direct and has_integer != has_fraction:
            raw[keyword] = None
            invalid_timing = True
            warning_messages.append(
                f"{hdu_label} split timing keyword {keyword} is incomplete; both "
                f"{integer_keyword} and {fraction_keyword} are required."
            )
            continue

        source_keywords: dict[str, str] = {}
        try:
            if has_direct:
                source_keywords[keyword] = _raw_decimal_card_value(header, keyword)
                exact = Decimal(source_keywords[keyword])
            else:
                source_keywords[integer_keyword] = _raw_decimal_card_value(
                    header, integer_keyword
                )
                source_keywords[fraction_keyword] = _raw_decimal_card_value(
                    header, fraction_keyword
                )
                exact = Decimal(source_keywords[integer_keyword]) + Decimal(
                    source_keywords[fraction_keyword]
                )
            stingray_value = high_precision_keyword_read(header, keyword)
            if (
                stingray_value is None
                or not exact.is_finite()
                or not np.isfinite(np.longdouble(stingray_value))
            ):
                raise ValueError("non-finite split timing value")
        except (InvalidOperation, TypeError, ValueError):
            raw[keyword] = None
            invalid_timing = True
            warning_messages.append(
                f"{hdu_label} timing keyword {keyword} is invalid or non-finite and "
                "is represented as null."
            )
            continue

        high_precision[keyword] = {
            "decimal": format(exact, "f"),
            "stingray_value": np.format_float_positional(
                np.longdouble(stingray_value), unique=True, trim="-"
            ),
            "source_keywords": source_keywords,
        }
        if not has_direct:
            raw[keyword] = _display_fits_value(np.longdouble(stingray_value))

        if has_direct and has_integer and has_fraction:
            try:
                split = Decimal(
                    _raw_decimal_card_value(header, integer_keyword)
                ) + Decimal(_raw_decimal_card_value(header, fraction_keyword))
            except (InvalidOperation, TypeError, ValueError):
                split = exact
            if split.is_finite() and split != exact:
                warning_messages.append(
                    f"{hdu_label} declares conflicting {keyword} and "
                    f"{integer_keyword}/{fraction_keyword} values; the direct "
                    f"{keyword} value was used."
                )

    split_conflict = False
    if all(keyword in header for keyword in ("MJDREF", "MJDREFI", "MJDREFF")):
        try:
            direct = Decimal(_raw_decimal_card_value(header, "MJDREF"))
            split = Decimal(_raw_decimal_card_value(header, "MJDREFI")) + Decimal(
                _raw_decimal_card_value(header, "MJDREFF")
            )
            split_conflict = (
                direct.is_finite() and split.is_finite() and direct != split
            )
        except (InvalidOperation, TypeError, ValueError):
            pass
        if split_conflict:
            warning_messages.append(
                f"{hdu_label} declares conflicting MJDREF and MJDREFI/MJDREFF values; "
                "the direct MJDREF value was used."
            )

    try:
        mjdref = _decimal_mjdref(header)
    except (InvalidOperation, TypeError, ValueError):
        mjdref = None
        status = "invalid"
        note = "MJDREF is invalid or non-finite and was not interpreted."
        warning_messages.append(f"{hdu_label} MJDREF is invalid or non-finite.")
    else:
        status = "available" if mjdref is not None else "missing"
        note = (
            "MJDREF is preserved as an exact decimal assembled from its original "
            "FITS card or MJDREFI/MJDREFF components."
            if mjdref is not None
            else "No MJDREF or MJDREFI/MJDREFF time-reference keyword is present in this HDU."
        )
        if split_conflict:
            note += " Conflicting split reference cards are present."
    if invalid_timing and status != "invalid":
        status = "invalid"
        note += " One or more timing keywords are invalid and were represented as null."
    return {
        "mjdref": mjdref,
        "status": status,
        "note": note,
        "keywords": raw,
        "high_precision_keywords": high_precision,
    }


def _hdu_kind(hdu: fits.hdu.base.ExtensionHDU | fits.PrimaryHDU) -> str:
    if isinstance(hdu, fits.BinTableHDU):
        return "binary_table"
    if isinstance(hdu, fits.TableHDU):
        return "ascii_table"
    if isinstance(hdu, fits.PrimaryHDU):
        return "primary"
    if isinstance(hdu, (fits.ImageHDU, fits.CompImageHDU)):
        return "image"
    return type(hdu).__name__


def _inspect_fits(stream: BinaryIO) -> tuple[list[dict[str, Any]], list[str], str]:
    """Inspect FITS headers without touching table/image data arrays."""
    warning_messages: list[str] = [
        "FITS DATASUM/CHECKSUM values were not verified during header-only inspection."
    ]
    with collect_warnings(warning_messages):
        with (
            duplicate_binary_stream(stream) as fits_stream,
            fits.open(
                fits_stream,
                mode="readonly",
                memmap=True,
                lazy_load_hdus=True,
                # checksum=True can force DATASUM reads of large HDUs, defeating
                # this inspector's deliberate header-only boundary.
                checksum=False,
            ) as hdul,
        ):
            if len(hdul) > MAX_INSPECT_HDUS:
                raise ValueError(
                    f"FITS file has {len(hdul):,} HDUs; the inspection cap is {MAX_INSPECT_HDUS:,}"
                )

            summaries: list[dict[str, Any]] = []
            detected_type = "fits"
            for index, hdu in enumerate(hdul):
                header = hdu.header
                kind = _hdu_kind(hdu)
                columns: list[dict[str, Any]] = []
                if isinstance(hdu, (fits.BinTableHDU, fits.TableHDU)):
                    column_count = int(header.get("TFIELDS", 0) or 0)
                    if column_count > MAX_COLUMNS_PER_HDU:
                        raise ValueError(
                            f"HDU {index} has {column_count:,} columns; the inspection cap is "
                            f"{MAX_COLUMNS_PER_HDU:,}"
                        )
                    columns = [
                        {
                            "name": column.name,
                            "format": str(column.format),
                            "unit": str(column.unit) if column.unit else None,
                        }
                        for column in hdu.columns
                    ]

                axes = [
                    int(header[f"NAXIS{axis}"])
                    for axis in range(1, int(header.get("NAXIS", 0) or 0) + 1)
                ]
                row_count = (
                    int(header.get("NAXIS2", 0) or 0)
                    if isinstance(hdu, (fits.BinTableHDU, fits.TableHDU))
                    else None
                )
                name = str(header.get("EXTNAME", hdu.name or "PRIMARY"))
                column_names = {column["name"].upper() for column in columns}
                if name.upper() == "EBOUNDS" and {"CHANNEL", "E_MIN", "E_MAX"}.issubset(
                    column_names
                ):
                    detected_type = "rmf"

                summaries.append(
                    {
                        "index": index,
                        "name": name,
                        "type": kind,
                        "row_count": row_count,
                        "dimensions": axes,
                        "columns": columns,
                        "timing": _timing_metadata(
                            header, warning_messages, f"HDU {index} ({name})"
                        ),
                    }
                )

            mjdrefs = {
                Decimal(summary["timing"]["mjdref"]["decimal"])
                for summary in summaries
                if summary["timing"]["mjdref"] is not None
            }
            if len(mjdrefs) > 1:
                warning_messages.append(
                    "Different HDUs declare different MJDREF values; the file's time "
                    "reference is ambiguous and must be interpreted per HDU."
                )
    return summaries, warning_messages, detected_type


def _energy_unit_scales(
    ebounds: fits.BinTableHDU,
) -> tuple[tuple[float, float] | None, list[str]]:
    """Validate EBOUNDS units and return per-column conversions to keV."""
    warnings_out: list[str] = []
    units: list[str | None] = []
    for name in ("E_MIN", "E_MAX"):
        unit = ebounds.columns[name].unit
        units.append(str(unit).strip() if unit else None)
    scales: list[float | None] = []
    for name, unit_text in zip(("E_MIN", "E_MAX"), units, strict=True):
        if unit_text is None:
            scales.append(None)
            continue
        try:
            parsed_unit = u.Unit(unit_text)
        except (TypeError, ValueError) as exc:
            raise ValueError(
                f"RMF {name} unit '{unit_text}' is not a recognized physical unit"
            ) from exc
        if not parsed_unit.is_equivalent(u.keV):
            raise ValueError(
                f"RMF {name} unit '{unit_text}' is not energy-equivalent and cannot "
                "be calibrated to keV"
            )
        scale = float(parsed_unit.to(u.keV))
        if not math.isfinite(scale) or scale <= 0:
            raise ValueError(f"RMF {name} unit '{unit_text}' has an invalid keV scale")
        scales.append(scale)
    if scales[0] is None or scales[1] is None:
        warnings_out.append(
            "E_MIN/E_MAX units are missing; calibrated energy conversion is disabled."
        )
        return None, warnings_out
    scale_min, scale_max = scales
    if not math.isclose(scale_min, scale_max, rel_tol=0.0, abs_tol=0.0):
        warnings_out.append(
            f"E_MIN and E_MAX use different energy units ({units[0]} and {units[1]}); "
            "each bound was independently normalized to keV."
        )
    return (scale_min, scale_max), warnings_out


def _ebounds_digest(channels, e_min, e_max):
    """Fingerprint the exact channel-to-keV mapping, independent of row order."""
    digest = hashlib.sha256(b"stingray-explorer.ebounds.keV.v1\0")
    order = np.argsort(channels)
    for values, dtype in ((channels, "<i8"), (e_min, "<f8"), (e_max, "<f8")):
        digest.update(np.ascontiguousarray(values[order], dtype=dtype).tobytes())
    return digest.hexdigest()


class ResponseBounds(NamedTuple):
    channels: np.ndarray
    lower: np.ndarray
    upper: np.ndarray
    unit: str | None
    identity: dict[str, str]
    warnings: list[str]


@contextmanager
def _decoded_rmf_stream(
    stream: BinaryIO, *, cancellation_check=None,
) -> Generator[BinaryIO, None, None]:
    from .data_service import _decoded_event_stream

    validate_file_size(stream, MAX_RMF_BYTES, "RMF file")
    with _decoded_event_stream(
        stream, fmt="fits", max_bytes=MAX_RMF_BYTES, label="RMF input",
        cancellation_check=cancellation_check,
    ) as decoded:
        yield decoded


@contextmanager
def _pinned_rmf_stream(granted: GrantedReadFile) -> Generator[BinaryIO, None, None]:
    """Retain compressed responses once for every reader using the same grant."""
    from .data_service import _fits_compression, _spooled_copy

    validate_file_size(granted.stream, MAX_RMF_BYTES, "RMF file")
    if _fits_compression(granted.stream) in {None, "zip"}:
        yield granted.stream
        return
    with (
        _spooled_copy(granted, max_bytes=MAX_RMF_BYTES) as retained,
        _decoded_rmf_stream(retained) as decoded,
    ):
        yield decoded


def _load_valid_rmf(
    stream: BinaryIO, *, require_energy_unit: bool, allow_point_table: bool = False,
    cancellation_check=None,
) -> ResponseBounds:
    """Load a bounded EBOUNDS table through public Stingray I/O and validate it."""
    with _decoded_rmf_stream(stream, cancellation_check=cancellation_check) as decoded:
        return _read_rmf_bounds(
            decoded, require_energy_unit=require_energy_unit, allow_point_table=allow_point_table,
        )


def _read_rmf_bounds(
    stream: BinaryIO, *, require_energy_unit: bool, allow_point_table: bool,
) -> ResponseBounds:
    with (
        duplicate_binary_stream(stream) as fits_stream,
        fits.open(
            fits_stream,
            mode="readonly",
            memmap=True,
            lazy_load_hdus=True,
            # Only inspect NAXIS2/columns before the allocation cap.  The public
            # read_rmf call below reopens with checksum=True after that cap passes.
            checksum=False,
        ) as hdul,
    ):
        matches = [hdu for hdu in hdul if hdu.name.upper() == "EBOUNDS"]
        if len(matches) != 1:
            raise ValueError(
                "RMF must contain exactly one EBOUNDS binary-table extension"
            )
        ebounds = matches[0]
        if not isinstance(ebounds, fits.BinTableHDU):
            raise ValueError("EBOUNDS must be a FITS binary table")
        row_count = int(ebounds.header.get("NAXIS2", 0) or 0)
        if row_count < 1:
            raise ValueError("RMF EBOUNDS contains no channel rows")
        if row_count > MAX_RMF_ROWS:
            raise ValueError(
                f"RMF EBOUNDS has {row_count:,} rows; the supported cap is {MAX_RMF_ROWS:,}"
            )
        names = {name.upper() for name in (ebounds.columns.names or [])}
        missing = sorted({"CHANNEL", "E_MIN", "E_MAX"} - names)
        if missing:
            raise ValueError(
                f"RMF EBOUNDS is missing required column(s): {', '.join(missing)}"
            )
        energy_scales, warnings_out = _energy_unit_scales(ebounds)
        identity = response_identity(ebounds.header, hdul[0].header)

    # Public Stingray 2.2.10 API.  It opens with memmap=False, which is why the
    # NAXIS2 allocation cap is checked from the lazy header before this call.
    with collect_warnings(warnings_out):
        with duplicate_binary_stream(stream) as rmf_stream:
            channels_raw, e_min_raw, e_max_raw = read_rmf(rmf_stream)
    if any("verification failed" in message.lower() for message in warnings_out):
        raise ValueError("RMF FITS checksum or DATASUM verification failed")
    channels_array = np.asarray(channels_raw)
    e_min = np.asarray(e_min_raw, dtype=float)
    e_max = np.asarray(e_max_raw, dtype=float)

    if energy_scales is not None:
        with np.errstate(over="ignore", invalid="ignore"):
            e_min = e_min * energy_scales[0]
            e_max = e_max * energy_scales[1]

    if any(array.ndim != 1 for array in (channels_array, e_min, e_max)):
        raise ValueError("RMF EBOUNDS columns must be one-dimensional")
    if not (len(channels_array) == len(e_min) == len(e_max) == row_count):
        raise ValueError("RMF EBOUNDS columns have inconsistent lengths")
    for array, label in ((e_min, "E_MIN"), (e_max, "E_MAX")):
        bad = np.flatnonzero(~np.isfinite(array))
        if bad.size:
            raise ValueError(f"RMF {label}[{int(bad[0])}] must be finite")
    if channels_array.dtype.kind not in {"i", "u"}:
        raise ValueError("RMF CHANNEL values must use an integer FITS column")
    if channels_array.dtype.kind == "i" and np.any(channels_array < 0):
        raise ValueError("RMF CHANNEL values must be non-negative integers")
    too_large = np.flatnonzero(channels_array > MAX_EXACT_CHANNEL)
    if too_large.size:
        index = int(too_large[0])
        raise ValueError(
            f"RMF CHANNEL[{index}] exceeds the exact JSON/JavaScript integer cap "
            f"of {MAX_EXACT_CHANNEL:,}"
        )
    channels = channels_array.astype(np.int64, copy=False)
    unique, counts = np.unique(channels, return_counts=True)
    duplicated = unique[counts > 1]
    if duplicated.size:
        raise ValueError(f"RMF CHANNEL contains duplicate value {int(duplicated[0])}")
    negative_bounds = np.flatnonzero((e_min < 0) | (e_max <= 0))
    if negative_bounds.size:
        raise ValueError(
            f"RMF energy bounds row {int(negative_bounds[0])} must be non-negative "
            "photon energies with E_MAX > 0"
        )
    invalid_bounds = np.flatnonzero(e_min >= e_max)
    if allow_point_table and np.array_equal(e_min, e_max):
        warnings_out.append(
            "Legacy point-energy table. Each channel has one energy and no finite response width."
        )
    elif invalid_bounds.size:
        index = int(invalid_bounds[0])
        raise ValueError(f"RMF energy bounds row {index} must satisfy E_MIN < E_MAX")
    if require_energy_unit and energy_scales is None:
        raise ValueError(warnings_out[0])
    energy_unit = "keV" if energy_scales is not None else None
    return ResponseBounds(channels, e_min, e_max, energy_unit, identity, warnings_out)


def _validate_pi_values(values: Any, *, maximum: int) -> np.ndarray:
    if isinstance(values, (bool, np.bool_)):
        raise ValueError("PI values must be a one-dimensional array, not a boolean")
    if isinstance(values, (str, bytes, bytearray, memoryview)):
        raise ValueError("PI values must be a one-dimensional array, not text")
    if isinstance(values, Mapping):
        raise ValueError("PI values must be a one-dimensional array, not a mapping")

    if isinstance(values, np.ndarray):
        if values.ndim != 1:
            raise ValueError("PI values must be a one-dimensional array")
        if values.size > maximum:
            raise ValueError(
                f"PI values contains {values.size:,} values; the cap is {maximum:,}"
            )
        materialized: Any = values
    elif isinstance(values, (list, tuple)):
        if len(values) > maximum:
            raise ValueError(
                f"PI values contains {len(values):,} values; the cap is {maximum:,}"
            )
        materialized = values
    else:
        shape = getattr(values, "shape", None)
        if shape is not None:
            try:
                dimensions = tuple(shape)
            except TypeError:
                dimensions = ()
            if len(dimensions) != 1:
                raise ValueError("PI values must be a one-dimensional array")
            if (
                isinstance(dimensions[0], (int, np.integer))
                and int(dimensions[0]) > maximum
            ):
                raise ValueError(
                    f"PI values contains {int(dimensions[0]):,} values; the cap is "
                    f"{maximum:,}"
                )
        if isinstance(values, Sized):
            try:
                hinted_length = len(values)
            except (TypeError, ValueError, OverflowError):
                hinted_length = None
            if hinted_length is not None and hinted_length > maximum:
                raise ValueError(
                    f"PI values contains {hinted_length:,} values; the cap is "
                    f"{maximum:,}"
                )
        try:
            materialized = list(islice(iter(values), maximum + 1))
        except (TypeError, ValueError) as exc:
            raise ValueError(
                f"PI values must contain only numeric values ({exc})"
            ) from exc
        if len(materialized) > maximum:
            raise ValueError(
                f"PI values contains at least {len(materialized):,} values; the cap is "
                f"{maximum:,}"
            )

    if len(materialized) < 1:
        raise ValueError("PI values must contain at least 1 value(s)")
    if any(
        isinstance(item, Iterable)
        and not isinstance(item, (str, bytes, bytearray, memoryview))
        for item in materialized
    ):
        raise ValueError("PI values must be a one-dimensional array")

    exact = np.empty(len(materialized), dtype=np.int64)
    for index, item in enumerate(materialized):
        if isinstance(item, (bool, np.bool_)):
            raise ValueError("PI values must contain integer channels, not booleans")
        if isinstance(item, Integral):
            integer = int(item)
        elif isinstance(item, Real):
            numeric = float(item)
            if not math.isfinite(numeric):
                raise ValueError(f"PI values[{index}] must be finite")
            if not numeric.is_integer():
                raise ValueError(f"PI values[{index}] must be an integer channel")
            integer = int(numeric)
        else:
            raise ValueError(f"PI values[{index}] must be an integer channel")
        if integer < 0:
            raise ValueError(f"PI values[{index}] must be non-negative")
        if integer > MAX_EXACT_CHANNEL:
            raise ValueError(
                f"PI values[{index}] exceeds the exact JSON/JavaScript integer cap "
                f"of {MAX_EXACT_CHANNEL:,}"
            )
        exact[index] = integer
    return exact


def _energy_midpoints(e_min: np.ndarray, e_max: np.ndarray) -> np.ndarray:
    """Compute finite midpoints without overflowing ``e_min + e_max``."""
    midpoints = e_min / 2.0 + e_max / 2.0
    bad = np.flatnonzero(~np.isfinite(midpoints))
    if bad.size:
        raise ValueError(
            f"RMF energy midpoint at row {int(bad[0])} is not finite after keV conversion"
        )
    return midpoints


def _calibrate_pi(
    pi_values: Any,
    granted: GrantedReadFile,
    *,
    maximum: int,
    events: Any = None,
) -> tuple[np.ndarray, np.ndarray, str, list[str], str, dict[str, str]]:
    pis = _validate_pi_values(pi_values, maximum=maximum)
    with _pinned_rmf_stream(granted) as stream:
        return _calibrate_pi_stream(pis, stream, events=events)


def _calibrate_pi_stream(
    pis: np.ndarray, rmf_stream: BinaryIO, *, events: Any,
) -> tuple[np.ndarray, np.ndarray, str, list[str], str, dict[str, str]]:
    channels, e_min, e_max, unit, identity, warnings_out = _load_valid_rmf(
        rmf_stream, require_energy_unit=True
    )
    if events is not None:
        check_response_identity(events, identity, warnings_out)
    unique_pis, inverse = np.unique(pis, return_inverse=True)
    covered_unique = np.isin(unique_pis, channels)
    covered = covered_unique[inverse]
    if not np.all(covered):
        missing = np.unique(pis[~covered])
        shown = ", ".join(str(int(value)) for value in missing[:10])
        suffix = " ..." if missing.size > 10 else ""
        raise ValueError(
            "Every PI value must have an exact RMF EBOUNDS channel match; missing "
            f"channel(s): {shown}{suffix}"
        )

    work = len(channels) * len(unique_pis)
    if work > MAX_RMF_PI_WORK:
        raise ValueError(
            "RMF conversion would require "
            f"{work:,} channel comparisons ({len(channels):,} RMF channels x "
            f"{len(unique_pis):,} unique PI values); the work cap is "
            f"{MAX_RMF_PI_WORK:,}"
        )

    # Public Stingray call, after defending against its silent zero-for-miss
    # behavior, malformed EBOUNDS inputs, and O(channels * PI) implementation.
    # Supplying only unique PI values avoids repeating upstream comparisons for
    # duplicate event channels.
    with collect_warnings(warnings_out):
        with duplicate_binary_stream(rmf_stream) as upstream_stream:
            upstream_unique = np.asarray(
                pi_to_energy(unique_pis, upstream_stream), dtype=float
            )
    if upstream_unique.shape != unique_pis.shape:
        raise ValueError("Stingray returned an unexpected calibrated-energy shape")
    bad = np.flatnonzero(~np.isfinite(upstream_unique))
    if bad.size:
        warnings_out.append(
            "Stingray's raw-unit midpoint calculation produced a non-finite value; "
            "the returned calibration uses overflow-safe, unit-normalized RMF bounds."
        )

    # Stingray 2.2.10 ignores TUNITn and returns the numeric midpoint in the
    # source units.  Use the already validated, per-bound keV values so mixed
    # but energy-equivalent E_MIN/E_MAX units remain scientifically meaningful.
    midpoints = _energy_midpoints(e_min, e_max)
    channel_to_energy = {
        int(channel): float(midpoint)
        for channel, midpoint in zip(channels, midpoints, strict=True)
    }
    unique_energies = np.asarray(
        [channel_to_energy[int(pi)] for pi in unique_pis], dtype=float
    )
    energies = unique_energies[inverse]
    assert unit is not None
    return pis, energies, unit, warnings_out, _ebounds_digest(channels, e_min, e_max), identity


def _estimated_value_bytes(
    value: Any, limit: int, active: set[int] | None = None
) -> int:
    """Estimate serialized size while counting every repeated reference.

    Shared values are expanded once per occurrence by JSON/ECSV/FITS metadata
    serialization, so they must be charged once per occurrence here as well.
    Only references on the active recursion path are special: those are cycles
    and cannot be represented by the supported export formats.
    """
    if active is None:
        active = set()
    if value is None or isinstance(value, (bool, float, np.number)):
        return 32
    if type(value) is int:
        bit_length = abs(value).bit_length()
        decimal_bytes = 1 + (bit_length * 30_103) // 100_000
        if value < 0:
            decimal_bytes += 1
        return max(32, int(value.__sizeof__()), decimal_bytes)
    if isinstance(value, str):
        return len(value.encode("utf-8"))
    if isinstance(value, (bytes, bytearray)):
        return len(value)
    if isinstance(value, np.ndarray) and value.dtype.kind != "O":
        return int(value.nbytes)
    identity = id(value)
    if identity in active:
        raise ValueError(
            "Analysis result metadata contains a cycle and cannot be serialized safely"
        )
    active.add(identity)
    try:
        total = 0
        if isinstance(value, dict):
            iterable = value.items()
            for key, item in iterable:
                total += _estimated_value_bytes(key, limit - total, active)
                total += _estimated_value_bytes(item, limit - total, active)
                if total > limit:
                    return total
            return total
        if isinstance(value, np.ndarray):
            # Object arrays store pointers in ``nbytes``; their referenced
            # values are what serializers actually expand.
            total = int(value.nbytes)
            iterable = value.flat
        elif isinstance(value, (list, tuple)):
            iterable = value
        else:
            return len(str(value).encode("utf-8"))
        for item in iterable:
            total += _estimated_value_bytes(item, limit - total, active)
            if total > limit:
                return total
        return total
    finally:
        active.remove(identity)


def _analysis_non_column_fields(result: dict[str, Any]) -> set[str]:
    """Return explicitly declared top-level metadata fields."""
    source_metadata = result.get("metadata")
    if source_metadata is None:
        return set()
    if not isinstance(source_metadata, dict):
        raise ValueError("Analysis result metadata must be a mapping for export")
    declared = source_metadata.get("non_column_fields", [])
    if declared is None:
        return set()
    if not isinstance(declared, (list, tuple)) or any(
        not isinstance(name, str) or not name for name in declared
    ):
        raise ValueError(
            "Analysis result metadata.non_column_fields must be a list of field names"
        )
    fields = set(declared)
    reserved = fields & ANALYSIS_RESERVED_FIELDS
    if reserved:
        raise ValueError(
            "Analysis result metadata.non_column_fields cannot include reserved field "
            f"'{sorted(reserved)[0]}'"
        )
    missing = fields - result.keys()
    if missing:
        raise ValueError(
            "Analysis result metadata.non_column_fields references unknown field "
            f"'{sorted(missing)[0]}'"
        )
    return fields


def _analysis_column_array(value: Any, key: str) -> np.ndarray:
    """Return a supported one-dimensional array for one analysis column.

    Timing estimators legitimately produce nullable floating-point sequences.
    NumPy otherwise turns those into object arrays, indistinguishable from
    nested arbitrary Python values.  Accept exactly ``None`` plus real scalar
    numbers and normalize ``None`` to a mask.  An unmasked NaN remains an
    unmasked NaN, so formats capable of representing masks can preserve the
    scientific distinction between missing and non-finite values.
    """
    source_is_masked = isinstance(value, (MaskedColumn, Masked)) or np.ma.isMaskedArray(
        value
    )
    masked_value = np.ma.asarray(value)
    array = np.asarray(masked_value.data)
    if array.ndim != 1 or array.dtype.kind != "O":
        if array.ndim == 1 and source_is_masked:
            return np.ma.array(
                array,
                mask=np.ma.getmaskarray(masked_value),
                copy=False,
            )
        return array

    normalized: list[Any] = []
    mask = np.ma.getmaskarray(masked_value).copy()
    added_missing_mask = False
    for index, item in enumerate(array):
        if mask[index]:
            # A masked payload is scientifically absent.  Do not reject a
            # valid nullable numeric column merely because its hidden storage
            # uses an arbitrary object sentinel.
            normalized.append(float("nan"))
            continue
        if item is None:
            normalized.append(float("nan"))
            mask[index] = True
            added_missing_mask = True
            continue
        if isinstance(item, (bool, np.bool_)) or not isinstance(item, Real):
            raise ValueError(
                f"Analysis result column '{key}' contains nested or object values and "
                "cannot be losslessly represented by the supported export formats"
            )
        if isinstance(item, Integral) and abs(int(item)) > MAX_EXACT_CHANNEL:
            raise ValueError(
                f"Analysis result column '{key}' contains an integer that cannot be "
                "represented exactly by the nullable numeric export encoding"
            )
        if isinstance(item, np.floating) and item.dtype.itemsize > 8:
            # Keep extended precision for the exact float64-parts export.
            normalized.append(item)
        else:
            normalized.append(float(item))
    wide = any(
        isinstance(item, np.floating) and item.dtype.itemsize > 8 for item in normalized
    )
    normalized_array = np.asarray(normalized, dtype=np.longdouble if wide else float)
    if source_is_masked or added_missing_mask:
        return np.ma.array(normalized_array, mask=mask, copy=False)
    return normalized_array


def _normalized_analysis_column(
    original: Any,
    normalized: np.ndarray,
    name: str,
) -> Column:
    """Build a normalized column without discarding masks or display metadata."""
    values = np.ma.asarray(normalized)
    data = np.asarray(values.data)
    masked = np.ma.isMaskedArray(normalized)
    source_is_masked = isinstance(
        original, (MaskedColumn, Masked)
    ) or np.ma.isMaskedArray(original)
    common = {
        "name": name,
        "unit": getattr(original, "unit", None),
        "format": getattr(original, "format", None),
        "description": getattr(original, "description", None),
        "meta": copy.deepcopy(getattr(original, "meta", {})),
        "copy": False,
    }
    if not masked:
        return Column(data, **common)

    fill_value = np.ma.default_fill_value(data)
    fill_reason: str | None = None
    if source_is_masked and hasattr(original, "fill_value"):
        try:
            fill_value = (
                np.asarray(getattr(original, "fill_value"), dtype=data.dtype)
                .reshape(())
                .item()
            )
        except (TypeError, ValueError, OverflowError):
            fill_reason = (
                f"HDF5 export cannot preserve column '{name}' custom fill value "
                "after nullable numeric normalization"
            )
    replacement = MaskedColumn(
        data,
        mask=np.ma.getmaskarray(values),
        fill_value=fill_value,
        **common,
    )
    if fill_reason is not None:
        setattr(replacement, ANALYSIS_HDF5_FILL_REASON_ATTRIBUTE, fill_reason)
    return replacement


def _validate_analysis_dtype(array: np.ndarray, key: str) -> None:
    """Reject dtypes that any advertised export format cannot encode."""
    if array.dtype.kind == "c":
        raise ValueError(
            f"Analysis result column '{key}' is complex; export separate real and "
            "imaginary columns for a lossless representation"
        )
    if array.dtype.kind in {"M", "m", "S", "V"}:
        raise ValueError(
            f"Analysis result column '{key}' uses {array.dtype}, which is not "
            "losslessly supported by every enabled export format"
        )
    if array.dtype.kind == "U" and any(not str(item).isascii() for item in array.flat):
        raise ValueError(
            f"Analysis result column '{key}' contains non-ASCII Unicode text, which "
            "is not losslessly supported by every enabled export format"
        )
    if array.dtype.kind == "O":
        raise ValueError(
            f"Analysis result column '{key}' contains nested or object values and "
            "cannot be losslessly represented by the supported export formats"
        )


def _validate_analysis_allocation(
    row_count: int, column_count: int, estimated_bytes: int
) -> None:
    if column_count > MAX_EXPORT_COLUMNS:
        raise ValueError(
            f"Analysis result has {column_count:,} columns; the export column cap is "
            f"{MAX_EXPORT_COLUMNS:,}"
        )
    cells = row_count * column_count
    if cells > MAX_EXPORT_CELLS:
        raise ValueError(
            f"Analysis result has {cells:,} cells; the export cell cap is "
            f"{MAX_EXPORT_CELLS:,}"
        )
    if estimated_bytes > MAX_EXPORT_ESTIMATED_BYTES:
        raise ValueError(
            f"Analysis result is estimated at {estimated_bytes / 1024**2:.1f} MiB; "
            "the export estimated-size cap is "
            f"{MAX_EXPORT_ESTIMATED_BYTES / 1024**2:.1f} MiB"
        )


def _power_color_columns(product: Any) -> Any:
    """Expose one row per segment without altering the stored nested record."""
    if not isinstance(product, dict):
        return product
    provenance = product.get("provenance")
    if (
        not isinstance(provenance, dict)
        or provenance.get("operation") != "timing_power_colors"
    ):
        return product
    record = dict(product)
    metadata = dict(record.get("metadata", {}))
    units = dict(metadata.get("units", {}))
    # Keep the original scientific labels. Fractional variances, ratios and
    # fractional rms are dimensionless rather than physical units named rms.
    metadata["scientific_units"] = units.copy()
    for field in ("power_colors", "band_variance_errors"):
        values = record.pop(field)
        units.pop(field, None)
        if set(values) != {"A", "B", "C", "D"}:
            raise ValueError(f"Expected bands A through D in {field}")
        for band, column in values.items():
            name = f"{field}_{band}"
            if name in record:
                raise ValueError(f"Duplicate power colour column {name}")
            record[name] = column
            units[name] = "1"
    for name in ("total_rms", "total_rms_err"):
        if name in record:
            units[name] = "1"
    if "segment_count_rates" in record:
        units["segment_count_rates"] = "ct / s"
    if "poisson_power_by_segment" in record:
        units["poisson_power_by_segment"] = "1 / Hz"
    metadata["units"] = units
    metadata["frequency_unit"] = "Hz"
    metadata["non_column_fields"] = [
        key
        for key in ("freq_ranges", "band_order", "band_bin_counts", "hue_center")
        if key in record
    ]
    record["metadata"] = metadata
    return record


def _bispectrum_rows(product: Bispectrum) -> int:
    """Check all grids and budget the expanded axes before flattening."""
    n = len(product.freq)
    if n == 0 or np.shape(product.lags) != (n,) or np.shape(product.freq) != (n,):
        raise ValueError("Bispectrum frequency and lag axes must have the same length")
    matrices = [product.bispec, product.bispec_mag, product.bispec_phase, product.cum3]
    if product.window is not None:
        matrices.append(product.window)
    if any(np.shape(matrix) != (n, n) for matrix in matrices):
        raise ValueError("Bispectrum grid does not match its axes")
    rows = n * n
    columns = 9 + int(product.window is not None)
    estimated = sum(matrix.nbytes for matrix in matrices) + 2 * n * (
        product.freq.nbytes + product.lags.nbytes
    )
    _validate_analysis_allocation(rows, columns, estimated)
    return rows


def _bispectrum_table(product: Bispectrum) -> Table:
    """Write frequency-domain and lag-domain grids in row-major order."""
    n = len(product.freq)
    table = Table(
        {
            "freq_i": np.repeat(product.freq, n),
            "freq_j": np.tile(product.freq, n),
            "lag_i": np.repeat(product.lags, n),
            "lag_j": np.tile(product.lags, n),
            "bispec_real": product.bispec.real.ravel(),
            "bispec_imag": product.bispec.imag.ravel(),
            "bispec_mag": product.bispec_mag.ravel(),
            "bispec_phase": product.bispec_phase.ravel(),
            "cum3": product.cum3.ravel(),
        }
    )
    if product.window is not None:
        table["window"] = product.window.ravel()
    for axis in ("i", "j"):
        table[f"freq_{axis}"].unit = u.Hz
        table[f"lag_{axis}"].unit = u.s
    for name in ("bispec_real", "bispec_imag", "bispec_mag", "cum3"):
        table[name].unit = u.ct**3
    table["bispec_phase"].unit = u.rad
    table.meta.update(
        shape=[n, n],
        order="C",
        maxlag=int(product.maxlag),
        scale=product.scale,
        window_name=product.window_name,
        sampling_frequency_hz=float(product.fs),
        sample_count=int(product.n),
        warnings=getattr(product, "warnings", []),
        provenance=getattr(product, "provenance", {}),
    )
    return table


def _analysis_result_row_count(result: Any) -> int:
    """Validate tabular shape and return rows before copying/building a Table."""
    if verified_table.claims(result):
        return result["provenance"]["input_source"]["row_count"]
    if isinstance(result, Bispectrum):
        return _bispectrum_rows(result)
    result = _power_color_columns(result)
    if claims_pulsar_product(result):
        validate_pulsar_product(result)
        arrays = result["arrays"]
        rows = (
            len(arrays["frequencies"])
            if result["kind"] == "pulsar_search"
            else len(arrays["time_centers"])
            if result["kind"] == "pulsar_phaseogram"
            else len(arrays["counts"])
        )
        cells = sum(int(np.asarray(value).size) for value in arrays.values())
        if cells > MAX_EXPORT_CELLS:
            raise ValueError("Full pulsar export exceeds the scientific cell limit")
        _validate_analysis_allocation(
            rows,
            len(arrays),
            _estimated_value_bytes(result, MAX_EXPORT_ESTIMATED_BYTES),
        )
        return rows
    if claims_simulator_product(result):
        validate_simulator_product(result)
        if result["schema"] == "stingray-explorer.simulated-observation.v1":
            rows, columns, cells = len(result["time"]), 6, 6 * len(result["time"])
        else:
            rows, columns = len(result["trials"]["index"]), len(result["trials"])
            cells = sum(
                int(np.asarray(value).size) for value in result["trials"].values()
            )
        if cells > MAX_EXPORT_CELLS:
            raise ValueError("Full simulator export exceeds the scientific cell limit")
        _validate_analysis_allocation(
            rows, columns, _estimated_value_bytes(result, MAX_EXPORT_ESTIMATED_BYTES)
        )
        return rows
    if claims_psd_assessment(result):
        validate_psd_assessment(result)
        rows = len(result["trials"]["index"])
        _validate_analysis_allocation(
            rows, 20, _estimated_value_bytes(result, MAX_EXPORT_ESTIMATED_BYTES)
        )
        return rows
    if claims_psd_posterior(result):
        validate_psd_posterior(result)
        rows = int(np.prod(np.asarray(result["chain"]).shape[:2]))
        columns = 5 + len(result["parameter_order"])
        _validate_analysis_allocation(
            rows, columns, _estimated_value_bytes(result, MAX_EXPORT_ESTIMATED_BYTES)
        )
        return rows
    if claims_psd_fit(result):
        validate_psd_fit(result)
        rows = len(result["freq"])
        columns = 5 + len(result["components"])
        _validate_analysis_allocation(
            rows, columns, _estimated_value_bytes(result, MAX_EXPORT_ESTIMATED_BYTES)
        )
        return rows
    if isinstance(result, Table):
        row_count = len(result)
        if row_count <= MAX_EXPORT_ROWS:
            _validate_analysis_allocation(row_count, len(result.colnames), 0)
            estimated_bytes = sum(
                int(np.asarray(result[name]).nbytes) for name in result.colnames
            ) + _estimated_value_bytes(dict(result.meta), MAX_EXPORT_ESTIMATED_BYTES)
            _validate_analysis_allocation(
                row_count, len(result.colnames), estimated_bytes
            )
            for name in result.colnames:
                array = _analysis_column_array(result[name], name)
                if array.ndim != 1:
                    raise ValueError(
                        f"Analysis result column '{name}' has {array.ndim} dimensions "
                        "and cannot be losslessly represented as one tabular column"
                    )
                _validate_analysis_dtype(array, name)
        return row_count
    if not isinstance(result, dict):
        raise ValueError("Analysis result is not a tabular mapping")
    for key in result:
        if not isinstance(key, str):
            raise ValueError(
                "Analysis result field names must be text; found a field name "
                f"of type {type(key).__name__}"
            )

    non_column_fields = _analysis_non_column_fields(result)
    reserved = ANALYSIS_RESERVED_FIELDS | non_column_fields
    expected_length: int | None = None
    column_names: set[str] = set()
    estimated_bytes = _estimated_value_bytes(
        {key: result[key] for key in reserved if key in result},
        MAX_EXPORT_ESTIMATED_BYTES,
    )
    for key, value in result.items():
        if key in reserved:
            continue
        if isinstance(value, dict):
            raise ValueError(
                f"Analysis result field '{key}' is nested or non-tabular and cannot be "
                "losslessly represented by the supported export formats"
            )
        try:
            raw_length = None if isinstance(value, (str, bytes)) else len(value)
        except TypeError:
            raw_length = None
        if raw_length is not None and raw_length > MAX_EXPORT_ROWS:
            return raw_length

        value_bytes = _estimated_value_bytes(
            value, MAX_EXPORT_ESTIMATED_BYTES - estimated_bytes
        )
        if estimated_bytes + value_bytes > MAX_EXPORT_ESTIMATED_BYTES:
            _validate_analysis_allocation(
                raw_length or expected_length or 0,
                len(column_names) + 1,
                estimated_bytes + value_bytes,
            )

        array = _analysis_column_array(value, str(key))
        if array.ndim == 0:
            if isinstance(value, u.Quantity) and value.isscalar:
                estimated_bytes += value_bytes
                continue
            scalar = array.item()
            if isinstance(scalar, (complex, np.complexfloating)):
                raise ValueError(
                    f"Analysis result scalar '{key}' is complex; export explicit real "
                    "and imaginary values instead"
                )
            if scalar is None or isinstance(scalar, (str, bool, int, float)):
                estimated_bytes += _estimated_value_bytes(
                    scalar, MAX_EXPORT_ESTIMATED_BYTES - estimated_bytes
                )
                continue
            raise ValueError(
                f"Analysis result field '{key}' is nested or non-tabular and cannot be "
                "losslessly represented by the supported export formats"
            )
        if array.ndim != 1:
            raise ValueError(
                f"Analysis result field '{key}' has {array.ndim} dimensions and cannot "
                "be losslessly represented as one tabular column"
            )
        _validate_analysis_dtype(array, str(key))
        if expected_length is None:
            expected_length = len(array)
        elif len(array) != expected_length:
            raise ValueError(
                "Analysis result contains one-dimensional columns with different lengths"
            )
        column_names.add(str(key))
        estimated_bytes += max(value_bytes, int(array.nbytes))
        _validate_analysis_allocation(
            expected_length, len(column_names), estimated_bytes
        )

    if expected_length is None:
        raise ValueError(
            "Analysis result does not contain exportable one-dimensional columns"
        )
    source_metadata = result.get("metadata")
    if source_metadata is not None:
        assert isinstance(source_metadata, dict)
        units = source_metadata.get("units", {})
        if units is not None:
            if not isinstance(units, dict):
                raise ValueError("Analysis result metadata.units must be a mapping")
            for column_name, unit_label in units.items():
                if column_name not in column_names:
                    raise ValueError(
                        f"Analysis result metadata.units references unknown column "
                        f"'{column_name}'"
                    )
                try:
                    u.Unit(unit_label)
                except (TypeError, ValueError) as exc:
                    raise ValueError(
                        f"Analysis result column '{column_name}' has invalid unit "
                        f"'{unit_label}'"
                    ) from exc
    provenance = result.get("provenance")
    if provenance is not None and not isinstance(provenance, dict):
        raise ValueError("Analysis result provenance must be a mapping for export")
    _validate_analysis_allocation(expected_length, len(column_names), estimated_bytes)
    return expected_length


def _analysis_table(result: Any) -> Table:
    row_count = _analysis_result_row_count(result)
    if row_count > MAX_EXPORT_ROWS:
        raise ValueError(
            f"Analysis result has {row_count:,} rows; the export cap is "
            f"{MAX_EXPORT_ROWS:,}"
        )
    if isinstance(result, Bispectrum):
        return _bispectrum_table(result)
    result = _power_color_columns(result)
    if claims_psd_fit(result):
        return fit_table(result)
    if claims_psd_posterior(result):
        return posterior_table(result)
    if claims_psd_assessment(result):
        return assessment_table(result)
    if claims_simulator_product(result):
        return simulator_table(result)
    if claims_pulsar_product(result):
        return pulsar_table(result)
    if isinstance(result, Table):
        table = result.copy(copy_data=True)
        hdf5_fill_reasons: dict[str, str] = {}
        for name in table.colnames:
            original = table[name]
            array = _analysis_column_array(original, name)
            if np.asarray(original).dtype.kind == "O" and array.dtype.kind != "O":
                replacement = _normalized_analysis_column(original, array, name)
                fill_reason = getattr(
                    replacement, ANALYSIS_HDF5_FILL_REASON_ATTRIBUTE, None
                )
                if fill_reason is not None:
                    hdf5_fill_reasons[name] = str(fill_reason)
                table.replace_column(
                    name,
                    replacement,
                )
        _reject_complex_columns(table)
        if hdf5_fill_reasons:
            setattr(
                table,
                ANALYSIS_HDF5_FILL_REASON_ATTRIBUTE,
                hdf5_fill_reasons,
            )
        return table
    if not isinstance(result, dict):
        raise ValueError("Analysis result is not a tabular mapping")

    non_column_fields = _analysis_non_column_fields(result)
    reserved = ANALYSIS_RESERVED_FIELDS | non_column_fields
    columns: dict[str, Any] = {}
    hdf5_fill_reasons: dict[str, str] = {}
    metadata: dict[str, Any] = {}
    expected_length: int | None = None
    for key, value in result.items():
        if key in reserved:
            continue
        array = _analysis_column_array(value, str(key))
        if array.ndim == 0:
            if isinstance(value, u.Quantity) and value.isscalar:
                metadata[str(key)] = value.copy()
                continue
            scalar = array.item()
            if isinstance(scalar, (complex, np.complexfloating)):
                raise ValueError(
                    f"Analysis result scalar '{key}' is complex; export explicit real "
                    "and imaginary values instead"
                )
            if scalar is None or isinstance(scalar, (str, bool, int, float)):
                metadata[str(key)] = scalar
                continue
            raise ValueError(
                f"Analysis result field '{key}' is nested or non-tabular and cannot be "
                "losslessly represented by the supported export formats"
            )
        if array.ndim != 1:
            raise ValueError(
                f"Analysis result field '{key}' has {array.ndim} dimensions and cannot "
                "be losslessly represented as one tabular column"
            )
        _validate_analysis_dtype(array, str(key))
        if expected_length is None:
            expected_length = len(array)
        elif len(array) != expected_length:
            raise ValueError(
                "Analysis result contains one-dimensional columns with different lengths"
            )
        normalized_column = _normalized_analysis_column(value, array, str(key))
        fill_reason = getattr(
            normalized_column, ANALYSIS_HDF5_FILL_REASON_ATTRIBUTE, None
        )
        if fill_reason is not None:
            hdf5_fill_reasons[str(key)] = str(fill_reason)
        columns[str(key)] = normalized_column

    if expected_length is None or not columns:
        raise ValueError(
            "Analysis result does not contain exportable one-dimensional columns"
        )
    table = Table(columns)
    if hdf5_fill_reasons:
        setattr(
            table,
            ANALYSIS_HDF5_FILL_REASON_ATTRIBUTE,
            hdf5_fill_reasons,
        )
    table.meta.update(metadata)
    for key in ANALYSIS_RESERVED_FIELDS:
        if key in result:
            table.meta[key] = result[key]
    for key in non_column_fields:
        table.meta[key] = result[key]

    source_metadata = result.get("metadata")
    if source_metadata is not None:
        if not isinstance(source_metadata, dict):
            raise ValueError("Analysis result metadata must be a mapping for export")
        units = source_metadata.get("units", {})
        if units is not None:
            if not isinstance(units, dict):
                raise ValueError("Analysis result metadata.units must be a mapping")
            for column_name, unit_label in units.items():
                if column_name not in table.colnames:
                    raise ValueError(
                        f"Analysis result metadata.units references unknown column "
                        f"'{column_name}'"
                    )
                try:
                    declared_unit = u.Unit(unit_label)
                except (TypeError, ValueError) as exc:
                    raise ValueError(
                        f"Analysis result column '{column_name}' has invalid unit "
                        f"'{unit_label}'"
                    ) from exc
                existing_unit = table[column_name].unit
                if existing_unit is not None:
                    if not existing_unit.is_equivalent(declared_unit):
                        raise ValueError(
                            f"Analysis result column '{column_name}' unit "
                            f"'{existing_unit}' conflicts with metadata unit "
                            f"'{declared_unit}'"
                        )
                    table[column_name].convert_unit_to(declared_unit)
                else:
                    table[column_name].unit = declared_unit
    return table


def _reject_complex_columns(table: Table) -> None:
    """Fail closed on columns unsupported by every enabled export format."""
    for name in table.colnames:
        values = np.asarray(table[name])
        if values.ndim != 1:
            raise ValueError(
                f"Analysis result column '{name}' has {values.ndim} dimensions and "
                "cannot be losslessly represented as one tabular column"
            )
        _validate_analysis_dtype(values, name)


def _gti_array_for_export(
    obj: Any, *, preserve_dtype: bool = False
) -> np.ndarray | None:
    """Return only explicitly stored GTIs, including a zero-row GTI.

    Stingray's public ``gti`` property synthesizes and caches ``[time[0],
    time[-1]]`` when ``_gti`` is ``None``.  Export must not turn that implicit
    convenience interval into source data, so inspect the backing value first.
    """
    gti = stored_gti(obj, fall_back_to_public=True)
    if gti is None:
        return None
    return _normalize_gti_array(gti, preserve_dtype=preserve_dtype)


def _normalize_gti_array(gti: Any, *, preserve_dtype: bool = False) -> np.ndarray:
    """Validate and copy one explicit seconds-based GTI value."""
    array = np.asarray(gti)
    if not preserve_dtype and not _is_extended_float(array.dtype):
        # Extended-precision GTIs stay as they are: the export splits them
        # into exact float64 parts instead of rounding them here.
        array = np.asarray(array, dtype=float)
    elif array.dtype.kind not in {"f", "i", "u"}:
        try:
            array = np.asarray(gti, dtype=np.longdouble)
        except (TypeError, ValueError, OverflowError) as exception:
            raise ValueError(
                "Loaded object GTIs must be numeric for export"
            ) from exception
    if array.size == 0:
        return np.empty(
            (0, 2),
            dtype=array.dtype if preserve_dtype else float,
        )
    if array.ndim != 2 or array.shape[1] != 2:
        raise ValueError("Loaded object GTIs must have shape (n, 2) for export")
    bad = np.argwhere(~np.isfinite(array))
    if bad.size:
        row, column = (int(value) for value in bad[0])
        raise ValueError(f"Loaded object GTI[{row}, {column}] must be finite")
    # Astropy's ECSV ndarray representer transposes Fortran-ordered arrays
    # before recording their shape. FITS readers commonly assemble GTIs from
    # a pair of START/STOP columns, producing just that memory layout. Keep
    # the scientific (n, 2) coordinates and dtype, independently of storage
    # order, when writing portable metadata.
    return np.array(array, copy=True, order="C")


def _apply_known_units(
    table: Table,
    object_type: str,
    obj: Any,
    explicit_gti: np.ndarray | None,
) -> None:
    """Restore units that Stingray's ``to_astropy_table`` currently omits."""
    known_units: dict[str, u.UnitBase] = {}
    if object_type == "analysis_result" and isinstance(obj, dict):
        # Older records may label only the independent axis. Fill missing
        # column units on the export table without editing the saved record.
        source = obj.get("provenance")
        if isinstance(source, dict) and source.get("operation") in (
            "deadtime_pds_correction", "deadtime_fad_correction"
        ):
            labels = deadtime_units(source["operation"], obj.get("norm"))
            known_units.update({key: u.Unit(label) for key, label in labels.items()})
        if (
            isinstance(source, dict)
            and source.get("operation") in ("correlation_auto", "correlation_cross")
            and obj.get("norm") in ("none", "variance")
        ):
            known_units.update(
                {key: u.Unit(label) for key, label in correlation_units(obj["norm"]).items()}
            )
        elif (
            isinstance(source, dict)
            and source.get("operation") in (
                "varenergy_rms_spectrum", "varenergy_covariance_spectrum",
                "varenergy_averaged_covariance_spectrum",
            )
            and obj.get("norm") in ("abs", "frac")
        ):
            known_units.update(
                {key: u.Unit(label) for key, label in energy_amplitude_units(obj["norm"]).items()}
            )
        elif (
            isinstance(source, dict)
            and source.get("operation") == "varenergy_variable_energy_spectrum"
            and obj.get("norm") == "frac"
        ):
            known_units.update({key: u.Unit(label) for key, label in variable_energy_units().items()})
    if object_type in {"event_list", "lightcurve"}:
        known_units["time"] = u.s
    if object_type == "event_list":
        known_units["energy"] = u.keV
    elif object_type == "lightcurve":
        known_units.update(
            {
                "counts": u.ct,
                "counts_err": u.ct,
                "countrate": u.ct / u.s,
                "countrate_err": u.ct / u.s,
                "bin_lo": u.s,
                "bin_hi": u.s,
                "dt": u.s,
                "bg_counts": u.ct,
                "baseline_counts": u.ct,
                "background_estimate": u.ct,
                "background_error": u.ct,
                "input_frac_exp": u.dimensionless_unscaled,
                "bg_ratio": u.dimensionless_unscaled,
                "frac_exp": u.dimensionless_unscaled,
            }
        )

    for name in table.colnames:
        unit = known_units.get(name.lower())
        if unit is not None and getattr(table[name], "unit", None) is None:
            table[name].unit = unit

    if object_type in {"event_list", "lightcurve"}:
        table.meta.setdefault("time_unit", "s")
        dt = getattr(obj, "dt", None)
        if dt is not None:
            table.meta.setdefault("dt_unit", "s")
        if explicit_gti is not None:
            table.meta["gti"] = explicit_gti
            table.meta["gti_time_unit"] = "s"
            table.meta["gti_status"] = "present"
        else:
            table.meta.pop("gti", None)
            table.meta.pop("gti_time_unit", None)
            table.meta["gti_status"] = "missing"
    if object_type == "event_list":
        for name in table.colnames:
            if name.lower() == "energy":
                # The column can retain a physical unit from a saved project.
                # Keep the exported numbers and both unit declarations together.
                table.meta["energy_unit"] = str(table[name].unit)
    if object_type == "lightcurve":
        table.meta.setdefault("count_unit", "ct")
    rmf_provenance = getattr(obj, "rmf_conversion_provenance", None)
    if rmf_provenance is not None:
        if not isinstance(rmf_provenance, dict):
            raise ValueError("RMF conversion provenance must be a mapping for export")
        table.meta["rmf_conversion_provenance"] = rmf_provenance


def _is_extended_float(dtype: np.dtype[Any]) -> bool:
    return dtype.kind == "f" and dtype.itemsize > 8


def _exact_float64_parts(values: Any, location: str) -> list[np.ndarray]:
    """Split extended-precision floats into float64 parts whose sum is exact.

    Each part is the remaining residual rounded to float64, so ``part[0]`` is
    the correctly rounded value, and the error of each round-to-nearest step
    is itself representable at the source precision.  Non-finite values stay
    in ``part[0]`` with zero residuals.  The split is checked by adding the
    parts back at the source precision; a value beyond float64's range, or a
    residual below its subnormal range, is refused rather than rounded.
    """
    source = np.asarray(values)
    finite = np.isfinite(source)
    zero = np.zeros((), dtype=source.dtype)
    with np.errstate(over="ignore", under="ignore", invalid="ignore"):
        first = source.astype(np.float64)
        if np.any(finite & ~np.isfinite(first)):
            raise ValueError(
                f"{location} has values outside the float64 range and cannot be "
                "exported exactly"
            )
        parts = [first]
        remainder = np.where(finite, source - first.astype(source.dtype), zero)
        while np.any(remainder != 0):
            if len(parts) == MAX_EXTENDED_PRECISION_PARTS:
                raise ValueError(
                    f"{location} has {source.dtype} values that cannot be written "
                    f"exactly as {MAX_EXTENDED_PRECISION_PARTS} float64 parts"
                )
            part = remainder.astype(np.float64)
            parts.append(part)
            remainder = remainder - part.astype(source.dtype)
        rebuilt = parts[0].astype(source.dtype)
        for part in parts[1:]:
            rebuilt = rebuilt + part.astype(source.dtype)
    if not np.array_equal(rebuilt, source, equal_nan=True):
        raise ValueError(
            f"{location} could not be split into float64 parts that reproduce its "
            f"{source.dtype} values exactly"
        )
    return parts


def _extended_precision_record(dtype: np.dtype[Any]) -> dict[str, Any]:
    return {
        "source_dtype": str(dtype),
        "source_mantissa_bits": int(np.finfo(dtype).nmant) + 1,
    }


def _metadata_location(path: tuple[str | int, ...]) -> str:
    location = "Metadata"
    for key in path:
        location += f"[{key}]" if isinstance(key, int) else f".{key}"
    return location


def _split_extended_precision_metadata(
    value: Any,
    path: tuple[str | int, ...],
    records: list[dict[str, Any]],
) -> Any:
    """Return ``value`` with extended floats as float64, recording residuals.

    Containers are copied only where something changed, so ordinary metadata
    keeps its identity and type.
    """
    if isinstance(value, Masked) or np.ma.isMaskedArray(value):
        if _is_extended_float(np.asarray(value).dtype):
            raise ValueError(
                f"{_metadata_location(path)} is masked extended-precision data, "
                "which cannot be exported exactly"
            )
        return value
    if isinstance(value, u.Quantity):
        if not _is_extended_float(value.dtype):
            return value
        parts = _exact_float64_parts(value.value, _metadata_location(path))
        if len(parts) > 1:
            record = _extended_precision_record(value.dtype)
            record.update(
                {
                    "path": list(path),
                    "unit": value.unit.to_string(),
                    "residuals": [
                        float(part) if part.ndim == 0 else part for part in parts[1:]
                    ],
                }
            )
            records.append(record)
        return u.Quantity(parts[0], value.unit, copy=False)
    if isinstance(value, (np.ndarray, np.generic)):
        dtype = np.asarray(value).dtype
        if not _is_extended_float(dtype):
            return value
        parts = _exact_float64_parts(value, _metadata_location(path))
        if len(parts) > 1:
            record = _extended_precision_record(dtype)
            record.update(
                {
                    "path": list(path),
                    "residuals": [
                        float(part) if part.ndim == 0 else part for part in parts[1:]
                    ],
                }
            )
            records.append(record)
        if isinstance(value, np.generic):
            return np.float64(parts[0])
        return parts[0]
    if isinstance(value, dict):
        result = value
        for key, item in value.items():
            converted = _split_extended_precision_metadata(item, (*path, key), records)
            if converted is not item:
                if result is value:
                    result = copy.copy(value)
                result[key] = converted
        return result
    if isinstance(value, (list, tuple)):
        items = [
            _split_extended_precision_metadata(item, (*path, index), records)
            for index, item in enumerate(value)
        ]
        if all(new is old for new, old in zip(items, value, strict=True)):
            return value
        if isinstance(value, list):
            result_list = copy.copy(value)
            result_list[:] = items
            return result_list
        if type(value) is tuple:
            return tuple(items)
        return type(value)(*items)
    return value


def _split_extended_precision(table: Table) -> Table:
    """Write every extended-precision value as exact float64 parts.

    A column that float64 holds exactly is simply cast.  Otherwise the column
    keeps its name and unit with the correctly rounded float64 value, and
    ``<name>_residual1`` (and ``_residual2`` for 113-bit sources) follow it.
    Metadata values keep float64 in place, with residuals listed by path.
    ``metadata.extended_precision`` documents every split, so readers can
    rebuild the source values and ordinary float64 readers stay correct to
    float64 precision.
    """
    if EXTENDED_PRECISION_META_KEY in table.meta:
        raise ValueError(
            f"Export reserves the top-level metadata key "
            f"'{EXTENDED_PRECISION_META_KEY}'"
        )
    taken = {str(name).lower() for name in table.colnames}
    column_records: dict[str, dict[str, Any]] = {}
    for name in list(table.colnames):
        column = table[name]
        values = np.ma.asarray(column)
        data = np.asarray(values.data)
        if not _is_extended_float(data.dtype):
            continue
        masked = _is_masked_column(column)
        mask = np.ma.getmaskarray(values) if masked else None
        # Hidden payloads under a mask are not scientific values; never let
        # one refuse the export or leak into a residual.
        source = np.where(mask, np.zeros((), data.dtype), data) if masked else data
        parts = _exact_float64_parts(source, f"Column '{name}'")
        fill_value = None
        if masked:
            fill_parts = _exact_float64_parts(
                np.asarray(column.fill_value, dtype=data.dtype).reshape(()),
                f"Column '{name}' fill value",
            )
            if len(fill_parts) > 1:
                raise ValueError(
                    f"Column '{name}' has a {data.dtype} fill value that float64 "
                    "cannot hold exactly, so it cannot be exported without "
                    "changing it"
                )
            fill_value = np.float64(fill_parts[0])
        unit = getattr(column, "unit", None)
        _replace_table_column(
            table, name, parts[0], masked=masked, mask=mask, fill_value=fill_value
        )
        record = _extended_precision_record(data.dtype)
        record["parts"] = [name]
        position = table.colnames.index(name)
        for index, part in enumerate(parts[1:], start=1):
            residual_name = f"{name}{EXTENDED_PRECISION_RESIDUAL_SUFFIX}{index}"
            if residual_name.lower() in taken:
                raise ValueError(
                    f"Column '{name}' needs the residual column '{residual_name}' "
                    "to be exported exactly, but that name is already in use"
                )
            taken.add(residual_name.lower())
            common = {
                "name": residual_name,
                "unit": unit,
                "description": (
                    f"Exact float64 residual {index} of '{name}'; see "
                    f"metadata.{EXTENDED_PRECISION_META_KEY}"
                ),
            }
            residual = (
                MaskedColumn(part, mask=mask, fill_value=0.0, **common)
                if masked
                else Column(part, **common)
            )
            table.add_column(residual, index=position + index)
            record["parts"].append(residual_name)
        if len(parts) > 1:
            column_records[name] = record
    if len(table.colnames) > MAX_EXPORT_COLUMNS:
        raise ValueError(
            f"Export needs {len(table.colnames):,} columns to keep extended "
            f"precision exactly; the export column cap is {MAX_EXPORT_COLUMNS:,}"
        )
    if len(table) * len(table.colnames) > MAX_EXPORT_CELLS:
        raise ValueError(
            f"Export needs {len(table) * len(table.colnames):,} cells to keep "
            f"extended precision exactly; the export cell cap is "
            f"{MAX_EXPORT_CELLS:,}"
        )

    metadata_records: list[dict[str, Any]] = []
    converted_meta = _split_extended_precision_metadata(
        table.meta, (), metadata_records
    )
    if converted_meta is not table.meta:
        table.meta = converted_meta
    if column_records or metadata_records:
        table.meta[EXTENDED_PRECISION_META_KEY] = {
            "schema": EXTENDED_PRECISION_SCHEMA,
            "reconstruction": EXTENDED_PRECISION_RECONSTRUCTION,
            "columns": column_records,
            "metadata": metadata_records,
        }
    return table


def _export_table_for_object(
    obj: Any,
    object_type: str,
    *,
    preserve_timing_precision: bool = False,
) -> Table:
    return _split_extended_precision(
        _table_for_object(
            obj,
            object_type,
            preserve_timing_precision=preserve_timing_precision,
        )
    )


class DynamicalExportBudget(NamedTuple):
    """Optional tighter ceilings for a session's long-form grid expansion."""

    columns: int = MAX_EXPORT_COLUMNS
    cells: int = MAX_EXPORT_CELLS
    bytes: int = MAX_EXPORT_ESTIMATED_BYTES


def _object_row_count(
    obj: Any, object_type: str, *, dynamical_budget: DynamicalExportBudget | None = None
) -> int:
    if object_type == "event_list":
        values = getattr(obj, "time", None)
        if (
            values is None
            and isinstance(getattr(obj, "event_lineage", None), dict)
            and obj.event_lineage.get("operation") == "simulated_observation_events"
        ):
            values = np.empty(0, dtype=float)
    elif object_type == "lightcurve":
        values = getattr(obj, "time", None)
    elif object_type == "spectrum":
        if getattr(obj, "dyn_ps", None) is not None:
            frequency, time, matrix = dynamical_spectrum_geometry(obj)
            row_count = int(frequency.size) * int(time.size)
            if row_count > MAX_EXPORT_ROWS:
                return row_count
            # Long-form export repeats axes and indices. Bound that expansion
            # before allocating it, as well as the scientific source copy.
            # A local budget may restrict the projection further. It cannot
            # relax any application-wide limit or the source snapshot checks.
            limits = dynamical_budget or DynamicalExportBudget()
            max_columns = min(MAX_EXPORT_COLUMNS, limits.columns)
            max_cells = min(MAX_EXPORT_CELLS, limits.cells)
            max_bytes = min(MAX_EXPORT_ESTIMATED_BYTES, limits.bytes)
            columns = 8 if np.iscomplexobj(matrix) else 5
            if columns > max_columns:
                raise ValueError(
                    f"Dynamical export has {columns:,} projected columns; "
                    f"the export column cap is {max_columns:,}"
                )
            projected_bytes = row_count * (
                16
                + frequency.dtype.itemsize
                + time.dtype.itemsize
                + (
                    4 * matrix.real.dtype.itemsize
                    if np.iscomplexobj(matrix)
                    else matrix.dtype.itemsize
                )
            )
            if row_count * columns > max_cells:
                raise ValueError(
                    f"Dynamical export has {row_count * columns:,} projected cells; "
                    f"the export cell cap is {max_cells:,}"
                )
            if projected_bytes > max_bytes:
                raise ValueError(
                    "Dynamical export projection exceeds the export size cap of "
                    f"{max_bytes / 1024**2:.1f} MiB"
                )
            _enforce_precopy_caps(
                obj,
                "Loaded dynamical spectrum",
                max_rows=MAX_EXPORT_ROWS,
                max_columns=MAX_EXPORT_COLUMNS,
                max_cells=MAX_EXPORT_CELLS,
                max_bytes=MAX_EXPORT_ESTIMATED_BYTES,
            )
            return row_count
        values = getattr(obj, "freq", None)
    else:
        row_count = _analysis_result_row_count(obj)
        if row_count > MAX_EXPORT_ROWS:
            return row_count
        _enforce_precopy_caps(
            obj,
            "Analysis result",
            max_rows=MAX_EXPORT_ROWS,
            max_columns=MAX_EXPORT_COLUMNS,
            max_cells=MAX_EXPORT_CELLS,
            max_bytes=MAX_EXPORT_ESTIMATED_BYTES,
        )
        return row_count
    if values is None:
        axis_name = "frequency" if object_type == "spectrum" else "time"
        raise ValueError(
            f"Loaded {object_type.replace('_', ' ')} has no {axis_name} array"
        )
    _enforce_precopy_caps(
        obj,
        f"Loaded {object_type.replace('_', ' ')}",
        max_rows=MAX_EXPORT_ROWS,
        max_columns=MAX_EXPORT_COLUMNS,
        max_cells=MAX_EXPORT_CELLS,
        max_bytes=MAX_EXPORT_ESTIMATED_BYTES,
    )
    array = np.asarray(values)
    if array.ndim != 1:
        axis_name = "frequency" if object_type == "spectrum" else "time"
        raise ValueError(
            f"Loaded {object_type.replace('_', ' ')} {axis_name} must be one-dimensional"
        )
    row_count = len(array)
    return row_count


_CLOCK_CARDS = {"timesys": "TIMESYS", "timeref": "TIMEREF", "ephem": "PLEPHEM"}


def _clock_cards(table: Table) -> dict[str, str]:
    # Preserve unrepresentable or legacy values in METADATA only. Never
    # infer an active time standard from an inherited header or a default.
    cards = {}
    for field, keyword in _CLOCK_CARDS.items():
        value = table.meta.get(field)
        if isinstance(value, str):
            text = value.strip()
            if text and text.isascii() and text.isprintable():
                cards[keyword] = text
    return cards


def _table_for_object(
    obj: Any,
    object_type: str,
    *,
    preserve_timing_precision: bool = False,
) -> Table:
    if object_type == "analysis_result" and claims_psd_fit(obj):
        return fit_table(obj)
    if object_type == "analysis_result" and claims_psd_posterior(obj):
        return posterior_table(obj)
    if object_type == "analysis_result" and claims_psd_assessment(obj):
        return assessment_table(obj)
    if object_type == "analysis_result" and claims_simulator_product(obj):
        return simulator_table(obj)
    if object_type == "analysis_result" and claims_pulsar_product(obj):
        return pulsar_table(obj)
    if object_type == "spectrum":
        # The maintained projection uses real-valued scientific columns for
        # complex products and carries the original frozen result identity.
        return spectrum_table(obj)
    if object_type == "analysis_result":
        table = _analysis_table(obj)
        explicit_gti = None
    else:
        # Isolate Stingray's lazy metadata caches for the entire projection.
        # Even meta_attrs() can materialize implicit GTIs. Reusing the same
        # input must never turn them into explicit exposure on a later pass.
        obj = copy.copy(obj)
        explicit_gti = _gti_array_for_export(
            obj, preserve_dtype=preserve_timing_precision
        )
        empty_simulated_events = (
            object_type == "event_list"
            and getattr(obj, "time", None) is None
            and isinstance(getattr(obj, "event_lineage", None), dict)
            and obj.event_lineage.get("operation") == "simulated_observation_events"
        )
        if empty_simulated_events:
            # Supported Stingray releases represent an explicitly empty native
            # EventList as time=None and cannot tabulate that scalar sentinel.
            # The full simulation record still distinguishes events=[] from
            # unrequested materialization. Preserve an actual empty time column
            # and the library's declared scientific metadata for this case.
            table = Table({"time": np.empty(0, dtype=float)})
            for attribute in obj.meta_attrs():
                if attribute != "gti":
                    table.meta[attribute] = copy.deepcopy(getattr(obj, attribute))
        else:
            table = obj.to_astropy_table()
        # Lightcurve.to_astropy_table omits the active time system, reference
        # and ephemeris even when supplied by the mission file.
        for field in _CLOCK_CARDS:
            value = getattr(obj, field, None)
            if value is not None:
                table.meta[field] = copy.deepcopy(value)
        if object_type == "event_list":
            if getattr(obj, "energy_origin", None) is not None:
                from .event_calibration import calibration_status

                table.meta["energy_calibration"] = calibration_status(obj)
            lineage = getattr(obj, "event_lineage", None)
            if isinstance(lineage, dict):
                # Preserve only the known scientific lineage, not arbitrary
                # object attributes that a native library may omit as objects.
                table.meta["event_lineage"] = _public_lineage(copy.deepcopy(lineage))
                if (
                    lineage.get("operation") == "simulated_observation_events"
                    and getattr(obj, "time", None) is None
                    and "time" not in table.colnames
                ):
                    table["time"] = np.empty(0, dtype=float)
        if isinstance(getattr(obj, "header", None), fits.Header):
            # Preserve every FITS card, including repeated COMMENT/HISTORY,
            # instead of older Stingray's lossy dict/header commentary proxies.
            table.meta["header"] = obj.header.tostring(
                sep="\n", endcard=False, padding=False
            )
        # Stingray declares its scientific scalar fields through meta_attrs(),
        # but Lightcurve.to_astropy_table() currently omits several of them.
        # Add every declared value that the public serializer left out so the
        # HDF5 semantic comparison sees the complete source projection.
        if preserve_timing_precision:
            for attribute in obj.meta_attrs():
                if attribute == "gti" or attribute in table.meta:
                    continue
                table.meta[attribute] = copy.deepcopy(getattr(obj, attribute))
        if object_type == "lightcurve":
            for attribute in obj.array_attrs():
                values = getattr(obj, attribute, None)
                if values is None or attribute in table.colnames:
                    continue
                array = (
                    np.ma.asarray(values)
                    if isinstance(values, Masked) or np.ma.isMaskedArray(values)
                    else np.asarray(values)
                )
                if array.ndim != 1 or len(array) != len(table):
                    raise ValueError(
                        f"Loaded Lightcurve {attribute} must be a one-dimensional "
                        "array aligned with time"
                    )
                table[attribute] = _normalized_analysis_column(values, array, attribute)
            dt = np.asarray(getattr(obj, "dt", None))
            if dt.ndim == 1:
                if len(dt) != len(table):
                    raise ValueError(
                        "Loaded Lightcurve per-bin dt must be aligned with time"
                    )
                table["dt"] = np.array(dt, copy=True)
        if preserve_timing_precision:
            # Preserve additional application provenance and other non-null
            # public scalar fields that Stingray does not declare through
            # meta_attrs().  Aligned scientific arrays are represented as
            # columns above or by Stingray's own table projection.
            for attribute, value in vars(obj).items():
                if (
                    attribute.startswith("_")
                    or attribute in table.colnames
                    or attribute in table.meta
                    or value is None
                ):
                    continue
                try:
                    aligned = np.ndim(value) >= 1 and len(value) == len(table)
                except TypeError:
                    aligned = False
                if aligned:
                    raise ValueError(
                        f"Loaded {object_type.replace('_', ' ')} field '{attribute}' "
                        "was not represented as a scientific column"
                    )
                table.meta[attribute] = copy.deepcopy(value)
    if not table.colnames:
        raise ValueError("Loaded object has no exportable columns")
    identity = getattr(obj, "result_identity", None)
    if isinstance(identity, dict):
        table.meta["result_identity"] = copy.deepcopy(identity)
    if isinstance(table.meta.get("header"), dict):
        from astropy.io.fits.header import _HeaderCommentaryCards

        table.meta["header"] = {
            key: list(value) if isinstance(value, _HeaderCommentaryCards) else value
            for key, value in table.meta["header"].items()
        }
    _reject_complex_columns(table)
    _apply_known_units(table, object_type, obj, explicit_gti)
    return table


def _fits_hdul_for_table(
    table: Table, object_type: str, obj: Any, warnings_out: list[str]
) -> fits.HDUList:
    """Build a generic, explicitly non-OGIP FITS table export."""
    primary = fits.PrimaryHDU()
    primary.header["CREATOR"] = "Stingray Explorer"
    extension_name = "EVENTS" if object_type == "event_list" else "DATA"
    # FITS headers cannot represent ndarray/dict metadata such as GTIs and
    # provenance.  Build the data HDU from columns only, then preserve GTIs in
    # their own extension below.  This also prevents Astropy from silently
    # dropping metadata while emitting process-global warnings.
    fits_table = table.copy(copy_data=True)
    fits_table.meta.clear()
    # FITS has no native dex unit. The original analysis unit is already
    # preserved in METADATA. Avoid emitting Astropy's misleading warning
    # that the unit cannot be recovered, and tell FITS readers where it is.
    uses_dex_metadata = False
    metadata = table.meta.get("metadata")
    declared = metadata.get("units") if isinstance(metadata, dict) else None
    if object_type == "analysis_result" and isinstance(declared, dict):
        for column in fits_table.itercols():
            if column.unit == u.dex and declared.get(column.name) == "dex":
                column.unit = None
                uses_dex_metadata = True
                warnings_out.append(
                    f"FITS stores the dex unit for {column.name} in METADATA "
                    "(metadata.units). Use ECSV to keep the unit on the column."
                )
    data_hdu = fits.table_to_hdu(fits_table)
    if uses_dex_metadata:
        data_hdu.header.add_history("For dex column units, see METADATA JSON metadata.units.")
    data_hdu.name = extension_name
    data_hdu.header["HDUCLASS"] = "STINGRAY"
    data_hdu.header["HDUCLAS1"] = "GENERIC"
    mjdref = getattr(obj, "mjdref", None)
    if mjdref is not None and np.isfinite(float(mjdref)):
        mjd_decimal = Decimal(str(mjdref))
        mjd_integer = int(mjd_decimal)
        # The single keyword keeps Stingray's explicit ``fmt='fits'`` generic
        # reader useful; the split cards retain the source components for
        # FITS-aware consumers.
        data_hdu.header["MJDREF"] = float(mjd_decimal)
        data_hdu.header["MJDREFI"] = mjd_integer
        data_hdu.header["MJDREFF"] = float(mjd_decimal - Decimal(mjd_integer))
    dt = getattr(obj, "dt", None)
    if dt is not None and np.asarray(dt).ndim == 0 and np.isfinite(float(dt)):
        data_hdu.header["TIMEDEL"] = float(dt)
    if any(name.lower() == "time" for name in table.colnames):
        data_hdu.header["TIMEUNIT"] = "s"
    data_hdu.header.add_history(
        "Generic Stingray/Astropy table export; this file is not an OGIP event product."
    )

    hdus: list[fits.hdu.base.ExtensionHDU | fits.PrimaryHDU] = [primary, data_hdu]
    if object_type in {"event_list", "lightcurve"}:
        data_hdu.header.update(_clock_cards(table))
        if object_type == "lightcurve":
            data_hdu.header.update(curve_cards(table.meta))
        if table.meta.get("gti_status") == "present":
            gti_array = _normalize_gti_array(table.meta["gti"])
            gti_columns = {
                "START": u.Quantity(gti_array[:, 0], u.s),
                "STOP": u.Quantity(gti_array[:, 1], u.s),
            }
            # Mirror the data columns: exact residuals of extended-precision
            # GTIs follow START and STOP as START_residual1, STOP_residual1...
            gti_record = next(
                (
                    record
                    for record in table.meta.get(EXTENDED_PRECISION_META_KEY, {}).get(
                        "metadata", []
                    )
                    if record.get("path") == ["gti"]
                ),
                None,
            )
            if gti_record is not None:
                for index, residual in enumerate(gti_record["residuals"], start=1):
                    residual_array = np.asarray(residual, dtype=np.float64)
                    suffix = f"{EXTENDED_PRECISION_RESIDUAL_SUFFIX}{index}"
                    gti_columns[f"START{suffix}"] = u.Quantity(
                        residual_array[:, 0], u.s
                    )
                    gti_columns[f"STOP{suffix}"] = u.Quantity(residual_array[:, 1], u.s)
            gti_table = Table(gti_columns)
            gti_hdu = fits.table_to_hdu(gti_table)
            gti_hdu.name = "GTI"
            gti_hdu.header["HDUCLASS"] = "STINGRAY"
            gti_hdu.header["HDUCLAS1"] = "GTI"
            gti_hdu.header["TIMEUNIT"] = "s"
            for keyword in ("MJDREF", "MJDREFI", "MJDREFF", *_CLOCK_CARDS.values()):
                if keyword in data_hdu.header:
                    gti_hdu.header[keyword] = data_hdu.header[keyword]
            hdus.append(gti_hdu)
    if table.meta:
        safe_metadata = json_safe(dict(table.meta), warnings_out, "metadata")
        encoded_metadata = json.dumps(
            safe_metadata,
            allow_nan=False,
            ensure_ascii=True,
            separators=(",", ":"),
        ).encode("ascii")
        metadata_hdu = fits.BinTableHDU.from_columns(
            [
                fits.Column(
                    name="JSON",
                    format=f"{max(1, len(encoded_metadata))}A",
                    array=np.asarray([encoded_metadata]),
                )
            ],
            name="METADATA",
        )
        metadata_hdu.header["HDUCLASS"] = "STINGRAY"
        metadata_hdu.header["HDUCLAS1"] = "METADATA"
        metadata_hdu.header["SCHEMA"] = "stingray-explorer.metadata.v1"
        hdus.append(metadata_hdu)
    return fits.HDUList(hdus)


def _json_export_payload(
    table: Table,
    *,
    object_type: str,
    object_name: str,
    warnings_out: list[str],
) -> dict[str, Any]:
    columns: dict[str, Any] = {}
    for name in table.colnames:
        masked_values = np.ma.asarray(table[name])
        values = np.asarray(masked_values.data)
        masked = np.ma.getmaskarray(masked_values)
        masked_count = int(np.count_nonzero(masked))
        if masked_count:
            warnings_out.append(
                f"columns.{name} contains {masked_count:,} masked value(s); they are "
                "represented as null."
            )
        if values.dtype.kind == "f":
            finite = np.isfinite(values)
            # A masked nullable value may use NaN only as its hidden storage.
            # Report non-finite values only when they are scientifically
            # present, not when the mask already declares them missing.
            nonfinite_count = int(np.count_nonzero(~finite & ~masked))
            if nonfinite_count:
                warnings_out.append(
                    f"columns.{name} contains {nonfinite_count:,} non-finite value(s); "
                    "they are represented as null."
                )
            if nonfinite_count or masked_count:
                # A table row may itself be a fixed-shape scientific array.
                # Apply nulls per scalar cell and then restore every dimension;
                # testing an entire row mask as a Boolean is ambiguous.
                columns[name] = (
                    np.asarray(
                        [
                            float(value) if is_finite and not is_masked else None
                            for value, is_finite, is_masked in zip(
                                values.flat, finite.flat, masked.flat, strict=True
                            )
                        ],
                        dtype=object,
                    )
                    .reshape(values.shape)
                    .tolist()
                )
                continue
        safe_values = json_safe(values, warnings_out, f"columns.{name}")
        if masked_count:
            safe_array = np.asarray(safe_values, dtype=object)
            safe_array[masked] = None
            safe_values = safe_array.tolist()
        columns[name] = safe_values
    return {
        "schema": "stingray-explorer.tabular.v1",
        "object_type": object_type,
        "object_name": object_name,
        "row_count": len(table),
        "columns": columns,
        "column_units": {
            name: (
                str(table[name].unit)
                if getattr(table[name], "unit", None) is not None
                else None
            )
            for name in table.colnames
        },
        "metadata": json_safe(dict(table.meta), warnings_out, "metadata"),
    }


def _optional_hdf5_runtime() -> tuple[Any | None, str | None]:
    """Load h5py lazily so the rest of General I/O remains independently usable."""
    try:
        module = importlib.import_module("h5py")
    except Exception:
        return None, HDF5_UNAVAILABLE_REASON
    if not callable(getattr(module, "File", None)):
        return None, HDF5_UNAVAILABLE_REASON
    return module, None


def _hdf5_capability() -> dict[str, Any]:
    module, reason = _optional_hdf5_runtime()
    available = module is not None
    return {
        "supported": available,
        "notes": (
            "Versioned Stingray Explorer HDF5 table with a complete semantic "
            "reopen comparison before publication."
            if available
            else "Optional HDF5 runtime dependency is unavailable."
        ),
        "reason": reason,
        "extensions": [HDF5_EXTENSION],
        "dependency": {
            "name": "h5py",
            "available": available,
            "version": str(getattr(module, "__version__", "unknown"))
            if available
            else None,
        },
    }


def _hdf5_object_name_reason(object_name: str) -> str | None:
    if "\0" in object_name:
        return "HDF5 export does not support NUL characters in object names"
    try:
        object_name.encode("utf-8")
    except UnicodeEncodeError:
        return "HDF5 export requires object names that are valid UTF-8 text"
    return None


def _hdf5_dtype_reason(dtype: np.dtype[Any], column_name: str) -> str | None:
    kind = dtype.kind
    if kind not in HDF5_SUPPORTED_COLUMN_KINDS:
        return (
            f"HDF5 export does not support column '{column_name}' with logical "
            f"dtype {dtype}; supported logical kinds are boolean, integer, "
            "floating point, and ASCII Unicode text"
        )
    if kind == "U":
        if dtype.itemsize <= 0 or dtype.itemsize % np.dtype("U1").itemsize != 0:
            return (
                f"HDF5 export cannot represent column '{column_name}' with "
                f"logical dtype {dtype}"
            )
        return None
    if dtype.itemsize not in HDF5_SUPPORTED_ITEM_SIZES[kind]:
        return (
            f"HDF5 export does not support column '{column_name}' with logical "
            f"dtype {dtype}; its {dtype.itemsize}-byte width is unsupported"
        )
    return None


def _hdf5_metadata_reason(
    value: Any,
    location: str,
    active: set[int] | None = None,
) -> str | None:
    """Return why metadata is outside the explicitly verified HDF5 subset."""
    if active is None:
        active = set()
    if value is None or type(value) in {str, bool, int, float}:
        return None
    if isinstance(value, Masked) or np.ma.isMaskedArray(value):
        return f"HDF5 export does not support masked metadata at '{location}'"
    if isinstance(value, np.generic):
        return _hdf5_dtype_reason(np.asarray(value).dtype, location)
    if isinstance(value, u.UnitBase):
        return _hdf5_unit_reason(value, location)
    if isinstance(value, u.Quantity):
        if type(value) is not u.Quantity:
            return (
                f"HDF5 export does not support Quantity subclass "
                f"'{type(value).__name__}' at '{location}'"
            )
        quantity_dtype = np.asarray(value.value).dtype
        reason = _hdf5_dtype_reason(quantity_dtype, location)
        if reason is not None:
            return reason
        if quantity_dtype.kind in {"b", "i", "u"}:
            return (
                f"HDF5 export does not support integer or boolean Quantity "
                f"metadata at '{location}' because Astropy reopens it as "
                "floating point"
            )
        return _hdf5_unit_reason(value.unit, location)
    if type(value) is np.ndarray:
        return _hdf5_dtype_reason(value.dtype, location)
    if isinstance(value, np.ndarray):
        return (
            f"HDF5 export does not support ndarray subclass "
            f"'{type(value).__name__}' at '{location}'"
        )
    if isinstance(value, (bytes, bytearray, memoryview)):
        return f"HDF5 export does not support binary metadata at '{location}'"

    identity = id(value)
    if identity in active:
        return f"HDF5 export metadata at '{location}' contains a cycle"
    active.add(identity)
    try:
        if type(value) is dict:
            for key, item in value.items():
                if not isinstance(key, str):
                    return f"HDF5 export metadata at '{location}' has a non-text key"
                reason = _hdf5_metadata_reason(item, f"{location}.{key}", active)
                if reason is not None:
                    return reason
            return None
        if isinstance(value, Mapping):
            return (
                f"HDF5 export does not support metadata mapping subclass "
                f"'{type(value).__name__}' at '{location}'"
            )
        if type(value) in {list, tuple}:
            for index, item in enumerate(value):
                reason = _hdf5_metadata_reason(item, f"{location}[{index}]", active)
                if reason is not None:
                    return reason
            return None
        if isinstance(value, (list, tuple)):
            return (
                f"HDF5 export does not support metadata sequence subclass "
                f"'{type(value).__name__}' at '{location}'"
            )
    finally:
        active.remove(identity)
    return (
        f"HDF5 export does not support metadata value '{location}' of type "
        f"{type(value).__name__}"
    )


def _hdf5_unit_reason(unit: u.UnitBase, location: str) -> str | None:
    """Reject units the standalone reader cannot reconstruct exactly."""
    try:
        encoded = unit.to_string()
        decoded = u.Unit(encoded, parse_strict="raise")
    except Exception:
        return (
            f"HDF5 export cannot reopen the unit '{unit}' at '{location}' "
            "without an external custom-unit definition"
        )
    if decoded != unit:
        return f"HDF5 export cannot round-trip the unit at '{location}' exactly"
    return None


def _canonicalize_hdf5_metadata(value: Any) -> Any:
    """Normalize supported scalar types to Astropy's stable YAML representation."""
    if isinstance(value, np.generic):
        kind = np.asarray(value).dtype.kind
        if kind == "b":
            return bool(value)
        if kind in {"i", "u"}:
            return int(value)
        if kind == "f":
            return float(value)
        if kind == "U":
            return str(value)
    if isinstance(value, u.Quantity):
        if value.isscalar:
            scalar = _canonicalize_hdf5_metadata(np.asarray(value.value)[()])
            return u.Quantity(scalar, value.unit, copy=True)
        return value.copy()
    if type(value) is np.ndarray:
        return value.copy()
    if type(value) is dict:
        return {key: _canonicalize_hdf5_metadata(item) for key, item in value.items()}
    if type(value) is list:
        return [_canonicalize_hdf5_metadata(item) for item in value]
    if type(value) is tuple:
        return tuple(_canonicalize_hdf5_metadata(item) for item in value)
    return value


def _is_masked_column(column: Any) -> bool:
    return isinstance(column, MaskedColumn) or np.ma.isMaskedArray(column)


def _encode_hdf5_fill_value(value: Any, dtype: np.dtype[Any]) -> dict[str, Any]:
    """Encode one dtype-coerced scalar without losing non-finite float values."""
    scalar = np.asarray(value, dtype=dtype).reshape(()).item()
    if dtype.kind == "b":
        return {"kind": "bool", "value": bool(scalar)}
    if dtype.kind in {"i", "u"}:
        return {"kind": "integer", "value": str(int(scalar))}
    if dtype.kind == "f":
        converted = float(scalar)
        if math.isnan(converted):
            encoded = "nan"
        elif math.isinf(converted):
            encoded = "+inf" if converted > 0 else "-inf"
        else:
            encoded = converted.hex()
        return {"kind": "float", "value": encoded}
    if dtype.kind == "U":
        return {"kind": "unicode", "value": str(scalar)}
    raise ValueError(f"Cannot encode an HDF5 fill value for logical dtype {dtype}")


def _logical_dtype_from_manifest(entry: Mapping[str, Any]) -> np.dtype[Any]:
    kind = entry.get("dtype_kind")
    itemsize = entry.get("dtype_itemsize")
    if (
        not isinstance(kind, str)
        or not isinstance(itemsize, int)
        or isinstance(itemsize, bool)
    ):
        raise ValueError("HDF5 column manifest contains an invalid logical dtype")
    if kind == "b" and itemsize == 1:
        return np.dtype("?")
    if kind in {"i", "u", "f"} and itemsize in HDF5_SUPPORTED_ITEM_SIZES[kind]:
        return np.dtype(f"{kind}{itemsize}").newbyteorder("=")
    if kind == "U" and itemsize > 0 and itemsize % np.dtype("U1").itemsize == 0:
        return np.dtype(f"U{itemsize // np.dtype('U1').itemsize}")
    raise ValueError("HDF5 column manifest declares an unsupported logical dtype")


def _decode_hdf5_fill_value(
    encoded: Any, dtype: np.dtype[Any]
) -> np.generic | str | bool:
    if not isinstance(encoded, Mapping):
        raise ValueError("HDF5 column manifest contains an invalid fill value")
    kind = encoded.get("kind")
    value = encoded.get("value")
    if kind == "bool" and isinstance(value, bool):
        decoded: Any = value
    elif kind == "integer" and isinstance(value, str):
        decoded = int(value)
    elif kind == "float" and isinstance(value, str):
        if value == "nan":
            decoded = float("nan")
        elif value == "+inf":
            decoded = float("inf")
        elif value == "-inf":
            decoded = float("-inf")
        else:
            decoded = float.fromhex(value)
    elif kind == "unicode" and isinstance(value, str):
        decoded = value
    else:
        raise ValueError("HDF5 column manifest contains an invalid fill value")
    return np.asarray(decoded, dtype=dtype).reshape(()).item()


def _replace_table_column(
    table: Table,
    name: str,
    data: np.ndarray,
    *,
    masked: bool,
    mask: np.ndarray | None = None,
    fill_value: Any = None,
) -> None:
    original = table[name]
    common = {
        "name": name,
        "unit": getattr(original, "unit", None),
        "format": getattr(original, "format", None),
        "description": getattr(original, "description", None),
        "meta": copy.deepcopy(getattr(original, "meta", {})),
        "copy": False,
    }
    if masked:
        replacement = MaskedColumn(
            data,
            mask=mask,
            fill_value=fill_value,
            **common,
        )
    else:
        replacement = Column(data, **common)
    table.replace_column(name, replacement)


def _prepare_hdf5_table(table: Table) -> tuple[Table, list[dict[str, Any]]]:
    """Canonicalize endian representation and create an ordered schema manifest."""
    if "__serialized_columns__" in table.meta:
        raise ValueError(
            "HDF5 export does not support the reserved top-level metadata key "
            "'__serialized_columns__'"
        )
    metadata_reason = _hdf5_metadata_reason(table.meta, "metadata")
    if metadata_reason is not None:
        raise ValueError(metadata_reason)
    table_fill_reasons = getattr(table, ANALYSIS_HDF5_FILL_REASON_ATTRIBUTE, {})
    if isinstance(table_fill_reasons, Mapping) and table_fill_reasons:
        first_name = next(iter(table_fill_reasons))
        raise ValueError(str(table_fill_reasons[first_name]))
    source_names = set(table.colnames)
    for name in table.colnames:
        if _is_masked_column(table[name]) and f"{name}.mask" in source_names:
            raise ValueError(
                f"HDF5 export cannot serialize masked column '{name}' because "
                f"column '{name}.mask' conflicts with its schema mask field"
            )
    for name in table.colnames:
        fill_reason = getattr(table[name], ANALYSIS_HDF5_FILL_REASON_ATTRIBUTE, None)
        if fill_reason is not None:
            raise ValueError(str(fill_reason))

    canonical = table.copy(copy_data=True)
    canonical.meta = _canonicalize_hdf5_metadata(canonical.meta)
    manifest: list[dict[str, Any]] = []
    for name in canonical.colnames:
        column = canonical[name]
        if not isinstance(column, Column):
            raise ValueError(
                f"HDF5 export does not support mixin column '{name}' of type "
                f"{type(column).__name__}"
            )
        if not isinstance(name, str) or not name:
            raise ValueError("HDF5 export requires non-empty text column names")
        if not name.isprintable():
            raise ValueError(
                f"HDF5 export does not support control characters in column "
                f"name {name!r}"
            )
        column_format = getattr(column, "format", None)
        if column_format is not None and not isinstance(column_format, str):
            raise ValueError(
                f"HDF5 export does not support callable or non-text format "
                f"metadata on column '{name}'"
            )
        description = getattr(column, "description", None)
        if description is not None and not isinstance(description, str):
            raise ValueError(
                f"HDF5 export does not support non-text description metadata "
                f"on column '{name}'"
            )
        values = np.ma.asarray(column)
        data = np.asarray(values.data)
        if data.ndim != 1:
            raise ValueError(f"HDF5 export requires one-dimensional column '{name}'")
        reason = _hdf5_dtype_reason(data.dtype, name)
        if reason is not None:
            raise ValueError(reason)
        if data.dtype.kind == "U" and any(
            not str(item).isascii() for item in data.flat
        ):
            raise ValueError(
                f"HDF5 export column '{name}' contains non-ASCII Unicode text; "
                "this schema only verifies fixed-width ASCII text losslessly"
            )

        dtype = data.dtype.newbyteorder("=")
        masked = _is_masked_column(column)
        mask = np.ma.getmaskarray(values) if masked else None
        fill_value = getattr(column, "fill_value", None) if masked else None
        if data.dtype.byteorder not in {"=", "|"}:
            data = data.astype(dtype, copy=True)
            _replace_table_column(
                canonical,
                name,
                data,
                masked=masked,
                mask=mask,
                fill_value=fill_value,
            )
            column = canonical[name]
            values = np.ma.asarray(column)
            data = np.asarray(values.data)

        column_meta_reason = _hdf5_metadata_reason(
            getattr(column, "meta", {}), f"columns.{name}.meta"
        )
        if column_meta_reason is not None:
            raise ValueError(column_meta_reason)
        column.meta = _canonicalize_hdf5_metadata(column.meta)
        column_unit = getattr(column, "unit", None)
        if column_unit is not None:
            unit_reason = _hdf5_unit_reason(column_unit, f"columns.{name}.unit")
            if unit_reason is not None:
                raise ValueError(unit_reason)
        entry: dict[str, Any] = {
            "name": name,
            "dtype_kind": data.dtype.kind,
            "dtype_itemsize": data.dtype.itemsize,
            "masked": masked,
            "unit": str(column_unit) if column_unit is not None else None,
        }
        if masked:
            entry["fill_value"] = _encode_hdf5_fill_value(column.fill_value, data.dtype)
            entry["mask_stored"] = bool(np.any(mask))
        manifest.append(entry)

    manifest_bytes = len(
        json.dumps(
            manifest,
            allow_nan=False,
            ensure_ascii=True,
            separators=(",", ":"),
        ).encode("utf-8")
    )
    if manifest_bytes > HDF5_MANIFEST_MAX_BYTES:
        raise ValueError("HDF5 column manifest exceeds the 2 MiB schema cap")
    try:
        with serialize_context_as("hdf5"):
            serialized_table = astropy_table_serialize.represent_mixins_as_columns(
                canonical
            )
        yaml_lines = astropy_table_meta.get_yaml_from_table(serialized_table)
    except Exception as exception:
        raise ValueError(
            "HDF5 export metadata cannot be represented by the installed "
            "Astropy runtime"
        ) from exception
    if not isinstance(yaml_lines, list) or any(
        not isinstance(line, str) for line in yaml_lines
    ):
        raise ValueError("HDF5 export metadata serialization is invalid")
    yaml_width = max(
        (len(line.encode("utf-8")) for line in yaml_lines),
        default=0,
    )
    yaml_bytes = len(yaml_lines) * yaml_width
    table_bytes = sum(
        int(np.asarray(serialized_table[name]).nbytes)
        for name in serialized_table.colnames
    )
    estimated_bytes = table_bytes + yaml_bytes + manifest_bytes
    if estimated_bytes > MAX_EXPORT_ESTIMATED_BYTES:
        raise ValueError(
            f"HDF5 serialized table is estimated at least "
            f"{estimated_bytes / 1024**2:.1f} MiB; the export size cap is "
            f"{MAX_EXPORT_ESTIMATED_BYTES / 1024**2:.1f} MiB"
        )
    return canonical, manifest


def _hdf5_object_support_reason(
    obj: Any,
    object_type: str,
    object_name: str | None = None,
    *,
    projection: Table | None = None,
) -> str | None:
    """Check one bounded object without mutating application state."""
    if object_name is not None:
        name_reason = _hdf5_object_name_reason(object_name)
        if name_reason is not None:
            return name_reason
    try:
        # A shallow object copy keeps array allocation bounded while isolating
        # Stingray's lazy GTI/property caches from the catalog operation.
        if projection is not None:
            # The catalogue has already validated this spectrum in this pass.
            table = projection
        elif object_type == "spectrum" and getattr(obj, "dyn_ps", None) is not None:
            table = _split_extended_precision(
                dynamical_spectrum_table(copy.copy(obj), schema_only=True)
            )
        else:
            table = _export_table_for_object(
                copy.copy(obj), object_type, preserve_timing_precision=True
            )
        _prepare_hdf5_table(table)
    except Exception as exception:
        return str(exception)
    return None


def _write_hdf5_table(
    stream: BinaryIO,
    h5py_module: Any,
    table: Table,
    manifest: list[dict[str, Any]],
    *,
    object_type: str,
    object_name: str,
) -> None:
    name_reason = _hdf5_object_name_reason(object_name)
    if name_reason is not None:
        raise ValueError(name_reason)
    manifest_json = json.dumps(
        manifest,
        allow_nan=False,
        ensure_ascii=True,
        separators=(",", ":"),
    )
    manifest_encoded = manifest_json.encode("utf-8")
    if len(manifest_encoded) > HDF5_MANIFEST_MAX_BYTES:
        raise ValueError("HDF5 column manifest exceeds the 2 MiB schema cap")
    with h5py_module.File(stream, "w") as handle:
        table.write(
            handle,
            format="hdf5",
            path=HDF5_TABLE_PATH,
            serialize_meta=True,
        )
        group = handle[HDF5_GROUP_PATH]
        group.attrs["schema"] = HDF5_SCHEMA
        group.attrs["table_path"] = HDF5_TABLE_PATH
        group.attrs["object_type"] = object_type
        group.attrs["object_name"] = object_name
        group.attrs["row_count"] = len(table)
        handle.create_dataset(
            HDF5_MANIFEST_PATH,
            shape=(),
            dtype=f"S{max(1, len(manifest_encoded))}",
            data=np.bytes_(manifest_encoded),
        )
        handle.flush()


def _text_hdf5_attribute(value: Any, name: str) -> str:
    if isinstance(value, bytes):
        try:
            value = value.decode("utf-8")
        except UnicodeDecodeError as exception:
            raise ValueError(f"HDF5 {name} attribute is not UTF-8") from exception
    if not isinstance(value, str):
        raise ValueError(f"HDF5 {name} attribute is invalid")
    return value


def _require_hdf5_hard_link(
    handle: Any,
    h5py_module: Any,
    path: str,
    label: str,
) -> None:
    link = handle.get(path, getlink=True)
    if not isinstance(link, h5py_module.HardLink):
        raise ValueError(f"HDF5 verification found a noncanonical {label} link")


def _require_self_contained_hdf5_dataset(dataset: Any, label: str) -> None:
    if bool(dataset.is_virtual) or bool(dataset.external):
        raise ValueError(
            f"HDF5 verification found a non-self-contained {label} dataset"
        )


def _validated_hdf5_manifest(
    manifest: Any,
) -> tuple[list[dict[str, Any]], list[tuple[str, np.dtype[Any]]]]:
    """Validate the bounded manifest before any table dataset is materialized."""
    if not isinstance(manifest, list):
        raise ValueError("HDF5 column manifest must be a list")
    if not manifest or len(manifest) > MAX_EXPORT_COLUMNS:
        raise ValueError(
            f"HDF5 column manifest must contain between 1 and "
            f"{MAX_EXPORT_COLUMNS:,} columns"
        )
    seen: set[str] = set()
    physical_fields: list[tuple[str, np.dtype[Any]]] = []
    for entry in manifest:
        if not isinstance(entry, dict):
            raise ValueError("HDF5 column manifest contains an invalid entry")
        masked = entry.get("masked")
        required_keys = {
            "name",
            "dtype_kind",
            "dtype_itemsize",
            "masked",
            "unit",
        }
        if masked is True:
            required_keys.update({"fill_value", "mask_stored"})
        if type(masked) is not bool or set(entry) != required_keys:
            raise ValueError("HDF5 column manifest contains an invalid entry")
        name = entry.get("name")
        if (
            not isinstance(name, str)
            or not name
            or not name.isprintable()
            or name in seen
        ):
            raise ValueError("HDF5 column manifest contains an invalid column name")
        seen.add(name)
        unit = entry.get("unit")
        if unit is not None and not isinstance(unit, str):
            raise ValueError("HDF5 column manifest contains an invalid unit")
        logical_dtype = _logical_dtype_from_manifest(entry)
        physical_fields.append((name, logical_dtype))
        if masked:
            # Validate the scalar now; the restored column uses the same decode.
            _decode_hdf5_fill_value(entry.get("fill_value"), logical_dtype)
            mask_stored = entry.get("mask_stored")
            if type(mask_stored) is not bool:
                raise ValueError("HDF5 column manifest contains an invalid entry")
            if mask_stored:
                physical_fields.append((f"{name}.mask", np.dtype("?")))
    return manifest, physical_fields


def _hdf5_dataset_logical_bytes(dataset: Any) -> int:
    return int(dataset.size) * int(dataset.dtype.itemsize)


def _validate_hdf5_table_storage(
    handle: Any,
    h5py_module: Any,
    *,
    row_count: int,
    manifest: list[dict[str, Any]],
    physical_fields: list[tuple[str, np.dtype[Any]]],
    manifest_bytes: int,
) -> None:
    """Bound and validate all datasets before Astropy allocates a Table."""
    _require_hdf5_hard_link(handle, h5py_module, HDF5_TABLE_PATH, "table dataset")
    table_dataset = handle[HDF5_TABLE_PATH]
    if not isinstance(table_dataset, h5py_module.Dataset):
        raise ValueError("HDF5 verification found an invalid table dataset")
    _require_self_contained_hdf5_dataset(table_dataset, "table")
    if len(table_dataset.shape) != 1 or int(table_dataset.shape[0]) != row_count:
        raise ValueError("HDF5 schema row count does not match the table dataset")
    if table_dataset.dtype.hasobject or table_dataset.dtype.metadata is not None:
        raise ValueError("HDF5 table dataset contains an unbounded variable dtype")
    actual_fields = table_dataset.dtype.names
    expected_names = tuple(name for name, _dtype in physical_fields)
    if actual_fields is None or tuple(actual_fields) != expected_names:
        raise ValueError("HDF5 table storage fields do not match the column manifest")
    expected_storage_fields: list[tuple[str, np.dtype[Any]]] = []
    for name, logical_dtype in physical_fields:
        field_dtype = table_dataset.dtype.fields[name][0]
        if field_dtype.hasobject or field_dtype.subdtype is not None:
            raise ValueError(
                f"HDF5 table storage field '{name}' has an unsupported dtype"
            )
        if logical_dtype.kind == "U":
            expected_kind = "S"
            expected_itemsize = logical_dtype.itemsize // np.dtype("U1").itemsize
            expected_storage_dtype = h5py_module.string_dtype(
                encoding="ascii",
                length=expected_itemsize,
            )
        else:
            expected_kind = logical_dtype.kind
            expected_itemsize = logical_dtype.itemsize
            expected_storage_dtype = logical_dtype.newbyteorder("=")
        expected_storage_fields.append((name, expected_storage_dtype))
        allowed_metadata = field_dtype.metadata is None or (
            expected_kind == "S" and field_dtype.metadata == {"h5py_encoding": "ascii"}
        )
        if (
            field_dtype.kind != expected_kind
            or field_dtype.itemsize != expected_itemsize
            or not allowed_metadata
        ):
            raise ValueError(
                f"HDF5 table storage field '{name}' does not match its logical dtype"
            )

    # High-level NumPy dtypes do not expose every HDF5 type property.  Compare
    # the complete low-level compound type against the exact packed type our
    # writer creates so padding, byte order, integer precision/offset/sign,
    # string padding/cset, and boolean enum semantics are all canonical.
    expected_storage_dtype = np.dtype(expected_storage_fields, align=False)
    actual_hdf_type = table_dataset.id.get_type()
    expected_hdf_type = h5py_module.h5t.py_create(
        expected_storage_dtype,
        logical=True,
    )
    try:
        if not actual_hdf_type.equal(expected_hdf_type):
            raise ValueError(
                "HDF5 table storage has a noncanonical compound layout or member type"
            )
    finally:
        expected_hdf_type.close()
        actual_hdf_type.close()

    cells = row_count * len(manifest)
    if cells > MAX_EXPORT_CELLS:
        raise ValueError(
            f"HDF5 table has {cells:,} cells; the export cell cap is "
            f"{MAX_EXPORT_CELLS:,}"
        )
    if HDF5_ASTROPY_METADATA_PATH not in handle:
        raise ValueError("HDF5 verification could not find Astropy table metadata")
    _require_hdf5_hard_link(
        handle,
        h5py_module,
        HDF5_ASTROPY_METADATA_PATH,
        "Astropy table metadata",
    )
    metadata_dataset = handle[HDF5_ASTROPY_METADATA_PATH]
    if not isinstance(metadata_dataset, h5py_module.Dataset):
        raise ValueError("HDF5 verification found invalid Astropy table metadata")
    _require_self_contained_hdf5_dataset(metadata_dataset, "Astropy table metadata")
    if (
        len(metadata_dataset.shape) != 1
        or int(metadata_dataset.size) <= 0
        or metadata_dataset.dtype.kind != "S"
        or metadata_dataset.dtype.itemsize <= 0
        or metadata_dataset.dtype.hasobject
    ):
        raise ValueError("HDF5 verification found invalid Astropy table metadata")
    metadata_bytes = _hdf5_dataset_logical_bytes(metadata_dataset)
    table_bytes = _hdf5_dataset_logical_bytes(table_dataset)
    estimated_bytes = manifest_bytes + metadata_bytes + table_bytes
    if estimated_bytes > MAX_EXPORT_ESTIMATED_BYTES:
        raise ValueError(
            f"HDF5 artifact is estimated at least "
            f"{estimated_bytes / 1024**2:.1f} MiB; the export size cap is "
            f"{MAX_EXPORT_ESTIMATED_BYTES / 1024**2:.1f} MiB"
        )


def _restore_hdf5_columns(table: Table, manifest: list[dict[str, Any]]) -> Table:
    if len(manifest) != len(table.colnames):
        raise ValueError("HDF5 column manifest length does not match the table")
    for index, entry in enumerate(manifest):
        if not isinstance(entry, dict):
            raise ValueError("HDF5 column manifest contains an invalid entry")
        name = entry.get("name")
        if not isinstance(name, str) or table.colnames[index] != name:
            raise ValueError("HDF5 column manifest order does not match the table")
        logical_dtype = _logical_dtype_from_manifest(entry)
        column = table[name]
        values = np.ma.asarray(column)
        data = np.asarray(values.data)
        masked = entry.get("masked")
        if not isinstance(masked, bool):
            raise ValueError("HDF5 column manifest has an invalid mask declaration")
        actual_masked = _is_masked_column(column)
        if actual_masked != masked:
            raise ValueError(f"HDF5 column '{name}' mask capability changed")
        declared_unit = entry.get("unit")
        actual_unit = (
            str(column.unit) if getattr(column, "unit", None) is not None else None
        )
        if declared_unit == "" and actual_unit is None:
            # Astropy omits an explicit unscaled dimensionless unit from its
            # HDF5 YAML. The verified manifest distinguishes it from an absent
            # unit, just as it restores masked columns and logical dtypes.
            column.unit = u.dimensionless_unscaled
            actual_unit = ""
        if actual_unit != declared_unit:
            raise ValueError(f"HDF5 column '{name}' unit manifest changed")

        if logical_dtype.kind == "U":
            character_count = logical_dtype.itemsize // np.dtype("U1").itemsize
            if data.dtype.kind == "S" and data.dtype.itemsize == character_count:
                try:
                    restored_data = data.astype(logical_dtype)
                except UnicodeDecodeError as exception:
                    raise ValueError(
                        f"HDF5 column '{name}' is not valid ASCII text"
                    ) from exception
            elif data.dtype == logical_dtype:
                restored_data = data
            else:
                raise ValueError(f"HDF5 column '{name}' logical dtype changed")
        else:
            if (
                data.dtype.kind != logical_dtype.kind
                or data.dtype.itemsize != logical_dtype.itemsize
            ):
                raise ValueError(f"HDF5 column '{name}' logical dtype changed")
            restored_data = (
                data.astype(logical_dtype, copy=True)
                if data.dtype.byteorder not in {"=", "|"}
                else data
            )

        fill_value = None
        if masked:
            fill_value = _decode_hdf5_fill_value(entry.get("fill_value"), logical_dtype)
        if restored_data is not data or masked:
            _replace_table_column(
                table,
                name,
                restored_data,
                masked=masked,
                mask=np.ma.getmaskarray(values) if masked else None,
                fill_value=fill_value,
            )
    return table


def _read_hdf5_table(
    stream: BinaryIO,
    h5py_module: Any,
    *,
    object_type: str,
    object_name: str | None,
) -> tuple[Table, list[dict[str, Any]]]:
    # Export verification owns its reader. Import already has a pinned file
    # open and may assign a different local name to the original object.
    reader = nullcontext(stream) if isinstance(stream, h5py_module.File) else h5py_module.File(stream, "r")
    with reader as handle:
        if HDF5_GROUP_PATH not in handle:
            raise ValueError("HDF5 verification could not find the schema group")
        _require_hdf5_hard_link(handle, h5py_module, HDF5_GROUP_PATH, "schema group")
        group = handle[HDF5_GROUP_PATH]
        if not isinstance(group, h5py_module.Group):
            raise ValueError("HDF5 verification found an invalid schema group")
        schema = _text_hdf5_attribute(group.attrs.get("schema"), "schema")
        if schema != HDF5_SCHEMA:
            raise ValueError("HDF5 verification found an unexpected schema marker")
        table_path = _text_hdf5_attribute(group.attrs.get("table_path"), "table path")
        if table_path != HDF5_TABLE_PATH or HDF5_TABLE_PATH not in handle:
            raise ValueError("HDF5 verification found an unexpected table path")
        stored_type = _text_hdf5_attribute(
            group.attrs.get("object_type"), "object type"
        )
        stored_name = _text_hdf5_attribute(
            group.attrs.get("object_name"), "object name"
        )
        if stored_type != object_type or (object_name is not None and stored_name != object_name):
            raise ValueError("HDF5 verification found unexpected object identity")
        row_count = group.attrs.get("row_count")
        if not isinstance(row_count, (int, np.integer)) or isinstance(
            row_count, (bool, np.bool_)
        ):
            raise ValueError("HDF5 verification found an invalid row count")
        row_count = int(row_count)
        if row_count < 0 or row_count > MAX_EXPORT_ROWS:
            raise ValueError(
                f"HDF5 table row count exceeds the export cap of {MAX_EXPORT_ROWS:,}"
            )
        if HDF5_MANIFEST_PATH not in handle:
            raise ValueError("HDF5 verification could not find the column manifest")
        _require_hdf5_hard_link(
            handle, h5py_module, HDF5_MANIFEST_PATH, "column manifest"
        )
        manifest_dataset = handle[HDF5_MANIFEST_PATH]
        if not isinstance(manifest_dataset, h5py_module.Dataset):
            raise ValueError("HDF5 verification found an invalid column manifest")
        if (
            manifest_dataset.shape != ()
            or manifest_dataset.dtype.kind != "S"
            or manifest_dataset.dtype.itemsize <= 0
            or manifest_dataset.dtype.itemsize > HDF5_MANIFEST_MAX_BYTES
            or manifest_dataset.dtype.hasobject
        ):
            raise ValueError(
                "HDF5 column manifest storage exceeds or violates the 2 MiB schema cap"
            )
        _require_self_contained_hdf5_dataset(manifest_dataset, "column manifest")
        manifest_bytes = int(manifest_dataset.dtype.itemsize)
        manifest_text = _text_hdf5_attribute(manifest_dataset[()], "column manifest")
        if len(manifest_text.encode("utf-8")) > HDF5_MANIFEST_MAX_BYTES:
            raise ValueError("HDF5 column manifest exceeds the 2 MiB schema cap")
        try:
            manifest = json.loads(manifest_text)
        except json.JSONDecodeError as exception:
            raise ValueError("HDF5 column manifest is invalid JSON") from exception
        manifest, physical_fields = _validated_hdf5_manifest(manifest)
        _validate_hdf5_table_storage(
            handle,
            h5py_module,
            row_count=row_count,
            manifest=manifest,
            physical_fields=physical_fields,
            manifest_bytes=manifest_bytes,
        )
        reopened = Table.read(
            handle,
            format="hdf5",
            path=HDF5_TABLE_PATH,
        )
        if len(reopened) != row_count:
            raise ValueError("HDF5 schema row count does not match the table")
    return _restore_hdf5_columns(reopened, manifest), manifest


def _semantic_array_equal(expected: np.ndarray, actual: np.ndarray) -> bool:
    if expected.shape != actual.shape:
        return False
    if expected.dtype.kind == "f" and actual.dtype.kind == "f":
        return bool(np.array_equal(expected, actual, equal_nan=True))
    return bool(np.array_equal(expected, actual))


def _assert_hdf5_semantic_equal(expected: Any, actual: Any, location: str) -> None:
    if isinstance(expected, u.Quantity):
        if not isinstance(actual, u.Quantity) or expected.unit != actual.unit:
            raise ValueError(f"HDF5 verification changed {location} units")
        _assert_hdf5_semantic_equal(expected.value, actual.value, location)
        return
    if isinstance(expected, u.UnitBase):
        if not isinstance(actual, u.UnitBase) or expected != actual:
            raise ValueError(f"HDF5 verification changed {location}")
        return
    if isinstance(expected, np.ndarray):
        if not isinstance(actual, np.ndarray):
            raise ValueError(f"HDF5 verification changed {location} type")
        if (
            expected.dtype.kind != actual.dtype.kind
            or expected.dtype.itemsize != actual.dtype.itemsize
        ):
            raise ValueError(f"HDF5 verification changed {location} dtype")
        if not _semantic_array_equal(expected, actual):
            raise ValueError(f"HDF5 verification changed {location} values")
        return
    if isinstance(expected, Mapping):
        if not isinstance(actual, Mapping) or set(expected) != set(actual):
            raise ValueError(f"HDF5 verification changed {location} keys")
        for key in expected:
            _assert_hdf5_semantic_equal(expected[key], actual[key], f"{location}.{key}")
        return
    if isinstance(expected, (list, tuple)):
        if not isinstance(actual, type(expected)) or len(expected) != len(actual):
            raise ValueError(f"HDF5 verification changed {location} sequence")
        for index, (expected_item, actual_item) in enumerate(
            zip(expected, actual, strict=True)
        ):
            _assert_hdf5_semantic_equal(
                expected_item, actual_item, f"{location}[{index}]"
            )
        return
    if isinstance(expected, np.generic):
        if isinstance(expected, np.floating):
            expected = float(expected)
        else:
            expected = expected.item()
    if isinstance(actual, np.generic):
        if isinstance(actual, np.floating):
            actual = float(actual)
        else:
            actual = actual.item()
    if isinstance(expected, bool) or isinstance(actual, bool):
        if type(expected) is not type(actual) or expected != actual:
            raise ValueError(f"HDF5 verification changed {location}")
        return
    if isinstance(expected, float) and isinstance(actual, (int, float)):
        if math.isnan(expected) and isinstance(actual, float) and math.isnan(actual):
            return
        if expected == actual:
            return
        raise ValueError(f"HDF5 verification changed {location}")
    if expected != actual:
        raise ValueError(f"HDF5 verification changed {location}")


def _verify_hdf5_table(expected: Table, actual: Table) -> list[str]:
    if len(expected) != len(actual):
        raise ValueError("HDF5 semantic verification changed the row count")
    if expected.colnames != actual.colnames:
        raise ValueError("HDF5 semantic verification changed the column order")
    for name in expected.colnames:
        expected_column = expected[name]
        actual_column = actual[name]
        expected_values = np.ma.asarray(expected_column)
        actual_values = np.ma.asarray(actual_column)
        expected_data = np.asarray(expected_values.data)
        actual_data = np.asarray(actual_values.data)
        if (
            expected_data.dtype.kind != actual_data.dtype.kind
            or expected_data.dtype.itemsize != actual_data.dtype.itemsize
        ):
            raise ValueError(
                f"HDF5 semantic verification changed column '{name}' logical dtype"
            )
        if _is_masked_column(expected_column) != _is_masked_column(actual_column):
            raise ValueError(
                f"HDF5 semantic verification changed column '{name}' mask capability"
            )
        expected_mask = np.ma.getmaskarray(expected_values)
        actual_mask = np.ma.getmaskarray(actual_values)
        if not np.array_equal(expected_mask, actual_mask):
            raise ValueError(
                f"HDF5 semantic verification changed column '{name}' masks"
            )
        # Masked payload bytes are deliberately non-scientific and serializers
        # may normalize them.  The mask and fill semantics are checked
        # separately; compare values only where the column says they exist.
        if not _semantic_array_equal(
            expected_data[~expected_mask], actual_data[~actual_mask]
        ):
            raise ValueError(
                f"HDF5 semantic verification changed column '{name}' values"
            )
        expected_unit = getattr(expected_column, "unit", None)
        actual_unit = getattr(actual_column, "unit", None)
        if expected_unit != actual_unit:
            raise ValueError(
                f"HDF5 semantic verification changed column '{name}' units"
            )
        for attribute in ("description", "format", "meta"):
            _assert_hdf5_semantic_equal(
                getattr(expected_column, attribute, None),
                getattr(actual_column, attribute, None),
                f"column '{name}' {attribute}",
            )
        if _is_masked_column(expected_column):
            _assert_hdf5_semantic_equal(
                np.asarray(expected_column.fill_value, dtype=expected_data.dtype),
                np.asarray(actual_column.fill_value, dtype=actual_data.dtype),
                f"column '{name}' fill value",
            )
    _assert_hdf5_semantic_equal(
        dict(expected.meta), dict(actual.meta), "table metadata"
    )
    return list(HDF5_VERIFICATION_CHECKS)


def _spectrum_numeric_equal(expected: np.ndarray, actual: np.ndarray) -> bool:
    """Avoid NumPy's lossy promotion when comparing mixed numeric kinds."""
    if expected.shape != actual.shape:
        return False
    if expected.dtype.kind == actual.dtype.kind:
        return bool(np.array_equal(expected, actual))
    # int64/float64 and signed/unsigned comparisons can promote both arrays to
    # float64, declaring different integers above 2**53 equal. Python's scalar
    # integer/float equality retains the integer's exact value.
    return all(
        left.item() == right.item()
        for left, right in zip(expected.flat, actual.flat, strict=True)
    )


def _verify_spectrum_table(
    expected: Table, actual: Table, export_format: str
) -> list[str]:
    """Verify a reopened scientific projection, allowing format dtype conventions.

    FITS uses big-endian arrays and ASCII may infer integral numeric columns.
    Compare scientific values and unavailable-value masks, rather than those
    physical encodings. All metadata-capable formats must preserve the frozen
    identity and original inputs exactly; CSV explicitly preserves values only.
    """
    if len(expected) != len(actual) or expected.colnames != actual.colnames:
        raise ValueError(
            "Spectrum semantic verification changed rows or ordered columns"
        )
    for name in expected.colnames:
        expected_values = np.ma.asarray(expected[name])
        actual_values = np.ma.asarray(actual[name])
        expected_data = np.asarray(expected_values.data)
        actual_data = np.asarray(actual_values.data)
        assessment_success_flag = (
            name == "success"
            and expected.meta.get("psd_assessment", {}).get("schema")
            == "stingray-explorer.psd-assessment.v1"
            and expected_data.dtype.kind == "b"
            and actual_data.dtype.kind == "b"
        )
        simulator_flag = (
            (
                expected.meta.get("simulated_observation", {}).get("schema")
                == "stingray-explorer.simulated-observation.v1"
                and name == "observed_mask"
            )
            or (
                expected.meta.get("qpo_recovery", {}).get("schema")
                == "stingray-explorer.qpo-recovery.v1"
                and name
                in {
                    "generation_success",
                    "psd_success",
                    "success",
                    "detected",
                    "decision_valid",
                    "localized",
                }
            )
        ) and expected_data.dtype.kind == actual_data.dtype.kind == "b"
        if (
            not assessment_success_flag
            and not simulator_flag
            and (
                expected_data.dtype.kind not in "fiu"
                or actual_data.dtype.kind not in "fiu"
            )
        ):
            raise ValueError(
                f"Spectrum column '{name}' was not reopened as numeric data"
            )
        expected_mask = np.ma.getmaskarray(expected_values) | ~np.isfinite(
            expected_data
        )
        actual_mask = np.ma.getmaskarray(actual_values) | ~np.isfinite(actual_data)
        if not np.array_equal(expected_mask, actual_mask):
            raise ValueError(
                f"Spectrum semantic verification changed column '{name}' null values"
            )
        if not _spectrum_numeric_equal(
            expected_data[~expected_mask], actual_data[~actual_mask]
        ):
            raise ValueError(
                f"Spectrum semantic verification changed column '{name}' values"
            )
        if export_format != "csv":
            expected_unit = (
                getattr(expected[name], "unit", None) or u.dimensionless_unscaled
            )
            actual_unit = (
                getattr(actual[name], "unit", None) or u.dimensionless_unscaled
            )
            if expected_unit != actual_unit:
                raise ValueError(
                    f"Spectrum semantic verification changed column '{name}' units"
                )
    checks = [
        "ordered_columns",
        "numeric_values",
        "nullable_values",
        "complex_components",
    ]
    if export_format != "csv":
        expected_meta = json_safe(dict(expected.meta), [], "metadata")
        actual_meta = json_safe(dict(actual.meta), [], "metadata")
        if expected_meta != actual_meta:
            raise ValueError(
                "Spectrum semantic verification changed frozen result identity or metadata"
            )
        checks.extend(["column_units", "result_identity_and_original_inputs"])
    return checks


def _verify_json_export(table, payload, reopened_json, semantic_projection):
    """Check both the written envelope and its fidelity to the source table."""
    spectrum_checks = None
    if reopened_json.get("schema") != "stingray-explorer.tabular.v1":
        raise ValueError("JSON verification found an unexpected schema")
    reopened_rows = int(reopened_json.get("row_count", -1))
    if reopened_json != payload or list(
        reopened_json.get("columns", {})
    ) != list(payload["columns"]):
        raise ValueError(
            "JSON semantic verification changed values, units, metadata or column order"
        )
    if semantic_projection:
        # Comparing JSON only to its encoded payload cannot
        # detect loss in that encoding (e.g. float128 ->
        # float64). Reconstruct numeric columns and compare
        # them to the original scientific table as well.
        reopened = Table()
        for name, values in reopened_json["columns"].items():
            cells = np.asarray(values, dtype=object)
            missing = np.asarray(
                [value is None for value in cells.flat]
            ).reshape(cells.shape)
            if not np.any(missing):
                # A full recovery row has fixed-shape numeric
                # trajectories. A one-dimensional row mask
                # cannot be attached to that two-dimensional
                # array; retain its actual cell dimensions.
                reopened[name] = Column(
                    np.asarray(values),
                    unit=reopened_json["column_units"].get(name),
                )
            else:
                reopened[name] = MaskedColumn(
                    np.asarray(
                        [
                            0 if absent else value
                            for value, absent in zip(
                                cells.flat, missing.flat, strict=True
                            )
                        ]
                    ).reshape(cells.shape),
                    mask=missing,
                    unit=reopened_json["column_units"].get(name),
                )
        reopened.meta = reopened_json["metadata"]
        spectrum_checks = _verify_spectrum_table(table, reopened, "json")
    return reopened_rows, spectrum_checks


class IOUtilityService(BaseService):
    """General I/O Utilities service with exact native-file grant checks."""

    def __init__(
        self, state_manager, performance_monitor=None, *,
        dynamical_budget: DynamicalExportBudget | None = None,
    ):
        super().__init__(state_manager, performance_monitor)
        self._dynamical_budget = dynamical_budget

    def _export_rows(self, obj: Any, object_type: str) -> int:
        return _object_row_count(obj, object_type, dynamical_budget=self._dynamical_budget)

    def inspect_file(self, file_path: str, file_grant: str) -> dict[str, Any]:
        from .data_service import _decoded_event_stream, _fits_compression, _spooled_copy

        try:
            with open_verified_read_grant(file_path, file_grant) as granted:
                path = granted.path
                size = validate_file_size(
                    granted.stream, MAX_FITS_INSPECT_BYTES, "Selected file"
                )
                suffix = path.suffix.lower()
                transport_suffixes = {".gz", ".bz2", ".xz", ".z"}
                fits_suffix = (
                    path.with_suffix("").suffix.lower() if suffix in transport_suffixes else suffix
                )
                if suffix in transport_suffixes and fits_suffix in FITS_EXTENSIONS:
                    suffix = fits_suffix + suffix
                granted.stream.seek(0)
                stream = granted.stream
                magic = stream.read(30)
                looks_like_fits = magic.startswith(b"SIMPLE  =")
                compressed = _fits_compression(stream) not in {None, "zip"}

                base_data: dict[str, Any] = {
                    "path": str(path),
                    "filename": path.name,
                    "extension": suffix or None,
                    "size_bytes": size,
                    "supported": False,
                    "detected_type": "unknown",
                    "hdus": [],
                    "warnings": [],
                }
                if fits_suffix not in FITS_EXTENSIONS and not looks_like_fits:
                    base_data["warnings"] = [
                        "This inspector currently supports FITS-family files only; use Data "
                        "Ingestion for loading other tabular files."
                    ]
                    base_data["provenance"] = operation_provenance(
                        "inspect_file",
                        input_source={"kind": "native_file", "path": str(path)},
                        parameters={"header_only": True},
                    )
                    return self.create_result(
                        success=True,
                        data=base_data,
                        message=f"'{path.name}' is not a supported inspection format",
                        warnings=base_data["warnings"],
                    )

                if compressed:
                    # Reuse ingestion's pinned, size-checked compressed snapshot
                    # and bounded decoder. Passing the original archive straight
                    # to Astropy could otherwise decompress it without a cap.
                    with (
                        _spooled_copy(granted, max_bytes=MAX_FITS_INSPECT_BYTES) as retained,
                        _decoded_event_stream(retained, fmt="fits") as decoded,
                    ):
                        hdus, warning_messages, detected_type = _inspect_fits(decoded)
                    warning_messages.append(
                        "The compressed FITS archive was decoded within the scientific input "
                        "size cap before inspecting its headers."
                    )
                else:
                    hdus, warning_messages, detected_type = _inspect_fits(granted.stream)
                base_data.update(
                    {
                        "supported": True,
                        "detected_type": detected_type,
                        "hdus": hdus,
                        "warnings": warning_messages,
                        "provenance": operation_provenance(
                            "inspect_file",
                            input_source={"kind": "native_file", "path": str(path)},
                            parameters={
                                "header_only": True,
                                "lazy_data": True,
                                **({"compressed_input": True} if compressed else {}),
                            },
                        ),
                    }
                )
                return self.create_result(
                    success=True,
                    data=base_data,
                    message=f"Inspected {len(hdus)} FITS HDU(s) in '{path.name}'",
                    warnings=warning_messages,
                )
        except Exception as exception:
            return self.handle_error(
                exception, "Inspecting selected file", file=file_path
            )

    def inspect_rmf(
        self, rmf_path: str, rmf_grant: str, *,
        channel: int | None = None, energy_kev: float | None = None,
    ) -> dict[str, Any]:
        try:
            with open_verified_read_grant(rmf_path, rmf_grant) as granted:
                path = granted.path
                file_size = granted.size_bytes
                with _pinned_rmf_stream(granted) as stream:
                    channels, e_min, e_max, unit, identity, warning_messages = _load_valid_rmf(
                        stream, require_energy_unit=False
                    )
            midpoints = _energy_midpoints(e_min, e_max)
            order = np.argsort(channels)
            sorted_channels = channels[order]
            gaps = np.diff(sorted_channels) != 1
            if np.any(gaps):
                warning_messages.append(
                    "RMF channels are not contiguous; conversion remains available only for "
                    "exact listed channel values."
                )
            lookup = {}
            matches = len(channels)
            indices = range(min(matches, MAX_EVENT_PREVIEW_ROWS))
            if channel is not None or energy_kev is not None:
                if channel is not None:
                    if energy_kev is not None:
                        raise ValueError("Choose either a PI channel or an energy")
                    value = int(_validate_pi_values([channel], maximum=1)[0])
                    lookup["channel"] = value
                    found = np.flatnonzero(channels == value)
                else:
                    if unit is None:
                        raise ValueError("Energy lookup requires declared energy units for both bounds")
                    if isinstance(energy_kev, bool) or not math.isfinite(energy_kev) or energy_kev < 0:
                        raise ValueError("Supply a finite, nonnegative energy in keV")
                    lookup["energy_kev"] = energy_kev
                    found = np.flatnonzero((e_min <= energy_kev) & (energy_kev < e_max))
                matches = len(found)
                indices = found[:MAX_EVENT_PREVIEW_ROWS]
            preview_count = len(indices)
            rows = [
                {
                    "channel": int(channels[index]),
                    "energy_min": float(e_min[index]),
                    "energy_max": float(e_max[index]),
                    "energy_midpoint": float(midpoints[index]),
                }
                for index in indices
            ]
            data = {
                "path": str(path),
                "filename": path.name,
                "size_bytes": file_size,
                "ebounds_sha256": _ebounds_digest(channels, e_min, e_max) if unit else None,
                "response_identity": identity,
                "channel_count": len(channels),
                "channel_min": int(np.min(channels)),
                "channel_max": int(np.max(channels)),
                "energy_min": float(np.min(e_min)),
                "energy_max": float(np.max(e_max)),
                "energy_unit": unit,
                "conversion_supported": unit is not None,
                "contiguous_channels": not bool(np.any(gaps)),
                "preview_rows": rows,
                "preview_truncated": preview_count < matches,
                "match_count": matches,
                "lookup": lookup,
                "warnings": warning_messages,
                "provenance": operation_provenance(
                    "inspect_rmf",
                    input_source={"kind": "native_rmf", "path": str(path)},
                    parameters={"ebounds_only": True, "response_identity": identity, **lookup},
                    calibrated=unit is not None,
                ),
            }
            return self.create_result(
                success=True,
                data=data,
                message=f"Inspected {len(channels):,} RMF channel(s)",
                warnings=warning_messages,
            )
        except Exception as exception:
            return self.handle_error(exception, "Inspecting RMF", file=rmf_path)

    def convert_pi_values(
        self,
        pi_values: Any,
        rmf_path: str,
        rmf_grant: str,
    ) -> dict[str, Any]:
        try:
            with open_verified_read_grant(rmf_path, rmf_grant) as granted:
                path = granted.path
                pis, energies, unit, warning_messages, digest, identity = _calibrate_pi(
                    pi_values, granted, maximum=MAX_ARRAY_INPUT
                )
            rows = [
                {"index": index, "pi": int(pi), "energy": float(energy)}
                for index, (pi, energy) in enumerate(zip(pis, energies, strict=True))
            ]
            data = {
                "rows": rows,
                "count": len(rows),
                "energy_unit": unit,
                "plot": bounded_plot_preview(pis, energies),
                "warnings": warning_messages,
                "provenance": operation_provenance(
                    "rmf_pi_to_energy",
                    input_source={"kind": "pasted_pi", "count": len(pis)},
                    parameters={"rmf_path": str(path), "ebounds_sha256": digest, "response_identity": identity},
                    calibrated=True,
                    energy_unit=unit,
                ),
            }
            return self.create_result(
                success=True,
                data=data,
                message=f"Converted {len(pis):,} PI value(s) to calibrated energy",
                warnings=warning_messages,
            )
        except Exception as exception:
            return self.handle_error(
                exception, "Converting PI values with RMF", file=rmf_path
            )

    def convert_event_list(
        self,
        event_list_name: str,
        rmf_path: str,
        rmf_grant: str,
        save_as: str | None = None,
        expected_dataset_id: str | None = None,
    ) -> dict[str, Any]:
        try:
            with open_verified_read_grant(rmf_path, rmf_grant) as granted:
                path = granted.path
                if save_as is not None:
                    name_error = validate_derived_name(save_as)
                    if name_error:
                        raise ValueError(name_error)
                parent_id = self.state.get_event_identity(event_list_name)
                if parent_id is None:
                    raise ValueError(f"EventList '{event_list_name}' not found")
                if expected_dataset_id is not None and expected_dataset_id != parent_id:
                    raise ValueError("The original event list was replaced. Select it again.")
                source = self.state.copy_event_data(
                    event_list_name,
                    expected_dataset_id=parent_id,
                    max_events=MAX_EXPORT_ROWS,
                    max_columns=MAX_EXPORT_COLUMNS,
                    max_cells=MAX_EXPORT_CELLS,
                    max_bytes=MAX_EXPORT_ESTIMATED_BYTES,
                )
                if source is None:
                    raise ValueError(f"EventList '{event_list_name}' not found")
                source_pi = getattr(source, "pi", None)
                if source_pi is None:
                    raise ValueError(
                        f"EventList '{event_list_name}' has no PI channel data"
                    )
                if getattr(source, "time", None) is None or len(source.time) != len(
                    source_pi
                ):
                    raise ValueError(
                        "EventList PI and time arrays must have the same length"
                    )

                pis, energies, unit, warning_messages, digest, identity = _calibrate_pi(
                    source_pi, granted, maximum=MAX_EXPORT_ROWS, events=source
                )
            # ``source`` is already a StateManager deep copy.  Only this
            # detached object receives energy/provenance attributes.
            # The deep copy already contains the source PI array byte-for-byte;
            # keep it untouched (including dtype) and add only calibrated energy.
            source.energy = np.array(energies, copy=True)
            provenance = operation_provenance(
                "rmf_event_list_pi_to_energy",
                input_source={
                    "kind": "loaded_event_list", "name": event_list_name, "dataset_id": parent_id
                },
                parameters={
                    "rmf_path": str(path), "save_as": save_as, "ebounds_sha256": digest,
                    "response_identity": identity,
                },
                calibrated=True,
                energy_unit=unit,
            )
            source.energy_origin = "rmf"
            source.rmf_conversion_provenance = provenance
            source.event_lineage = make_lineage(
                "rmf_pi_to_energy",
                [
                    parent_record(
                        event_list_name,
                        source,
                        parent_id,
                    )
                ],
                {"energy_unit": unit, "ebounds_sha256": digest},
            )

            saved = save_as is not None

            preview_count = min(len(pis), MAX_EVENT_PREVIEW_ROWS)
            preview_rows = [
                {
                    "index": index,
                    "pi": int(pis[index]),
                    "energy": float(energies[index]),
                }
                for index in range(preview_count)
            ]
            data = {
                "source_name": event_list_name,
                "source_dataset_id": parent_id,
                "saved": saved,
                "saved_name": save_as if saved else None,
                "event_count": len(pis),
                "energy_unit": unit,
                "preview_rows": preview_rows,
                "preview_truncated": preview_count < len(pis),
                "plot": bounded_plot_preview(pis, energies),
                "pi_preserved": True,
                "warnings": warning_messages,
                "provenance": provenance,
            }
            action = f"saved as '{save_as}'" if saved else "previewed without saving"
            with self.state.guard_event_source(event_list_name, parent_id):
                if save_as is not None:
                    if not self.state.add_event_data_if_absent(save_as, source):
                        raise ValueError(f"EventList name '{save_as}' already exists")
                    data["saved_dataset_id"] = self.state.get_event_identity(save_as)
            return self.create_result(
                success=True,
                data=data,
                message=f"Calibrated {len(pis):,} EventList PI value(s); {action}",
                warnings=warning_messages,
            )
        except IncompatibleResponse as exception:
            return self.create_result(success=False, data=None, message=str(exception))
        except Exception as exception:
            return self.handle_error(
                exception,
                "Converting EventList PI with RMF",
                event_list=event_list_name,
                file=rmf_path,
            )

    @staticmethod
    def _format_capabilities(
        object_type: str,
        hdf5_capability: dict[str, Any] | None = None,
    ) -> dict[str, dict[str, Any]]:
        common = {
            "csv": {
                "supported": True,
                "notes": (
                    "Tabular values only; column units, metadata, and GTIs are not "
                    "preserved."
                ),
            },
            "ecsv": {
                "supported": True,
                "notes": "Astropy ECSV table with serializable metadata.",
            },
            "json": {
                "supported": True,
                "notes": "Strict JSON tabular envelope; non-finite values become null with warnings.",
            },
            "fits": {
                "supported": True,
                "notes": "Generic FITS binary table, not an OGIP/HEASoft event product.",
            },
            "hdf5": copy.deepcopy(hdf5_capability or _hdf5_capability()),
            "presto": {
                "supported": object_type == "lightcurve",
                "notes": (
                    "ZIP with little-endian float32 counts and observation fields. "
                    "Requires 2 to 131,072 contiguous, fully exposed Poisson bins, even length, "
                    "exact count conversion and source JSON up to 8 MiB. No clock correction is applied. "
                    "External PRESTO loading awaits validation."
                ),
            },
            "xspec": {
                "supported": object_type in {"spectrum", "analysis_result"},
                "notes": (
                    "ZIP with OGIP PHA, unity response and original JSON for 1 to 32,768 "
                    "contiguous bins. Frequency in Hz uses a surrogate keV axis. "
                    "Exclude QUALITY=1 channels. XSPEC loading still needs validation."
                ),
            },
            "qdp": {
                "supported": object_type in {"spectrum", "analysis_result"},
                "notes": (
                    "One-dimensional power, cross or energy spectra up to 32,768 bins. "
                    "Symmetric X errors are bin half widths. NO marks missing values. "
                    "Comments preserve units, auxiliary columns and provenance."
                ),
            },
        }
        if object_type in {"event_list", "lightcurve"}:
            common["fits"]["notes"] += (
                " A separate GTI extension is included when available."
            )
        if object_type == "spectrum":
            for format_name in ("ecsv", "json", "fits"):
                common[format_name]["notes"] += (
                    " Spectrum columns preserve real/imaginary cross power and "
                    "frozen result identity with original inputs; reopened values, "
                    "units, and metadata are verified before publication. "
                    "Dynamical grids retain every original frequency-time cell "
                    "with explicit indices and full-grid layout metadata."
                )
            common["csv"]["notes"] += (
                " Spectrum numeric columns are verified, including separate "
                "complex components; use a metadata-capable format to retain "
                "the original analysis inputs and result identity."
            )
        return common

    def list_exportable_objects(self) -> dict[str, Any]:
        try:
            hdf5_capability = _hdf5_capability()
            enabled_formats = ["csv", "ecsv", "json", "fits"]
            if hdf5_capability["supported"]:
                enabled_formats.append("hdf5")
            objects: list[dict[str, Any]] = []
            event_lists, event_ids = self.state.event_catalog()
            sources = (
                ("event_list", event_lists),
                ("lightcurve", self.state.get_lightcurve_data()),
                ("analysis_result", self.state.get_analysis_result()),
                ("spectrum", self.state.get_spectrum_data()),
            )
            for object_type, entries in sources:
                for name, obj in entries:
                    reason: str | None = None
                    projection = None
                    try:
                        row_count = self._export_rows(obj, object_type)
                        if row_count > MAX_EXPORT_ROWS:
                            reason = (
                                f"Object has {row_count:,} rows; the export cap is "
                                f"{MAX_EXPORT_ROWS:,}"
                            )
                        elif object_type == "spectrum":
                            # Validate the shared scientific projection even
                            # without optional HDF5. Shape, identity, and norm
                            # failures apply to every advertised format.
                            if getattr(obj, "dyn_ps", None) is not None:
                                projection = _split_extended_precision(
                                    dynamical_spectrum_table(
                                        copy.copy(obj), schema_only=True
                                    )
                                )
                            else:
                                projection = _split_extended_precision(
                                    spectrum_table(copy.copy(obj))
                                )
                    except Exception as exception:
                        row_count = None
                        reason = str(exception)
                    formats = list(enabled_formats) if reason is None else []
                    format_reasons: dict[str, str] = {}
                    # Identified simulations and pulsar products always exclude
                    # HDF5. Avoid materializing tables we cannot advertise.
                    restricted = claims_simulator_product(obj) or claims_pulsar_product(
                        obj
                    )
                    if verified_table.claims(obj):
                        formats = ["json"] if reason is None else []
                        format_reasons.update({
                            fmt: "Verified imports preserve the original JSON document"
                            for fmt in enabled_formats if fmt != "json"
                        })
                    elif reason is None and not restricted:
                        if hdf5_capability["supported"]:
                            hdf5_reason = _hdf5_object_support_reason(
                                obj, object_type, name, projection=projection
                            )
                        else:
                            hdf5_reason = hdf5_capability["reason"]
                        if hdf5_reason is not None:
                            format_reasons["hdf5"] = hdf5_reason
                            if "hdf5" in formats:
                                formats.remove("hdf5")
                    kind = kind_of(STORE_FOR_OBJECT_TYPE[object_type], obj)
                    if restricted:
                        # Full simulator products require shared axes, role
                        # conventions and provenance as well as every row.
                        # These are the three verified v1 representations.
                        for unsupported in ("csv", "hdf5"):
                            if unsupported in formats:
                                formats.remove(unsupported)
                            format_reasons[unsupported] = (
                                "Full identified timing products are verified in ECSV, JSON and FITS; choose a metadata-preserving v1 format"
                            )
                    entry = {
                        "object_type": object_type,
                        "kind": kind.key,
                        "default_plot": kind.default_plot,
                        "name": name,
                        "row_count": row_count,
                        "exportable": reason is None,
                        "formats": formats,
                        "format_reasons": format_reasons,
                        "reason": reason,
                    }
                    if (
                        object_type in {"spectrum", "lightcurve"}
                        or claims_psd_fit(obj)
                        or claims_psd_posterior(obj)
                        or claims_psd_assessment(obj)
                        or claims_simulator_product(obj)
                        or claims_pulsar_product(obj)
                    ):
                        identity = (
                            fit_identity(obj)
                            if claims_psd_fit(obj)
                            else posterior_identity(obj)
                            if claims_psd_posterior(obj)
                            else assessment_identity(obj)
                            if claims_psd_assessment(obj)
                            else pulsar_identity(obj)
                            if claims_pulsar_product(obj)
                            else simulation_identity(obj)
                            if claims_simulator_product(obj)
                            else getattr(obj, "result_identity", {})
                        )
                        if identity.get("result_id"):
                            entry["result_id"] = identity["result_id"]
                            entry["backend_session_id"] = identity.get(
                                "backend_session_id"
                            )
                        if (
                            object_type == "spectrum"
                            and not identity.get("result_id")
                            and reason is None
                        ):
                            entry["exportable"] = False
                            entry["formats"] = []
                            entry["reason"] = (
                                "This spectrum has no saved result identity; recreate it before export"
                            )
                    if object_type == "event_list":
                        entry["result_id"] = event_ids[name]
                        entry["backend_session_id"] = self.state.session_id
                    if object_type == "analysis_result":
                        stored = stored_identity(name, obj)
                        if stored and stored["result_id"]:
                            entry["result_id"] = stored["result_id"]
                            entry["backend_session_id"] = stored["backend_session_id"]
                    if (entry["exportable"] and entry.get("result_id")
                            and spectral_exchange.eligible(obj, object_type)):
                        if 0 < row_count <= spectral_exchange.MAX_SPECTRAL_ROWS:
                            entry["formats"].extend(("qdp", "xspec"))
                        else:
                            format_reasons["qdp"] = "QDP requires 1 to 32,768 bins"
                            format_reasons["xspec"] = "XSPEC requires 1 to 32,768 bins"
                    if object_type == "lightcurve" and entry["exportable"] and entry.get("result_id"):
                        restriction = presto_export.reason(obj, row_count)
                        if restriction:
                            format_reasons["presto"] = restriction
                        else:
                            entry["formats"].append("presto")
                    objects.append(entry)

            if any("qdp" in entry["formats"] for entry in objects):
                enabled_formats.extend(("qdp", "xspec"))
            if any("presto" in entry["formats"] for entry in objects):
                enabled_formats.append("presto")
            matrix = {
                object_type: self._format_capabilities(object_type, hdf5_capability)
                for object_type in sorted(EXPORT_OBJECT_TYPES)
            }
            excluded_formats = {
                "pickle": "Unsafe deserialization format; intentionally unsupported."
            }
            if not hdf5_capability["supported"]:
                excluded_formats["hdf5"] = hdf5_capability["reason"]
            data = {
                "objects": objects,
                "capability_matrix": matrix,
                "format_allowlist": enabled_formats,
                "excluded_formats": excluded_formats,
                "row_cap": MAX_EXPORT_ROWS,
                "provenance": operation_provenance(
                    "list_exportable_objects",
                    input_source={"kind": "application_state"},
                    parameters={},
                ),
            }
            return self.create_result(
                success=True,
                data=data,
                message=f"Found {sum(item['exportable'] for item in objects)} exportable object(s)",
            )
        except Exception as exception:
            return self.handle_error(exception, "Listing exportable objects")

    def export_table_adapter(self, file_path, file_grant):
        """Only export the bundled module. No renderer or project data enters code."""
        from pathlib import Path

        try:
            if Path(file_path).suffix.lower() != ".py":
                raise ValueError("Choose a new .py file for the Python adapter")
            with open_secure_publication(file_path, file_grant) as publication:
                publication.assert_destination_available()
                source = Path(__file__).with_name("explorer_tables.py")
                if source.is_symlink() or not source.is_file():
                    raise ValueError("The bundled Python adapter is unavailable")
                raw = source.read_bytes()
                if not raw or len(raw) > 256 * 1024:
                    raise ValueError("Invalid bundled Python adapter size")
                digest = hashlib.sha256(raw).hexdigest()
                publication.reserve_staging(".py")
                with publication.open_writer("wb", encoding=None) as stream:
                    stream.write(raw)
                with publication.open_reader("rb", encoding=None) as stream:
                    if stream.read(len(raw) + 1) != raw:
                        raise ValueError("Python adapter failed byte verification")
                if publication.verified_size() != len(raw):
                    raise ValueError("Python adapter size changed")
                warnings = publication.publish()
            return self.create_result(
                True, {"sha256": digest, "bytes": len(raw)}, "Saved and verified Python adapter",
                warnings=warnings,
            )
        except Exception as exc:
            return self.handle_error(exc, "Exporting Python adapter")

    def import_verified_table(self, file_path, file_grant, sha256, output_name):
        try:
            session = self.state.session_id
            record, table = verified_table.read_record(
                file_path, file_grant, sha256, output_name, session
            )
            data = verified_table.describe(record, table)
            with self.state._lock:
                if session != self.state.session_id:
                    raise ValueError("The active workspace changed")
                if not self.state.add_analysis_result_if_absent(output_name, record):
                    raise ValueError("This result name already exists. Choose another name.")
            return self.create_result(True, data, "Verified JSON table imported")
        except Exception as exc:
            return self.handle_error(exc, "Importing verified table")

    def inspect_verified_table(self, name, expected_result_id):
        try:
            record = self.state.copy_analysis_result(name, expected_result_id=expected_result_id)
            if not verified_table.claims(record):
                raise ValueError("Select an imported JSON table")
            _, table = verified_table.verify(record, name)
            return self.create_result(
                True, verified_table.describe(record, table), "Verified JSON table"
            )
        except Exception as exc:
            return self.handle_error(exc, "Inspecting verified table")

    def _copy_export_object(
        self, object_type: str, object_name: str, expected_result_id: str | None = None
    ) -> Any:
        if object_type == "event_list":
            result = self.state.copy_event_data(
                object_name,
                max_events=MAX_EXPORT_ROWS,
                max_columns=MAX_EXPORT_COLUMNS,
                max_cells=MAX_EXPORT_CELLS,
                max_bytes=MAX_EXPORT_ESTIMATED_BYTES,
                expected_dataset_id=expected_result_id,
            )
        elif object_type == "lightcurve":
            identity_guard = (
                {"expected_result_id": expected_result_id}
                if expected_result_id is not None
                else {}
            )
            result = self.state.copy_lightcurve_data(
                object_name,
                max_points=MAX_EXPORT_ROWS,
                max_columns=MAX_EXPORT_COLUMNS,
                max_cells=MAX_EXPORT_CELLS,
                max_bytes=MAX_EXPORT_ESTIMATED_BYTES,
                **identity_guard,
            )
        elif object_type == "analysis_result":
            candidate = self.state.get_analysis_result(object_name)
            if (
                isinstance(candidate, Bispectrum)
                and _bispectrum_rows(candidate) > MAX_EXPORT_ROWS
            ):
                raise ValueError("Bispectrum exceeds the export row cap")
            result = self.state.copy_analysis_result(
                object_name,
                max_rows=MAX_EXPORT_ROWS,
                max_columns=MAX_EXPORT_COLUMNS,
                max_cells=MAX_EXPORT_CELLS,
                max_bytes=MAX_EXPORT_ESTIMATED_BYTES,
                expected_result_id=expected_result_id,
            )
        elif object_type == "spectrum":
            if not isinstance(expected_result_id, str) or not expected_result_id:
                raise ValueError(
                    "Spectrum export requires expected_result_id from the current catalog; refresh and select the result again"
                )
            candidate = self.state.get_spectrum_data(object_name)
            if candidate is not None and getattr(candidate, "dyn_ps", None) is not None:
                candidate = self.state.copy_spectrum_for_analysis(
                    object_name, expected_result_id=expected_result_id
                )
                if candidate is not None:
                    rows = self._export_rows(candidate, object_type)
                    if rows > MAX_EXPORT_ROWS:
                        raise ValueError(
                            f"Object has {rows:,} rows; the export cap is {MAX_EXPORT_ROWS:,}"
                        )
            result = self.state.copy_spectrum_data(
                object_name,
                max_rows=MAX_EXPORT_ROWS,
                max_columns=MAX_EXPORT_COLUMNS,
                max_cells=MAX_EXPORT_CELLS,
                max_bytes=MAX_EXPORT_ESTIMATED_BYTES,
                expected_result_id=expected_result_id,
            )
        else:
            raise ValueError(
                "object_type must be one of: event_list, lightcurve, analysis_result, spectrum"
            )
        if result is None:
            label = object_type.replace("_", " ").title()
            raise ValueError(f"{label} '{object_name}' not found")
        return result

    def export_object(
        self,
        object_type: str,
        object_name: str,
        export_format: str,
        destination_path: str,
        destination_grant: str,
        expected_result_id: str | None = None,
        *, presto: presto_export.PrestoFields | dict | None = None,
    ) -> dict[str, Any]:
        context_stack = ExitStack()
        warning_messages: list[str] = []
        try:
            publication = context_stack.enter_context(
                open_secure_publication(
                    destination_path,
                    destination_grant,
                )
            )
            path = publication.path
            destination_name = publication.filename
            if destination_name in {"", ".", ".."} or os.sep in destination_name:
                raise ValueError("The selected destination filename is invalid")
            if os.altsep is not None and os.altsep in destination_name:
                raise ValueError("The selected destination filename is invalid")

            publication.revalidate("The selected destination path changed")
            requested_format = export_format.lower().strip()
            if requested_format not in EXPORT_EXTENSIONS:
                raise ValueError(
                    "format must be one of: " + ", ".join(EXPORT_EXTENSIONS)
                )
            if requested_format == "presto":
                if object_type != "lightcurve" or not expected_result_id or presto is None:
                    raise ValueError("PRESTO requires an identified light curve and observation fields")
                presto = presto_export.PrestoFields.model_validate(presto)
            elif presto is not None:
                raise ValueError("Observation fields are only valid for PRESTO")
            expected_extension = EXPORT_EXTENSIONS[requested_format]
            if path.suffix.lower() != expected_extension:
                raise ValueError(
                    f"{requested_format.upper()} export requires the exact "
                    f"'{expected_extension}' filename extension"
                )
            h5py_module = None
            if requested_format == "hdf5":
                h5py_module, hdf5_reason = _optional_hdf5_runtime()
                if h5py_module is None:
                    raise RuntimeError(hdf5_reason or HDF5_UNAVAILABLE_REASON)
                name_reason = _hdf5_object_name_reason(object_name)
                if name_reason is not None:
                    raise ValueError(name_reason)
            publication.assert_destination_available()
            obj = self._copy_export_object(object_type, object_name, expected_result_id)
            if verified_table.claims(obj):
                receipt = verified_table.export_copy(
                    publication, obj, object_name, expected_result_id, requested_format
                )
                return self.create_result(
                    True, receipt, "Re-exported the original verified JSON table",
                    warnings=receipt["warnings"],
                )
            if (
                claims_simulator_product(obj) or claims_pulsar_product(obj)
            ) and requested_format not in {
                "ecsv",
                "json",
                "fits",
            }:
                raise ValueError(
                    "Full identified timing products require verified ECSV, JSON or FITS output"
                )
            semantic_projection = (
                object_type == "spectrum"
                or claims_psd_fit(obj)
                or claims_psd_posterior(obj)
                or claims_psd_assessment(obj)
                or claims_simulator_product(obj)
                or claims_pulsar_product(obj)
            )
            row_count = self._export_rows(obj, object_type)
            if row_count > MAX_EXPORT_ROWS:
                raise ValueError(
                    f"Object has {row_count:,} rows; the export cap is {MAX_EXPORT_ROWS:,}"
                )
            if requested_format in ("qdp", "xspec") and (
                not expected_result_id or not spectral_exchange.eligible(obj, object_type)
                or not 0 < row_count <= spectral_exchange.MAX_SPECTRAL_ROWS
            ):
                raise ValueError(f"{requested_format.upper()} requires an identified one-dimensional power, cross or energy spectrum with 1 to 32,768 bins")
            if requested_format == "presto" and row_count > presto_export.MAX_BINS:
                raise ValueError("PRESTO supports up to 131,072 bins")
            table = _export_table_for_object(
                obj,
                object_type,
                preserve_timing_precision=requested_format == "hdf5",
            )
            event_identity = None
            if object_type == "event_list" and expected_result_id is not None:
                # The state manager validated the selected ID under its lock.
                # Preserve the snapshot's identity as history, never as the
                # active dataset ID when this file is loaded into a new session.
                event_identity = {
                    "name": object_name,
                    "result_id": expected_result_id,
                    "backend_session_id": self.state.session_id,
                }
                if requested_format != "csv":
                    history = getattr(obj, "event_export_history", [])
                    if not isinstance(history, list) or not all(
                        isinstance(item, dict) and item.keys() == event_identity.keys()
                        and all(isinstance(value, str) for value in item.values())
                        for item in history
                    ):
                        raise ValueError("Invalid event export history")
                    table.meta["event_export_history"] = [*copy.deepcopy(history), event_identity]
            if len(table) != row_count:
                raise ValueError(
                    "Export table row count does not match the loaded object"
                )
            if requested_format in ("qdp", "xspec", "presto"):
                payload = _json_export_payload(
                    table, object_type=object_type, object_name=object_name,
                    warnings_out=warning_messages,
                )
                if requested_format == "presto":
                    receipt = presto_export.export_presto(
                        publication, obj, payload, expected_result_id, warning_messages, presto
                    )
                else:
                    writer = (
                        spectral_exchange.export_qdp
                        if requested_format == "qdp"
                        else xspec_export.export_xspec
                    )
                    receipt = writer(
                        publication, obj, payload, expected_result_id, warning_messages
                    )
                product = "time series" if requested_format == "presto" else "spectrum"
                return self.create_result(
                    True, receipt, f"Exported verified {requested_format.upper()} {product}",
                    warnings=warning_messages,
                )
            hdf5_manifest: list[dict[str, Any]] | None = None
            if requested_format == "hdf5":
                table, hdf5_manifest = _prepare_hdf5_table(table)

            # Write and verify in a private same-directory staging area.  The
            # platform adapter exposes the user-visible destination only after
            # verification, using an exclusive no-replacement publication.
            publication.reserve_staging(expected_extension)
            if (
                object_type in {"event_list", "lightcurve"}
                and table.meta.get("gti_status") == "missing"
            ):
                warning_messages.append(
                    "The source has no explicit GTI; no GTI was synthesized for export."
                )
            split_columns = list(
                table.meta.get(EXTENDED_PRECISION_META_KEY, {}).get("columns", {})
            )
            if split_columns:
                # CSV drops the metadata record, so say it in the result too.
                warning_messages.append(
                    "Extended-precision column(s) "
                    + ", ".join(f"'{name}'" for name in split_columns)
                    + " are written as float64 values plus exact "
                    f"'<name>{EXTENDED_PRECISION_RESIDUAL_SUFFIX}1' (and "
                    f"'<name>{EXTENDED_PRECISION_RESIDUAL_SUFFIX}2') columns; add "
                    "them in order at extended precision to rebuild the source "
                    "values exactly."
                )
            if requested_format == "csv":
                warning_messages.append(
                    "CSV stores tabular values only; column units, object metadata, and "
                    "GTIs are not preserved."
                )
            elif requested_format == "fits":
                warning_messages.append(
                    "FITS output is a generic binary-table export, not an OGIP/HEASoft "
                    "event product, and may not preserve every object metadata field."
                )

            if requested_format == "hdf5":
                mode = "w+b"
            elif requested_format == "fits":
                mode = "wb"
            else:
                mode = "w"
            with publication.open_writer(
                mode,
                encoding=None if "b" in mode else "utf-8",
            ) as stream:
                with collect_warnings(warning_messages):
                    if requested_format == "csv":
                        table.write(stream, format="ascii.csv", overwrite=False)
                    elif requested_format == "ecsv":
                        table.write(EcsvTextWriter(stream), format="ascii.ecsv", overwrite=False)
                    elif requested_format == "fits":
                        with _fits_hdul_for_table(
                            table, object_type, obj, warning_messages
                        ) as hdul:
                            hdul.writeto(stream, checksum=True)
                    elif requested_format == "hdf5":
                        assert h5py_module is not None
                        assert hdf5_manifest is not None
                        _write_hdf5_table(
                            stream,
                            h5py_module,
                            table,
                            hdf5_manifest,
                            object_type=object_type,
                            object_name=object_name,
                        )
                    else:
                        payload = _json_export_payload(
                            table,
                            object_type=object_type,
                            object_name=object_name,
                            warnings_out=warning_messages,
                        )
                        json.dump(
                            payload,
                            stream,
                            allow_nan=False,
                            ensure_ascii=False,
                            separators=(",", ":"),
                        )

            # Hash the exact staged bytes, including any platform line endings.
            json_digest = None
            import_limitation = None
            hdf5_checks: list[str] | None = None
            spectrum_checks: list[str] | None = None
            with publication.open_reader(
                "rb", encoding=None,
            ) as reopened_stream:
                if requested_format in {"csv", "ecsv"}:
                    reopened = Table.read(
                        reopened_stream,
                        format=(
                            "ascii.csv" if requested_format == "csv" else "ascii.ecsv"
                        ),
                    )
                    reopened_rows = len(reopened)
                    if requested_format == "ecsv" and object_type in {"event_list", "lightcurve"}:
                        expected_status = table.meta.get("gti_status")
                        if reopened.meta.get("gti_status") != expected_status:
                            raise ValueError("ECSV verification changed the GTI status")
                        if expected_status == "present":
                            if (
                                "gti" not in reopened.meta
                                or reopened.meta.get("gti_time_unit") != table.meta.get("gti_time_unit")
                                or not np.array_equal(reopened.meta["gti"], table.meta["gti"])
                            ):
                                raise ValueError("ECSV verification changed the GTI coordinates or units")
                        elif "gti" in reopened.meta:
                            raise ValueError("ECSV verification added an undeclared GTI")
                        try:
                            _assert_hdf5_semantic_equal(
                                table.meta.get(EXTENDED_PRECISION_META_KEY),
                                reopened.meta.get(EXTENDED_PRECISION_META_KEY),
                                "extended precision metadata",
                            )
                        except ValueError as exception:
                            raise ValueError(
                                "ECSV verification changed extended precision metadata"
                            ) from exception
                    if semantic_projection:
                        spectrum_checks = _verify_spectrum_table(
                            table, reopened, requested_format
                        )
                elif requested_format == "fits":
                    with fits.open(
                        reopened_stream, checksum=True, memmap=False
                    ) as hdul:
                        hdul.verify("exception")
                        for hdu in hdul:
                            if (
                                "CHECKSUM" not in hdu.header
                                or hdu.verify_checksum() != 1
                            ):
                                raise ValueError("FITS CHECKSUM verification failed")
                            if "DATASUM" not in hdu.header or hdu.verify_datasum() != 1:
                                raise ValueError("FITS DATASUM verification failed")
                        reopened_rows = int(hdul[1].header.get("NAXIS2", 0) or 0)
                        if object_type == "lightcurve":
                            for keyword, value in curve_cards(table.meta).items():
                                if hdul[1].header.get(keyword) != value:
                                    raise ValueError(f"FITS {keyword} changed on reopen")
                        if object_type in {"event_list", "lightcurve"}:
                            for keyword, value in _clock_cards(table).items():
                                if hdul[1].header.get(keyword) != value or (
                                    "GTI" in hdul and hdul["GTI"].header.get(keyword) != value
                                ):
                                    raise ValueError(f"FITS {keyword} changed on reopen")
                            if table.meta.get("gti_status") == "present":
                                expected_gti = _normalize_gti_array(table.meta["gti"])
                                if "GTI" not in hdul:
                                    raise ValueError(
                                        "FITS verification could not find the GTI extension"
                                    )
                                actual_gti_rows = int(
                                    hdul["GTI"].header.get("NAXIS2", -1)
                                )
                                if actual_gti_rows != len(expected_gti):
                                    raise ValueError(
                                        "FITS GTI verification found an unexpected row count"
                                    )
                        if table.meta and "METADATA" not in hdul:
                            raise ValueError(
                                "FITS verification could not find object metadata"
                            )
                        if semantic_projection:
                            reopened = Table(hdul[1].data)
                            for column in hdul[1].columns:
                                if column.unit:
                                    reopened[column.name].unit = u.Unit(column.unit)
                            reopened.meta = json.loads(hdul["METADATA"].data["JSON"][0])
                            spectrum_checks = _verify_spectrum_table(
                                table, reopened, requested_format
                            )
                elif requested_format == "hdf5":
                    assert h5py_module is not None
                    assert hdf5_manifest is not None
                    reopened, reopened_manifest = _read_hdf5_table(
                        reopened_stream,
                        h5py_module,
                        object_type=object_type,
                        object_name=object_name,
                    )
                    _assert_hdf5_semantic_equal(
                        hdf5_manifest,
                        reopened_manifest,
                        "HDF5 column manifest",
                    )
                    hdf5_checks = _verify_hdf5_table(table, reopened)
                    reopened_rows = len(reopened)
                    if semantic_projection:
                        spectrum_checks = _verify_spectrum_table(
                            table, reopened, requested_format
                        )
                else:
                    raw = reopened_stream.read()
                    reopened_json = None
                    if len(raw) <= verified_table.MAX_BYTES:
                        json_digest = hashlib.sha256(raw).hexdigest()
                        reopened_json, import_limitation = verified_table.check_export(
                            raw, json_digest
                        )
                    else:
                        import_limitation = "Choose a JSON table up to 8 MiB"
                    if reopened_json is None:
                        reopened_json = json.loads(raw)
                    del raw
                    reopened_rows, spectrum_checks = _verify_json_export(
                        table, payload, reopened_json, semantic_projection
                    )
            if reopened_rows != row_count:
                raise ValueError(
                    f"Reopened artifact has {reopened_rows:,} rows; expected {row_count:,}"
                )

            byte_size = publication.verified_size()

            # Publish the already verified artifact through the platform's
            # single-operation, exclusive no-replacement primitive.
            warning_messages.extend(publication.publish())
            provenance_parameters = {
                "format": requested_format,
                "destination_path": str(path),
                "exclusive_non_overwrite": True,
                "reopen_verified": True,
            }
            if requested_format == "hdf5":
                provenance_parameters["schema"] = HDF5_SCHEMA
            data = {
                "path": str(path),
                "bytes": byte_size,
                "format": requested_format,
                "row_count": row_count,
                "object_type": object_type,
                "object_name": object_name,
                "verified": True,
                "warnings": warning_messages,
                "provenance": operation_provenance(
                    "export_loaded_object",
                    input_source={"kind": object_type, "name": object_name},
                    parameters=provenance_parameters,
                ),
            }
            if json_digest:
                data["sha256"] = json_digest
            if import_limitation:
                data["import_limitation"] = import_limitation
            source_identity = (
                fit_identity(obj)
                if claims_psd_fit(obj)
                else posterior_identity(obj)
                if claims_psd_posterior(obj)
                else assessment_identity(obj)
                if claims_psd_assessment(obj)
                else pulsar_identity(obj)
                if claims_pulsar_product(obj)
                else simulation_identity(obj)
                if claims_simulator_product(obj)
                else stored_identity(object_name, obj)
                if object_type == "analysis_result"
                else getattr(obj, "result_identity", None)
            )
            if event_identity is not None:
                source_identity = event_identity
            if isinstance(source_identity, dict) and source_identity.get("result_id"):
                identity = copy.deepcopy(source_identity)
                data["result_id"] = identity["result_id"]
                data["backend_session_id"] = identity["backend_session_id"]
                data["result_identity"] = identity
                data["provenance"]["input_source"].update(
                    {
                        "result_id": identity["result_id"],
                        "backend_session_id": identity["backend_session_id"],
                    }
                )
            if semantic_projection:
                assert spectrum_checks is not None
                data["verification"] = {
                    "schema": "stingray-explorer.psd-fit-export.v1"
                    if claims_psd_fit(obj)
                    else "stingray-explorer.psd-posterior-export.v1"
                    if claims_psd_posterior(obj)
                    else "stingray-explorer.psd-assessment-export.v1"
                    if claims_psd_assessment(obj)
                    else "stingray-explorer.pulsar-export.v1"
                    if claims_pulsar_product(obj)
                    else "stingray-explorer.simulator-export.v1"
                    if claims_simulator_product(obj)
                    else "stingray-explorer.spectrum-export.v1",
                    "format": requested_format,
                    "semantic_round_trip": True,
                    "metadata_preserved": requested_format != "csv",
                    "checks": spectrum_checks,
                }
            if requested_format == "hdf5":
                assert h5py_module is not None
                assert hdf5_checks is not None
                data["verification"] = {
                    "schema": HDF5_SCHEMA,
                    "table_path": HDF5_TABLE_PATH,
                    "semantic_round_trip": True,
                    "checks": hdf5_checks,
                    "h5py_version": str(getattr(h5py_module, "__version__", "unknown")),
                }
                if object_type == "spectrum":
                    data["verification"]["metadata_preserved"] = True
                    data["verification"]["spectrum_checks"] = spectrum_checks
            return self.create_result(
                success=True,
                data=data,
                message=f"Exported {row_count:,} row(s) to '{path.name}'",
                warnings=warning_messages,
            )
        except Exception as exception:
            return self.handle_error(
                exception,
                "Exporting loaded object",
                object_type=object_type,
                object_name=object_name,
                destination=destination_path,
            )
        finally:
            context_stack.close()
