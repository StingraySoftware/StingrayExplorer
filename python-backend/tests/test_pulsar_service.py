"""Backend contract and publication tests for real native Pulsar products."""

from copy import deepcopy

import numpy as np
import pytest
from pydantic import ValidationError
from stingray import EventList

from models.pulsar import (
    PulsarFoldRequest,
    PulsarPhaseogramRequest,
    PulsarSearchRequest,
)
from services.pulsar_service import PulsarService, compute_pulsar
from services.state_manager import StateManager


def event_state():
    state = StateManager()
    # Independently declared fixture: four photons per coherent period,
    # uneven exposure, and two deliberately out-of-GTI events.
    times = np.sort(
        np.concatenate(
            (
                (np.arange(24, dtype=np.longdouble) + np.longdouble("0.05")) / 2,
                (np.arange(24, dtype=np.longdouble) + np.longdouble("0.1")) / 2,
                np.array([-0.01, 12.0], dtype=np.longdouble),
            )
        )
    )
    event_list = EventList(
        time=times, gti=np.array([[0, 4], [6, 12]], dtype=np.longdouble), dt=0.0
    )
    event_list.timesys = "tdb"
    event_list.timeref = "solarsystem"
    event_list.mjdref = np.longdouble("58000.1234567890123")
    event_list.event_selection = {"energy_range": [2.0, 10.0]}
    event_list.event_lineage = {
        "operation": "independent_fixture",
        "warnings": ["A source-selection warning must remain attached"],
    }
    state.add_event_data("photons", event_list)
    return state


def request_body(state, kind="fold", **changes):
    fields = {
        "event_list_name": "photons",
        "expected_event_list_id": state.get_event_identity("photons"),
        "output_name": kind,
        "reference_time": "0.0",
        "nbin": 16,
        "background": False,
    }
    if kind == "search":
        fields.update(
            frequency_min=1.8,
            frequency_max=2.2,
            frequency_count=17,
            method="z2_n",
            nharm=2,
        )
    else:
        fields["frequency"] = 2.0
        if kind == "phaseogram":
            fields["nt"] = 12
    fields.update(changes)
    return fields


@pytest.mark.parametrize(
    ("model", "operation"),
    [
        (PulsarFoldRequest, "fold"),
        (PulsarPhaseogramRequest, "phaseogram"),
        (PulsarSearchRequest, "search"),
    ],
)
@pytest.mark.parametrize(
    ("key", "value"),
    [
        ("nbin", True),
        ("nbin", 3),
        ("nbin", 257),
        ("reference_time", 123.0),
        ("reference_time", " NaN"),
        ("reference_time", "NaN"),
        ("reference_time", "Infinity"),
        ("reference_time", ""),
        ("output_name", "../bad"),
        ("background", "false"),
        ("unsupported", 1),
    ],
)
def test_strict_common_request_rejects_invalid_fields(model, operation, key, value):
    body = request_body(event_state(), operation, **{key: value})
    with pytest.raises(ValidationError):
        model.model_validate(body)


@pytest.mark.parametrize(
    ("key", "value"),
    [
        ("frequency_min", 0),
        ("frequency_max", float("inf")),
        ("frequency_count", True),
        ("frequency_count", 1),
        ("frequency_count", 8193),
        ("nharm", 0),
        ("nharm", 17),
        ("method", "automatic"),
    ],
)
def test_strict_search_controls(key, value):
    body = request_body(event_state(), "search", **{key: value})
    with pytest.raises(ValidationError):
        PulsarSearchRequest.model_validate(body)


def test_reference_epoch_keeps_original_decimal_string():
    value = "300000000.123456789012345"
    body = request_body(event_state(), reference_time=value)
    assert PulsarFoldRequest.model_validate(body).reference_time == value


@pytest.mark.parametrize("operation", ["fold", "phaseogram", "search"])
def test_real_products_are_published_and_only_views_returned(operation):
    state = event_state()
    service = PulsarService(state)
    body = request_body(state, operation)
    result = getattr(service, operation)(body)
    assert result["success"], result
    view = result["data"]
    record = state.get_analysis_result(operation)
    assert record["kind"] == f"pulsar_{operation}"
    assert "A source-selection warning must remain attached" in record["warnings"]
    assert "A source-selection warning must remain attached" in result["warnings"]
    assert view["name"] == operation
    assert view["result_id"] == record["result_id"]
    assert record["source_event_list"] == {
        "name": "photons",
        "result_id": body["expected_event_list_id"],
        "backend_session_id": state.session_id,
    }
    assert "input_snapshot" in record
    assert "time" not in view["input_snapshot"]
    assert "gti" not in view["input_snapshot"]
    assert record["settings"]["requested"] == {
        key: value for key, value in body.items() if key != "background"
    }
    copied = state.copy_pulsar_product(operation, record["result_id"])
    assert copied is not record
    reread = service.get_result(operation, record["result_id"])
    assert reread["success"], reread
    listing = service.list_results(f"pulsar_{operation}")
    assert listing["success"]
    assert [item["name"] for item in listing["data"]] == [operation]
    assert listing["data"][0]["eligible"]


