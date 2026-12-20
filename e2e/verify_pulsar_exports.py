"""Independently verify complete Pulsar exports and measured event extractions.

Only the public ECSV, JSON and FITS formats, explicit scientific equations and
matching public Stingray algorithms for measured observations are used here.
Application codecs, timing kernels and product validators are
deliberately not imported.  Pre-save JSON files are exact references for the
files exported after a fresh process has reopened the saved project.
"""

import argparse
from decimal import Decimal, ROUND_FLOOR, localcontext
from fractions import Fraction
import hashlib
import json
from pathlib import Path
import re

from astropy import units as u
from astropy.io import fits
from astropy.table import MaskedColumn, Table
import numpy as np
from scipy.integrate import quad
from scipy.special import gammaln
from scipy.stats import chi2


KINDS = ("search", "fold", "phaseogram")
FORMATS = ("ecsv", "json", "fits")
BOOLEAN_COLUMNS = {"valid_exposure", "valid_exposure_matrix", "phase_exposure_uniform"}
MEASURED_SCHEMA = "stingray-explorer.measured-pulsar-fixture.v2"


def semantic_timing_value(field, value):
    """Compare fixture declarations to native metadata without rewriting either.

    FITS/Stingray normalizes recognized timing strings, including case.  This
    normalization is confined to fixture-vs-loader physical interpretation;
    complete product, project, export and bounded-view metadata comparisons
    remain exact.
    """
    if value is None:
        return None
    assert isinstance(value, str), field
    value = value.strip().lower()
    if value in {"", "unknown", "none", "null", "n/a"}:
        return None
    if field == "timesys":
        value = "tt" if value == "tdt" else value
        assert value in {"tai", "tt", "tdb", "tcb", "tcg", "utc", "ut1", "gps"}
        return value
    if field == "timeref":
        value = re.sub(r"[ _-]", "", value)
        aliases = {
            "local": "local", "solarsystem": "solarsystem", "ssb": "solarsystem",
            "barycenter": "solarsystem", "barycentre": "solarsystem", "barycentric": "solarsystem",
            "geocenter": "geocenter", "geocentre": "geocenter", "geocentric": "geocenter",
            "heliocenter": "heliocenter", "heliocentre": "heliocenter", "heliocentric": "heliocenter",
            "topocenter": "topocenter", "topocentre": "topocenter", "topocentric": "topocenter",
        }
        assert value in aliases
        return aliases[value]
    assert field == "ephem"
    value = re.sub(r"^jpl[ _-]*", "", value)
    value = re.sub(r"^de[ _-]*", "de", value)
    assert re.fullmatch(r"de[0-9]{3,4}[a-z]?", value)
    return value


def _json_column(values, name, unit):
    """Read nullable vector columns without flattening their scientific shape."""
    values = np.asarray(values, dtype=object)
    mask = np.equal(values, None)  # noqa: E711
    present = values[~mask]
    if not mask.any():
        if name in BOOLEAN_COLUMNS:
            assert all(value in (0, 1) for value in present)
            return MaskedColumn(np.asarray(values.tolist(), dtype=np.uint8), name=name, unit=unit)
        return MaskedColumn(np.asarray(values.tolist()), name=name, unit=unit)
    if len(present) > 0 and all(isinstance(value, bool) for value in present):
        dtype, missing = bool, False
    elif len(present) == 0 or all(isinstance(value, (int, float)) for value in present):
        dtype, missing = np.float64, 0.0
    elif all(isinstance(value, str) for value in present):
        dtype, missing = str, ""
    else:
        raise AssertionError(f"Unrecognized JSON column representation: {name}")
    filled = np.where(mask, missing, values).astype(dtype)
    return MaskedColumn(filled, mask=mask, name=name, unit=unit)


def read_export(kind, path):
    """Decode an export without using a production format reader."""
    path = Path(path)
    if kind == "ecsv":
        table = Table.read(path, format="ascii.ecsv")
        return table, table.meta
    if kind == "fits":
        table = Table.read(path, format="fits", hdu=1)
        with fits.open(path, memmap=False) as hdus:
            assert "METADATA" in hdus, "Missing complete FITS metadata extension"
            metadata = json.loads(hdus["METADATA"].data["JSON"][0])
        return table, metadata
    if kind == "json":
        payload = json.loads(path.read_text())
        assert payload["schema"] == "stingray-explorer.tabular.v1"
        assert set(payload["column_units"]) == set(payload["columns"])
        table = Table()
        for name, values in payload["columns"].items():
            table.add_column(_json_column(values, name, payload["column_units"][name]))
        assert payload["row_count"] == len(table)
        return table, payload["metadata"]
    raise ValueError(f"Unsupported independent reader: {kind}")


def assert_exact_export(reference, reference_metadata, table, metadata):
    """Require every scientific cell, nullable mask, unit and metadata value."""
    assert table.colnames == reference.colnames, "Export column order changed"
    assert len(table) == len(reference), "Full export row count changed"
    for name in reference.colnames:
        expected, actual = reference[name], table[name]
        assert actual.shape == expected.shape, name
        expected_mask = np.ma.getmaskarray(expected)
        actual_mask = np.ma.getmaskarray(actual)
        np.testing.assert_array_equal(actual_mask, expected_mask, err_msg=name)
        np.testing.assert_array_equal(
            np.asarray(actual)[~actual_mask],
            np.asarray(expected)[~expected_mask],
            err_msg=name,
        )
        assert u.Unit(actual.unit or "") == u.Unit(expected.unit or ""), name
        assert actual.dtype.kind == expected.dtype.kind, name
        if actual.dtype.kind not in "SU":
            assert actual.dtype.itemsize == expected.dtype.itemsize, name
    assert metadata == reference_metadata, "Complete export metadata changed"


def _relative_seconds(times, reference_time):
    # longdouble has only float64 precision on macOS arm64.  Preserve the
    # epoch's decimal residual separately rather than assuming an extended
    # NumPy scalar can represent it.  Nearby binary timestamps subtract
    # exactly (Sterbenz's lemma), before the small residual is applied.
    with localcontext() as context:
        context.prec = 60
        exact_epoch = Decimal(str(reference_time))
        origin = float(exact_epoch)
        residual = float(exact_epoch - Decimal.from_float(origin))
    return (np.asarray(times, dtype=np.longdouble) - origin) - residual


