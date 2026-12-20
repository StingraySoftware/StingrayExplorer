"""Independent display aggregation and lossless scientific-storage regressions."""

from copy import deepcopy
import json
import sys

import numpy as np
import pytest
from stingray import DynamicalPowerspectrum

from services.analysis_jobs import _preview
from services import scientific_compatibility
from services.display_projection import dynamical_projection
from services.project_service import ProjectService
from services.spectrum_service import SpectrumService
from services.state_manager import StateManager
from tests.mission_rxte import observed_window
from tests.mission_session import grant, grant_session as grant_session
from tests.test_rxte_dynamical_gap_view import capture as gap_capture
from tests.test_rxte_dynamical_grid import dynamical_state


@pytest.fixture(scope="module")
def measured_dynamic():
    return dynamical_state().get_spectrum_data("dynamic")


def test_uneven_rectangular_groups_use_all_original_cells_once(measured_dynamic):
    matrix = measured_dynamic.dyn_ps
    result = dynamical_projection(
        measured_dynamic, max_frequency_bins=4, max_time_bins=3
    )
    frequency_edges = [0, 255, 511, 767, 1023]
    time_edges = [0, 1, 2, 4]
    expected = [
        [
            np.mean(matrix[first:last, start:stop])
            for start, stop in zip(time_edges, time_edges[1:])
        ]
        for first, last in zip(frequency_edges, frequency_edges[1:])
    ]
    np.testing.assert_allclose(result["dyn_ps"], expected, rtol=2e-13)
    metadata = result["display_projection"]
    assert result["shape"] == metadata["full_shape"] == [1023, 4]
    assert metadata["display_shape"] == metadata["max_shape"] == [4, 3]
    assert metadata["frequency_index_edges"] == frequency_edges
    assert metadata["time_index_edges"] == time_edges
    for axis, indices, key in (
        (measured_dynamic.freq, frequency_edges, "frequency_ranges"),
        (measured_dynamic.time, time_edges, "time_ranges"),
    ):
        np.testing.assert_array_equal(
            metadata[key],
            # The display metadata explicitly serializes the original
            # endpoints to binary64; the measured source is not changed.
            [[float(axis[i]), float(axis[j - 1])]
             for i, j in zip(indices, indices[1:])],
        )
    np.testing.assert_allclose(
        result["freq"],
        [
            np.mean(measured_dynamic.freq[i:j])
            for i, j in zip(frequency_edges, frequency_edges[1:])
        ],
        rtol=2e-15,
    )
    np.testing.assert_allclose(
        result["time"],
        [
            np.mean(measured_dynamic.time[i:j])
            for i, j in zip(time_edges, time_edges[1:])
        ],
        rtol=2e-15,
    )
    assert metadata["method"] == "finite_mean"
    assert metadata["full_resolution_preserved"] is True


def test_measured_boundary_cells_remain_in_the_display_coverage(measured_dynamic):
    matrix = measured_dynamic.dyn_ps
    result = dynamical_projection(
        measured_dynamic, max_frequency_bins=3, max_time_bins=3
    )
    metadata = result["display_projection"]
    restored_total = 0
    visited = np.zeros_like(matrix, dtype=int)
    for row, (first, last) in enumerate(
        zip(metadata["frequency_index_edges"], metadata["frequency_index_edges"][1:])
    ):
        for column, (start, stop) in enumerate(
            zip(metadata["time_index_edges"], metadata["time_index_edges"][1:])
        ):
            original = matrix[first:last, start:stop]
            assert result["dyn_ps"][row][column] == pytest.approx(
                original.mean(), rel=2e-13
            )
            restored_total += result["dyn_ps"][row][column] * original.size
            visited[first:last, start:stop] += 1
    assert restored_total == pytest.approx(matrix.sum(), rel=2e-13)
    np.testing.assert_array_equal(visited, np.ones_like(visited))


@pytest.fixture(scope="module")
def measured_missing_windows():
    # The measured view represents only actually unobserved Fourier powers
    # as nulls. Use a detached spectrum for the projection checks.
    record = gap_capture()["legacy"]
    state = StateManager()
    events = observed_window(((0, 21), (26, 64)))
    state.add_event_data("m82_gap", events)
    response = SpectrumService(state).create_dynamical_power_spectrum(
        "m82_gap", 1 / 128, 1 / 16, output_name="gap"
    )
    assert response["success"]
    spectrum = state.get_spectrum_data("gap")
    spectrum.time = np.asarray(record["time"])
    spectrum.dyn_ps = np.asarray(record["dyn_ps"], dtype=float)
    return spectrum


