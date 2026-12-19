"""Shared production-backed measured RXTE grouped-fit fixture."""

import numpy as np
from stingray import AveragedPowerspectrum

from services.modeling_service import ModelingService
from services.spectrum_service import SpectrumService
from services.state_manager import StateManager
from tests.mission_rxte import load_observation, reference_events


def noise():
    return dict(noise=dict(value=2.0, lower=0.01, upper=15.0, fixed=False))



def rebinned(state, factor=0.2, log=True):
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



def fit_grouped(factor, log):
    state = StateManager()
    load_observation(state, "ev1")
    request = rebinned(state, factor, log)
    response = ModelingService(state).fit(request)
    assert response["success"], response
    fit = state.get_analysis_result("fit")
    parent = state.get_spectrum_data("parent")
    child = state.get_spectrum_data("groups")
    events = reference_events()
    direct = AveragedPowerspectrum.from_events(
        events,
        dt=0.0625,
        segment_size=8.0,
        norm="leahy",
        silent=True,
    )
    counts = np.diff(
        np.searchsorted(events.time, events.gti[0, 0] + np.arange(1537) / 16)
    )
    independent = (
        2
        * np.sum(abs(np.fft.rfft(counts.reshape(12, 128)))[:, 1:-1] ** 2, axis=0)
        / counts.sum()
    )
    assert parent.m == direct.m == 12
    for spectrum in (parent, direct):
        np.testing.assert_array_equal(spectrum.freq, np.arange(1, 64) / 8)
        np.testing.assert_allclose(spectrum.power, independent, atol=1e-12, rtol=2e-13)
    membership = np.broadcast_to(child.m / parent.m, child.freq.shape).astype(int)
    starts = np.cumsum(membership) - membership
    measured = np.array(
        [
            independent[start : start + size].mean()
            for start, size in zip(starts, membership)
        ]
    )
    indices = fit["input_snapshot"]["frequency_indices"]
    shapes = membership[indices] * 12
    np.testing.assert_allclose(fit["power"], measured[indices], rtol=2e-13)
    assert fit["grouping"]["first_fourier_bin"] == starts[indices[0]] + 1
    np.testing.assert_array_equal(fit["grouping"]["bin_counts"], membership[indices])
    return state, fit, shapes


def posterior_request(fit, *, steps=800):
    return dict(
        fit_name="fit",
        expected_fit_id=fit["result_id"],
        output_name="posterior",
        priors={"noise": {"kind": "log_uniform", "lower": 0.1, "upper": 10.0}},
        walkers=8,
        warmup_steps=200,
        sample_steps=steps,
        seed=1932,
        predictive_draws=32,
        background=False,
    )