def phase_coordinates(event_times, frequency, reference_time, phase0=0.0):
    """Evaluate phases after precision-safe subtraction of a declared epoch."""
    cycles = _relative_seconds(event_times, reference_time) * np.longdouble(frequency) + np.longdouble(phase0)
    return np.asarray(cycles - np.floor(cycles), dtype=np.float64)


def _decimal_clock_value(value):
    if isinstance(value, (int, np.integer)):
        return Decimal(int(value))
    numerator, denominator = np.asarray(value)[()].as_integer_ratio()
    return Decimal(numerator) / Decimal(denominator)


def decimal_phase_coordinates(event_times, frequency, reference_time, phase0=0.0):
    """Separate high-precision phase oracle for delicate clock-origin tests."""
    with localcontext() as context:
        context.prec = 180
        origin = Decimal(str(reference_time))
        freq = Decimal.from_float(float(frequency))
        offset = Decimal.from_float(float(phase0))
        result = []
        for time in event_times:
            cycles = (_decimal_clock_value(time) - origin) * freq + offset
            result.append(float(cycles % 1 if cycles >= 0 else cycles % 1 + 1) % 1)
    return np.asarray(result)


def direct_counts(event_times, frequency, reference_time, phase_edges, phase0=0.0):
    indices = direct_phase_indices(event_times, frequency, reference_time, len(phase_edges) - 1, phase0)
    counts = np.bincount(indices, minlength=len(phase_edges) - 1)
    assert int(counts.sum()) == len(event_times), "Phase histogram lost events"
    return counts.astype(np.int64)


def direct_phase_indices(event_times, frequency, reference_time, nbin, phase0=0.0):
    phases = phase_coordinates(event_times, frequency, reference_time, phase0)
    indices = np.minimum((phases * nbin).astype(int), nbin - 1)
    # Decimal evaluation supplies a separate exact-boundary oracle.  The
    # kernel uses rational arithmetic; this reader never calls that code.
    near = np.abs(phases * nbin - np.rint(phases * nbin)) < 1e-8
    if np.any(near):
        with localcontext() as context:
            context.prec = 180
            epoch = Decimal(str(reference_time))
            freq = Decimal.from_float(float(frequency))
            offset = Decimal.from_float(float(phase0))
            for index in np.flatnonzero(near):
                cycles = (_decimal_clock_value(event_times[index]) - epoch) * freq + offset
                phase = cycles - cycles.to_integral_value(rounding=ROUND_FLOOR)
                indices[index] = int((phase * nbin).to_integral_value(rounding=ROUND_FLOOR))
    return indices


def _periodic_primitive(cycles, low, high):
    whole = np.floor(cycles)
    fraction = cycles - whole
    return whole * (high - low) + np.clip(fraction - low, 0, high - low)


def direct_exposure(gti, frequency, reference_time, phase_edges, phase0=0.0):
    """Integrate phase-bin indicators analytically over every good interval.

    The antiderivative uses full cycles and the remaining fraction.  No event
    sampling, Stingray helper, time-grid approximation or production code is
    involved.
    """
    frequency = np.longdouble(frequency)
    assert frequency > 0 and np.isfinite(frequency)
    edges = np.asarray(phase_edges, dtype=np.longdouble)
    assert edges[0] == 0 and edges[-1] == 1 and np.all(np.diff(edges) > 0)
    exposure = np.zeros(len(edges) - 1, dtype=np.longdouble)
    for start, stop in np.asarray(gti, dtype=np.longdouble):
        assert start < stop
        # Drop the common integer cycles before evaluating the primitive.
        # Subtracting two large cumulative values loses a tiny interval on
        # hosts whose longdouble is binary64. The interval width comes from
        # the actual time endpoints, rather than a difference of rounded cycles.
        left = _relative_seconds([start], reference_time)[0] * frequency + np.longdouble(phase0)
        left -= np.floor(left)
        right = left + (stop - start) * frequency
        exposure += (
            _periodic_primitive(right, edges[:-1], edges[1:])
            - _periodic_primitive(left, edges[:-1], edges[1:])
        ) / frequency
    assert np.all(exposure >= 0)
    np.testing.assert_allclose(
        exposure.sum(), np.diff(np.asarray(gti, dtype=np.longdouble)).sum(),
        rtol=1e-13, atol=1e-12,
    )
    return np.asarray(exposure, dtype=float)


def direct_phaseogram(
    event_times, gti, frequency, reference_time, phase_edges, time_edges, phase0=0.0,
    *, time_edges_relative=False,
):
    """Time-major count and physical-exposure matrices from raw events/GTIs."""
    times = np.asarray(event_times)
    indices = direct_phase_indices(times, frequency, reference_time, len(phase_edges) - 1, phase0)
    coordinates = _relative_seconds(times, reference_time) if time_edges_relative else times
    rows = np.searchsorted(time_edges, coordinates, side="right") - 1
    assert np.all((rows >= 0) & (rows < len(time_edges) - 1))
    counts = np.zeros((len(time_edges) - 1, len(phase_edges) - 1), dtype=np.int64)
    np.add.at(counts, (rows, indices), 1)
    assert int(counts.sum()) == len(times), "Phaseogram lost events"
    exposure = []
    intervals = _relative_seconds(gti, reference_time) if time_edges_relative else gti
    exposure_epoch = 0 if time_edges_relative else reference_time
    for left, right in zip(time_edges[:-1], time_edges[1:], strict=True):
        clipped = [
            [max(start, left), min(stop, right)]
            for start, stop in intervals
            if start < right and stop > left
        ]
        exposure.append(
            direct_exposure(clipped, frequency, exposure_epoch, phase_edges, phase0)
            if clipped else np.zeros(len(phase_edges) - 1)
        )
    return counts.astype(np.int64), np.asarray(exposure)


