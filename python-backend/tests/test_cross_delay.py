"""Cross-channel sign, phase wrapping, amplitude and failure cases."""

import numpy as np
import pytest
from astropy.table import Table
from stingray import Lightcurve

from services.cross_delay import DelayRequest, DelayService, calculate
from services.curve_pairs import CurvePairRequest, CurvePairService
from services.io_utility_service import IOUtilityService
from services.state_manager import StateManager
from tests.test_io_utility_service import make_grant
from tests.test_stored_analysis_results import file_grant_secret as file_grant_secret


def single_spectrum(shift):
    state = StateManager()
    samples = np.random.default_rng(746).poisson(70, 512)
    for name, y in (("x", np.roll(samples, shift)), ("y", samples)):
        state.add_lightcurve_data(
            name,
            Lightcurve(
                (np.arange(512) + 0.5) / 64,
                y,
                dt=1 / 64,
                gti=[[0.0, 8.0]],
                skip_checks=True,
            ),
        )
    pair = CurvePairService(state).run(
        CurvePairRequest(
            lightcurve_names=["x", "y"],
            expected_lightcurve_ids=[
                state.get_lightcurve_identity(name) for name in ("x", "y")
            ],
            operation="cross_spectrum",
            output_name="pair",
        )
    )
    assert pair["success"], pair
    return state, pair


@pytest.mark.parametrize("shift", [21, -21, 0])
def test_delay_recovers_wrapped_phases_from_two_real_curves(shift):
    state, pair = single_spectrum(shift)
    request = DelayRequest(
        name="pair",
        expected_result_id=pair["data"]["result_id"],
        minimum_frequency=0.1,
        maximum_frequency=32.0,
        maximum_delay=0.7,
        output_name="delay",
    )
    response = DelayService(state).run(request)
    assert response["success"], response
    data = response["data"]
    assert data["delay"] == pytest.approx(shift / 64, abs=1e-12)
    z = np.asarray(data["cross_real"]) + 1j * np.asarray(data["cross_imag"])
    assert data["amplitude"] == pytest.approx(np.mean(np.abs(z)), rel=1e-12)
    expected = data["amplitude"] * np.exp(
        2j * np.pi * np.array(data["freq"]) * shift / 64
    )
    np.testing.assert_allclose(data["residual_real"], (z - expected).real, atol=1.0e-11)
    np.testing.assert_allclose(data["residual_imag"], (z - expected).imag, atol=1.0e-11)
    state.remove_spectrum_data("pair")
    assert not DelayService(state).run(
        request.model_copy(update={"output_name": "late"})
    )["success"]


@pytest.mark.parametrize("power,limit", [(0, 1.0), (-1, 0.001), (1, 12.0), (1, 300.0)])
def test_unidentified_and_aliased_delays_are_refused(power, limit):
    with pytest.raises(ValueError):
        calculate(
            dict(
                freq=np.arange(1, 21) / 10,
                power=np.full(20, power, dtype=complex),
                request=dict(
                    name="pair",
                    expected_result_id="x",
                    minimum_frequency=0.0,
                    maximum_frequency=2.0,
                    maximum_delay=limit,
                ),
                parent={},
                norm="leahy",
            )
        )


def test_single_fit_ecsv_preserves_complex_columns_and_identity(tmp_path):
    state, pair = single_spectrum(-21)
    parent = pair["data"]["result_id"]
    response = DelayService(state).run(
        DelayRequest(
            name="pair",
            expected_result_id=parent,
            minimum_frequency=2,
            maximum_frequency=14,
            maximum_delay=0.6,
            output_name="delay",
        )
    )
    assert response["success"], response
    identity = response["stored_result"]["result_id"]
    path = tmp_path / "delay.ecsv"
    exported = IOUtilityService(state).export_object(
        "analysis_result",
        "delay",
        "ecsv",
        str(path),
        make_grant(path, "write"),
        expected_result_id=identity,
    )
    assert exported["success"], exported
    table = Table.read(path, format="ascii.ecsv")
    assert table.meta["provenance"]["result_id"] == identity
    assert table.meta["provenance"]["input_source"]["result_id"] == parent
    np.testing.assert_array_equal(table["freq"], np.arange(16, 113) / 8)
    for part in ("real", "imag"):
        for prefix in ("cross", "model", "residual"):
            key = prefix + "_" + part
            np.testing.assert_array_equal(table[key], response["data"][key])
        np.testing.assert_allclose(
            table["model_" + part] + table["residual_" + part],
            table["cross_" + part],
            atol=1e-12,
        )
