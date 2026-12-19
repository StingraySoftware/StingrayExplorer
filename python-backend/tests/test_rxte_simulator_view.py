"""Verify the stored simulator renderer reference against independent mathematics."""

import json
from pathlib import Path

from services.simulator_service import SimulatorService
from services.state_manager import StateManager
from tests.rxte_simulator_cases import (
    fixed_recovery_request, generation_request, recovery_controls, recovery_request,
)
from tests.test_modeling_workflow import _assert_exact
from tests.test_posterior_workflow import _json_plain
from tests.test_simulator_workflow import _assert_recovery_science, _independent_observation_replay


def test_rxte_simulator_renderer_reference():
    capture = json.loads(
        (Path(__file__).parents[2] / "src/test/rxteSimulator.json").read_bytes()
    )
    request = generation_request()
    assert capture["generation"] == request
    assert capture["recovery"] == recovery_controls()
    state = StateManager()
    service = SimulatorService(state)
    generated = service.generate({**request, "background": False})
    assert generated["success"], generated
    record = state.get_analysis_result(request["output_name"])
    _independent_observation_replay(record)
    for key, value in capture["observation"].items():
        _assert_exact(_json_plain(generated["data"][key]), value)
    recovery = recovery_request(state)
    result = service.recover({**recovery, "background": False})
    assert result["success"], result
    experiment = state.get_analysis_result(recovery["output_name"])
    _assert_recovery_science(experiment, recovery)
    for key, value in capture["outcome"].items():
        _assert_exact(_json_plain(result["data"][key]), value)
    fixed = fixed_recovery_request(state)
    result = service.recover({**fixed, "background": False})
    assert result["success"], result
    experiment = state.get_analysis_result(fixed["output_name"])
    _assert_recovery_science(experiment, fixed)
    for key, value in capture["fixed_outcome"].items():
        _assert_exact(_json_plain(result["data"][key]), value)
