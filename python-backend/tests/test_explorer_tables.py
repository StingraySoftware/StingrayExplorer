"""Portable adapters must retain scientific values, masks and source identity."""

from hashlib import sha256
import json

import numpy as np
import pytest

from services import explorer_tables as et
from services.io_utility_service import IOUtilityService
from services.state_manager import StateManager
from tests.mission_session import grant as make_grant, grant_session as grant_session
from tests.test_verified_table import document


def example():
    table = document()
    arrivals = table["columns"]["arrival_ns"]
    edges = table["metadata"]["edges_s"]
    counts = [sum(value is not None for value in row) for row in arrivals]
    columns = table["columns"]
    columns["single_ns"] = [
        row[0] if count == 1 else None
        for count, row in zip(counts, arrivals, strict=True)
    ]
    columns["count"] = counts
    columns["single"] = [count == 1 for count in counts]
    # Signed offsets before the final right edge include negative zero.
    columns["time"] = [-(edges[-1] - t) for t in edges[1:]]
    columns["mixed"] = [counts[0], float(counts[1])]
    table["column_units"].update(
        single_ns="ns", count="ct", single=None, time="s", mixed="ct"
    )
    return table


def test_pandas_preserves_exact_nullable_integers_nested_values_and_units(tmp_path):
    table = example()
    raw = json.dumps(table).encode()
    path = tmp_path / "source.json"
    path.write_bytes(raw)
    digest = sha256(raw).hexdigest()
    with pytest.raises(ValueError, match="SHA-256"):
        et.read(path, "0" * 64)
    frame = et.to_pandas(et.read(path, digest.upper()))
    assert frame["single_ns"].tolist() == [503797846029726982, None]
    assert frame["count"].sum() == 3
    assert np.signbit(frame["time"][1])
    assert frame.attrs["stingray_explorer"]["table"]["column_units"]["time"] == "s"
    result = et.from_pandas(frame)
    assert json.dumps(result, sort_keys=True) == json.dumps(table, sort_keys=True)
    frame["arrival_ns"][0][0] = frame["arrival_ns"][1][0]
    assert table["columns"]["arrival_ns"][0][0] == 503797846029726982
    with pytest.raises(ValueError, match="Changed table"):
        et.from_pandas(frame)


def test_pandas_changes_require_a_new_record_and_import_as_read_only(
    tmp_path, grant_session
):
    grant_session.submit(_derived_rates, tmp_path).result()


def _derived_rates(tmp_path):
    table = example()
    frame = et.to_pandas(table)
    frame["rate"] = frame["count"] / 2
    with pytest.raises(ValueError, match="Changed table"):
        et.from_pandas(frame)
    with pytest.raises(ValueError, match="distinct name"):
        et.from_pandas(frame, name=table["object_name"])
    derived = et.from_pandas(
        frame,
        name="rates",
        units={**table["column_units"], "rate": "ct / s"},
        operation="Divide counts by 2 seconds",
    )
    assert "result_id" not in derived["metadata"]
    assert derived["metadata"]["source"]["table"]["metadata"] == table["metadata"]
    raw, digest = et.encode(derived)
    path = tmp_path / "rates.json"
    path.write_bytes(raw)
    service = IOUtilityService(StateManager())
    result = service.import_verified_table(
        str(path), make_grant(path, "read"), digest, "rates"
    )
    assert result["success"], result
    assert (
        result["data"]["result_id"]
        and result["data"]["provenance"]["input_source"]["sha256"] == digest
    )
    assert et.read(path, digest)["columns"]["rate"] == [0.5, 1.0]


def test_pandas_rejects_lost_index_or_altered_identity():
    frame = et.to_pandas(example())
    with pytest.raises(ValueError, match="index"):
        et.from_pandas(frame.iloc[::-1])
    with pytest.raises(ValueError, match="unique"):
        et.from_pandas(frame[["count", "count"]])
    frame.attrs["stingray_explorer"]["table"]["metadata"]["source_sha256"] = "wrong"
    with pytest.raises(ValueError, match="metadata changed"):
        et.from_pandas(frame)


def test_adapter_export_is_bundled_source_only_and_exclusive(tmp_path, grant_session):
    grant_session.submit(_adapter, tmp_path).result()


def _adapter(tmp_path):
    from pathlib import Path

    service = IOUtilityService(StateManager())
    target = tmp_path / "explorer_tables.py"
    wrong = tmp_path / "other.py"
    bad = tmp_path / "not-python.json"
    assert not service.export_table_adapter(str(target), make_grant(wrong, "write"))[
        "success"
    ]
    assert not service.export_table_adapter(str(bad), make_grant(bad, "write"))[
        "success"
    ]
    assert not list(tmp_path.iterdir())
    grant = make_grant(target, "write")
    result = service.export_table_adapter(str(target), grant)
    assert result["success"], result
    assert target.read_bytes() == Path(et.__file__).read_bytes()
    assert result["data"]["sha256"] == sha256(target.read_bytes()).hexdigest()
    assert not service.export_table_adapter(str(target), grant)["success"]
    assert target.read_bytes() == Path(et.__file__).read_bytes()


