"""Authenticated native file choices and byte-preserving JSON table round trips."""

from hashlib import sha256
import json

import numpy as np
import pytest
from stingray import Lightcurve

from services.io_utility_service import IOUtilityService
from services.project_service import ProjectService
from services.spectrum_service import SpectrumService
from services.state_manager import StateManager
from services.verified_table import parse, MAX_BYTES
from tests.test_io_utility_service import (
    file_grant_secret as file_grant_secret,
    make_grant,
)


def export(service, name, path, identity, kind="analysis_result"):
    return service.export_object(
        kind, name, path.suffix[1:], str(path), make_grant(path, "write"), identity
    )


def test_power_table_verified_even_after_project_reopen(tmp_path):
    state = StateManager()
    service = IOUtilityService(state)
    counts = np.random.default_rng(42).poisson(25, 128)
    curve = Lightcurve((np.arange(128) + 0.5) / 8, counts, dt=0.125, gti=[[0, 16]])
    state.add_lightcurve_data("counts", curve)
    power = SpectrumService(state).create_power_spectrum(
        lightcurve_name="counts", norm="leahy", output_name="raw"
    )
    assert power["success"], power
    original = tmp_path / "periodogram.json"
    original_id = power["data"]["result_id"]
    receipt = export(service, "raw", original, original_id, "spectrum")
    assert receipt["success"], receipt
    digest = sha256(original.read_bytes()).hexdigest()
    assert receipt["data"]["sha256"] == digest
    table = json.loads(original.read_bytes())
    expected = 2 * abs(np.fft.rfft(counts)[1:-1]) ** 2 / counts.sum()
    np.testing.assert_allclose(table["columns"]["power"], expected)
    assert original_id in json.dumps(table["metadata"])
    read = make_grant(original, "read")
    result = service.import_verified_table(str(original), read, digest.upper(), "copy")
    assert result["success"], result
    snapshot = result["data"]
    identity = snapshot["provenance"]["result_id"]
    assert identity != original_id
    assert snapshot["provenance"]["input_source"]["sha256"] == digest
    assert not service.import_verified_table(str(original), read, digest, "copy")[
        "success"
    ]
    assert not service.inspect_verified_table("copy", original_id)["success"]
    with pytest.raises(ValueError, match="cannot be replaced"):
        state.add_analysis_result("copy", {"power": [0]})
    entries = service.list_exportable_objects()["data"]["objects"]
    item = next(row for row in entries if row["name"] == "copy")
    assert item["result_id"] == identity and item["kind"] == "verified_table"
    assert item["formats"] == ["json"] and item["row_count"] == 63
    project = tmp_path / "saved.srproj"
    saved = ProjectService(state).save(
        str(project), make_grant(project, "write"), {}, None
    )
    assert saved["success"], saved
    restored = StateManager()
    opened = ProjectService(restored).reopen(str(project), make_grant(project, "read"))
    assert opened["success"], opened
    reopened = IOUtilityService(restored)
    assert reopened.inspect_verified_table("copy", identity)["data"] == snapshot
    for target, wrong in [
        ("bad.json", original_id),
        ("bad.csv", identity),
        ("unnamed.json", None),
    ]:
        path = tmp_path / target
        assert not export(reopened, "copy", path, wrong)["success"]
        assert not path.exists()
    copy = tmp_path / "copy.json"
    response = export(reopened, "copy", copy, identity)
    assert response["success"], response
    assert copy.read_bytes() == original.read_bytes()
    assert not export(reopened, "copy", copy, identity)["success"]
    assert copy.read_bytes() == original.read_bytes()
    restored.get_analysis_result("copy")["document"] += " "
    assert not reopened.inspect_verified_table("copy", identity)["success"]
    assert not export(reopened, "copy", tmp_path / "corrupt.json", identity)["success"]
    bad = tmp_path / "corrupt.srproj"
    assert not ProjectService(restored).save(
        str(bad), make_grant(bad, "write"), {}, None
    )["success"]
    assert not bad.exists()


def document():
    return dict(
        schema="stingray-explorer.tabular.v1",
        object_type="analysis_result",
        object_name="array",
        row_count=2,
        columns={"values": [[2**60 + 1, None], [4, 5]]},
        column_units={"values": "ct"},
        metadata={"clock": {"mjdref": "58000.123456789012345"}},
    )


def test_wrong_grant_and_changed_bytes_leave_no_record(tmp_path):
    state = StateManager()
    service = IOUtilityService(state)
    path = tmp_path / "arrays.json"
    raw = json.dumps(document()).encode()
    path.write_bytes(raw)
    digest = sha256(raw).hexdigest()
    assert not service.import_verified_table(
        str(path), make_grant(path, "write"), digest, "saved"
    )["success"]
    path.write_bytes(raw + b" ")
    assert not service.import_verified_table(
        str(path), make_grant(path, "read"), digest, "saved"
    )["success"]
    assert not state.get_analysis_result()
    path.write_bytes(raw)
    result = service.import_verified_table(
        str(path), make_grant(path, "read"), digest, "saved"
    )
    assert result["success"], result
    column = result["data"]["columns"][0]
    assert column["unit"] == "ct"
    assert str(2**60 + 1) in column["preview"] and "null" in column["preview"]
    assert "58000.123456789012345" in result["data"]["metadata_preview"]


@pytest.mark.parametrize(
    "change",
    [
        {"row_count": 1},
        {"row_count": True},
        {"columns": {"values": [[1, 2], [3]]}},
        {"column_units": {}},
        {"schema": "unknown"},
        {"metadata": {"bad": float("inf")}},
        {"metadata": {"file_grant": "invalid"}},
        {"columns": {"values": [{}, {}]}},
    ],
)
def test_malformed_even_with_matching_hash(change):
    raw = json.dumps({**document(), **change}).encode()
    with pytest.raises(ValueError):
        parse(raw, sha256(raw).hexdigest())


def test_duplicate_keys_and_large_input():
    for raw in (b'{"schema":"x","schema":"y"}', b" " * (MAX_BYTES + 1)):
        with pytest.raises(ValueError):
            parse(raw, sha256(raw).hexdigest())
