"""Keep high-epoch RXTE colour segments aligned with elapsed photon times."""

import warnings

import numpy as np
import pytest

from services.color_service import ColorService
from services.state_manager import StateManager
from tests.clock_oracles import expected_fft_origin
from tests.mission_rxte import load_observation, reference_events


def test_rxte_colour_segments_match_elapsed_photon_clock():
    state = StateManager()
    original = load_observation(state)
    raw = reference_events()
    origin, stop = raw.gti[0]
    events = raw.apply_mask((raw.time >= origin) & (raw.time < stop))
    events.gti = raw.gti.copy()
    local = events.shift(-origin)
    # Force Stingray's time intervals for unbinned photons, including on 2.2.
    local.dt = 0
    dt = 0.01
    soft, hard, total = [0.5, 6], [6, 80], [0.5, 80]
    response = ColorService(state).color_evolution(
        "m82", soft, hard, total, segment_size=dt, output_name="hr"
    )
    assert response["success"], response["message"]
    data = response["data"]
    edges = np.arange(9901) * dt
    assert edges[-1] <= stop - origin < edges[-1] + dt
    times = events.time - origin
    valid = np.diff(np.searchsorted(times, edges)) >= 2
    assert valid.sum() == 466
    assert data["n_segments"] == valid.sum()
    assert data["n_skipped_segments"] == 9900 - valid.sum()
    assert data["exposure_used"] == pytest.approx(valid.sum() * dt, abs=1e-12)
    assert data["exposure_total"] == stop - origin
    assert any("9434 segments" in note for note in data["warnings"])
    assert any("undefined" in note for note in data["warnings"])
    with warnings.catch_warnings():
        warnings.filterwarnings(
            "ignore", message=r"Segment .*has one data point or less"
        )
        starts, stops, colors, color_errors = local.get_color_evolution(
            [soft, hard], dt
        )
        t0, t1, rates, rate_errors = local.get_intensity_evolution(total, dt)
    np.testing.assert_array_equal(starts, t0)
    np.testing.assert_array_equal(stops, t1)
    # The renderer uses binary64 seconds even on x87 hosts. Require exact
    # equality after a single conversion back to the displayed clock.
    for field, local_time in (
        ("start", starts[valid]),
        ("stop", stops[valid]),
        ("time", (starts[valid] + stops[valid]) / 2),
    ):
        np.testing.assert_array_equal(
            data[field], np.asarray(origin + local_time, float)
        )
    for field, direct in (
        ("intensity", rates),
        ("intensity_error", rate_errors),
        ("color1", colors),
        ("color1_error", color_errors),
    ):
        np.testing.assert_array_equal(
            np.asarray(data[field], float), np.asarray(direct, float)
        )

    def counts(band):
        selected = times[(events.energy >= band[0]) & (events.energy < band[1])]
        return np.diff(np.searchsorted(selected, edges))[valid]

    a, b, n = map(counts, (soft, hard, total))
    np.testing.assert_array_equal(n, a + b)
    np.testing.assert_allclose(rates, n / dt, rtol=2e-12)
    np.testing.assert_allclose(rate_errors, np.sqrt(n) / dt, rtol=2e-12)
    finite = (a > 0) & (b > 0)
    np.testing.assert_array_equal(np.isfinite(colors), finite)
    np.testing.assert_array_equal(np.isfinite(color_errors), finite)
    ratio = b[finite] / a[finite]
    np.testing.assert_allclose(colors[finite], ratio, rtol=1e-14)
    np.testing.assert_allclose(
        color_errors[finite],
        ratio * (1 / np.sqrt(a[finite]) + 1 / np.sqrt(b[finite])),
        rtol=1e-14,
    )
    record = state.get_analysis_result("hr")
    expected_origin = expected_fft_origin(raw.gti, dt)
    assert np.longdouble(record["provenance"]["parameters"]["segment_origin_s"]) == expected_origin
    np.testing.assert_array_equal(original.time, raw.time)
    np.testing.assert_array_equal(original.gti, raw.gti)
    assert original.dt == raw.dt
