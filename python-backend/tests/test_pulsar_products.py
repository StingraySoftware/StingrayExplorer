"""Focused product-contract regressions beyond the independent science suite."""

from copy import deepcopy
import gc
import weakref

from astropy.table import MaskedColumn, Table
import numpy as np
import pytest
from stingray import EventList

from services.io_utility_service import _json_export_payload
from services.pulsar_math import compute_pulsar_fold, compute_pulsar_phaseogram
from services.pulsar_products import (
    _snapshot_digest,
    build_pulsar_record,
    build_pulsar_view,
    capture_pulsar_source_snapshot,
    validate_pulsar_product,
    validate_pulsar_view,
)


def _record(kind="pulsar_fold", *, dt=0):
    events = EventList(time=np.arange(256, dtype=float) / 16, gti=[[0, 16]], dt=dt)
    snapshot = capture_pulsar_source_snapshot(
        events,
        {"name": "photons", "result_id": "source-id", "backend_session_id": "session"},
    )
    request = {
        "event_list_name": "photons",
        "expected_event_list_id": "source-id",
        "output_name": "product",
        "reference_time": "0",
        "nbin": 8,
        "frequency": 1.0,
    }
    if kind == "pulsar_phaseogram":
        request["nt"] = 4
    controls = {
        key: value
        for key, value in request.items()
        if key not in {"event_list_name", "expected_event_list_id", "output_name"}
    }
    compute = (
        compute_pulsar_phaseogram
        if kind == "pulsar_phaseogram"
        else compute_pulsar_fold
    )
    return build_pulsar_record(
        kind=kind,
        name="product",
        backend_session_id="session",
        request_dict=request,
        math_result=compute(events.time, events.gti, controls),
        source_snapshot=snapshot,
    )


def test_source_fingerprint_retains_extended_precision_and_ignores_padding():
    if np.finfo(np.longdouble).nmant <= np.finfo(float).nmant:
        pytest.skip("This native platform has no extra long-double precision")
    origin = np.longdouble("1000000000")
    values = origin + np.array(["0.0000000001", "0.0000000002"], dtype=np.longdouble)
    assert float(values[0]) == float(values[1])
    events = EventList(
        time=values, gti=np.array([[origin, origin + 1]], dtype=np.longdouble)
    )
    identity = {"name": "precise", "result_id": "id", "backend_session_id": "session"}
    first = capture_pulsar_source_snapshot(events, identity)
    second = capture_pulsar_source_snapshot(deepcopy(events), identity)
    assert first["source_digest"] == second["source_digest"]
    assert first["time"].dtype == values.dtype
    assert first["time"][0] != first["time"][1]
    events.time[0] = events.time[1]
    assert (
        capture_pulsar_source_snapshot(events, identity)["source_digest"]
        != first["source_digest"]
    )


def test_native_metadata_cycle_is_refused_before_deepcopy():
    events = EventList(time=[0.25], gti=[[0, 1]])
    lineage = {}
    lineage["self"] = lineage
    events.event_lineage = lineage
    with pytest.raises(ValueError, match="cyclic"):
        capture_pulsar_source_snapshot(
            events,
            {"name": "photons", "result_id": "id", "backend_session_id": "session"},
        )
    assert events.event_lineage is lineage


def test_validation_cache_keeps_only_value_fingerprints():
    record = _record()
    array = weakref.ref(record["arrays"]["counts"])
    validate_pulsar_product(record)
    del record
    gc.collect()
    assert array() is None


def test_actual_phaseogram_projection_reports_the_full_heatmap_shape():
    record = _record("pulsar_phaseogram")
    view = build_pulsar_view(record)
    assert view["display"]["original_shape"] == [4, 8]
    assert view["display"]["displayed_shape"] == [4, 8]
    assert np.asarray(view["arrays"]["counts_matrix"]).shape == (4, 8)
    assert "time" not in view["input_snapshot"]
    validate_pulsar_view(view, record)


def test_quantized_clock_alias_is_descriptive_and_has_no_continuous_null_p_value():
    record = _record(dt=1 / 16)
    assert record["inference"]["local_p_values"] == [None]
    assert record["inference"]["local_log_p_values"] == [None]
    assert record["inference"]["local_probability_status"] == [
        "unavailable_quantized_event_times"
    ]
    assert any("quantized" in warning for warning in record["warnings"])
    validate_pulsar_view(build_pulsar_view(record))


def test_nested_lineage_digest_is_part_of_the_scientific_fingerprint():
    value = {
        "source_digest": "self",
        "metadata": {"parents": [{"source_digest": "first"}]},
    }
    original = _snapshot_digest(value)
    value["source_digest"] = "ignored self field"
    assert _snapshot_digest(value) == original
    value["metadata"]["parents"][0]["source_digest"] = "second"
    assert _snapshot_digest(value) != original


def test_json_multidimensional_nulls_preserve_every_cell_and_axis():
    values = np.arange(24, dtype=float).reshape(2, 3, 4)
    mask = values % 5 == 0
    table = Table()
    table["cells"] = MaskedColumn(values, mask=mask)
    warnings = []
    payload = _json_export_payload(
        table,
        object_type="analysis_result",
        object_name="cells",
        warnings_out=warnings,
    )
    reopened = np.asarray(payload["columns"]["cells"], dtype=object)
    assert reopened.shape == values.shape
    assert sum(value is None for value in reopened.flat) == np.count_nonzero(mask)
    np.testing.assert_array_equal(reopened[~mask].astype(float), values[~mask])
    assert any("5 masked" in warning for warning in warnings)


def test_clock_warnings_survive_projection_and_legacy_products_still_open():
    record = _record()
    messages = [m for m in record["warnings"] if "TIMEREF" in m or "MJDREF" in m]
    assert len(messages) == 2
    view = build_pulsar_view(record)
    assert all(m in view["warnings"] for m in messages)
    for product, validate in [
        (record, validate_pulsar_product),
        (view, validate_pulsar_view),
    ]:
        altered = deepcopy(product)
        altered["warnings"].remove(messages[0])
        with pytest.raises(ValueError, match="warnings"):
            validate(altered)
        del altered["provenance"]["clock_policy"]
        validate(altered)
