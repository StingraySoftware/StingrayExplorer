"""Independent display aggregation and lossless scientific-storage regressions."""

from copy import deepcopy
import json
from types import SimpleNamespace

import numpy as np
import pytest
from stingray import DynamicalPowerspectrum, EventList, Lightcurve

from services.analysis_jobs import _preview
from services import scientific_compatibility
from services.display_projection import dynamical_projection
from services.project_service import ProjectService
from services.spectrum_service import SpectrumService
from services.state_manager import StateManager
from tests.test_io_utility_service import TEST_SECRET, make_grant


def _spectrum(matrix, *, frequency=None, time=None):
    values = np.asarray(matrix)
    return SimpleNamespace(
        dyn_ps=values,
        freq=np.asarray(
            frequency if frequency is not None else np.arange(values.shape[0]) + 0.5,
            dtype=float,
        ),
        time=np.asarray(
            time if time is not None else np.arange(values.shape[1]) + 0.5,
            dtype=float,
        ),
        segment_size=1.0,
        dt=1.0,
    )


def test_uneven_rectangular_groups_use_all_original_cells_once():
    # Hard-coded source rectangles provide an oracle independent of the
    # production grouping/reduction algorithm, including both short edges.
    matrix = np.arange(35, dtype=float).reshape(5, 7)
    result = dynamical_projection(
        _spectrum(matrix), max_frequency_bins=3, max_time_bins=2
    )
    frequency_edges = [0, 1, 3, 5]
    time_edges = [0, 3, 7]
    expected = [
        [
            np.mean(matrix[first:last, start:stop])
            for start, stop in zip(time_edges, time_edges[1:])
        ]
        for first, last in zip(frequency_edges, frequency_edges[1:])
    ]
    np.testing.assert_allclose(result["dyn_ps"], expected)
    metadata = result["display_projection"]
    assert result["shape"] == metadata["full_shape"] == [5, 7]
    assert metadata["display_shape"] == [3, 2]
    assert metadata["max_shape"] == [3, 2]
    assert metadata["frequency_index_edges"] == frequency_edges
    assert metadata["time_index_edges"] == time_edges
    assert metadata["frequency_ranges"] == [[0.5, 0.5], [1.5, 2.5], [3.5, 4.5]]
    assert metadata["time_ranges"] == [[0.5, 2.5], [3.5, 6.5]]
    np.testing.assert_array_equal(result["freq"], [0.5, 2, 4])
    np.testing.assert_array_equal(result["time"], [1.5, 5])
    assert metadata["method"] == "finite_mean"
    assert metadata["full_resolution_preserved"] is True