def test_xarray_variable_projection_preserves_cells_and_avoids_name_collisions():
    table = example()
    table["columns"]["row"] = table["columns"]["count"].copy()
    table["column_units"]["row"] = "ct"
    variables, attrs = et._variables(table)
    assert attrs["row_dimension"] == "_row"
    assert variables["arrival_ns"][0] == ["_row", "_row_0_1"]
    assert variables["arrival_ns"][1].shape == (2, 2)
    assert variables["count"][1].dtype == np.dtype("int64")
    for key, (dims, values, fields) in variables.items():
        assert dims[0] == "_row"
        assert fields["units"] == table["column_units"][key]
        assert json.dumps(values.tolist()) == json.dumps(table["columns"][key])
    columns = {key: value[1].tolist() for key, value in variables.items()}
    assert et._restore(attrs["stingray_explorer"], columns, "xarray") == table


def test_optional_xarray_in_memory_round_trip():
    pytest.importorskip("xarray")
    table = example()
    dataset = et.to_xarray(table)
    assert dataset.sizes["row"] == 2
    assert dataset["time"].attrs["units"] == "s"
    assert et.from_xarray(dataset) == table
    dataset["count"] = dataset["count"] * 2
    with pytest.raises(ValueError, match="Changed table"):
        et.from_xarray(dataset)
    derived = et.from_xarray(
        dataset, name="double", units=table["column_units"], operation="Double counts"
    )
    assert derived["columns"]["count"] == [2, 4]


def curve_table(tmp_path, model="poisson"):
    """Read the measured partial first M82 bin, then export via a native grant."""
    from astropy.io import fits
    from services.lightcurve_service import LightcurveService
    from tests.mission_rxte import partial_first_bin, reference_events
    from tests.test_verified_table import export

    events = reference_events()
    curve = partial_first_bin(bins=16)
    cols = [
        fits.Column(name="TIME", format="D", unit="s", array=curve.time),
        fits.Column(name="COUNTS", format="D", unit="count", array=curve.counts),
        fits.Column(name="FRACEXP", format="D", array=curve.frac_exp),
    ]
    if model == "gauss":
        # Measured counts with the upper Gehrels approximation as supplied sigma.
        cols.append(
            fits.Column(
                name="ERROR",
                format="D",
                unit="count",
                array=1 + np.sqrt(curve.counts + 0.75),
            )
        )
    hdu = fits.BinTableHDU.from_columns(cols, name="RATE")
    hdu.header.update(
        TIMESYS=events.timesys,
        TIMEREF=events.timeref,
        TIMEUNIT="s",
        TIMEPIXR=0.5,
        TIMEDEL=curve.dt,
        MJDREF=float(events.mjdref),
        PLEPHEM=events.ephem,
        TELESCOP=events.mission,
        INSTRUME=events.instr,
    )
    gti = fits.BinTableHDU.from_columns(
        [
            fits.Column(name=key, unit="s", format="D", array=curve.gti[:, i])
            for i, key in enumerate(("START", "STOP"))
        ],
        name="GTI",
    )
    source = tmp_path / "m82.lc"
    fits.HDUList([fits.PrimaryHDU(), hdu, gti]).writeto(source, checksum=True)
    state = StateManager()
    loaded = LightcurveService(state).load_lightcurve_file(
        str(source),
        make_grant(source, "read"),
        "flux",
        hdu=1,
        rate_column="COUNTS",
        fracexp_limit=0.5,
    )
    assert loaded["success"], loaded
    assert state.get_lightcurve_data("flux").err_dist == model
    path = tmp_path / "flux.json"
    result = export(
        IOUtilityService(state), "flux", path, loaded["data"]["result_id"], "lightcurve"
    )
    assert result["success"], result
    return et.read(path, result["data"]["sha256"])


@pytest.fixture(scope="module")
def timed_table(tmp_path_factory, grant_session):
    return grant_session.submit(curve_table, tmp_path_factory.mktemp("timed")).result()


@pytest.mark.parametrize("model", ["poisson", "gauss"])
def test_absolute_time_and_errors_round_trip_without_guessing_utc(
    tmp_path, model, grant_session
):
    from astropy.time import Time
    from tests.mission_rxte import partial_first_bin

    table = grant_session.submit(curve_table, tmp_path, model).result()
    series = et.to_timeseries(table)
    assert series.time.scale == "tdb"
    original = partial_first_bin(bins=16)
    # Calculate separately in two-part days, without rounding to one MJD.
    times = original.time.astype(float)
    whole, sub = np.divmod(times, 86400)
    reference = Time(
        float(original.mjdref) + whole, sub / 86400, format="mjd", scale="tdb"
    )
    np.testing.assert_allclose((series.time - reference).sec, 0, atol=1e-11, rtol=0)
    np.testing.assert_array_equal(
        series["flux"].value, original.counts / original.frac_exp
    )
    sigma = (
        np.sqrt(original.counts)
        if model == "poisson"
        else 1 + np.sqrt(original.counts + 0.75)
    )
    np.testing.assert_allclose(
        series["flux_err"].value, sigma / original.frac_exp, rtol=1e-14
    )
    assert et.from_timeseries(series) == table
    with pytest.raises(ValueError, match="Time coordinates"):
        et.from_timeseries(series[:2])
    series["flux"][np.argmax(original.counts)] *= 2
    with pytest.raises(ValueError, match="flux changed"):
        et.from_timeseries(series)