@pytest.mark.parametrize("operation", ["fold", "phaseogram", "search"])
def test_replaced_source_cannot_be_published(operation):
    state = event_state()
    service = PulsarService(state)
    payload = service._prepare(request_body(state, operation), f"pulsar_{operation}")
    outcome = compute_pulsar(payload)
    assert outcome["success"], outcome
    state.add_event_data("photons", deepcopy(state.get_event_data("photons")))
    with pytest.raises(ValueError):
        service._publish(payload, outcome)
    assert state.get_analysis_result(operation) is None


@pytest.mark.parametrize("operation", ["fold", "phaseogram", "search"])
def test_same_identity_source_numeric_mutation_cannot_be_published(operation):
    state = event_state()
    service = PulsarService(state)
    payload = service._prepare(request_body(state, operation), f"pulsar_{operation}")
    outcome = compute_pulsar(payload)
    assert outcome["success"], outcome
    state.get_event_data("photons").time[2] += np.longdouble("0.001")
    with pytest.raises(ValueError):
        service._publish(payload, outcome)
    assert state.get_analysis_result(operation) is None


def test_wrong_expected_source_id_is_refused_without_product():
    state = event_state()
    response = PulsarService(state).fold(
        request_body(state, expected_event_list_id="outdated")
    )
    assert not response["success"]
    assert state.get_analysis_result("fold") is None


def test_names_cannot_overwrite_native_or_analysis_products():
    state = event_state()
    service = PulsarService(state)
    assert not service.fold(request_body(state, output_name="photons"))["success"]
    assert service.fold(request_body(state))["success"]
    assert not service.fold(request_body(state))["success"]
    assert (
        service.configuration()["data"]["family"]
        == "constant_frequency_event_timing_v1"
    )


def test_changed_session_cannot_publish_captured_work():
    state = event_state()
    service = PulsarService(state)
    payload = service._prepare(request_body(state), "pulsar_fold")
    outcome = compute_pulsar(payload)
    assert outcome["success"], outcome
    state.session_id = "new-session"
    with pytest.raises(ValueError):
        service._publish(payload, outcome)
    assert state.get_analysis_result("fold") is None


@pytest.mark.parametrize("operation", ["fold", "phaseogram"])
def test_explicit_exposure_with_zero_photons_preserves_valid_empty_observation(
    operation,
):
    state = StateManager()
    state.add_event_data(
        "photons", EventList(time=np.array([], dtype=float), gti=[[0.0, 10.0]])
    )
    response = getattr(PulsarService(state), operation)(request_body(state, operation))
    assert response["success"], response
    record = state.get_analysis_result(operation)
    assert len(record["input_snapshot"]["time"]) == 0
    assert np.sum(record["arrays"]["counts"]) == 0
    assert record["inference"].get("local_p_value") is None


def test_empty_search_refuses_before_any_product():
    state = StateManager()
    state.add_event_data(
        "photons", EventList(time=np.array([], dtype=float), gti=[[0.0, 10.0]])
    )
    response = PulsarService(state).search(request_body(state, "search"))
    assert not response["success"]
    assert state.get_analysis_result("search") is None


@pytest.mark.parametrize("operation", ["fold", "search"])
def test_quantized_homogeneous_events_cannot_claim_continuous_phase_probability(
    operation,
):
    state = StateManager()
    # One photon in each clock bin is a quantized homogeneous-count fixture.
    # At the clock frequency all phases are exactly zero, despite no injected
    # continuous-time pulsation model. Its large statistic is descriptive.
    state.add_event_data(
        "photons", EventList(time=np.arange(512) / 2, gti=[[0, 256]], dt=0.5)
    )
    response = getattr(PulsarService(state), operation)(request_body(state, operation))
    assert response["success"], response
    record = state.get_analysis_result(operation)
    inference = record["inference"]
    assert all(value is None for value in inference["local_p_values"])
    assert all(value is None for value in inference["local_log_p_values"])
    assert set(inference["local_probability_status"]) == {
        "unavailable_quantized_event_times"
    }
    if operation == "fold":
        assert record["arrays"]["counts"][0] == 512
        assert np.sum(record["arrays"]["counts"][1:]) == 0
    else:
        assert all(item["local_p_value"] is None for item in record["candidates"])
