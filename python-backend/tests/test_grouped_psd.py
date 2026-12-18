"""Grouped-bin Gamma likelihoods compared with distribution and score oracles."""

import numpy as np
import pytest
from scipy.optimize import brentq
from scipy.stats import gamma

from services.psd_fit_math import fit_psd


def noise():
    return dict(noise=dict(value=2.0, lower=0.01, upper=15.0, fixed=False))


def test_grouped_constant_mean_curvature_and_deviance():
    powers = np.array([4.0, 1.0, 2.0, 3.0, 1.0, 1.1])
    counts = np.array([1, 1, 2, 4, 5, 7])
    freq = (counts.cumsum() - (counts - 1) / 2) * 0.125
    result = fit_psd(
        freq,
        powers,
        8,
        "constant",
        noise(),
        bin_counts=counts,
        fourier_resolution=0.125,
    )
    mean = np.average(powers, weights=counts)
    assert mean != pytest.approx(powers.mean())
    shape = counts * 8
    row = result["parameters"][0]
    assert row["value"] == pytest.approx(mean)
    assert row["standard_error"] == pytest.approx(mean / np.sqrt(shape.sum()))
    likelihood = gamma.logpdf(powers, shape, scale=mean / shape).sum()
    saturated = gamma.logpdf(powers, shape, scale=powers / shape).sum()
    assert result["statistics"]["log_likelihood"] == pytest.approx(likelihood)
    assert result["statistics"]["saturated_deviance"] == pytest.approx(
        2 * (saturated - likelihood)
    )


def test_grouped_continuum_weighted_score_and_hessian():
    counts = np.arange(1, 21)
    freq = (counts.cumsum() - (counts - 1) / 2) * 0.125
    base = 1.5 / np.sqrt(freq)
    power = 2.0 + base + np.sin(freq)
    params = noise()
    params.update(
        continuum_amplitude=dict(value=1.5, lower=0, upper=2, fixed=True),
        continuum_index=dict(value=0.5, lower=0, upper=2, fixed=True),
    )
    result = fit_psd(
        freq,
        power,
        12,
        "power_law_constant",
        params,
        bin_counts=counts,
        fourier_resolution=0.125,
    )
    assert result["convergence"]["success"]
    root = brentq(
        lambda v: np.sum(counts * (power - v - base) / (v + base) ** 2), 1.0, 3.0
    )
    information = np.sum(12 * counts * (2 * power - root - base) / (root + base) ** 3)
    assert result["parameters"][0]["value"] == pytest.approx(root, rel=1e-7)
    assert result["parameters"][0]["standard_error"] == pytest.approx(
        information**-0.5, rel=1e-7
    )


@pytest.mark.parametrize(
    "counts", [[1, 2], [1, 1.5, 2], [0, 1, 3], [1, True, 2], [1, 1, 2**53], [1, 1, 1]]
)
def test_grouped_shapes_refuse_misaligned_or_nonphysical_counts(counts):
    with pytest.raises(ValueError):
        fit_psd(
            [0.1, 0.2, 0.4],
            [2.0, 2.0, 2.0],
            4,
            "constant",
            noise(),
            bin_counts=counts,
            fourier_resolution=0.1,
        )


def rebinned(state, factor=0.2, log=True):
    from services.spectrum_service import SpectrumService

    service = SpectrumService(state)
    assert service.create_averaged_power_spectrum(
        "ev1", 0.0625, 8, norm="leahy", output_name="parent"
    )["success"]
    original = state.get_spectrum_data("parent")
    result = service.rebin_spectrum("parent", factor, log, "groups")
    assert result["success"], result
    child = state.get_spectrum_data("groups")
    return dict(
        name="groups",
        expected_result_id=child.result_identity["result_id"],
        grouped_parent_id=original.result_identity["result_id"],
        model="constant",
        parameters=noise(),
        output_name="fit",
        min_freq=0.2,
        max_freq=7.8,
        background=False,
    )


@pytest.mark.parametrize(
    "bad",
    [
        "fractional",
        "missing",
        "id",
        "removed",
        "mean",
        "count",
        "grid",
        "late_original",
        "late_counts",
    ],
)
def test_grouped_fit_rejects_unverified_membership(loaded_state, bad):
    from services.modeling_service import ModelingService, compute_psd_fit

    request = (
        rebinned(loaded_state, 1.5, False)
        if bad == "fractional"
        else rebinned(loaded_state)
    )
    child = loaded_state.get_spectrum_data("groups")
    service = ModelingService(loaded_state)
    if bad == "missing":
        del request["grouped_parent_id"]
    elif bad == "id":
        request["grouped_parent_id"] = "stale"
    elif bad == "removed":
        loaded_state.remove_spectrum_data("parent")
    elif bad == "mean":
        child.power[3] *= 1.1
    elif bad == "count":
        child.m[3] += 1
    elif bad == "grid":
        child.freq[3] += 0.01
    if bad.startswith("late"):
        payload = service._prepare(request)
        computed = compute_psd_fit(payload)
        if bad == "late_counts":
            child.m[3] += 1
        else:
            loaded_state.get_spectrum_data("parent").power[4] *= 1.2
        with pytest.raises(ValueError):
            service._publish(payload, computed)
    else:
        result = service.fit(request)
        assert not result["success"], result
    assert loaded_state.get_analysis_result("fit") is None


def test_grouped_comparison_uses_distinct_shapes_for_each_group(loaded_state):
    from services.modeling_service import ModelingService
    from services.fit_comparison import CompareRequest, CompareService

    request = rebinned(loaded_state)
    fit = ModelingService(loaded_state)
    left = fit.fit(request)
    assert left["success"], left
    request["parameters"]["noise"].update(value=3.0, fixed=True)
    right = fit.fit({**request, "output_name": "fixed"})
    assert right["success"], right
    comparison = CompareRequest(
        fit_names=["fit", "fixed"],
        expected_fit_ids=[left["data"]["result_id"], right["data"]["result_id"]],
    )
    service = CompareService(loaded_state)
    result = service.run(comparison)
    assert result["success"], result
    shape = np.array(left["data"]["grouping"]["bin_counts"]) * left["data"]["m"]
    expected = [
        gamma.logpdf(
            v["data"]["power"], shape, scale=np.array(v["data"]["model_power"]) / shape
        ).sum()
        for v in (left, right)
    ]
    assert result["data"]["delta_log_likelihood"][1] == pytest.approx(
        expected[1] - expected[0], abs=1e-10
    )
    loaded_state.remove_spectrum_data("parent")
    assert not service.run(comparison)["success"]
