"""RXTE PCA powers, exposure and segment times near the GTI tolerance."""

import numpy as np
import pytest
from stingray import DynamicalPowerspectrum
from stingray.fourier import integrate_power_in_frequency_range

from models.event_selection import NonSpectralEventSelection
from services.job_memory import JobMemoryBudget
from services.power_color_helpers import (
    check_power_color_allocation,
    validate_power_color_inputs,
)
from services.state_manager import StateManager
from services.timing_service import TimingService
from tests.clock_oracles import expected_fft_origin
from tests.mission_rxte import load_observation
from tests.test_rxte_fft_boundaries import observation, separated


def test_rxte_power_colour_segments_preserve_gap():
    events, gtis = observation()
    state = StateManager()
    original = load_observation(state)
    dt, length = 1 / 8, 8
    edges = [1, 3, 7, 15, 30]
    bands = {
        name: (lo / length, hi / length)
        for name, lo, hi in zip("ABCD", edges[:-1], edges[1:], strict=True)
    }
    result = TimingService(state).calculate_power_colors(
        "m82",
        dt,
        length,
        bands,
        selection=NonSpectralEventSelection(gti=gtis.tolist()),
        output_name="powers",
    )
    assert result["success"], result["message"]
    data = result["data"]
    counts = []
    for lo, hi in gtis:
        selected = events.time[(events.time >= lo) & (events.time < hi)]
        counts.append(np.histogram(selected - lo, bins=64, range=(0, 8))[0])
    counts = np.array(counts)
    np.testing.assert_array_equal(counts.sum(axis=1), [264, 300])
    rates = counts.sum(axis=1) / length
    np.testing.assert_array_equal(data["segment_count_rates"], rates)
    np.testing.assert_array_equal(data["time"], np.asarray(gtis[:, 0] + 4, float))
    direct = DynamicalPowerspectrum(
        separated(events, gtis), segment_size=length, sample_time=dt, norm="frac"
    )
    np.testing.assert_array_equal(direct.freq, np.arange(1, 32) / length)
    assert data["df"] == direct.df == 1 / length
    assert data["common_mean_count_rate"] == direct.meanrate == rates.mean()
    noise = 2 * rates / rates.mean() ** 2
    np.testing.assert_allclose(data["poisson_power_by_segment"], noise, rtol=2e-15)
    power = abs(np.fft.rfft(counts)[:, 1:-1]) ** 2 * 2 * dt / (64 * counts.mean() ** 2)
    np.testing.assert_allclose(direct.dyn_ps.T, power, rtol=2e-12, atol=2e-15)
    for i, density in enumerate(power):
        for name, (lo, hi) in bands.items():
            first, last = int(lo * length) - 1, int(hi * length)
            w = np.full(last - first, 1 / length)
            w[[0, -1]] /= 2
            target = (
                np.dot(density[first:last] - noise[i], w),
                np.linalg.norm(density[first:last] * w),
            )
            reference = integrate_power_in_frequency_range(
                direct.freq,
                direct.dyn_ps[:, i],
                [lo, hi],
                df=direct.df,
                m=1,
                poisson_power=noise[i],
            )
            measured = (
                data["power_colors"][name][i],
                data["band_variance_errors"][name][i],
            )
            np.testing.assert_allclose(measured, target, rtol=2e-12, atol=2e-15)
            np.testing.assert_allclose(measured, reference, rtol=2e-12, atol=2e-15)
    params = state.get_analysis_result("powers")["provenance"]["parameters"]
    assert params["fft_gti_guard"]["before_gti"] == [1]
    np.testing.assert_array_equal(original.time, events.time)
    np.testing.assert_array_equal(original.gti, events.gti)


def test_crab_power_colour_sparse_times_return_to_mission_epoch():
    from tests.mission_astrosat import detector_pair

    events, _ = detector_pair()
    dt = float(20 * events.dt)
    length = dt * 24
    origin = events.gti[0, 0]
    state = StateManager()
    state.add_event_data("crab", events)
    edges = [1, 3, 5, 7, 10]
    bands = {
        key: (lo / length, hi / length)
        for key, lo, hi in zip("ABCD", edges[:-1], edges[1:], strict=True)
    }
    result = TimingService(state).calculate_power_colors(
        "crab", dt, length, bands, output_name="crab_power"
    )
    assert result["success"], result["message"]
    data = result["data"]
    local = events.shift(-origin)
    direct = DynamicalPowerspectrum(
        local, sample_time=dt, segment_size=length, norm="frac"
    )
    counts = np.histogram(events.time - origin, bins=np.arange(39 * 24 + 1) * dt)[
        0
    ].reshape(39, 24)
    retained = counts.sum(axis=1) >= 2
    assert retained.sum() == 34
    np.testing.assert_array_equal(
        data["time"], np.asarray(origin + (np.arange(39) + 0.5) * length, float)
    )
    np.testing.assert_allclose(
        data["segment_count_rates"], counts.sum(axis=1) / length, rtol=2e-15
    )
    mean = counts[retained].mean()
    density = (
        abs(np.fft.rfft(counts[retained], axis=1)[:, 1:-1]) ** 2
        * 2
        * dt
        / (24 * mean**2)
    )
    np.testing.assert_allclose(direct.dyn_ps.T, density, rtol=2e-12, atol=2e-15)
    for name, powers in data["power_colors"].items():
        np.testing.assert_array_equal(np.isfinite(np.asarray(powers, float)), retained)
        first, last = bands[name]
        for j, i in enumerate(np.flatnonzero(retained)):
            noise = 2 * counts[i].sum() / length / direct.meanrate**2
            reference = integrate_power_in_frequency_range(
                direct.freq,
                direct.dyn_ps[:, j],
                [first, last],
                df=direct.df,
                m=1,
                poisson_power=noise,
            )
            np.testing.assert_allclose(
                [powers[i], data["band_variance_errors"][name][i]],
                reference,
                rtol=2e-12,
                atol=2e-15,
            )
    expected_origin = expected_fft_origin(events.gti, length)
    assert np.longdouble(data["provenance"]["parameters"]["fft_origin_s"]) == expected_origin
    assert events.gti[0, 0] == origin


@pytest.mark.parametrize(
    "bins,advice", [(16, "longer segments"), (524288, "Increase dt")]
)
def test_power_colour_grid_at_rxte_tick(bins, advice):
    events, _ = observation()
    dt = float(events.dt)
    duration = dt * bins
    edges = [1, 2, 3, 4, 6]
    bands = {
        key: (lo / duration, hi / duration)
        for key, lo, hi in zip("ABCD", edges[:-1], edges[1:], strict=True)
    }
    # Both requests fit the existing per-segment limits. Do not construct
    # either full grid, even if an unusually large host could support it.
    assert validate_power_color_inputs(dt, duration, bands) == bands
    limits = JobMemoryBudget(1)
    budget = limits.worker_cap(min(1024**3, limits.worker_budget_bytes))
    with pytest.raises(ValueError, match=advice):
        check_power_color_allocation(events.gti, dt, duration, budget)
    check_power_color_allocation(events.gti, 1 / 64, 16, budget)
