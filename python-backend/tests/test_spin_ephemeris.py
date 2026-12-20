"""Exact epoch conversion and clock binding for explicit spin ephemerides."""

from copy import deepcopy
from decimal import Decimal, localcontext
from fractions import Fraction

import numpy as np
import pytest

from services.pulsar_service import PulsarService
from services.pulsar_products import validate_pulsar_product, validate_pulsar_view
from services.state_manager import StateManager
from tests.mission_rxte import geocentric_input, local_epoch_events
from tests.mission_session import grant, grant_session as grant_session
from tests.pulsar_export_reference import _assert_complete_export, _read_export
from tests.test_pulsar_service import request_body


def trial_solution(state):
    # A user-entered trial model, not an astrophysical timing solution.
    # Native binary128 shortest decimal epochs can exceed Decimal's default
    # 28-digit context. Keep all source digits and the intended 86.4 ps step.
    with localcontext() as context:
        context.prec = 80
        epoch = Decimal(str(state.get_event_data("photons").mjdref)) + Decimal("1e-15")
    return f"""UNITS TDB
TIMEREF SOLARSYSTEM
EPHEM JPL-DE430
PEPOCH {epoch:f}
F0 2
F1 -1.5D-7
F2 3.125e-10"""


def source():
    state = StateManager()
    events = local_epoch_events()
    events = events.apply_mask((events.time >= 0) & (events.time < 12), inplace=False)
    assert len(events.time) == 443
    events.gti = np.array([[0, 4], [6, 12]], dtype=np.longdouble)
    state.add_event_data("photons", events)
    return state


def inspect(state, text=None, **overrides):
    if text is None:
        text = trial_solution(state)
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
    assert record["settings"]["requested"]["spin_ephemeris"] == trial_solution(state)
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
        altered["settings"]["requested"]["spin_ephemeris"] = trial_solution(state).replace(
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
        "EPHEM DE440",
    ],
)
def test_never_silently_discard_terms_or_accept_incompatible_clocks(line):
    state = source()
    label = line.split()[0]
    text = "\n".join(
        [row for row in trial_solution(state).splitlines() if row.split()[0] != label or line == "F0 4"]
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
    events = state.get_event_data("photons")
    events.mjdref = np.float64(events.mjdref)
    epoch = str(events.mjdref)
    text = trial_solution(state)
    text = "\n".join(f"PEPOCH {epoch}" if row.startswith("PEPOCH ") else row for row in text.splitlines())
    solution = inspect(state, text)["data"]
    assert Fraction(solution["reference_time"]) == 0
    assert PulsarService(state).fold(request_body(state, **solution))["success"]


def test_ephemeris_can_use_source_clock_and_zero_derivatives():
    from services.pulsar_delays import DelayRequest, DelayService

    measured = source().get_event_data("photons")
    geocentre, direction = geocentric_input(measured)
    state = StateManager()
    state.add_event_data("earth", geocentre)
    service = DelayService(state)
    result = service.run(DelayRequest(
        event_list_name="earth", expected_dataset_id=state.get_event_identity("earth"),
        output_name="barycentric", method="geocentric", **direction,
    ))
    assert result["success"], result
    barycentric = state.get_event_data("barycentric")
    for field in ("time", "gti"):
        np.testing.assert_allclose(getattr(barycentric, field), getattr(measured, field), atol=1e-9, rtol=0)
    # Exercise an explicit trial binary correction to obtain a SOURCE clock.
    result = service.run(DelayRequest(
        event_list_name="barycentric", expected_dataset_id=state.get_event_identity("barycentric"),
        output_name="photons", method="binary", period_s=4080.0, axis_light_s=12.0,
        eccentricity=0.37, omega_deg=62.0, periastron_s="500",
    ))
    assert result["success"], result
    events = state.get_event_data("photons")
    assert events.timeref == "source" and events.ephem == "erfa-epv00"
    text = f"UNITS TDB\nTIMEREF SOURCE\nEPHEM ERFA-EPV00\nPEPOCH {str(events.mjdref)}\nF0 2\nF2 0"
    solution = inspect(state, text)["data"]
    assert solution == {"frequency": 2, "reference_time": "0", "spin_ephemeris": text}
    assert PulsarService(state).fold(request_body(state, **solution))["success"]
    assert not inspect(state, text.replace(str(events.mjdref), "1e29"))["success"]


def _export_solution(tmp_path, format_name):
    from services.io_utility_service import IOUtilityService

    state = source()
    result = PulsarService(state).fold(request_body(state, **inspect(state)["data"]))
    assert result["success"], result["message"]
    record = state.get_analysis_result("fold")
    path = tmp_path / f"solution.{format_name}"
    receipt = IOUtilityService(state).export_object(
        "analysis_result", "fold", format_name, str(path),
        grant(path, "write"), expected_result_id=record["result_id"],
    )
    assert receipt["success"], receipt
    table, metadata = _read_export(path, format_name)
    _assert_complete_export(record, table, metadata)
    assert metadata["pulsar_product"]["settings"]["requested"]["spin_ephemeris"] == trial_solution(state)


@pytest.mark.parametrize("format_name", ["ecsv", "json", "fits"])
def test_explicit_spin_ephemeris_preserved_in_fold_export(grant_session, tmp_path, format_name):
    grant_session.submit(_export_solution, tmp_path, format_name).result()
