"""Verify the stored simulator renderer reference against independent mathematics."""

from copy import deepcopy
import json
from pathlib import Path
import sysconfig

import numpy as np
import pytest

from services.simulator_service import SimulatorService
from services.state_manager import StateManager
from tests.rxte_simulator_cases import (
    fixed_recovery_request,
    generation_request,
    recovery_controls,
    recovery_request,
    sparse_generation_request,
    sparse_recovery_request,
)
from tests.rxte_simulator_reference import native_x64_fixed_reference
from tests.test_modeling_workflow import _assert_exact
from tests.test_posterior_workflow import _json_plain
from tests.test_simulator_workflow import (
    _assert_recovery_science,
    _independent_observation_replay,
)
from tests.test_simulator_stingray_compatibility import measured_count_lightcurve


# A genuine x86-64 run of this M82-conditioned recipe independently replayed
# all science and reproduced every discrete field of the arm64 capture. Only
# these floating fields differed. Use the same tolerances as the independent
# rate, periodogram and Gamma-likelihood/LRT acceptance readers.
OBSERVATION_ROUNDING = {
    ("latent_rate",): (2e-12, 1e-12),
    ("psd", "data", "power"): (5e-12, 1e-12),
}
RECOVERY_ROUNDING = {
    ("threshold", "value"): (1e-9, 1e-8),
    ("trials", "null_log_likelihood"): (1e-11, 1e-8),
    ("trials", "alternative_log_likelihood"): (1e-11, 1e-8),
    ("trials", "lrt"): (1e-9, 1e-8),
}
# For the freely optimized centroid the measured cross-ABI displacement was
# 3.97e-8 Hz. A 1e-7 Hz absolute bound is less than one millionth of the
# 0.125 Hz frequency bin, while every localization decision remains exact.
FREE_RECOVERY_ROUNDING = {
    **RECOVERY_ROUNDING,
    ("trials", "fitted_centroid_offset_hz"): (0.0, 1e-7),
}


def _assert_renderer_capture(actual, expected, rounding, path=()):
    if path in rounding:
        left, right = np.asarray(actual), np.asarray(expected)
        assert left.shape == right.shape
        assert left.dtype.kind == right.dtype.kind == "f"
        rtol, atol = rounding[path]
        np.testing.assert_allclose(left, right, rtol=rtol, atol=atol, equal_nan=False)
    elif isinstance(expected, dict):
        assert isinstance(actual, dict) and actual.keys() == expected.keys()
        for key in expected:
            _assert_renderer_capture(actual[key], expected[key], rounding, (*path, key))
    else:
        _assert_exact(actual, expected)


def _assert_captured_view(actual, expected, rounding):
    selected = {key: _json_plain(actual[key]) for key in expected}
    _assert_renderer_capture(selected, expected, rounding)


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
    # The canonical source counts stay integer. Directly exercise Stingray's
    # actual working-count representation on those same observed bins to
    # verify the platform-specific advisory before comparing all warnings.
    mask = record["observed_mask"]
    _, advisory = measured_count_lightcurve(
        record["time"][mask], record["counts"][mask], record["gti"],
        dt=request["recipe"]["dt"],
    )
    expected_observation = deepcopy(capture["observation"])
    expected_warnings = expected_observation["psd"]["data"]["warnings"]
    expected_observation["psd"]["data"]["warnings"] = [*advisory, *expected_warnings]
    _assert_captured_view(
        generated["data"], expected_observation, OBSERVATION_ROUNDING
    )
    recovery = recovery_request(state)
    result = service.recover({**recovery, "background": False})
    assert result["success"], result
    experiment = state.get_analysis_result(recovery["output_name"])
    _assert_recovery_science(experiment, recovery)
    _assert_captured_view(result["data"], capture["outcome"], FREE_RECOVERY_ROUNDING)
    fixed = fixed_recovery_request(state)
    result = service.recover({**fixed, "background": False})
    assert result["success"], result
    experiment = state.get_analysis_result(fixed["output_name"])
    _assert_recovery_science(experiment, fixed)
    fixed_reference = (
        native_x64_fixed_reference(fixed)
        if sysconfig.get_platform() == "win-amd64"
        else capture["fixed_outcome"]
    )
    _assert_captured_view(result["data"], fixed_reference, RECOVERY_ROUNDING)


def test_simulator_capture_rejects_discrete_and_out_of_bound_changes():
    capture = json.loads(
        (Path(__file__).parents[2] / "src/test/rxteSimulator.json").read_bytes()
    )
    observed = capture["observation"]
    for field in ("counts", "time", "observed_mask", "latent_rate"):
        changed = deepcopy(observed)
        if field == "observed_mask":
            changed[field][0] = not changed[field][0]
        elif field == "counts":
            changed[field][0] += 1
        elif field == "time":
            changed[field][0] = np.nextafter(changed[field][0], np.inf)
        else:
            changed[field][0] += 1e-5
        with pytest.raises(AssertionError):
            _assert_renderer_capture(changed, observed, OBSERVATION_ROUNDING)
    changed = deepcopy(observed)
    changed["psd"]["data"]["warnings"].clear()
    with pytest.raises(AssertionError):
        _assert_renderer_capture(changed, observed, OBSERVATION_ROUNDING)
    recovered = capture["outcome"]
    changed = deepcopy(recovered)
    changed["trials"]["localized"][0] = not changed["trials"]["localized"][0]
    with pytest.raises(AssertionError):
        _assert_renderer_capture(changed, recovered, FREE_RECOVERY_ROUNDING)
    changed = deepcopy(recovered)
    changed["trials"]["fitted_centroid_offset_hz"][0] += 1e-4
    with pytest.raises(AssertionError):
        _assert_renderer_capture(changed, recovered, FREE_RECOVERY_ROUNDING)


def test_rxte_sparse_renderer_reference():
    state = StateManager()
    service = SimulatorService(state)
    request = sparse_generation_request()
    generated = service.generate(dict(request, background=False))
    assert generated["success"], generated
    record = state.get_analysis_result(request["output_name"])
    replay = _independent_observation_replay(record)
    assert not replay["counts"].any()
    assert generated["data"]["psd"]["status"] == "unavailable"
    assert record["diagnostics"]["expected_observed_photons"] == 28 / 64
    request = sparse_recovery_request(state)
    recovered = service.recover(dict(request, background=False))
    assert recovered["success"], recovered
    record = state.get_analysis_result(request["output_name"])
    _assert_recovery_science(record, request)
    assert record["threshold"]["failed_trials"] == 32
    assert len(record["failures"]) == 96
    assert {failure["stage"] for failure in record["failures"]} == {"psd"}
