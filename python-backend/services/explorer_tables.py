"""Portable adapters for Stingray Explorer tabular v1 exports.

With this file on your Python path, use:

    import explorer_tables as et
    table = et.read("power.json", receipt_sha256)
    frame = et.to_pandas(table)
    original = et.from_pandas(frame)
    raw, receipt = et.encode(original)

Supply a trusted receipt for read(). Unchanged round trips retain all fields.
For edited data supply a new name, explicit units and a description of the
operation to from_pandas(). The returned table records the source separately.
Only the standard library is needed for JSON. Install pandas for DataFrames,
xarray for Datasets, or Astropy for absolute time series. Lightkurve is
optional. Check the original clock and units before interpreting data.
"""

from copy import deepcopy
from hashlib import sha256
import json
import math
from pathlib import Path

SCHEMA = "stingray-explorer.tabular.v1"
MAX_BYTES = 8 * 1024**2
MAX_CELLS = 500_000


def _unique(items):
    result = {}
    for key, value in items:
        if key in result:
            raise ValueError("Duplicate JSON field")
        if any(
            word in key.lower()
            for word in ("grant", "secret", "credential", "password", "token")
        ):
            raise ValueError("Unexpected private field in export")
        result[key] = value
    return result


def _validate_tree(value, depth=0):
    if depth > 32:
        raise ValueError("Export metadata is too deeply nested")
    if isinstance(value, dict):
        for key, item in value.items():
            key.encode("utf-8")
            _validate_tree(item, depth + 1)
    elif isinstance(value, list):
        for item in value:
            _validate_tree(item, depth + 1)
    elif isinstance(value, float) and not math.isfinite(value):
        raise ValueError("Expected finite values or nulls in the export")
    elif isinstance(value, str):
        value.encode("utf-8")


def _shape(values, budget, depth=0):
    if not isinstance(values, list):
        if isinstance(values, dict):
            raise ValueError("Table cells must be scalar values or fixed-size arrays")
        budget[0] -= 1
        if budget[0] < 0:
            raise ValueError("Choose a table with at most 500,000 scalar cells")
        return ()
    if depth >= 8 or (depth and not values):
        raise ValueError("Invalid array column dimensions")
    shape = None
    for value in values:
        child = _shape(value, budget, depth + 1)
        if shape is not None and shape != child:
            raise ValueError("Array-valued cells must have a fixed shape")
        shape = child
    return (len(values), *(shape or ()))


def parse(raw, digest):
    if not raw or len(raw) > MAX_BYTES:
        raise ValueError("Choose a nonempty General I/O JSON export up to 8 MiB")
    if sha256(raw).hexdigest() != digest:
        raise ValueError("SHA-256 does not match the export receipt")
    try:
        table = json.loads(raw.decode("utf-8"), object_pairs_hook=_unique)
        _validate_tree(table)
    except (UnicodeError, RecursionError, json.JSONDecodeError) as exc:
        raise ValueError("Expected a UTF-8 JSON table") from exc
    if (
        not isinstance(table, dict)
        or set(table)
        != {
            "schema",
            "object_type",
            "object_name",
            "row_count",
            "columns",
            "column_units",
            "metadata",
        }
        or table["schema"] != SCHEMA
    ):
        raise ValueError("Expected a Stingray Explorer tabular v1 export")
    rows = table["row_count"]
    columns = table["columns"]
    units = table["column_units"]
    if (
        table["object_type"]
        not in ("event_list", "lightcurve", "spectrum", "analysis_result")
        or not isinstance(table["object_name"], str)
        or not 1 <= len(table["object_name"]) <= 4096
        or type(rows) is not int
        or not 0 <= rows <= MAX_CELLS
        or not isinstance(columns, dict)
        or not 1 <= len(columns) <= 256
        or not isinstance(units, dict)
        or units.keys() != columns.keys()
        or not isinstance(table["metadata"], dict)
    ):
        raise ValueError("Invalid table source, dimensions, metadata or units")
    budget = [MAX_CELLS]
    for key, values in columns.items():
        unit = units[key]
        if (
            not 1 <= len(key) <= 512
            or not isinstance(values, list)
            or len(values) != rows
            or unit is not None
            and (not isinstance(unit, str) or len(unit) > 512)
        ):
            raise ValueError("Misaligned columns or invalid unit label")
        _shape(values, budget)
    return table


def read(path, digest):
    """Read only the caller's chosen table, after checking the exact bytes."""
    with Path(path).open("rb") as stream:
        return parse(stream.read(MAX_BYTES + 1), digest.lower())