def test_boundary_impulses_remain_in_the_display_coverage():
    matrix = np.zeros((11, 13))
    matrix[0, 0] = 2
    matrix[0, -1] = 3
    matrix[-1, 0] = 5
    matrix[-1, -1] = 7
    result = dynamical_projection(
        _spectrum(matrix), max_frequency_bins=3, max_time_bins=4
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
            restored_total += result["dyn_ps"][row][column] * original.size
            visited[first:last, start:stop] += 1
    assert restored_total == pytest.approx(17)
    np.testing.assert_array_equal(visited, np.ones_like(visited))


def test_nonfinite_cells_are_omitted_without_converting_missing_power_to_zero():
    matrix = np.array(
        [[np.nan, np.inf, 2, 4], [-np.inf, np.nan, 6, np.nan]], dtype=float
    )
    result = dynamical_projection(
        _spectrum(matrix), max_frequency_bins=1, max_time_bins=2
    )
    assert result["dyn_ps"] == [[None, 4.0]]
    metadata = result["display_projection"]
    assert metadata["omitted_nonfinite"] == 5
    assert metadata["nonfinite_policy"] == "omit_from_display_mean"
    json.dumps(result, allow_nan=False)
    assert np.isnan(matrix[0, 0]) and np.isposinf(matrix[0, 1])


def test_representable_display_mean_does_not_overflow_with_large_finite_powers():
    matrix = np.full((2, 2), 1e308)
    result = dynamical_projection(
        _spectrum(matrix), max_frequency_bins=1, max_time_bins=1
    )
    assert result["dyn_ps"][0][0] == pytest.approx(1e308)
    assert result["display_projection"]["omitted_nonfinite"] == 0
    json.dumps(result, allow_nan=False)


def test_small_projection_keeps_each_cell_and_marks_identity_method():
    matrix = np.array([[0, -2, np.nan], [4, 8, np.inf]], dtype=float)
    matrix.setflags(write=False)
    original = matrix.tobytes()
    result = dynamical_projection(_spectrum(matrix))
    assert result["dyn_ps"] == [[0.0, -2.0, None], [4.0, 8.0, None]]
    assert result["display_projection"]["method"] == "identity"
    assert result["display_projection"]["display_shape"] == [2, 3]
    assert result["shape"] == [2, 3]
    assert matrix.tobytes() == original
    assert not matrix.flags.writeable


def test_large_readonly_matrix_has_bounded_json_without_mutating_scientific_array():
    matrix = np.full((1025, 1027), 7.25)
    matrix.setflags(write=False)
    original = matrix.tobytes()
    spectrum = _spectrum(matrix)
    frequency = spectrum.freq.copy()
    time = spectrum.time.copy()
    result = dynamical_projection(spectrum)
    assert result["shape"] == [1025, 1027]
    assert result["display_projection"]["display_shape"] == [512, 512]
    assert len(result["dyn_ps"]) == len(result["freq"]) == 512
    assert all(len(row) == 512 for row in result["dyn_ps"])
    assert len(result["time"]) == 512
    np.testing.assert_allclose(
        result["dyn_ps"], np.full((512, 512), 7.25), rtol=2e-16, atol=0
    )
    assert len(json.dumps(result, allow_nan=False).encode()) < 4_000_000
    assert matrix.tobytes() == original
    assert not matrix.flags.writeable
    np.testing.assert_array_equal(spectrum.freq, frequency)
    np.testing.assert_array_equal(spectrum.time, time)


@pytest.mark.parametrize("shape", [(1, 131073), (131073, 1)])
def test_very_wide_and_tall_groups_weight_tiles_by_their_finite_cell_counts(shape):
    matrix = np.full(shape, 4.0)
    matrix.ravel()[:65536] = np.nan
    matrix.ravel()[-1] = 10
    original = matrix.tobytes()
    result = dynamical_projection(
        _spectrum(matrix), max_frequency_bins=1, max_time_bins=1
    )
    assert result["dyn_ps"][0][0] == pytest.approx((65536 * 4 + 10) / 65537)
    assert result["display_projection"]["omitted_nonfinite"] == 65536
    assert matrix.tobytes() == original


def test_grouping_across_an_observation_gap_is_explicit():
    result = dynamical_projection(
        _spectrum(np.ones((2, 4)), time=[0.5, 1.5, 100.5, 101.5]),
        max_time_bins=1,
    )
    metadata = result["display_projection"]
    assert metadata["time_gap_count"] == 1
    assert metadata["time_groups_crossing_gaps"] == [0]
    assert metadata["time_ranges"] == [[0.5, 101.5]]


def test_preview_restricts_photons_and_gtis_before_the_real_histogram(monkeypatch):
    times = np.concatenate(
        [np.arange(1000.001, 1064, 0.0064), np.arange(50000, 50010, 0.01)]
    )
    events = EventList(
        time=times,
        energy=np.linspace(1, 10, len(times)),
        gti=[[1000, 1001000]],
    )
    original_times = events.time.copy()
    original_energies = events.energy.copy()
    original_gti = events.gti.copy()
    real_lightcurve = scientific_compatibility.compatible_event_lightcurve
    observed = []

    def measured_histogram(preview_events, dt):
        # Instrument the actual call boundary and then execute the real
        # histogram. No scientific result is substituted by this probe.
        assert preview_events is not events
        assert np.max(preview_events.gti) <= 1064
        assert np.max(preview_events.time) < 1064
        observed.append(len(preview_events.time))
        return real_lightcurve(preview_events, dt)

    monkeypatch.setattr(
        scientific_compatibility, "compatible_event_lightcurve", measured_histogram
    )
    result = _preview(events, 0.25, 4.0, "leahy")
    assert observed == [np.count_nonzero((times >= 1000) & (times < 1064))]
    assert result["n_segments"] == 16
    assert len(result["time"]) == 16
    assert result["preview"] is True
    edges = 1000 + np.arange(257) * 0.25
    reference = DynamicalPowerspectrum(
        Lightcurve(
            edges[:-1] + 0.125,
            np.histogram(times, bins=edges)[0],
            dt=0.25,
            gti=[[1000, 1064]],
            skip_checks=True,
        ),
        segment_size=4,
        norm="leahy",
    )
    np.testing.assert_allclose(result["dyn_ps"], reference.dyn_ps)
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
def test_invalid_display_budget_is_refused(options):
    with pytest.raises(ValueError):
        dynamical_projection(_spectrum(np.ones((2, 3))), **options)


@pytest.mark.parametrize("field,value", [("freq", [1]), ("time", [1])])
def test_misaligned_scientific_axes_are_refused(field, value):
    spectrum = _spectrum(np.ones((2, 3)))
    setattr(spectrum, field, np.asarray(value))
    with pytest.raises(ValueError):
        dynamical_projection(spectrum)


@pytest.mark.parametrize("field", ["freq", "time"])
def test_complex_coordinates_cannot_be_silently_cast_into_display_axes(field):
    spectrum = _spectrum(np.ones((2, 3)))
    setattr(spectrum, field, getattr(spectrum, field) + 1j)
    with pytest.raises(ValueError):
        dynamical_projection(spectrum)


def test_unnamed_downsampled_result_keeps_its_full_scientific_matrix():
    rng = np.random.default_rng(481)
    curve = Lightcurve(
        np.arange(8192) * 0.0625 + 0.03125,
        rng.poisson(8, 8192),
        dt=0.0625,
        gti=[[0, 512]],
        skip_checks=True,
    )
    spectrum = DynamicalPowerspectrum(curve, segment_size=128, norm="leahy")
    original = spectrum.dyn_ps.copy()
    state = StateManager()
    data = SpectrumService(state)._complete(
        spectrum,
        None,
        "dynamical_power_spectrum",
        [],
        {"dt": 0.0625, "segment_size": 128, "norm": "leahy", "output_name": None},
        [],
    )
    assert data["display_projection"]["method"] == "finite_mean"
    assert isinstance(data["name"], str) and data["name"]
    stored = state.get_spectrum_data(data["name"])
    assert stored is spectrum
    np.testing.assert_array_equal(stored.dyn_ps, original)
    assert stored.result_identity["result_id"] == data["result_id"]


def test_display_projection_does_not_replace_full_scientific_project_arrays(
    tmp_path, monkeypatch
):
    monkeypatch.setenv("STINGRAY_FILE_GRANT_SECRET", TEST_SECRET)
    rng = np.random.default_rng(923)
    curve = Lightcurve(
        np.arange(8192) * 0.0625 + 0.03125,
        rng.poisson(8, 8192),
        dt=0.0625,
        gti=[[0, 512]],
        skip_checks=True,
    )
    spectrum = DynamicalPowerspectrum(curve, segment_size=128, norm="leahy")
    original = spectrum.dyn_ps.copy()
    original_frequency = spectrum.freq.copy()
    original_time = spectrum.time.copy()
    state = StateManager()
    data = SpectrumService(state)._complete(
        spectrum,
        "full_dynamic",
        "dynamical_power_spectrum",
        [],
        {"dt": 0.0625, "segment_size": 128, "norm": "leahy"},
        ["Recorded scientific caveat"],
    )
    assert original.shape[0] > len(data["freq"])
    assert data["shape"] == list(original.shape)
    assert data["display_projection"]["full_resolution_preserved"] is True
    np.testing.assert_array_equal(
        state.get_spectrum_data("full_dynamic").dyn_ps, original
    )
    identity = deepcopy(spectrum.result_identity)
    assert identity["warnings"] == ["Recorded scientific caveat"]
    assert "display_projection" not in identity["parameters"]

    renderer = {
        "Dynamical Power Spectrum": {"result": data, "warnings": data["warnings"]}
    }
    project = tmp_path / "full-dynamic.srproj"
    saved = ProjectService(state).save(
        str(project), make_grant(project, "write"), renderer
    )
    assert saved["success"], saved
    target = StateManager()
    opened = ProjectService(target).reopen(str(project), make_grant(project, "read"))
    assert opened["success"], opened
    restored = target.get_spectrum_data("full_dynamic")
    np.testing.assert_array_equal(restored.dyn_ps, original)
    np.testing.assert_array_equal(restored.freq, original_frequency)
    np.testing.assert_array_equal(restored.time, original_time)
    assert restored.dyn_ps.dtype == original.dtype
    assert restored.result_identity == identity
    assert opened["data"]["renderer"] == renderer
