"""Grouped-bin Gamma likelihoods compared with distribution and score oracles."""

import numpy as np
import pytest
from scipy.optimize import brentq
from scipy.stats import gamma

from stingray import AveragedPowerspectrum

from services.psd_fit_math import fit_psd
from services.state_manager import StateManager
from tests.check_rxte_widths import independent
from tests.mission_rxte import load_observation, reference_events


@pytest.fixture
def loaded_state():
    state = StateManager()
    load_observation(state, "ev1")
    return state


@pytest.fixture
def grouped(loaded_state):
    rebinned(loaded_state)
    events = reference_events()
    direct = AveragedPowerspectrum.from_events(
        events, dt=.0625, segment_size=8., norm="leahy", silent=True
    ).rebin_log(.2)
    child = loaded_state.get_spectrum_data("groups")
    for field in ("freq", "power", "power_err", "m", "k"):
        np.testing.assert_array_equal(getattr(child, field), getattr(direct, field))
    _, _, measured = independent(events, .0625, 128, 12, .2)
    for actual, expected in zip((child.freq, child.power, child.power_err, child.k),
                                measured, strict=True):
        np.testing.assert_allclose(actual, expected, rtol=0, atol=1e-12)
    return child.freq, child.power, child.k


def noise():
    return dict(noise=dict(value=2.0, lower=0.01, upper=15.0, fixed=False))


def test_grouped_constant_mean_curvature_and_deviance(grouped):
    freq, powers, counts = grouped
    result = fit_psd(
        freq,
        powers,
        12,
        "constant",
        noise(),
        bin_counts=counts,
        fourier_resolution=0.125,
    )
    mean = np.average(powers, weights=counts)
    assert mean != pytest.approx(powers.mean())
    shape = counts * 12
    row = result["parameters"][0]
    assert row["value"] == pytest.approx(mean)
    assert row["standard_error"] == pytest.approx(mean / np.sqrt(shape.sum()))
    likelihood = gamma.logpdf(powers, shape, scale=mean / shape).sum()
    saturated = gamma.logpdf(powers, shape, scale=powers / shape).sum()
    assert result["statistics"]["log_likelihood"] == pytest.approx(likelihood)
    assert result["statistics"]["saturated_deviance"] == pytest.approx(
        2 * (saturated - likelihood)
    )


def test_grouped_continuum_weighted_score_and_hessian(grouped):
    freq, power, counts = grouped
    base = 1.5 / np.sqrt(freq)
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


@pytest.mark.parametrize("change", ["length", "fractional", "zero", "boolean", "overflow", "misaligned"])
def test_grouped_shapes_refuse_misaligned_or_nonphysical_counts(grouped, change):
    freq, power, counts = grouped
    damaged = counts.tolist()
    if change == "length":
        damaged.pop()
    elif change == "fractional":
        damaged[1] += .5
    elif change == "zero":
        damaged[0] = 0
    elif change == "boolean":
        damaged[0] = True
    elif change == "overflow":
        damaged[-1] = 2**53
    else:
        damaged.reverse()
    with pytest.raises(ValueError):
        fit_psd(freq, power, 12, "constant", noise(), bin_counts=damaged,
                fourier_resolution=.125)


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
        "factor", "late_factor", "truncated_log", "truncated_linear",
    ],
)
def test_grouped_fit_rejects_unverified_membership(loaded_state, bad):
    from services.modeling_service import ModelingService, compute_psd_fit

    request = (
        rebinned(loaded_state, 1.5 if bad == "fractional" else 2., False)
        if bad in ("fractional", "truncated_linear")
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
        child.power[[3, 4]] = child.power[[4, 3]]
    elif bad == "count":
        child.m[[3, 4]] = child.m[[4, 3]]
    elif bad == "grid":
        child.freq[[3, 4]] = child.freq[[4, 3]]
    elif bad == "factor":
        child.result_identity["parameters"]["rebin_factor"] = .1
        child.result_identity["provenance"]["parameters"]["rebin_factor"] = .1
    elif bad.startswith("truncated"):
        for field in ("freq", "power", "power_err", "m", "k", "unnorm_power", "unnorm_power_err"):
            values = getattr(child, field, None)
            if np.ndim(values) == 1:
                setattr(child, field, values[:-1])
    if bad.startswith("late"):
        payload = service._prepare(request)
        computed = compute_psd_fit(payload)
        if bad == "late_counts":
            child.m[[3, 4]] = child.m[[4, 3]]
        elif bad == "late_factor":
            child.result_identity["provenance"]["parameters"]["rebin_factor"] = .1
        else:
            power = loaded_state.get_spectrum_data("parent").power
            power[[4, 5]] = power[[5, 4]]
        with pytest.raises(ValueError):
            service._publish(payload, computed)
    else:
        result = service.fit(request)
        assert not result["success"], result
    assert loaded_state.get_analysis_result("fit") is None


@pytest.mark.parametrize(
    "factor,log,dt,segment",
    [(2., False, .125, 4.75), (2., False, .125, 8.), (.13, True, .0625, 8.)],
)
def test_preserve_native_group_membership(loaded_state, factor, log, dt, segment):
    from services.modeling_service import ModelingService
    from services.spectrum_service import SpectrumService

    service = SpectrumService(loaded_state)
    parent = service.create_averaged_power_spectrum(
        "ev1", dt, segment, norm="leahy", output_name="parent"
    )
    assert parent["success"], parent["message"]
    original = loaded_state.get_spectrum_data("parent")
    # Store the exact native grid with the original operation parameters,
    # including the previous short grid when Stingray rounds down a whole bin.
    native = original.rebin_log(factor) if log else original.rebin(f=factor)
    identity = original.result_identity
    child = service._complete(
        native, "groups", "rebin_spectrum", identity["inputs"],
        dict(rebin_factor=factor, log=log, output_name="groups", norm=original.norm),
        [], parent=(identity, "parent"), pinned=True,
    )
    response = ModelingService(loaded_state).fit(dict(
        name="groups", expected_result_id=child["result_id"],
        grouped_parent_id=parent["data"]["result_id"], model="constant",
        parameters=noise(), output_name="fit", min_freq=0., max_freq=8., background=False,
    ))
    assert response["success"], response["message"]
    memberships = response["data"]["grouping"]["bin_counts"]
    assert sum(memberships) == (len(original.freq) if log else len(native.freq) * int(factor))
    np.testing.assert_array_equal(response["data"]["power"], native.power)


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