def encode(table):
    """Return validated UTF-8 bytes and their SHA-256 for read-only import."""
    raw = json.dumps(
        table, allow_nan=False, ensure_ascii=False, separators=(",", ":")
    ).encode()
    digest = sha256(raw).hexdigest()
    parse(raw, digest)
    return raw, digest


def _context(table):
    # Bind metadata and columns together. A slice, reordered frame or column
    # edit must not implicitly claim the identity of the original observation.
    raw, _ = encode(table)
    checked = json.loads(raw)
    columns = checked.pop("columns")
    info = {"table": checked, "columns_sha256": _fingerprint(columns)}
    return columns, {**info, "content_sha256": _fingerprint(info)}


def _restore(context, columns, adapter, *, name=None, units=None, operation=None):
    if not isinstance(context, dict) or not isinstance(context.get("table"), dict):
        raise ValueError("Missing Stingray Explorer source metadata")
    source = deepcopy(context)
    digest = source.pop("content_sha256", None)
    if _fingerprint(source) != digest:
        raise ValueError("The original metadata changed")
    original = source["table"]
    if name is None and units is None and operation is None:
        if _fingerprint(columns) != source.get("columns_sha256"):
            raise ValueError(
                "Changed table. Supply a new name, column units and operation"
            )
        candidate = {**original, "columns": columns}
        raw, _ = encode(candidate)
        return json.loads(raw)
    if not isinstance(name, str) or not name.strip() or name == original["object_name"]:
        raise ValueError("Choose a distinct name for the derived table")
    if (
        not isinstance(operation, str)
        or not operation.strip()
        or not isinstance(units, dict)
    ):
        raise ValueError("Supply the operation and explicit column units")
    if not columns:
        raise ValueError("Expected at least one column")
    candidate = {
        "schema": SCHEMA,
        "object_type": "analysis_result",
        "object_name": name,
        "columns": columns,
        "row_count": len(next(iter(columns.values()))),
        "column_units": units,
        "metadata": {"adapter": adapter, "operation": operation, "source": context},
    }
    raw, _ = encode(candidate)
    return json.loads(raw)


def _fingerprint(table):
    raw = json.dumps(table, ensure_ascii=False, allow_nan=False, separators=(",", ":"))
    return sha256(raw.encode()).hexdigest()


def to_pandas(table):
    """Return a DataFrame with metadata, units and a content hash in attrs."""
    import pandas as pd

    columns, context = _context(table)
    data = {}
    for key, values in columns.items():
        # Keep nullable integers and heterogeneous cells out of float64
        # inference. Conversion can otherwise silently drop least-significant bits.
        types = {type(value) for value in values}
        dtype = None if types in ({int}, {float}, {bool}) else object
        data[key] = pd.Series(values, dtype=dtype)
    frame = pd.DataFrame(data)
    frame.attrs["stingray_explorer"] = context
    return frame


def from_pandas(frame, *, name=None, units=None, operation=None):
    """Return a validated table. An explicit row index must become a column."""
    import pandas as pd

    if not frame.columns.is_unique or not all(
        isinstance(k, str) for k in frame.columns
    ):
        raise ValueError("DataFrame columns require unique string names")
    if frame.index.name is not None or not frame.index.equals(
        pd.RangeIndex(len(frame))
    ):
        raise ValueError("Preserve the index as a column or explicitly reset it")
    columns = {key: frame[key].tolist() for key in frame.columns}
    return _restore(
        frame.attrs.get("stingray_explorer"),
        columns,
        "pandas",
        name=name,
        units=units,
        operation=operation,
    )


def _variables(table):
    """Provide one shared row dimension and separate axes for array cells."""
    import numpy as np

    columns, context = _context(table)
    dimension = "row"
    while any(key == dimension or key.startswith(dimension + "_") for key in columns):
        dimension = "_" + dimension
    variables = {}
    for index, (key, values) in enumerate(columns.items()):
        # Start with object arrays so nullable and mixed cells retain exact
        # element types. Convert only homogeneous numerical arrays.
        array = np.asarray(values, dtype=object)
        kinds = {type(item) for item in array.flat}
        if kinds == {float} or kinds == {bool}:
            array = np.asarray(values)
        elif kinds == {int} and all(-(2**63) <= item < 2**63 for item in array.flat):
            array = array.astype(np.int64)
        dims = [dimension] + [
            f"{dimension}_{index}_{axis}" for axis in range(1, array.ndim)
        ]
        variables[key] = (dims, array, {"units": table["column_units"][key]})
    return variables, {"stingray_explorer": context, "row_dimension": dimension}