def direct_z2(event_times, frequency, reference_time, nharm, phase0=0.0):
    """Unbinned event Fourier sums, independent of a folded-profile search."""
    phases = phase_coordinates(event_times, frequency, reference_time, phase0)
    assert len(phases) > 0
    power = 0.0
    for harmonic in range(1, nharm + 1):
        angle = 2 * np.pi * harmonic * phases
        power += np.cos(angle).sum() ** 2 + np.sin(angle).sum() ** 2
    return float(2 * power / len(phases))


def direct_binned_z2(counts, phase_centers, nharm):
    """Profile-weighted Fourier sum for an explicitly binned Z2 algorithm."""
    counts = np.asarray(counts)
    power = 0.0
    for harmonic in range(1, nharm + 1):
        angle = 2 * np.pi * harmonic * np.asarray(phase_centers)
        power += np.dot(counts, np.cos(angle)) ** 2
        power += np.dot(counts, np.sin(angle)) ** 2
    return float(2 * power / counts.sum())


def direct_ef(counts):
    counts = np.asarray(counts, dtype=float)
    mean = counts.mean()
    assert mean > 0
    return float(np.sum((counts - mean) ** 2 / mean))


def file_receipt(path):
    path = Path(path)
    content = path.read_bytes()
    return {"path": str(path.resolve()), "bytes": len(content),
            "sha256": hashlib.sha256(content).hexdigest()}


def decode_exact_array(encoded):
    """Read decimal source arrays while requiring their native representation."""
    assert set(encoded) == {"encoding", "dtype", "shape", "decimal"}
    assert encoded["encoding"] == "exact-decimal-numeric-array.v1"
    dtype = np.dtype(encoded["dtype"])
    assert dtype.kind in "fiu"
    shape = encoded["shape"]
    assert all(isinstance(size, int) and not isinstance(size, bool) and size >= 0 for size in shape)
    assert int(np.prod(shape)) == len(encoded["decimal"])
    assert all(isinstance(value, str) and Decimal(value).is_finite() for value in encoded["decimal"])
    array = np.asarray(encoded["decimal"], dtype=dtype).reshape(shape)
    assert np.isfinite(array).all()
    return array


def native_snapshot_mjdref(fixture):
    """Independently reconstruct the native precision of split FITS MJDREF."""
    metadata = fixture["timing_metadata"]
    components = metadata.get("mjdref_components")
    # Existing measured receipts did not record the split values. Recover them
    # from their exact, checksummed FITS selection when it is still available.
    if components is None and fixture.get("schema") == MEASURED_SCHEMA:
        source = fixture.get("fits_path")
        if source and Path(source).is_file():
            selection = Path(source)
            assert file_receipt(selection)["sha256"] == fixture["fits_sha256"]
            with fits.open(selection, memmap=True) as hdus:
                header = hdus["EVENTS"].header
                components = {key: header[key] for key in ("MJDREFI", "MJDREFF")}
    if components is None:
        return Decimal(str(metadata["mjdref"]))
    assert set(components) == {"MJDREFI", "MJDREFF"}
    integer = components["MJDREFI"]
    fraction = components["MJDREFF"]
    # FITS integer and fractional cards are read as Python numeric values. The
    # portable export sums them in binary64, while the scientific snapshot
    # preserves the native extended-precision sum used for timing.
    assert isinstance(integer, int) and not isinstance(integer, bool)
    assert isinstance(fraction, float) and np.isfinite(fraction)
    assert Decimal(str(integer + fraction)) == Decimal(str(metadata["mjdref"]))
    return Decimal(str(np.longdouble(integer) + np.longdouble(fraction)))


def fixture_clock_arrays(fixture):
    """Use independently encoded native clocks when they differ from the wire view."""
    native = fixture.get("native_clock")
    if native is None:
        return fixture["event_times"], fixture["gti"]
    assert set(native) == {"significand_bits", "time", "gti"}
    times, gti = (decode_exact_array(native[key]) for key in ("time", "gti"))
    assert times.dtype.kind == gti.dtype.kind == "f"
    assert np.finfo(times.dtype).nmant + 1 == native["significand_bits"]
    assert np.finfo(gti.dtype).nmant + 1 == native["significand_bits"]
    np.testing.assert_array_equal(times.astype(np.float64), fixture["event_times"])
    np.testing.assert_array_equal(gti.astype(np.float64), fixture["gti"])
    return times, gti


def verify_source_snapshot(snapshot, fixture):
    """Bind each full product to every independently verified photon."""
    identity = snapshot["identity"]
    assert set(identity) == {"name", "result_id", "backend_session_id"}
    assert all(isinstance(value, str) and value for value in identity.values())
    times = decode_exact_array(snapshot["time"])
    gti = decode_exact_array(snapshot["gti"])
    expected_times, expected_gti = fixture_clock_arrays(fixture)
    if "native_clock" in fixture:
        assert times.dtype == expected_times.dtype and gti.dtype == expected_gti.dtype
    np.testing.assert_array_equal(times, expected_times)
    np.testing.assert_array_equal(gti, expected_gti)
    assert times.ndim == 1 and np.all(np.diff(times) >= 0)
    assert gti.ndim == 2 and gti.shape[1] == 2
    observed = np.zeros(len(times), dtype=bool)
    for start, stop in gti:
        assert start < stop
        observed |= (times >= start) & (times < stop)
    assert observed.all(), "Independent fixture has an out-of-GTI photon"
    expected_metadata = fixture["timing_metadata"]
    actual_metadata = snapshot["metadata"]
    assert Decimal(actual_metadata["mjdref"]) == native_snapshot_mjdref(fixture)
    for key in ("timesys", "timeref", "ephem"):
        assert semantic_timing_value(key, actual_metadata.get(key)) == semantic_timing_value(key, expected_metadata.get(key)), key
    assert expected_metadata["barycentric_correction_applied"] is False
    assert semantic_timing_value("timeref", actual_metadata.get("timeref")) == "local"
    if fixture.get("schema") == MEASURED_SCHEMA:
        assert expected_metadata["clockapp"] is False
        assert not Decimal(str(actual_metadata.get("dt") or 0))
    assert isinstance(snapshot["source_digest"], str) and len(snapshot["source_digest"]) == 64
    actual_digest = hashlib.sha256(np.asarray(times, dtype="<f8").tobytes()).hexdigest()
    assert actual_digest == fixture["event_times_float64_le_sha256"]
    return {"event_times_checked": len(times), "gti_intervals_checked": len(gti),
            "source_identity": identity, "source_digest": snapshot["source_digest"],
            "native_event_times_sha256": actual_digest}