def test_nonfinite_cells_are_omitted_without_converting_missing_power_to_zero(
    measured_missing_windows,
):
    spectrum = measured_missing_windows
    matrix = spectrum.dyn_ps
    original = matrix.tobytes()
    result = dynamical_projection(spectrum, max_frequency_bins=1, max_time_bins=512)
    data = result["dyn_ps"][0]
    edges = result["display_projection"]["time_index_edges"]
    for index, (lo, hi) in enumerate(zip(edges, edges[1:])):
        block = matrix[:, lo:hi]
        finite = block[np.isfinite(block)]
        if finite.size:
            assert data[index] == pytest.approx(finite.mean(), rel=2e-13, abs=1e-14)
        else:
            assert data[index] is None
    metadata = result["display_projection"]
    assert metadata["omitted_nonfinite"] == 330
    assert metadata["nonfinite_policy"] == "omit_from_display_mean"
    assert any(value is None for value in data)
    json.dumps(result, allow_nan=False)
    assert matrix.tobytes() == original


def test_representable_display_mean_does_not_overflow_with_large_finite_powers(
    measured_dynamic,
):
    # A numerical range stress on a real measured pattern. The extreme
    # scale exercises binary64 representation, not a physical normalization.
    spectrum = deepcopy(measured_dynamic)
    normalized = spectrum.dyn_ps / spectrum.dyn_ps.max()
    scale = np.finfo(float).max * 0.75
    spectrum.dyn_ps = np.asarray(normalized * scale, dtype=float)
    with np.errstate(over="ignore"):
        assert np.isinf(spectrum.dyn_ps.sum())
    result = dynamical_projection(spectrum, max_frequency_bins=1, max_time_bins=1)
    assert result["dyn_ps"][0][0] == pytest.approx(normalized.mean() * scale, rel=2e-13)
    assert result["display_projection"]["omitted_nonfinite"] == 0
    json.dumps(result, allow_nan=False)


def test_small_projection_keeps_each_cell_and_marks_identity_method(
    measured_missing_windows,
):
    # A true eight-window subset, including an omitted empty window.
    spectrum = deepcopy(measured_missing_windows)
    start = int(np.flatnonzero(~np.isfinite(spectrum.dyn_ps[0]))[0])
    spectrum.dyn_ps = spectrum.dyn_ps[:, start : start + 8].copy()
    spectrum.time = spectrum.time[start : start + 8].copy()
    matrix = spectrum.dyn_ps
    matrix.setflags(write=False)
    original = matrix.tobytes()
    result = dynamical_projection(spectrum)
    expected = [[float(v) if np.isfinite(v) else None for v in row] for row in matrix]
    assert result["dyn_ps"] == expected
    assert result["display_projection"]["method"] == "identity"
    assert result["display_projection"]["display_shape"] == result["shape"] == [3, 8]
    assert matrix.tobytes() == original
    assert not matrix.flags.writeable


def test_large_readonly_matrix_has_bounded_json_without_mutating_scientific_array():
    state = StateManager()
    intervals = ((0, 64), (70, 90))
    events = observed_window(intervals)
    state.add_event_data("m82", events)
    dt, length = 1 / 32768, 1 / 8
    response = SpectrumService(state).create_dynamical_power_spectrum(
        "m82", dt, length, norm="frac", output_name="large"
    )
    assert response["success"]
    spectrum = state.get_spectrum_data("large")
    matrix = spectrum.dyn_ps
    blocks = np.vstack(
        [
            np.diff(
                np.searchsorted(
                    events.time, lo + np.arange(int((hi - lo) / dt) + 1) * dt
                )
            ).reshape(-1, 4096)
            for lo, hi in intervals
        ]
    )
    keep = blocks.sum(axis=1) > 0
    retained = blocks[keep]
    expected = (
        2
        * dt
        * abs(np.fft.rfft(retained, axis=1)[:, 1:-1]) ** 2
        / (4096 * retained.mean() ** 2)
    )
    np.testing.assert_allclose(matrix, expected.T, rtol=2e-12, atol=2e-15)
    assert matrix.shape[0] == 2047 and matrix.shape[1] > 512
    matrix.setflags(write=False)
    original = matrix.tobytes()
    frequency = spectrum.freq.copy()
    time = spectrum.time.copy()
    result = dynamical_projection(spectrum)
    assert result["shape"] == list(matrix.shape)
    assert result["display_projection"]["display_shape"] == [512, 512]
    assert len(result["dyn_ps"]) == len(result["freq"]) == len(result["time"]) == 512
    assert all(len(row) == 512 for row in result["dyn_ps"])
    fe = np.arange(513) * matrix.shape[0] // 512
    te = np.arange(513) * matrix.shape[1] // 512
    sums = np.add.reduceat(np.add.reduceat(matrix, fe[:-1], axis=0), te[:-1], axis=1)
    np.testing.assert_allclose(
        result["dyn_ps"],
        sums / np.outer(np.diff(fe), np.diff(te)),
        rtol=2e-13,
        atol=2e-15,
    )
    # Real binary64 ordinates require variable-length JSON; bound the size
    # from the 512² cell cap and at most 26 characters per value/delimiter,
    # leaving room for the four axes, index edges and projection metadata.
    assert len(json.dumps(result, allow_nan=False).encode()) < 8_000_000
    assert matrix.tobytes() == original
    assert not matrix.flags.writeable
    np.testing.assert_array_equal(spectrum.freq, frequency)
    np.testing.assert_array_equal(spectrum.time, time)


