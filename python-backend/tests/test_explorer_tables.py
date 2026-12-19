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
    from stingray import Lightcurve
    from tests.test_verified_table import export

    counts = np.array([4.0, 9.0, 0.0, 12.0])
    opts = {} if model == "poisson" else {"err": [0.1, 0.3, 0.4, 0.7]}
    dt = 2.0**-24
    curve = Lightcurve(
        (np.arange(4) + 0.5) * dt,
        counts,
        dt=dt,
        mjdref=58849.125,
        gti=[[0, 4 * dt]],
        err_dist=model,
        **opts,
    )
    curve.timesys = "TDB"
    curve.timeref = "SOLARSYSTEM"
    curve.ephem = "DE430"
    curve.input_frac_exp = np.array([1.0, 0.25, 1.0, 0.75])
    state = StateManager()
    state.add_lightcurve_data("flux", curve)
    path = tmp_path / "flux.json"
    result = export(IOUtilityService(state), "flux", path, None, "lightcurve")
    assert result["success"], result
    return et.read(path, result["data"]["sha256"])


@pytest.mark.parametrize("model", ["poisson", "gauss"])
def test_absolute_time_and_errors_round_trip_without_guessing_utc(tmp_path, model):
    from astropy.time import Time

    table = curve_table(tmp_path, model)
    series = et.to_timeseries(table)
    assert series.time.scale == "tdb"
    reference = Time(2458849.5, 0.125, format="jd", scale="tdb")
    seconds = (series.time - reference).sec
    np.testing.assert_allclose(
        seconds, (np.arange(4) + 0.5) / 2**24, atol=1e-11, rtol=0
    )
    assert len(set(series.time.mjd)) < 4  # single-float dates lose resolution
    np.testing.assert_array_equal(series["flux"].value, [4.0, 9.0, 0.0, 12.0])
    expected = [2.0, 6.0, 0.0, 4.0] if model == "poisson" else [0.1, 0.3, 0.4, 0.7]
    np.testing.assert_allclose(series["flux_err"].value, expected)
    assert et.from_timeseries(series) == table
    with pytest.raises(ValueError, match="Time coordinates"):
        et.from_timeseries(series[:2])
    series["flux"][0] *= 2
    with pytest.raises(ValueError, match="flux changed"):
        et.from_timeseries(series)


def test_refuse_ambiguous_clocks_or_bad_exposure(tmp_path):
    table = curve_table(tmp_path)
    for extra in [{"timesys": "RELATIVE"}, {"timesys": None}, {"mjdref": 0}]:
        with pytest.raises(ValueError, match="MJDREF"):
            et.to_timeseries({**table, "metadata": {**table["metadata"], **extra}})
    short = {**table["metadata"], "gti": [[0, 2**-23]]}
    with pytest.raises(ValueError, match="outside good times"):
        et.to_timeseries({**table, "metadata": short})
    table["columns"]["exposure_accepted"] = [True, False, True, True]
    table["column_units"]["exposure_accepted"] = None
    with pytest.raises(ValueError, match="rejected bins"):
        et.to_timeseries(table)


def test_optional_lightkurve_clock_and_identity(tmp_path):
    pytest.importorskip("lightkurve")
    table = curve_table(tmp_path)
    curve = et.to_lightkurve(table)
    assert curve.time.scale == "tdb"
    assert et.from_lightkurve(curve) == table


def test_utc_si_offsets_span_a_positive_leap_second(tmp_path):
    table = curve_table(tmp_path)
    table["metadata"].update(
        mjdref=57753, timesys="UTC", timeref="LOCAL", dt=1, gti=[[86398.5, 86402.5]]
    )
    table["columns"]["time"] = [86399.0, 86400.0, 86401.0, 86402.0]
    series = et.to_timeseries(table)
    assert series.time.isot.tolist() == [
        "2016-12-31T23:59:59.000",
        "2016-12-31T23:59:60.000",
        "2017-01-01T00:00:00.000",
        "2017-01-01T00:00:01.000",
    ]
    assert et.from_timeseries(series) == table