def verify_source_export(path, fixture, source_identity):
    table, metadata = read_export("json", path)
    payload = json.loads(Path(path).read_text())
    assert payload["object_type"] == "event_list"
    assert payload["object_name"] == source_identity["name"]
    assert "time" in table.colnames
    assert not np.ma.getmaskarray(table["time"]).any()
    np.testing.assert_array_equal(table["time"], fixture["event_times"])
    if fixture.get("schema") == MEASURED_SCHEMA:
        assert "pi" in table.colnames
        np.testing.assert_array_equal(table["pi"], fixture["event_pi"])
    assert u.Unit(table["time"].unit) == u.s
    np.testing.assert_array_equal(metadata["gti"], fixture["gti"])
    assert metadata["gti_status"] == "present"
    identity = metadata.get("result_identity") or metadata.get("event_lineage", {}).get("dataset_identity")
    if identity is not None:
        for key in ("result_id", "backend_session_id"):
            assert identity[key] == source_identity[key]
        if "name" in identity:
            assert identity["name"] == source_identity["name"]
    history = metadata.get("event_export_history", [])
    if history:
        assert all(isinstance(item, dict) and set(item) == {"name", "result_id", "backend_session_id"}
                   and all(isinstance(value, str) and value for value in item.values()) for item in history)
        assert history[-1]["name"] == source_identity["name"]
        assert history[-1]["result_id"] == source_identity["result_id"]
    assert Decimal(str(metadata["mjdref"])) == Decimal(str(fixture["timing_metadata"]["mjdref"]))
    for key in ("timesys", "timeref", "ephem"):
        assert semantic_timing_value(key, metadata.get(key)) == semantic_timing_value(key, fixture["timing_metadata"].get(key)), key
    return {"native_event_times_checked": len(table),
            "native_export_identity_available": identity is not None or bool(history),
            "native_export_session_id": history[-1]["backend_session_id"] if history else None,
            "receipt": file_receipt(path)}


def assert_source_export_continuity(reference_path, restored_path, source_identity=None):
    """Keep every source value exact and recognise the actual export session.

    Modern identified EventList exports record the exporting backend session
    in a final history entry. Reopening a saved project preserves the dataset
    ID and existing history, while its next export belongs to the new backend.
    Older exports without this entry must remain byte-identical.
    """
    reference_bytes = Path(reference_path).read_bytes()
    restored_bytes = Path(restored_path).read_bytes()
    reference, restored = json.loads(reference_bytes), json.loads(restored_bytes)
    before = reference["metadata"].get("event_export_history")
    after = restored["metadata"].get("event_export_history")
    if before is None and after is None:
        assert reference_bytes == restored_bytes, "Native export bytes changed"
        return {"native_export_history_available": False, "source_values_exact": True}
    assert isinstance(before, list) and before and isinstance(after, list) and after
    assert before[:-1] == after[:-1], "Prior native export history changed"
    for item in (before[-1], after[-1]):
        assert set(item) == {"name", "result_id", "backend_session_id"}
        assert all(isinstance(value, str) and value for value in item.values())
    assert before[-1]["name"] == after[-1]["name"]
    assert before[-1]["result_id"] == after[-1]["result_id"]
    if source_identity is not None:
        assert before[-1] == source_identity
    original_session, current_session = before[-1]["backend_session_id"], after[-1]["backend_session_id"]
    after[-1]["backend_session_id"] = original_session
    assert reference == restored, "Native measured arrays or other export metadata changed"
    return {"native_export_history_available": True, "source_values_exact": True,
            "original_export_session_id": original_session, "restored_export_session_id": current_session}


def reconstruct_record(kind, table, metadata):
    """Join public table columns to the complete declarative export metadata."""
    record = dict(metadata["pulsar_product"])
    auxiliary = record.pop("axes_and_auxiliary_arrays")
    arrays = {key: np.asarray(value) for key, value in auxiliary.items()}
    if kind == "fold":
        names = ["phase_centers", "counts", "exposure", "rate", "rate_error", "valid_exposure"]
    elif kind == "phaseogram":
        names = ["time_centers", "counts_matrix", "exposure_matrix", "rate_matrix", "rate_error_matrix", "valid_exposure_matrix"]
    else:
        names = ["frequencies", "statistics", "count_profiles", "exposure_profiles", "phase_exposure_uniform"]
        if record["settings"]["effective"]["method"] == "z2_n":
            names += ["harmonic_cos_sums", "harmonic_sin_sums"]
        names += ["local_p_values", "local_log_p_values"]
    assert table.colnames == ["index", *names]
    for name in table.colnames:
        mask = np.ma.getmaskarray(table[name])
        if name in {"local_p_values", "local_log_p_values"}:
            values = record["inference"][name]
            expected_mask = np.asarray([value is None for value in values])
            np.testing.assert_array_equal(mask, expected_mask)
            np.testing.assert_array_equal(np.asarray(table[name])[~mask], [value for value in values if value is not None])
            continue
        if name in {"rate", "rate_error", "rate_matrix", "rate_error_matrix"}:
            valid_name = "valid_exposure_matrix" if name.endswith("_matrix") else "valid_exposure"
            np.testing.assert_array_equal(mask, ~np.asarray(table[valid_name], dtype=bool))
            arrays[name] = np.where(mask, 0, np.asarray(table[name]))
        else:
            assert not mask.any(), f"Unexpected missing scientific array {name}"
            if name in BOOLEAN_COLUMNS:
                assert np.isin(table[name], [0, 1]).all()
                arrays[name] = np.asarray(table[name], dtype=bool)
            elif name != "index":
                arrays[name] = np.asarray(table[name])
    if "index" in table.colnames:
        np.testing.assert_array_equal(table["index"], np.arange(len(table)))
    record["arrays"] = arrays
    assert record["kind"] == f"pulsar_{kind}"
    assert record["schema"] == f"stingray-explorer.pulsar-{kind}.v1"
    identity = metadata["result_identity"]
    for key in identity:
        assert identity[key] == record[key], f"Pulsar export identity field {key}"
    return record