@pytest.mark.parametrize("orientation", ["wide", "tall"])
def test_wide_and_tall_groups_weight_tiles_by_their_finite_cell_counts(orientation):
    state = StateManager()
    if orientation == "wide":
        dt, length = 1 / 16384, 1 / 4096
        ntime = 131073
        events = observed_window(((0, ntime * length),))
        state.add_event_data("m82", events)
        response = SpectrumService(state).create_dynamical_power_spectrum(
            "m82", dt, length, norm="leahy", output_name="grid"
        )
        assert response["success"], response
        spectrum = state.get_spectrum_data("grid")
        counts = np.diff(
            np.searchsorted(events.time, np.arange(ntime * 4 + 1) * dt)
        ).reshape(-1, 4)
        keep = counts.sum(axis=1) > 0
        measured = counts[keep]
        expected = (
            2
            * abs(np.fft.rfft(measured, axis=1)[:, 1]) ** 2
            / measured.sum(axis=1).mean()
        )
        np.testing.assert_allclose(spectrum.dyn_ps[0], expected, rtol=2e-12, atol=1e-13)
        # Reconstruct the genuine unavailable empty windows of a legacy view.
        matrix = np.full((1, ntime), np.nan)
        matrix[0, keep] = spectrum.dyn_ps[0]
        spectrum.time = (np.arange(ntime) + 0.5) * length
        spectrum.dyn_ps = matrix
        assert (
            np.isfinite(matrix[:, :65536]).sum()
            != np.isfinite(matrix[:, 65536:131072]).sum()
        )
    else:
        dt, samples = 1 / 262144, 262148
        length = dt * samples
        events = observed_window(((0, 2 * length),))
        state.add_event_data("m82", events)
        response = SpectrumService(state).create_dynamical_power_spectrum(
            "m82", dt, length, norm="leahy", output_name="grid"
        )
        assert response["success"], response
        spectrum = state.get_spectrum_data("grid")
        counts = np.diff(
            np.searchsorted(events.time, np.arange(2 * samples + 1) * dt)
        ).reshape(2, samples)
        expected = (
            2
            * abs(np.fft.rfft(counts, axis=1)[:, 1:-1]) ** 2
            / counts.sum(axis=1).mean()
        )
        np.testing.assert_allclose(spectrum.dyn_ps, expected.T, rtol=2e-12, atol=1e-13)
        spectrum.dyn_ps = spectrum.dyn_ps[:, :1]
        spectrum.time = spectrum.time[:1]
        matrix = spectrum.dyn_ps
    assert matrix.shape == ((1, 131073) if orientation == "wide" else (131073, 1))
    original = matrix.tobytes()
    result = dynamical_projection(spectrum, max_frequency_bins=1, max_time_bins=1)
    finite = matrix[np.isfinite(matrix)]
    assert result["dyn_ps"][0][0] == pytest.approx(finite.mean(), rel=2e-13)
    assert (
        result["display_projection"]["omitted_nonfinite"] == matrix.size - finite.size
    )
    assert matrix.tobytes() == original


def test_grouping_across_an_observation_gap_is_explicit(measured_missing_windows):
    result = dynamical_projection(measured_missing_windows, max_time_bins=1)
    metadata = result["display_projection"]
    assert metadata["time_gap_count"] == 1
    assert metadata["time_groups_crossing_gaps"] == [0]
    assert metadata["time_ranges"] == [[0.03125, 63.96875]]


