"""Check complex cross products against explicit Fourier sums."""

import numpy as np
import pytest

from services.cross_products import CrossNormalization, CrossProductService
from services.curve_pairs import CurvePairRequest, CurvePairService
from services.state_manager import StateManager
from tests.test_curve_pairs import install
from tests.test_curve_pairs import app as app
from tests.test_process_jobs import _client


def source(state, averaged=True, norm="leahy"):
    args, a, b = install(state, gap=averaged)
    created = CurvePairService(state).run(
        CurvePairRequest(
            **args,
            norm=norm,
            segment_size=2 if averaged else None,
            operation="averaged_cross_spectrum" if averaged else "cross_spectrum",
            output_name="pair",
        )
    )
    assert created["success"], created
    samples = np.r_[8:56, 96:160] if averaged else np.arange(8, 128)
    bins = 16 if averaged else 120
    x, y = [values[samples].reshape(-1, bins) for values in (a, b)]
    first, second = [np.fft.rfft(values, axis=1)[:, 1:-1] for values in (x, y)]
    raw = np.mean(first.conj() * second, axis=0)
    photons = np.sqrt(x.sum(axis=1).mean() * y.sum(axis=1).mean())
    duration = bins / 8
    return dict(name="pair", expected_result_id=created["data"]["result_id"]), {
        "leahy": raw * 2 / photons,
        "abs": raw * 2 / duration,
        "frac": raw * 2 * duration / photons**2,
        "none": raw,
    }


@pytest.mark.parametrize("averaged", [False, True])
def test_cross_renormalization_chain(averaged):
    state = StateManager()
    args, expected = source(state, averaged)
    service = CrossProductService(state)
    first = state.get_spectrum_data("pair")
    before = first.power.copy()
    errors = first.power_err.copy()
    for norm in ("abs", "none", "frac", "leahy"):
        result = service.renormalize_cross(
            CrossNormalization(**args, norm=norm, output_name=norm)
        )
        assert result["success"], result
        data = result["data"]
        stored = state.get_spectrum_data(norm)
        np.testing.assert_allclose(stored.power, expected[norm], atol=1e-12)
        scale = np.abs(expected[norm][0] / expected["leahy"][0])
        np.testing.assert_allclose(stored.power_err, errors * scale, rtol=1e-12)
        assert (
            data["provenance"]["parent_result"]["result_id"]
            == args["expected_result_id"]
        )
        assert data["inputs"] == first.result_identity["inputs"]
        assert first.norm == "leahy"
        np.testing.assert_array_equal(first.power, before)
        args = dict(name=norm, expected_result_id=data["result_id"])


@pytest.mark.parametrize("log", [False, True])
def test_renormalization_preserves_rebinned_errors(log):
    state = StateManager()
    source(state)
    service = CrossProductService(state)
    result = service.rebin_spectrum(
        "pair", 0.2 if log else 2, log=log, output_name="grouped"
    )
    assert result["success"], result
    args = dict(name="grouped", expected_result_id=result["data"]["result_id"])
    grouped = state.get_spectrum_data("grouped")
    converted = service.renormalize_cross(
        CrossNormalization(**args, norm="frac", output_name="converted")
    )
    assert converted["success"], converted
    stored = state.get_spectrum_data("converted")
    scale = 2 / np.sqrt(grouped.nphots1 * grouped.nphots2)
    for key in ("power", "power_err"):
        np.testing.assert_allclose(
            getattr(stored, key), getattr(grouped, key) * scale, rtol=1e-12
        )
    np.testing.assert_array_equal(stored.m, grouped.m)


@pytest.mark.asyncio
async def test_renormalize_cross_route(app):
    state = app.state.state_manager
    args, expected = source(state)
    async with await _client(app) as client:
        for extra in (
            dict(expected_result_id="stale"),
            dict(output_name="pair"),
            dict(norm="leahy"),
            {},
        ):
            params = {**args, "norm": "none", **extra}
            response = (
                await client.post("/api/spectrum/renormalize-cross", json=params)
            ).json()
            assert response["success"] == (not extra), response
            if response["success"]:
                np.testing.assert_allclose(
                    response["data"]["power"], abs(expected["none"])
                )
    assert state.get_spectrum_data("pair").norm == "leahy"