def _uniform(exposure):
    exposure = np.asarray(exposure)
    mean = float(exposure.mean())
    return bool(mean > 0 and np.max(np.abs(exposure - mean)) <= 64 * np.finfo(float).eps * mean)


def _complete_cycles(gti, frequency):
    # This is an exact sufficient condition for a uniform *continuous* phase
    # window. Equality of a few phase-bin exposures alone is not sufficient.
    factor = Fraction.from_float(float(frequency))
    return all(
        ((Fraction.from_float(float(stop)) - Fraction.from_float(float(start))) * factor).denominator == 1
        for start, stop in gti
    )


def chi_square_log_tail(statistic, degrees):
    """Independent scaled Gamma-tail quadrature after linear-tail underflow.

    Production uses a finite integer/half-integer Gamma recurrence.  Here a
    change of integration variable factors out the tiny exponential before
    numerical quadrature, leaving an integral of order unity.
    """
    direct = float(chi2.logsf(statistic, degrees))
    if np.isfinite(direct):
        return direct
    shape, lower = degrees / 2, statistic / 2
    assert lower > 0 and np.isfinite(lower)
    def scaled_integrand(offset):
        exponent = -offset + (shape - 1) * np.log1p(offset / lower)
        # Infinite-domain quadrature probes negligible far-tail contributions.
        # Their representable zero does not erase the factored log probability.
        with np.errstate(under="ignore"):
            return np.exp(exponent)

    scaled, error = quad(scaled_integrand, 0, np.inf, epsabs=1e-12, epsrel=1e-12)
    assert scaled > 0 and error < 1e-9 * scaled
    return float(-lower + (shape - 1) * np.log(lower) - gammaln(shape) + np.log(scaled))


def verify_inference(inference, statistics, counts, exposure, method, nharm, gti, frequencies, *, quantized=False):
    assert inference["global_p_value"] is None
    assert inference["independent_trials"] is None
    assert inference["global_probability_status"] == "unavailable_without_search_calibration"
    assert inference["null_model"] == "homogeneous_poisson_with_uniform_phase_exposure"
    assert inference["approximation"] == "asymptotic_chi_square"
    assert isinstance(inference["interpretation"], str) and inference["interpretation"]
    statistics, frequencies = np.atleast_1d(statistics), np.atleast_1d(frequencies)
    counts, exposure = np.atleast_2d(counts), np.atleast_2d(exposure)
    assert len(inference["local_p_values"]) == len(statistics)
    assert len(inference["local_log_p_values"]) == len(statistics)
    assert len(inference["local_probability_status"]) == len(statistics)
    references = 0
    for index, (statistic, profile, window, frequency) in enumerate(zip(statistics, counts, exposure, frequencies, strict=True)):
        total = int(profile.sum())
        valid_window = _uniform(window) if method == "epoch_folding" else _complete_cycles(gti, frequency)
        if quantized:
            expected_status = "unavailable_quantized_event_times"
        elif total == 0:
            expected_status = "unavailable_no_photons"
        elif not valid_window:
            expected_status = "unavailable_nonuniform_phase_exposure"
        elif (method == "epoch_folding" and total / len(profile) < 10) or (method == "z2_n" and total < 50):
            expected_status = "unavailable_sparse_asymptotic_reference"
        else:
            expected_status = "asymptotic_uniform_poisson_reference"
        assert inference["local_probability_status"][index] == expected_status
        probability, log_probability = inference["local_p_values"][index], inference["local_log_p_values"][index]
        if expected_status != "asymptotic_uniform_poisson_reference":
            assert probability is None and log_probability is None
            continue
        degrees = len(profile) - 1 if method == "epoch_folding" else 2 * nharm
        np.testing.assert_allclose(probability, chi2.sf(statistic, degrees), rtol=1e-12, atol=1e-15)
        expected_log = chi_square_log_tail(statistic, degrees)
        np.testing.assert_allclose(log_probability, expected_log, rtol=1e-12, atol=1e-12)
        references += 1
    return references


def _verify_rates(counts, exposure, rate, error, valid):
    valid = np.asarray(valid)
    np.testing.assert_array_equal(valid, np.asarray(exposure) > 0)
    assert valid.dtype.kind == "b"
    assert not np.any((np.asarray(counts) > 0) & ~valid)
    expected_rate = np.divide(counts, exposure, out=np.zeros_like(exposure), where=valid)
    expected_error = np.divide(np.sqrt(counts), exposure, out=np.zeros_like(exposure), where=valid)
    np.testing.assert_allclose(rate, expected_rate, rtol=1e-12, atol=1e-12)
    np.testing.assert_allclose(error, expected_error, rtol=1e-12, atol=1e-12)
    assert np.isfinite(rate).all() and np.isfinite(error).all()
    np.testing.assert_array_equal(np.asarray(rate)[~valid], np.zeros(np.count_nonzero(~valid)))


