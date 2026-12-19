"""Refuse impossible grids on the actual M82 GTI before calling Stingray."""

import numpy as np
import pytest

from services.color_service import ColorService
from services.energy_grid import (
    color_grid_error,
    fft_segment_bytes,
    segment_counts,
    segment_grid_error,
    variance_grid_error,
)
from services.job_memory import JobMemoryBudget
from services.state_manager import StateManager
from services.varenergy_service import VarEnergyService
from tests.mission_rxte import load_observation, observed_window


@pytest.mark.parametrize("duration,low,high", [(8, 0.125, 1), (1e-8, 1e8, 2e8)])
def test_check_grid_before_allocating(duration, low, high):
    state = StateManager()
    events = load_observation(state)
    svc = VarEnergyService(state)
    # Probe validation alone first. Never construct the oversized grid on failure.
    _, _, error = svc._validate_timing(events, 1e-9, duration, low, high)
    assert error and "memory" in error
    result = svc.rms_spectrum(
        "m82", bin_time=1e-9, segment_size=duration, freq_min=low, freq_max=high,
        energy_min=0.5, energy_max=80, n_bands=3, output_name="large",
    )
    assert not result["success"] and "memory" in result["message"]
    assert state.get_analysis_result("large") is None


def test_reject_oversized_energy_axis():
    state = StateManager()
    load_observation(state)
    error = VarEnergyService(state)._energy_spec_error(0.5, 80, 10**12, False)
    assert error and "memory" in error


def test_variance_and_colour_refuse_oversized_grids():
    state = StateManager()
    events = load_observation(state)
    assert variance_grid_error(events.gti, 1e-9, 3)
    assert segment_grid_error(events.gti, 1e-9)
    variance = VarEnergyService(state).excess_variance_spectrum(
        "m82", bin_time=1e-9, energy_min=0.5, energy_max=80, n_bands=3, output_name="large",
    )
    colour = ColorService(state).color_evolution(
        "m82", (0.5, 6), (6, 80), (0.5, 80), segment_size=1e-9, output_name="large",
    )
    for result in (variance, colour):
        assert not result["success"] and "memory" in result["message"]
    assert "bin_time" in variance["message"]
    assert "longer segments" in colour["message"]
    assert state.get_analysis_result("large") is None


def test_normal_colour_after_rejection():
    state = StateManager()
    events = load_observation(state)
    svc = ColorService(state)
    params = dict(
        event_list_name="m82", color1_soft=(0.5, 6), color1_hard=(6, 80),
        intensity_band=(0.5, 80), output_name="colour",
    )
    assert segment_grid_error(events.gti, 1e-9)
    rejected = svc.color_evolution(**params, segment_size=1e-9)
    assert not rejected["success"] and "memory" in rejected["message"]
    result = svc.color_evolution(**params, segment_size=8)
    assert result["success"], result["message"]
    data = result["data"]
    assert data["n_segments"] == 12 and data["exposure_used"] == 96
    for i in range(12):
        start = events.gti[0, 0] + i * 8
        energy = events.energy[(events.time >= start) & (events.time < start + 8)]
        soft = np.count_nonzero((energy >= 0.5) & (energy < 6))
        hard = np.count_nonzero((energy >= 6) & (energy < 80))
        assert data["color1"][i] == pytest.approx(hard / soft, rel=1e-13)
        assert data["intensity"][i] == (hard + soft) / 8


@pytest.mark.parametrize("duration", [None, 1 / 8])
def test_colour_admission_counts_retained_result_columns(duration):
    edges = np.arange(513, dtype=np.longdouble) / 8
    windows = list(zip(edges[:-1], edges[1:], strict=True))
    events = observed_window(windows if duration is None else ((0, 64),))
    left = np.searchsorted(events.time, edges[:-1])
    right = np.searchsorted(events.time, edges[1:])
    assert len(events.time) == 2198
    assert np.count_nonzero(right - left > 1) == 481

    def admission(has_color2, budget):
        return color_grid_error(
            events.gti, duration, photon_count=len(events.time),
            has_color2=has_color2, budget=budget,
        )

    assert "retained colour segments" in admission(True, 400 * 1024)
    assert "retained colour segments" in admission(True, 550 * 1024)
    assert admission(False, 550 * 1024) is None
    assert admission(True, 700 * 1024) is None


def test_colour_admission_allows_sparse_measured_windows():
    events = observed_window()
    duration = 1 / 1024
    segments = segment_counts(events.gti, duration).sum()
    assert segments == 65536
    assert segments > 50 * (len(events.time) // 2)
    assert color_grid_error(
        events.gti, duration, photon_count=len(events.time),
        has_color2=True, budget=8 * 1024**2,
    ) is None


def test_sub_tick_fft_boundary_storage_before_allocation():
    state = StateManager()
    events = load_observation(state)
    tick = float(events.dt)
    assert tick == 2**-20
    # Even four bins per FFT require >100 million segment indices here.
    # Inspect validation alone. Never start the oversized transforms.
    _, _, error = VarEnergyService(state)._validate_timing(
        events, tick / 4, tick, 1 / tick, 1.5 / tick, 5
    )
    segments = segment_counts(events.gti, tick).sum()
    assert segments > 100_000_000
    assert fft_segment_bytes(segments, paired=True) > fft_segment_bytes(segments, paired=False)
    assert fft_segment_bytes(segments, paired=False) > 239 * segments
    if JobMemoryBudget(1).worker_budget_bytes < 320 * segments:
        assert error and "segment boundaries" in error
