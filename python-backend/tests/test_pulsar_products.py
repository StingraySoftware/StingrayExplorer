"""Focused product-contract regressions beyond the independent science suite."""

from copy import deepcopy
import gc
import weakref

from astropy.table import MaskedColumn, Table
import numpy as np
import pytest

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
from services.state_manager import StateManager
from tests.mission_rxte import geocentric_input, local_epoch_events
from tests.test_pulsar_service import event_state


def _photons():
    raw = local_epoch_events()
    events = raw.apply_mask((raw.time >= 0) & (raw.time < 16), inplace=False)
    events.gti = np.array([[0.0, 16.0]])
    assert len(events.time) == 581
    return events


def _identity(events):
    state = StateManager()
    state.add_event_data("photons", events)
    return {
        "name": "photons",
        "result_id": state.get_event_identity("photons"),
        "backend_session_id": state.session_id,
    }


def _record(kind="pulsar_fold", *, dt=None, geocentric=False):
    events = _photons()
    if dt is not None:
        events.time = np.floor(events.time / dt) * dt
        events.dt = dt
    if geocentric:
        events, _ = geocentric_input(events)
    identity = _identity(events)
    snapshot = capture_pulsar_source_snapshot(events, identity)
    request = {
        "event_list_name": "photons",
        "expected_event_list_id": identity["result_id"],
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
        backend_session_id=identity["backend_session_id"],
        request_dict=request,
        math_result=compute(events.time, events.gti, controls),
        source_snapshot=snapshot,
    )


def test_source_fingerprint_retains_extended_precision_and_ignores_padding():
    if np.finfo(np.longdouble).nmant <= np.finfo(float).nmant:
        pytest.skip("This native platform has no extra long-double precision")
    # Re-express a measured pair 14 native ticks apart at a clock origin
    # where binary64 aliases the two times but a wider ABI preserves them.
    events = _photons().apply_mask(np.array([496, 497]), inplace=False)
    assert np.diff(events.time).item() == 14 * 2**-20
    days = 2**21
    origin = np.longdouble(days) * 86400
    values = origin + events.time.astype(np.longdouble)
    np.testing.assert_array_equal(values - origin, events.time)
    assert float(values[0]) == float(values[1])
    events.time = values
    events.gti = events.gti.astype(np.longdouble) + origin
    events.mjdref -= days
    identity = _identity(events)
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
    state = event_state()
    events = state.get_event_data("photons")
    lineage = events.event_lineage
    lineage["parents"][0]["self"] = lineage
    with pytest.raises(ValueError, match="cyclic"):
        capture_pulsar_source_snapshot(events, _identity(events))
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
    events = event_state().get_event_data("photons")
    identity = _identity(events)
    value = capture_pulsar_source_snapshot(events, identity)
    narrower = capture_pulsar_source_snapshot(
        events.filter_energy_range([2, 8]), identity
    )
    parent = value["metadata"]["event_lineage"]["parents"][0]
    parent["source_digest"] = value["source_digest"]
    original = _snapshot_digest(value)
    value["source_digest"] = narrower["source_digest"]
    assert _snapshot_digest(value) == original
    parent["source_digest"] = narrower["source_digest"]
    assert _snapshot_digest(value) != original


def test_json_multidimensional_nulls_preserve_every_cell_and_axis():
    # Six one-second rows with five genuinely unexposed phase cells.
    events = _photons()
    gti = np.array([[0, 0.75], [1, 1.5], [2, 2.5], [3, 6]])
    result = compute_pulsar_phaseogram(
        events.time, gti, {"frequency": 1.0, "nbin": 4, "nt": 6, "reference_time": "0"}
    )
    values = result["arrays"]["rate_matrix"].reshape(2, 3, 4)
    mask = ~result["arrays"]["valid_exposure_matrix"].reshape(2, 3, 4)
    # Each complete phase cell spans 1/4 s, aligned with every GTI edge.
    edges = np.arange(25) / 4
    exposed = np.logical_or.reduce(
        [(edges[:-1] >= start) & (edges[:-1] < stop) for start, stop in gti]
    )
    counts = np.diff(np.searchsorted(events.time, edges))
    np.testing.assert_array_equal(mask.ravel(), ~exposed)
    np.testing.assert_array_equal(values[~mask], counts[exposed] * 4)
    assert np.count_nonzero(mask) == 5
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
    np.testing.assert_array_equal([v is None for v in reopened.flat], mask.ravel())
    np.testing.assert_array_equal(reopened[~mask].astype(float), values[~mask])
    assert any("5 masked" in warning for warning in warnings)


def test_clock_warnings_survive_projection_and_legacy_products_still_open():
    record = _record(geocentric=True)
    messages = [m for m in record["warnings"] if "TIMEREF" in m or "TIMESYS" in m]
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