def verify_product(kind, table, metadata, fixture):
    """Recompute every exported timing statistic from the independent photons."""
    record = reconstruct_record(kind, table, metadata)
    source_report = verify_source_snapshot(record["input_snapshot"], fixture)
    assert record["source_event_list"] == source_report["source_identity"]
    for key in ("name", "result_id", "backend_session_id", "created_at"):
        assert isinstance(record[key], str) and record[key]
    assert record["algorithm"] == "constant_frequency_explicit_gti_photon_timing_v1"
    assert isinstance(record["warnings"], list)
    assert all(isinstance(value, str) for value in record["warnings"])
    assert isinstance(record["limitations"], list) and record["limitations"]
    assert any("no barycentric" in value.lower() for value in record["limitations"])
    assert record["provenance"]["operation"] == f"pulsar_{kind}"
    for key in ("python", "stingray", "numpy", "scipy", "astropy"):
        assert record["provenance"]["versions"][key]
    request, settings = record["settings"]["requested"], record["settings"]["effective"]
    assert request["event_list_name"] == record["source_event_list"]["name"]
    assert request["expected_event_list_id"] == record["source_event_list"]["result_id"]
    assert request["output_name"] == record["name"]
    epoch, nbin = settings["reference_time"], settings["nbin"]
    assert isinstance(epoch, str) and Decimal(epoch).is_finite()
    assert isinstance(nbin, int) and 4 <= nbin <= 256
    times, gti = fixture_clock_arrays(fixture)
    summary = record["input_summary"]
    assert summary["input_event_count"] == summary["selected_event_count"] == len(times)
    assert summary["excluded_event_count"] == 0
    assert summary["gti_count"] == summary["input_gti_count"] == len(gti)
    assert summary["reference_time"] == epoch
    assert summary["gti_convention"] == "[start, stop)"
    assert summary["input_sorted"] is True
    np.testing.assert_allclose(summary["observed_duration"], np.diff(gti, axis=1).sum(), rtol=0, atol=1e-12)
    np.testing.assert_allclose(summary["elapsed_duration"], gti[-1][1] - gti[0][0], rtol=0, atol=1e-12)
    arrays = record["arrays"]
    for name in table.colnames:
        expected_unit = u.Hz if name == "frequencies" else u.ct if name in {"counts", "counts_matrix", "count_profiles"} else u.s if name in {"time_centers", "exposure", "exposure_matrix", "exposure_profiles"} else u.ct / u.s if name in {"rate", "rate_error", "rate_matrix", "rate_error_matrix"} else u.dimensionless_unscaled
        assert u.Unit(table[name].unit or "") == expected_unit, f"Scientific column unit {name}"
    for name in {"counts", "counts_matrix", "count_profiles"} & arrays.keys():
        assert arrays[name].dtype.kind in "iu" and np.all(arrays[name] >= 0), name
    dt = record["input_snapshot"]["metadata"].get("dt")
    quantized = dt is not None and Decimal(str(dt)) > 0
    phase_edges = np.linspace(0, 1, nbin + 1)
    report = {"kind": kind, **source_report, "full_rows_checked": len(table)}
    measured = fixture["schema"] == MEASURED_SCHEMA
    if measured:
        from stingray.pulse.pulsar import ef_profile_stat, phase_exposure, pulse_phase, z_n_events

        relative = np.asarray(_relative_seconds(times, epoch), dtype=float)
        relative_gtis = np.asarray(_relative_seconds(gti, epoch), dtype=float)

        def direct_stingray_profile(frequency):
            phases = pulse_phase(relative, frequency)
            return phases, np.histogram(phases, phase_edges)[0]

        def direct_stingray_exposure(frequency, intervals):
            if not len(intervals):
                return np.zeros(nbin)
            window = phase_exposure(intervals[0, 0], intervals[-1, 1], 1/frequency,
                                    nbin=nbin, gti=intervals)
            return window * (np.diff(intervals).sum() / window.sum())
    if kind == "search":
        frequencies = np.linspace(settings["frequency_min"], settings["frequency_max"], settings["frequency_count"])
        np.testing.assert_array_equal(arrays["frequencies"], frequencies)
        assert arrays["count_profiles"].shape == arrays["exposure_profiles"].shape == (len(frequencies), nbin)
        statistics = []
        cosine, sine = [], []
        for index, frequency in enumerate(frequencies):
            profile = direct_counts(times, frequency, epoch, phase_edges)
            window = direct_exposure(gti, frequency, epoch, phase_edges)
            np.testing.assert_array_equal(arrays["count_profiles"][index], profile)
            np.testing.assert_allclose(arrays["exposure_profiles"][index], window, rtol=1e-11, atol=1e-10)
            assert bool(arrays["phase_exposure_uniform"][index]) == _uniform(window)
            if settings["method"] == "epoch_folding":
                statistics.append(direct_ef(profile))
            else:
                phases = phase_coordinates(times, frequency, epoch)
                cosine.append([float(np.cos(2 * np.pi * harmonic * phases).sum()) for harmonic in range(1, settings["nharm"] + 1)])
                sine.append([float(np.sin(2 * np.pi * harmonic * phases).sum()) for harmonic in range(1, settings["nharm"] + 1)])
                statistics.append(direct_z2(times, frequency, epoch, settings["nharm"]))
            if measured:
                direct_phases, direct_profile = direct_stingray_profile(frequency)
                np.testing.assert_array_equal(profile, direct_profile)
                direct_statistic = (ef_profile_stat(direct_profile) if settings["method"] == "epoch_folding"
                                    else z_n_events(direct_phases, settings["nharm"]))
                np.testing.assert_allclose(arrays["statistics"][index], direct_statistic, rtol=2e-12, atol=2e-10)
        np.testing.assert_allclose(arrays["statistics"], statistics, rtol=1e-10, atol=1e-8)
        if settings["method"] == "z2_n":
            np.testing.assert_allclose(arrays["harmonic_cos_sums"], cosine, rtol=1e-10, atol=1e-8)
            np.testing.assert_allclose(arrays["harmonic_sin_sums"], sine, rtol=1e-10, atol=1e-8)
        else:
            assert arrays["harmonic_cos_sums"].shape == arrays["harmonic_sin_sums"].shape == (len(frequencies), 0)
        references = verify_inference(record["inference"], arrays["statistics"], arrays["count_profiles"], arrays["exposure_profiles"], settings["method"], settings["nharm"], gti, frequencies, quantized=quantized)
        left = np.r_[-np.inf, arrays["statistics"][:-1]]
        right = np.r_[arrays["statistics"][1:], -np.inf]
        maxima = np.flatnonzero((arrays["statistics"] >= left) & (arrays["statistics"] > right))
        ranked = sorted(maxima, key=lambda index: (-arrays["statistics"][index], int(index)))[:20]
        assert len(record["candidates"]) == len(ranked)
        for rank, (candidate, index) in enumerate(zip(record["candidates"], ranked, strict=True), start=1):
            assert candidate == {"rank": rank, "index": int(index), "frequency": float(frequencies[index]), "statistic": float(arrays["statistics"][index]), "local_p_value": record["inference"]["local_p_values"][index], "local_probability_status": record["inference"]["local_probability_status"][index]}
        assert frequencies[0] <= fixture["frequency"] <= frequencies[-1]
        tolerance = 2 / summary["elapsed_duration"] + np.max(np.diff(frequencies))
        assert abs(record["candidates"][0]["frequency"] - fixture["frequency"]) <= tolerance
        report.update(frequencies_checked=len(frequencies), frequency_profile_cells_checked=len(frequencies) * nbin, event_frequency_pairs_checked=len(times) * len(frequencies), local_probability_references_checked=references, candidates_checked=len(ranked), best_sampled_frequency=record["candidates"][0]["frequency"], coherent_fixture_frequency=fixture["frequency"])
        if measured:
            for index in {0, int(ranked[0]), len(frequencies)-1}:
                np.testing.assert_allclose(arrays["exposure_profiles"][index],
                                           direct_stingray_exposure(frequencies[index], relative_gtis),
                                           rtol=2e-12, atol=2e-8)
            report.update(stingray_grid_statistics_checked=len(frequencies), stingray_exposure_trials_checked=3)
    else:
        np.testing.assert_array_equal(arrays["phase_edges"], phase_edges)
        np.testing.assert_array_equal(arrays["phase_centers"], (phase_edges[:-1] + phase_edges[1:]) / 2)
        profile = direct_counts(times, settings["frequency"], epoch, phase_edges)
        window = direct_exposure(gti, settings["frequency"], epoch, phase_edges)
        np.testing.assert_array_equal(arrays["counts"], profile)
        np.testing.assert_allclose(arrays["exposure"], window, rtol=1e-11, atol=1e-10)
        _verify_rates(arrays["counts"], arrays["exposure"], arrays["rate"], arrays["rate_error"], arrays["valid_exposure"])
        statistic = direct_ef(profile) if profile.sum() else 0.0
        np.testing.assert_allclose(record["statistic"], statistic, rtol=1e-12, atol=1e-12)
        if measured:
            direct_phases, direct_profile = direct_stingray_profile(settings["frequency"])
            np.testing.assert_array_equal(profile, direct_profile)
            np.testing.assert_allclose(record["statistic"], ef_profile_stat(direct_profile), rtol=2e-12, atol=2e-10)
            np.testing.assert_allclose(window, direct_stingray_exposure(settings["frequency"], relative_gtis),
                                       rtol=2e-12, atol=2e-8)
            report.update(stingray_phase_profile_cells_checked=nbin)
        references = verify_inference(record["inference"], [record["statistic"]], profile, window, "epoch_folding", 1, gti, [settings["frequency"]], quantized=quantized)
        report.update(phase_bins_checked=nbin, selected_photons_counted=int(profile.sum()), local_probability_references_checked=references)
        if kind == "phaseogram":
            relative_gti = _relative_seconds(gti, epoch)
            time_edges = np.linspace(relative_gti[0, 0], relative_gti[-1, 1], settings["nt"] + 1, dtype=float)
            np.testing.assert_array_equal(arrays["time_edges"], time_edges)
            np.testing.assert_array_equal(arrays["time_centers"], (time_edges[:-1] + time_edges[1:]) / 2)
            matrix, exposure = direct_phaseogram(times, gti, settings["frequency"], epoch, phase_edges, time_edges, time_edges_relative=True)
            np.testing.assert_array_equal(arrays["counts_matrix"], matrix)
            np.testing.assert_allclose(arrays["exposure_matrix"], exposure, rtol=1e-11, atol=1e-10)
            _verify_rates(matrix, arrays["exposure_matrix"], arrays["rate_matrix"], arrays["rate_error_matrix"], arrays["valid_exposure_matrix"])
            np.testing.assert_array_equal(matrix.sum(axis=0), arrays["counts"])
            np.testing.assert_allclose(exposure.sum(axis=0), arrays["exposure"], rtol=1e-11, atol=1e-10)
            if measured:
                direct_matrix = np.histogram2d(relative, direct_phases, bins=(time_edges, phase_edges))[0]
                np.testing.assert_array_equal(matrix, direct_matrix)
                for i, (start, stop) in enumerate(zip(time_edges[:-1], time_edges[1:], strict=True)):
                    clipped = np.column_stack((np.maximum(relative_gtis[:, 0], start), np.minimum(relative_gtis[:, 1], stop)))
                    nonempty = clipped[clipped[:, 1] > clipped[:, 0]]
                    np.testing.assert_allclose(exposure[i], direct_stingray_exposure(settings["frequency"], nonempty),
                                               rtol=2e-12, atol=2e-8)
                report.update(stingray_phaseogram_cells_checked=matrix.size)
            report.update(time_bins_checked=settings["nt"], phaseogram_cells_checked=matrix.size, zero_exposure_cells_checked=int(np.count_nonzero(exposure == 0)))
    return record, report


