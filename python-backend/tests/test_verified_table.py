"""Authenticated native file choices and byte-preserving JSON table round trips."""

from decimal import Decimal
from fractions import Fraction
from hashlib import sha256
import json

import numpy as np
import pytest
from astropy.io import fits
from models.event_selection import EventSelection
from services.lightcurve_service import LightcurveService

from services.io_utility_service import IOUtilityService
from services.project_service import ProjectService
from services.spectrum_service import SpectrumService
from services.state_manager import StateManager
from services.verified_table import parse, MAX_BYTES
from tests.mission_rxte import load_observation, reference_events, OBSERVATION, SHA256
from tests.mission_session import grant as make_grant, grant_session as grant_session


def export(service, name, path, identity, kind="analysis_result"):
    return service.export_object(
        kind, name, path.suffix[1:], str(path), make_grant(path, "write"), identity
    )


@pytest.mark.parametrize("bins", [250_000, 262_144])
def test_export_receipt_counts_scalar_cells(tmp_path, grant_session, bins):
    grant_session.submit(_fast_curve_receipt, tmp_path, bins).result()


def _fast_curve_receipt(tmp_path, bins):
    state = StateManager()
    events = load_observation(state)
    start = float(events.gti[0, 0])
    dt = 1 / 8192
    end = start + bins * dt
    result = LightcurveService(state).create_lightcurve_from_event_list(
        "m82", dt, "fast", gti=[[start, end]]
    )
    assert result["success"], result["message"]
    service = IOUtilityService(state)
    path = tmp_path / "fast.json"
    original = state.get_lightcurve_data("fast").result_identity["result_id"]
    receipt = export(service, "fast", path, original, "lightcurve")
    assert receipt["success"], receipt["message"]
    raw = path.read_bytes()
    assert len(raw) < MAX_BYTES
    data = receipt["data"]
    assert data["verified"] and data["sha256"] == sha256(raw).hexdigest()
    columns = json.loads(raw)["columns"]
    assert set(columns) == {"time", "counts"}
    edges = start + dt * np.arange(bins + 1)
    np.testing.assert_array_equal(columns["time"], edges[:-1] + dt / 2)
    counts = np.diff(np.searchsorted(reference_events().time, edges))
    np.testing.assert_array_equal(columns["counts"], counts)
    imported = service.import_verified_table(
        str(path), make_grant(path, "read"), data["sha256"], "copy"
    )
    if bins == 250_000:
        assert imported["success"], imported["message"]
        assert not data.get("import_limitation")
    else:
        assert not imported["success"] and not state.get_analysis_result()
        assert "500,000 scalar cells" in data["import_limitation"]
        assert data["import_limitation"] in imported["message"]
    assert path.read_bytes() == raw


def test_power_table_verified_even_after_project_reopen(tmp_path, grant_session):
    grant_session.submit(_round_trip, tmp_path).result()


def _round_trip(tmp_path):
    state = StateManager()
    service = IOUtilityService(state)
    load_observation(state)
    ev = reference_events()
    a = ev.gti[0, 0]
    selection = EventSelection(time_intervals=[(a, a + 16)])
    binned = LightcurveService(state).create_lightcurve_from_event_list(
        "m82", 0.125, "counts", selection=selection
    )
    assert binned["success"], binned
    counts = np.diff(np.searchsorted(ev.time, a + np.arange(129) / 8))
    np.testing.assert_array_equal(state.get_lightcurve_data("counts").counts, counts)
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
        state.add_analysis_result("copy", state.get_analysis_result("copy"))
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
    """Two 2 s integrations, RXTE PCA M82 PI [16,19), in the common GTI."""
    events = reference_events()
    edges = events.gti[0, 0] + 2 * np.arange(3)
    photons = events.time[(events.pi >= 16) & (events.pi < 19)]
    cuts = np.searchsorted(photons, edges)
    assert np.diff(cuts).tolist() == [1, 2]
    # Integer nanoseconds are a storage convention, not a claim about
    # absolute clock accuracy. Keep absent second arrivals as nulls.
    times = []
    for a, b in zip(cuts[:-1], cuts[1:], strict=True):
        ns = [round(Fraction(*t.as_integer_ratio()) * 10**9) for t in photons[a:b]]
        times.append(ns + [None] * (2 - len(ns)))
    assert times[0][0] != int(float(times[0][0]))
    with fits.open(OBSERVATION) as hdus:
        hdr = hdus["XTE_SE"].header
        epoch = str(Decimal(str(hdr["MJDREFI"])) + Decimal(str(hdr["MJDREFF"])))
    np.testing.assert_array_equal(edges.astype(float), edges)
    return dict(
        schema="stingray-explorer.tabular.v1",
        object_type="analysis_result",
        object_name="m82_arrivals",
        row_count=2,
        columns={"arrival_ns": times},
        column_units={"arrival_ns": "ns"},
        metadata={
            "clock": {
                "mjdref": epoch,
                "timesys": events.timesys,
                "timeref": events.timeref,
            },
            "source_sha256": SHA256,
            "pi_range": [16, 19],
            "edges_s": edges.astype(float).tolist(),
        },
    )


def test_wrong_grant_and_changed_bytes_leave_no_record(tmp_path, grant_session):
    grant_session.submit(_import_changes, tmp_path).result()


def _import_changes(tmp_path):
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
    assert column["unit"] == "ns"
    assert str(503797846029726982) in column["preview"] and "null" in column["preview"]
    assert "49353.000696574074" in result["data"]["metadata_preview"]


@pytest.mark.parametrize(
    "change",
    ["rows", "boolean", "shape", "units", "schema", "infinity", "private", "cell"],
)
def test_malformed_even_with_matching_hash(change):
    source = document()
    if change == "rows":
        source["row_count"] -= 1
    elif change == "boolean":
        source["row_count"] = True
    elif change == "shape":
        source["columns"]["arrival_ns"][0].pop()
    elif change == "units":
        source["column_units"].clear()
    elif change == "schema":
        source["schema"] = "unknown"
    elif change == "infinity":
        source["metadata"]["edges_s"][0] = float("inf")
    elif change == "private":
        source["metadata"]["file_grant"] = None
    elif change == "cell":
        source["columns"]["arrival_ns"][0][1] = {}
    raw = json.dumps(source).encode()
    with pytest.raises(ValueError):
        parse(raw, sha256(raw).hexdigest())


def test_duplicate_keys_and_large_input():
    source = document()
    data = json.dumps(source).encode()
    duplicate = b'{"schema":' + json.dumps(source["schema"]).encode() + b"," + data[1:]
    for raw in (duplicate, data.ljust(MAX_BYTES + 1)):
        with pytest.raises(ValueError):
            parse(raw, sha256(raw).hexdigest())