def to_xarray(table):
    """Return an in-memory xarray Dataset with units and an explicit shared axis."""
    from xarray import Dataset

    variables, attributes = _variables(table)
    return Dataset(data_vars=variables, attrs=attributes)


def from_xarray(dataset, *, name=None, units=None, operation=None):
    """Return a table from a Dataset with aligned, row-first data variables."""
    if dataset.coords:
        raise ValueError("Convert coordinates to columns before table import")
    columns = {}
    row = dataset.attrs.get("row_dimension")
    context = dataset.attrs.get("stingray_explorer")
    if not isinstance(context, dict) or not isinstance(row, str):
        raise ValueError("Missing Stingray Explorer axes or source metadata")
    expected = context["table"]["column_units"] if units is None else units
    for key, variable in dataset.data_vars.items():
        if not variable.dims or variable.dims[0] != row:
            raise ValueError("All variables must have the same first row axis")
        if key not in expected or variable.attrs.get("units") != expected[key]:
            raise ValueError("Variable units must agree with the table")
        columns[key] = variable.values.tolist()
    return _restore(
        context, columns, "xarray", name=name, units=units, operation=operation
    )


def _curve_samples(table):
    """Project a fully observed count curve and its explicit clock for plotting."""
    import numpy as np
    from astropy import units as u
    from astropy.time import Time, TimeDelta
    from astropy.utils import iers

    columns, context = _context(table)
    meta = context["table"]["metadata"]
    units = context["table"]["column_units"]
    if table["object_type"] != "lightcurve" or not table["row_count"]:
        raise ValueError("Choose a nonempty light curve")
    if units.get("time") != "s" or units.get("counts") != "ct":
        raise ValueError("Expected time in seconds and counts per bin")
    for field in ("time_unit", "dt_unit", "gti_time_unit"):
        if meta.get(field) is not None and (
            not isinstance(meta[field], str) or u.Unit(meta[field]) != u.s
        ):
            raise ValueError(f"{field} must describe seconds")
    if "dt" in columns and units.get("dt") is not None and u.Unit(units["dt"]) != u.s:
        raise ValueError("Bin widths must be in seconds")
    for field in ("frac_exp", "input_frac_exp"):
        if (
            field in columns
            and units.get(field) is not None
            and u.Unit(units[field]) != u.dimensionless_unscaled
        ):
            raise ValueError("Exposure fractions must be dimensionless")
    scale = str(meta.get("timesys", "")).strip().lower()
    ref = meta.get("mjdref")
    if (
        scale not in {"tt", "tdb", "tai", "utc", "tcg", "tcb"}
        or type(ref) not in (int, float)
        or ref <= 0
    ):
        raise ValueError("An explicit time scale and positive MJDREF are required")
    if "exposure_accepted" in columns and any(
        flag is not True for flag in columns["exposure_accepted"]
    ):
        raise ValueError("Correct exposure to remove rejected bins first")

    def checked_number(value, key):
        # Check each JSON scalar before NumPy promotes a mixed column.
        # Both booleans and large integers can otherwise become floats.
        if type(value) not in (int, float) or (
            type(value) is float and not math.isfinite(value)
        ):
            raise ValueError(f"Expected finite scalar values in {key}")
        if type(value) is int and abs(value) > 2**53:
            raise ValueError(
                "Integer values exceed the exact range of the plotting adapter"
            )
        return value

    def vector(key):
        if key not in columns:
            raise ValueError(f"Missing column {key}")
        return np.asarray(
            [checked_number(item, key) for item in columns[key]], dtype=float
        )

    checked_number(ref, "mjdref")
    if "frac_exp" in columns and np.any(vector("frac_exp") != 1):
        raise ValueError("Correct exposure before converting partially exposed bins")
    fractions = (
        vector("input_frac_exp")
        if "input_frac_exp" in columns
        else np.ones(table["row_count"])
    )
    if np.any((fractions <= 0) | (fractions > 1)):
        raise ValueError("Invalid fractional exposure")

    t = vector("time")
    dt = vector("dt") if "dt" in columns else meta.get("dt")
    if not isinstance(dt, np.ndarray) and type(dt) not in (int, float):
        raise ValueError("Missing bin widths")
    if not isinstance(dt, np.ndarray):
        dt = float(checked_number(dt, "dt"))
    if np.any(np.asarray(dt) <= 0) or np.any(np.diff(t) <= 0):
        raise ValueError("Expected positive widths and increasing times")
    precision = meta.get("extended_precision", {})
    if precision.get("columns") or precision.get("metadata"):
        raise ValueError(
            "Use the original precision columns in pandas for extended-precision curves"
        )
    widths = np.broadcast_to(dt, t.shape)
    tolerance = np.minimum(4 * np.spacing(np.maximum(1.0, abs(t))), widths * 1e-5)
    # Compare separations to avoid subtracting half bins from large dates.
    if np.any(
        np.diff(t) + np.maximum(tolerance[:-1], tolerance[1:])
        < widths[:-1] / 2 + widths[1:] / 2
    ):
        raise ValueError("Time bins overlap")
    if meta.get("gti") is not None:
        if not isinstance(meta["gti"], list) or any(
            not isinstance(pair, list) or len(pair) != 2 for pair in meta["gti"]
        ):
            raise ValueError("Invalid good-time intervals")
        gti = np.asarray(
            [[checked_number(edge, "gti") for edge in pair] for pair in meta["gti"]],
            dtype=float,
        )
        if (
            gti.ndim != 2
            or gti.shape[1] != 2
            or not gti.size
            or not np.isfinite(gti).all()
            or np.any(gti[:, 0] >= gti[:, 1])
            or np.any(gti[1:, 0] < gti[:-1, 1])
        ):
            raise ValueError("Invalid good-time intervals")
        index = np.searchsorted(gti[:, 0], t - dt / 2 + tolerance, side="right") - 1
        if np.any(index < 0) or np.any(t + dt / 2 > gti[index, 1] + tolerance):
            raise ValueError("Exclude bins outside good times before conversion")
    counts = vector("counts")
    if str(meta.get("err_dist", "")).lower() == "poisson":
        if np.any(counts < 0):
            raise ValueError("Invalid Poisson counts")
        with np.errstate(over="raise", invalid="raise"):
            errors = np.sqrt(counts / fractions)
    elif (
        str(meta.get("err_dist", "")).lower() == "gauss"
        and units.get("counts_err") == "ct"
    ):
        errors = vector("counts_err")
        if np.any(errors < 0):
            raise ValueError("Uncertainties must be nonnegative")
    else:
        raise ValueError("Expected Poisson counts or recorded Gaussian count errors")

    # Adding seconds after rounding MJD to a single float can erase sub-us
    # differences. Let Astropy retain a two-part absolute time coordinate.
    with iers.conf.set_temp("auto_download", False):
        epoch = Time(ref, format="mjd", scale=scale)
        times = epoch + TimeDelta(t, format="sec")
    if np.any(times[1:] <= times[:-1]):
        raise ValueError("Distinct sample times collapsed in conversion")
    return times, counts * u.ct, errors * u.ct