def verify_summary(summary, record):
    """Check display projections against complete independent export records."""
    if isinstance(summary, (str, Path)):
        summary = json.loads(Path(summary).read_text())
    kind = record["kind"].removeprefix("pulsar_")
    assert summary["schema"] == f"stingray-explorer.pulsar-{kind}-view.v1"
    assert summary["full_product_schema"] == record["schema"]
    for key in ("kind", "name", "result_id", "backend_session_id", "created_at", "source_event_list", "settings", "provenance", "algorithm", "input_summary", "warnings", "limitations", "public_api_calls", "candidates"):
        assert summary[key] == record[key], f"Display header changed: {key}"
    source = record["input_snapshot"]
    assert summary["input_snapshot"] == {
        "identity": source["identity"], "metadata": source["metadata"],
        "source_digest": source["source_digest"],
        "event_count": source["time"]["shape"][0],
        "gti_count": source["gti"]["shape"][0],
    }
    assert "time" not in summary["input_snapshot"]
    assert "gti" not in summary["input_snapshot"]
    display = summary["display"]
    for key in ("export_full_product_available", "full_record_verified", "preview_only"):
        assert display[key] is True
    expected_inference = dict(record["inference"])
    if kind == "search":
        count = len(record["arrays"]["frequencies"])
        base = np.rint(np.linspace(0, count - 1, min(count, 1024))).astype(int)
        indices = np.unique(np.r_[base, [candidate["index"] for candidate in record["candidates"]]])
        np.testing.assert_array_equal(display["frequency_indices"], indices)
        assert display["original_frequency_count"] == count
        assert display["displayed_frequency_count"] == len(indices)
        assert display["sampling"] == "evenly_spaced_original_indices_plus_candidates"
        assert set(summary["arrays"]) == {"frequencies", "statistics", "phase_exposure_uniform"}
        for key, values in summary["arrays"].items():
            np.testing.assert_array_equal(values, record["arrays"][key][indices], err_msg=key)
        for key in ("local_p_values", "local_log_p_values", "local_probability_status"):
            expected_inference[key] = [record["inference"][key][index] for index in indices]
    else:
        assert set(summary["arrays"]) == set(record["arrays"])
        for key, values in summary["arrays"].items():
            np.testing.assert_array_equal(values, record["arrays"][key], err_msg=key)
        shape = record["arrays"]["counts_matrix" if kind == "phaseogram" else "counts"].shape
        assert display["original_shape"] == display["displayed_shape"] == list(shape)
        assert display["sampling"] == "all_original_cells"
        assert summary["statistic"] == record["statistic"]
    assert summary["inference"] == expected_inference
    return {"kind": kind, "bounded_view_checked": True,
            "displayed_frequency_count": display.get("displayed_frequency_count"),
            "original_frequency_count": display.get("original_frequency_count")}


