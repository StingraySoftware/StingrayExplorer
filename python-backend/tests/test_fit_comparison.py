"""Independent PSD comparisons and guarded publication."""

from decimal import Decimal, localcontext

import numpy as np
import pytest
from scipy.stats import gamma

from services.fit_comparison import (
    CompareRequest,
    CompareService,
    calculate,
    likelihood_gain,
)
from services.modeling_service import ModelingService
from tests.test_modeling_service import body, state as state  # noqa: F401


def make_fits(state, **changes):
    first = ModelingService(state).fit(body(state, output_name="noise"))
    assert first["success"], first
    params = body(state)["parameters"]
    params.update(
        lorentzian_amplitude=dict(value=1, lower=0, upper=15, fixed=False),
        lorentzian_frequency=dict(value=1, lower=0.1, upper=2, fixed=True),
        lorentzian_fwhm=dict(value=0.25, lower=0.01, upper=3, fixed=True),
    )
    second = ModelingService(state).fit(
        body(
            state,
            output_name="peak",
            model="components_flat_1",
            parameters=params,
            **changes,
        )
    )
    assert second["success"], second
    return dict(
        fit_names=["noise", "peak"],
        expected_fit_ids=[first["data"]["result_id"], second["data"]["result_id"]],
    )


def test_identical_bins_compare_normalized_likelihood_both_orders(state):
    inputs = make_fits(state)
    for order in (1, -1):
        request = CompareRequest(**{k: v[::order] for k, v in inputs.items()})
        result = CompareService(state).run(request)
        assert result["success"], result
        data = result["data"]
        likelihood, k = [], []
        for name in request.fit_names:
            fit = state.get_analysis_result(name)
            likelihood.append(
                gamma.logpdf(
                    fit["power"], fit["m"], scale=fit["model_power"] / fit["m"]
                ).sum()
            )
            k.append(sum(not row["fixed"] for row in fit["parameters"]))
        gain = likelihood[1] - likelihood[0]
        np.testing.assert_allclose(data["log_likelihood"], likelihood)
        assert data["delta_log_likelihood"] == pytest.approx([0, gain], abs=1e-12)
        assert data["delta_aic"] == pytest.approx(
            [0, 2 * (k[1] - k[0] - gain)], abs=1e-12
        )
        assert data["delta_bic"] == pytest.approx(
            [0, np.log(23) * (k[1] - k[0]) - 2 * gain], abs=1e-12
        )
        assert data["nested"] == (order == 1)
        assert "p_value" not in data


def test_gain_protects_nearly_equal_models(state):
    parent = state.get_spectrum_data("parent")
    power = left = float(parent.power[2])
    right = np.nextafter(left, np.inf)
    m = int(parent.m)
    with localcontext() as ctx:
        ctx.prec = 70
        a, b = Decimal(left), Decimal(float(right))
        reference = Decimal(m) * (a.ln() - b.ln() + Decimal(power) * (1 / a - 1 / b))
    actual = likelihood_gain([power], [left], [right], m)
    assert actual == pytest.approx(float(reference), rel=1e-12, abs=0)
    # Retain the high-weight numerical stress check on this same measured bin.
    weight = 10**12
    scaled = likelihood_gain([power], [left], [right], weight)
    assert scaled == pytest.approx(float(reference) * weight / m, rel=1e-12, abs=0)


@pytest.mark.parametrize(
    "change", ["band", "stale", "source", "duplicate", "late_fit", "late_source"]
)
def test_changed_fit_or_parent_never_publishes(state, change):
    inputs = make_fits(state, **({"max_freq": 2.5} if change == "band" else {}))
    if change == "stale":
        assert state.remove_analysis_result("noise")
        replacement = ModelingService(state).fit(body(state, output_name="noise"))
        assert replacement["success"]
        assert replacement["data"]["result_id"] != inputs["expected_fit_ids"][0]
    elif change == "source":
        power = state.get_spectrum_data("parent").power
        power[[2, 3]] = power[[3, 2]]
    elif change == "duplicate":
        for v in inputs.values():
            v[1] = v[0]
    service = CompareService(state)
    if change.startswith("late"):
        request = CompareRequest(**inputs, output_name="table")
        payload = service.prepare(request)
        data = calculate(payload)
        if change == "late_fit":
            state.remove_analysis_result("peak")
        else:
            power = state.get_spectrum_data("parent").power
            power[[1, 2]] = power[[2, 1]]
        with pytest.raises(ValueError):
            service.publish(request, payload, data)
    elif change == "duplicate":
        with pytest.raises(ValueError):
            CompareRequest(**inputs)
    else:
        assert not service.run(CompareRequest(**inputs, output_name="table"))["success"]
    assert state.get_analysis_result("table") is None
