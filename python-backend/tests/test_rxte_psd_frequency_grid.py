"""Actual measured FFT coordinates on native and float64 platforms."""

from tests.check_rxte_psd_frequency_grid import check_assessment, check_core, check_odd_grid, check_roundtrip, check_simulation_input
from tests.mission_session import grant_session as grant_session


def test_original_and_grouped_frequency_grid_roundtrip(grant_session, tmp_path):
    grant_session.submit(check_roundtrip, tmp_path).result(timeout=120)


def test_wide_original_frequency_grid_matches_independent_fft():
    check_core(wide=True)


def test_calibrated_assessment_preserves_the_measured_native_source():
    check_assessment()


def test_odd_tick_aligned_original_frequency_grid():
    check_odd_grid()


def test_psd_simulation_input_retains_the_verified_native_grid_lineage():
    check_simulation_input()