def test_preview_restricts_photons_and_gtis_before_the_real_histogram():
    events = observed_window(((0, 64), (80, 90)))
    original_times = events.time.copy()
    original_energies = events.energy.copy()
    original_gti = events.gti.copy()
    real_lightcurve = scientific_compatibility.compatible_event_lightcurve
    observed = []

    def observe(frame, event, _arg):
        if event == "call" and frame.f_code is real_lightcurve.__code__:
            preview_events = frame.f_locals["events"]
            assert preview_events is not events
            assert np.max(preview_events.gti) <= 64
            assert np.max(preview_events.time) < 64
            observed.append(len(preview_events.time))

    previous = sys.getprofile()
    try:
        sys.setprofile(observe)
        result = _preview(events, 0.25, 4.0, "leahy")
    finally:
        sys.setprofile(previous)
    assert observed == [2198]
    assert result["n_segments"] == len(result["time"]) == 16
    assert result["preview"] is True
    measured = observed_window()
    reference = DynamicalPowerspectrum(
        measured.to_lc(0.25), segment_size=4, norm="leahy"
    )
    np.testing.assert_allclose(result["dyn_ps"], reference.dyn_ps, rtol=2e-13)
    np.testing.assert_array_equal(result["freq"], reference.freq)
    np.testing.assert_array_equal(result["time"], reference.time)
    np.testing.assert_array_equal(events.time, original_times)
    np.testing.assert_array_equal(events.energy, original_energies)
    np.testing.assert_array_equal(events.gti, original_gti)


@pytest.mark.parametrize(
    "options",
    [
        {"max_frequency_bins": 0},
        {"max_time_bins": -1},
        {"max_frequency_bins": 1.5},
    ],
)
def test_invalid_display_budget_is_refused(options, measured_dynamic):
    with pytest.raises(ValueError):
        dynamical_projection(measured_dynamic, **options)


@pytest.mark.parametrize("field,value", [("freq", [1]), ("time", [1])])
def test_misaligned_scientific_axes_are_refused(field, value, measured_dynamic):
    spectrum = deepcopy(measured_dynamic)
    setattr(spectrum, field, np.asarray(value))
    with pytest.raises(ValueError):
        dynamical_projection(spectrum)


@pytest.mark.parametrize("field", ["freq", "time"])
def test_complex_coordinates_cannot_be_silently_cast_into_display_axes(
    field, measured_dynamic
):
    spectrum = deepcopy(measured_dynamic)
    setattr(spectrum, field, getattr(spectrum, field) + 1j)
    with pytest.raises(ValueError):
        dynamical_projection(spectrum)


def test_unnamed_downsampled_result_keeps_its_full_scientific_matrix(measured_dynamic):
    state = StateManager()
    width = 1049 * 2**-20
    state.add_event_data("ev1", observed_window(((0, 8192 * width),)))
    result = SpectrumService(state).create_dynamical_power_spectrum(
        "ev1", 0.001, 2048 * width, norm="frac"
    )
    assert result["success"], result
    data = result["data"]
    original = measured_dynamic.dyn_ps
    assert data["display_projection"]["method"] == "finite_mean"
    assert isinstance(data["name"], str) and data["name"]
    stored = state.get_spectrum_data(data["name"])
    np.testing.assert_array_equal(stored.dyn_ps, original)
    assert stored.result_identity["result_id"] == data["result_id"]


def _check_project_arrays(tmp_path):
    state = StateManager()
    width = 1049 * 2**-20
    state.add_event_data("ev1", observed_window(((0, 8192 * width),)))
    result = SpectrumService(state).create_dynamical_power_spectrum(
        "ev1", 0.001, 2048 * width, norm="frac", output_name="dynamic"
    )
    assert result["success"]
    data = result["data"]
    spectrum = state.get_spectrum_data("dynamic")
    original = spectrum.dyn_ps.copy()
    original_frequency = spectrum.freq.copy()
    original_time = spectrum.time.copy()
    assert original.shape[0] > len(data["freq"])
    assert data["shape"] == list(original.shape)
    assert data["display_projection"]["full_resolution_preserved"] is True
    np.testing.assert_array_equal(state.get_spectrum_data("dynamic").dyn_ps, original)
    identity = deepcopy(spectrum.result_identity)
    assert any("time resolution" in w for w in identity["warnings"])
    assert "display_projection" not in identity["parameters"]

    renderer = {
        "Dynamical Power Spectrum": {"result": data, "warnings": data["warnings"]}
    }
    project = tmp_path / "full-dynamic.srproj"
    saved = ProjectService(state).save(str(project), grant(project, "write"), renderer)
    assert saved["success"], saved
    target = StateManager()
    opened = ProjectService(target).reopen(str(project), grant(project, "read"))
    assert opened["success"], opened
    restored = target.get_spectrum_data("dynamic")
    np.testing.assert_array_equal(restored.dyn_ps, original)
    np.testing.assert_array_equal(restored.freq, original_frequency)
    np.testing.assert_array_equal(restored.time, original_time)
    assert restored.dyn_ps.dtype == original.dtype
    assert restored.result_identity == identity
    assert opened["data"]["renderer"] == renderer


def test_display_projection_does_not_replace_full_scientific_project_arrays(
    tmp_path, grant_session
):
    grant_session.submit(_check_project_arrays, tmp_path).result()