def to_timeseries(table):
    """Construct an absolute Astropy TimeSeries, retaining the original document."""
    from astropy.timeseries import TimeSeries

    times, flux, errors = _curve_samples(table)
    raw, digest = encode(table)
    return TimeSeries(
        time=times,
        data={"flux": flux, "flux_err": errors},
        meta={"EXPLORER_JSON": raw.decode(), "EXPLORER_SHA256": digest},
    )


def to_lightkurve(table):
    """Optional Lightkurve view of a verified, absolutely timed count curve."""
    from lightkurve import LightCurve

    series = to_timeseries(table)
    return LightCurve(
        time=series.time,
        flux=series["flux"],
        flux_err=series["flux_err"],
        meta=series.meta.copy(),
    )


def from_timeseries(series):
    """Recover the original only when all visible scientific coordinates match."""
    import numpy as np

    if set(series.colnames) != {"time", "flux", "flux_err"}:
        raise ValueError("Expected the original time, flux and uncertainty columns")
    table = parse(
        series.meta.get("EXPLORER_JSON", "").encode(),
        series.meta.get("EXPLORER_SHA256"),
    )
    times, flux, errors = _curve_samples(table)
    if (
        series.time.scale != times.scale
        or len(series) != len(times)
        or np.any(series.time.mask)
        or not np.all(series.time == times)
    ):
        raise ValueError("Time coordinates changed")
    for key, expected in (("flux", flux), ("flux_err", errors)):
        actual = series[key]
        if (
            actual.unit != expected.unit
            or np.any(np.ma.getmaskarray(actual))
            or not np.array_equal(actual.value, expected.value)
        ):
            raise ValueError(f"{key} changed. Export edited data as a new pandas table")
    return table


def from_lightkurve(curve):
    """Recover the original table from an unchanged Lightkurve view."""
    return from_timeseries(curve)
