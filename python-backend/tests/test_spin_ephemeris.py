"""Exact epoch conversion and clock binding for explicit spin ephemerides."""

from copy import deepcopy
from fractions import Fraction

import numpy as np
import pytest

from services.pulsar_service import PulsarService
from services.pulsar_products import validate_pulsar_product, validate_pulsar_view
from tests.test_pulsar_service import event_state, request_body

TEXT = """UNITS TDB
TIMEREF SOLARSYSTEM
EPHEM DE440
PEPOCH 58000.125000000000001
F0 2
F1 -1.5D-7
F2 3.125e-10"""


def source():
    state = event_state()
    events = state.get_event_data("photons")
    events.mjdref = np.longdouble("58000.125")
    events.ephem = "JPL-DE440"
    return state


def inspect(state, text=TEXT, **overrides):
    args = dict(
        event_list_name="photons",
        expected_event_list_id=state.get_event_identity("photons"),
        spin_ephemeris=text,
    )
    return PulsarService(state).inspect_ephemeris(dict(args, **overrides))


@pytest.mark.parametrize("operation", ["fold", "phaseogram"])
def test_correct_epoch_and_solution_survive_revalidation(operation):
    state = source()
    response = inspect(state)
    assert response["success"], response
    solution = response["data"]
    assert Fraction(solution["reference_time"]) == Fraction(86400, 10**15)
    assert solution["frequency"] == 2 and solution["fdot"] == -1.5e-7
    assert solution["fddot"] == 3.125e-10
    body = request_body(state, operation, **solution)
    result = getattr(PulsarService(state), operation)(body)
    assert result["success"], result
    record = state.get_analysis_result(operation)
    view = result["data"]
    validate_pulsar_view(view, record)
    assert record["settings"]["requested"]["spin_ephemeris"] == TEXT
    expected = np.zeros(16, int)
    for t in state.get_event_data("photons").time:
        if 0 <= t < 4 or 6 <= t < 12:
            x = Fraction(*t.as_integer_ratio()) - Fraction(86400, 10**15)
            phase = (
                2 * x - Fraction("1.5e-7") * x**2 / 2 + Fraction("3.125e-10") * x**3 / 6
            )
            expected[int((phase % 1) * 16)] += 1
    np.testing.assert_array_equal(view["arrays"]["counts"], expected)
    for original, validate in [
        (record, validate_pulsar_product),
        (view, validate_pulsar_view),
    ]:
        altered = deepcopy(original)
        altered["settings"]["requested"]["spin_ephemeris"] = TEXT.replace(
            "F0 2", "F0 3"
        )
        with pytest.raises(ValueError, match="ephemeris"):
            validate(altered)


@pytest.mark.parametrize(
    "line",
    [
        "F0 4",
        "BINARY BT",
        "F3 1e-8",
        "JUMP 1",
        "F0 2 1",
        "PEPOCH 5e999999",
        "F1 0x10",
        "F1 1D-900",
        "F0 nan",
        "UNITS TT",
        "TIMEREF SOURCE",
        "EPHEM DE430",
    ],
)
def test_never_silently_discard_terms_or_accept_incompatible_clocks(line):
    state = source()
    label = line.split()[0]
    text = "\n".join(
        [row for row in TEXT.splitlines() if row.split()[0] != label or line == "F0 4"]
        + [line]
    )
    assert not inspect(state, text)["success"]


def test_stale_preview_and_modified_controls_cannot_be_submitted():
    state = source()
    assert not inspect(state, expected_event_list_id="old")["success"]
    solution = inspect(state)["data"]
    service = PulsarService(state)
    body = request_body(state, **solution)
    assert not service.fold(dict(body, fdot=0))["success"]
    state.get_event_data("photons").timesys = "tcb"
    assert not service.fold(body)["success"]
    assert not state.has_analysis_result("fold")


def test_float64_epoch_is_identical_in_preview_and_stored_snapshot():
    state = source()
    state.get_event_data("photons").mjdref = np.float64("58000.123")
    solution = inspect(state, TEXT.replace("58000.125000000000001", "58000.123"))["data"]
    assert Fraction(solution["reference_time"]) == 0
    assert PulsarService(state).fold(request_body(state, **solution))["success"]


def test_ephemeris_can_use_source_clock_and_zero_derivatives():
    state = source()
    events = state.get_event_data("photons")
    events.timeref = "source"
    events.ephem = "erfa-epv00"
    text = "UNITS TDB\nTIMEREF SOURCE\nEPHEM ERFA-EPV00\nPEPOCH 58000.125\nF0 2\nF2 0"
    solution = inspect(state, text)["data"]
    assert solution == {"frequency": 2, "reference_time": "0", "spin_ephemeris": text}
    assert PulsarService(state).fold(request_body(state, **solution))["success"]
    assert not inspect(state, text.replace("58000.125", "1e29"))["success"]
