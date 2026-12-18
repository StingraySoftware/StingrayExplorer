"""Portable adapters must retain scientific values, masks and source identity."""

from hashlib import sha256
import json

import numpy as np
import pytest

from services import explorer_tables as et
from services.io_utility_service import IOUtilityService
from services.state_manager import StateManager
from tests.test_io_utility_service import (
    file_grant_secret as file_grant_secret,
    make_grant,
)
from tests.test_verified_table import document


def example():
    table = document()
    for key, values in {
        "channel": [2**60 + 19, None],
        "count": [1, 2],
        "flag": [True, False],
        "time": [0.125, -0.0],
        "mixed": [1, 1.0],
    }.items():
        table["columns"][key] = values
        table["column_units"][key] = "s" if key == "time" else None
    table["metadata"]["result_id"] = "original"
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
    assert frame["channel"].tolist() == [2**60 + 19, None]
    assert frame["count"].sum() == 3
    assert np.signbit(frame["time"][1])
    assert frame.attrs["stingray_explorer"]["table"]["column_units"]["time"] == "s"
    result = et.from_pandas(frame)
    assert json.dumps(result, sort_keys=True) == json.dumps(table, sort_keys=True)
    frame["values"][0][0] = 100
    assert table["columns"]["values"][0][0] == 2**60 + 1
    with pytest.raises(ValueError, match="Changed table"):
        et.from_pandas(frame)


def test_pandas_changes_require_a_new_record_and_import_as_read_only(tmp_path):
    table = example()
    frame = et.to_pandas(table)
    frame["rate"] = frame["count"] / 2
    with pytest.raises(ValueError, match="Changed table"):
        et.from_pandas(frame)
    with pytest.raises(ValueError, match="distinct name"):
        et.from_pandas(frame, name="array")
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
    assert result["data"]["result_id"] != "original"
    assert et.read(path, digest)["columns"]["rate"] == [0.5, 1.0]


def test_pandas_rejects_lost_index_or_altered_identity():
    frame = et.to_pandas(example())
    with pytest.raises(ValueError, match="index"):
        et.from_pandas(frame.iloc[::-1])
    with pytest.raises(ValueError, match="unique"):
        et.from_pandas(frame[["count", "count"]])
    frame.attrs["stingray_explorer"]["table"]["metadata"]["result_id"] = "wrong"
    with pytest.raises(ValueError, match="metadata changed"):
        et.from_pandas(frame)


def test_adapter_export_is_bundled_source_only_and_exclusive(tmp_path):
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
    table["columns"]["row"] = [5.0, 3.0]
    table["column_units"]["row"] = "ct"
    variables, attrs = et._variables(table)
    assert attrs["row_dimension"] == "_row"
    assert variables["values"][0] == ["_row", "_row_0_1"]
    assert variables["values"][1].shape == (2, 2)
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