def test_refuse_ambiguous_clocks_or_bad_exposure(timed_table):
    from copy import deepcopy

    table = deepcopy(timed_table)
    for extra in [{"timesys": "RELATIVE"}, {"timesys": None}, {"mjdref": 0}]:
        with pytest.raises(ValueError, match="MJDREF"):
            et.to_timeseries({**table, "metadata": {**table["metadata"], **extra}})
    short = deepcopy(table)
    short["metadata"]["gti"][0][1] = table["columns"]["time"][-1]
    with pytest.raises(ValueError, match="outside good times"):
        et.to_timeseries(short)
    table["columns"]["exposure_accepted"][1] = False
    with pytest.raises(ValueError, match="rejected bins"):
        et.to_timeseries(table)


@pytest.mark.parametrize(
    "damage",
    ["width_unit", "gti_unit", "fraction_unit", "overlap", "mixed_integer", "boolean"],
)
def test_timed_adapter_refuses_inconsistent_measurements(timed_table, damage):
    from copy import deepcopy

    table = deepcopy(timed_table)
    meta = table["metadata"]
    cols = table["columns"]
    if damage == "width_unit":
        meta["dt_unit"] = "ms"
    elif damage == "gti_unit":
        meta["gti_time_unit"] = "d"
    elif damage == "fraction_unit":
        table["column_units"]["input_frac_exp"] = "s"
    elif damage == "overlap":
        cols["time"][1] -= meta["dt"] / 2
    elif damage == "mixed_integer":
        cols["counts"][0] = document()["columns"]["arrival_ns"][0][0]
    elif damage == "boolean":
        cols["counts"][0] = True
    with pytest.raises(ValueError):
        et.to_timeseries(table)


def test_optional_lightkurve_clock_and_identity(timed_table):
    pytest.importorskip("lightkurve")
    curve = et.to_lightkurve(timed_table)
    assert curve.time.scale == "tdb"
    assert et.from_lightkurve(curve) == timed_table


def _timing_projection(tmp_path, mission):
    from stingray import Lightcurve
    from tests.mission_astrosat import crab_events
    from tests.mission_rxte import reference_events
    from tests.test_verified_table import export

    if mission == "rxte":
        events = reference_events()
        first = events.time[np.searchsorted(events.time, events.gti[0, 0])]
        # Only a floating point serialization check around a measured photon.
        # This grid is finer than the PCA time resolution.
        dt = np.spacing(float(first))
        centers = float(first) + np.arange(-1, 3) * dt
        relative = events.time - first
        counts = np.histogram(relative, bins=(np.arange(5) - 1.5) * dt)[0]
        gti = events.gti.astype(float)
    else:
        events = crab_events()
        # The excerpt has no GTI. Exercise its UTC offsets only.
        dt = 1 / 8
        edges = float(events.time[0]) + np.arange(5) * dt
        centers = edges[:-1] + dt / 2
        counts = np.diff(np.searchsorted(events.time, edges))
        gti = None
    curve = Lightcurve(
        centers, counts, dt=dt, gti=gti, mjdref=float(events.mjdref), skip_checks=True
    )
    curve.timesys = events.timesys
    curve.timeref = events.timeref
    curve.ephem = events.ephem
    state = StateManager()
    state.add_lightcurve_data("timings", curve)
    path = tmp_path / "clock.json"
    result = export(IOUtilityService(state), "timings", path, None, "lightcurve")
    assert result["success"], result
    return et.read(path, result["data"]["sha256"])


def test_adjacent_m82_clock_values_remain_distinct(tmp_path, grant_session):
    table = grant_session.submit(_timing_projection, tmp_path, "rxte").result()
    series = et.to_timeseries(table)
    dt = table["metadata"]["dt"]
    assert dt == 2**-24
    assert len(set(series.time.mjd)) < 4
    np.testing.assert_allclose(
        (series.time - series.time[0]).sec, np.arange(4) * dt, atol=1e-11, rtol=0
    )
    assert et.from_timeseries(series) == table


def test_utc_si_offsets_span_positive_leap_seconds(tmp_path, grant_session):
    from datetime import datetime, timedelta

    table = grant_session.submit(_timing_projection, tmp_path, "astrosat").result()
    assert table["metadata"]["mjdref"] == 55197
    assert table["metadata"].get("gti") is None
    series = et.to_timeseries(table)
    assert series.time.scale == "utc"
    # Elapsed SI seconds from 2010 to the 2022 excerpt include three leap
    # seconds (2012, 2015, 2016). datetime counts civil days of 86400 s.
    expected = [
        datetime(2010, 1, 1) + timedelta(seconds=t - 3)
        for t in table["columns"]["time"]
    ]
    assert series.time.to_datetime().tolist() == expected
    assert et.from_timeseries(series) == table