def validate_exports(fixture_path, baselines, paths, *, source_export_path=None, source_baseline_path=None, summaries=None):
    """Verify full pre-save products, any supplied format copies and views.

    ``baselines`` maps search/fold/phaseogram to JSON export paths; ``paths``
    maps each role to a possibly partial format-to-path mapping.  The frozen
    checker uses JSON-only before saving, then all formats after reopening.
    """
    assert set(baselines) == set(KINDS)
    assert set(paths) == set(KINDS)
    fixture_path = Path(fixture_path)
    fixture = json.loads(fixture_path.read_text())
    assert fixture["schema"] in (MEASURED_SCHEMA, "stingray-explorer.independent-pulsar-fixture.v1")
    assert fixture["photons"] == len(fixture["event_times"])
    records, products, copies, projections = {}, [], [], []
    for kind in KINDS:
        reference, metadata = read_export("json", baselines[kind])
        record, report = verify_product(kind, reference, metadata, fixture)
        records[kind] = record
        report["baseline"] = file_receipt(baselines[kind])
        products.append(report)
        assert set(paths[kind]).issubset(FORMATS) and paths[kind]
        for format_name, path in paths[kind].items():
            table, exported_metadata = read_export(format_name, path)
            assert_exact_export(reference, metadata, table, exported_metadata)
            copies.append({"kind": kind, "format": format_name,
                           "full_rows": len(table), "receipt": file_receipt(path)})
        if summaries is not None:
            projections.append(verify_summary(summaries[kind], record))
    identities = [record["source_event_list"] for record in records.values()]
    assert all(identity == identities[0] for identity in identities)
    digests = [record["input_snapshot"]["source_digest"] for record in records.values()]
    assert len(set(digests)) == 1
    reference_times = [record["settings"]["effective"]["reference_time"] for record in records.values()]
    assert len(set(reference_times)) == 1
    frequency = records["search"]["candidates"][0]["frequency"]
    assert records["fold"]["settings"]["effective"]["frequency"] == frequency
    assert records["phaseogram"]["settings"]["effective"]["frequency"] == frequency
    np.testing.assert_array_equal(records["fold"]["arrays"]["counts"], records["phaseogram"]["arrays"]["counts"])
    np.testing.assert_allclose(records["fold"]["arrays"]["exposure"], records["phaseogram"]["arrays"]["exposure"], rtol=0, atol=0)
    source_report = None
    if source_export_path is not None:
        source_report = verify_source_export(source_export_path, fixture, identities[0])
        if source_baseline_path is not None:
            source_report["continuity"] = assert_source_export_continuity(source_baseline_path, source_export_path, identities[0])
    return {
        "schema": "stingray-explorer.independent-pulsar-export-verification.v1",
        "status": "passed", "fixture": file_receipt(fixture_path),
        "source_event_count": len(fixture["event_times"]),
        "source_identity": identities[0], "source_digest": digests[0],
        "reference_time": reference_times[0], "candidate_handoff_frequency": frequency,
        "products": products, "exports": copies, "bounded_views": projections,
        "native_source_export": source_report,
        "scope": "All source photons/GTIs, direct histograms, analytic phase exposure, every search frequency, unbinned Fourier sums, candidate handoff, complete exports and supplied bounded views. Local probabilities remain conditional asymptotic references; global search significance is unavailable.",
    }


def _main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--fixture", required=True, type=Path)
    for kind in KINDS:
        parser.add_argument(f"--{kind}-baseline", required=True, type=Path)
        parser.add_argument(f"--{kind}-summary", type=Path)
    parser.add_argument("--directory", required=True, type=Path)
    parser.add_argument("--source-export", type=Path)
    parser.add_argument("--source-baseline", type=Path)
    parser.add_argument("--report", type=Path)
    arguments = parser.parse_args()
    baselines = {kind: getattr(arguments, f"{kind}_baseline") for kind in KINDS}
    paths = {kind: {format_name: arguments.directory / f"{kind}.{format_name}" for format_name in FORMATS} for kind in KINDS}
    summary_paths = {kind: getattr(arguments, f"{kind}_summary") for kind in KINDS}
    assert all(summary_paths.values()) or not any(summary_paths.values()), "Pass all three bounded-view summaries together"
    report = validate_exports(arguments.fixture, baselines, paths, source_export_path=arguments.source_export, source_baseline_path=arguments.source_baseline, summaries=summary_paths if all(summary_paths.values()) else None)
    encoded = json.dumps(report, indent=2, allow_nan=False)
    if arguments.report is not None:
        arguments.report.write_text(encoded + "\n")
    print(encoded)


if __name__ == "__main__":
    _main()
