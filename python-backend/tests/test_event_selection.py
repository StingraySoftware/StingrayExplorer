"""EventSelection request model, its application to a detached copy, and lineage."""

from pathlib import Path

import numpy as np
import pytest
from pydantic import ValidationError
from stingray import EventList

from models.event_selection import EventSelection
from services.event_selection import EventSelectionError, apply_event_selection
from services.project_service import decode, encode
from services.spectrum_products import input_snapshot
from services.state_manager import StateManager

REPOSITORY_DATA = Path(__file__).resolve().parents[2] / "files" / "data"


def _events(**columns):
    times = np.arange(10, dtype=float) + 0.5
    return EventList(time=times, gti=[[0.0, 10.0]], **columns)


# --- request model -------------------------------------------------------


def test_energy_and_pi_ranges_are_mutually_exclusive():
    with pytest.raises(ValidationError, match="energy_range or pi_range"):
        EventSelection(energy_range=[0.5, 2.0], pi_range=[10, 50])


@pytest.mark.parametrize(
    "fields",
    [
        {"energy_range": [2.0, 0.5]},
        {"energy_range": [2.0, 2.0]},
        {"pi_range": [50, 10]},
        {"time_intervals": [[5.0, 1.0]]},
        {"gti": [[3.0, 3.0]]},
    ],
)
def test_inverted_or_empty_ranges_are_rejected(fields):
    with pytest.raises(ValidationError, match="lower bound must be below"):
        EventSelection(**fields)


@pytest.mark.parametrize(
    "fields",
    [
        {"energy_range": [-1.0, 2.0]},
        {"energy_range": [0.5, float("inf")]},
        {"energy_range": [float("nan"), 2.0]},
        {"pi_range": [-1, 10]},
        {"detector_ids": []},
        {"time_intervals": []},
        {"time_intervals": [[0.0, 5.0], [4.0, 8.0]]},
        {"time_intervals": [[6.0, 8.0], [0.0, 5.0]]},
        {"unknown_field": 1},
    ],
)
def test_malformed_selections_are_rejected(fields):
    with pytest.raises(ValidationError):
        EventSelection(**fields)


def test_detector_ids_are_deduplicated_and_sorted():
    assert EventSelection(detector_ids=[3, 1, 3]).detector_ids == [1, 3]


def test_empty_selection_reports_no_criteria():
    assert EventSelection().is_empty()
    assert not EventSelection(pi_range=[0, 10]).is_empty()


# --- application ---------------------------------------------------------


def test_no_selection_returns_the_same_events():
    events = _events(energy=np.linspace(0.5, 9.5, 10))
    assert apply_event_selection(events, None) is events
    assert apply_event_selection(events, EventSelection()) is events


def test_energy_selection_is_half_open_and_leaves_input_untouched():
    events = _events(energy=np.arange(10, dtype=float))
    selected = apply_event_selection(events, EventSelection(energy_range=[2.0, 5.0]))
    np.testing.assert_array_equal(selected.energy, [2.0, 3.0, 4.0])
    np.testing.assert_array_equal(selected.time, [2.5, 3.5, 4.5])
    assert len(events.time) == 10
    assert getattr(events, "event_selection", None) is None


def test_pi_selection_uses_the_pi_column():
    events = _events(pi=np.arange(10), energy=np.arange(10, dtype=float) * 10)
    selected = apply_event_selection(events, EventSelection(pi_range=[3, 6]))
    np.testing.assert_array_equal(selected.pi, [3, 4, 5])
    np.testing.assert_array_equal(selected.energy, [30.0, 40.0, 50.0])


def test_detector_selection_keeps_requested_detectors():
    events = _events(energy=np.ones(10))
    events.detector_id = np.array([0, 1, 2, 0, 1, 2, 0, 1, 2, 0])
    selected = apply_event_selection(events, EventSelection(detector_ids=[0, 2]))
    np.testing.assert_array_equal(selected.detector_id, [0, 2, 0, 2, 0, 2, 0])


def test_time_intervals_and_extra_gti_restrict_events_and_exposure():
    events = _events(energy=np.ones(10))
    selected = apply_event_selection(
        events,
        EventSelection(time_intervals=[[1.0, 6.0]], gti=[[0.0, 3.0], [4.0, 9.0]]),
    )
    np.testing.assert_array_equal(selected.time, [1.5, 2.5, 4.5, 5.5])
    np.testing.assert_array_equal(
        np.asarray(selected.gti, dtype=float), [[1, 3], [4, 6]]
    )


def test_selection_record_describes_exactly_what_was_applied():
    events = _events(energy=np.arange(10, dtype=float))
    selected = apply_event_selection(
        events, EventSelection(energy_range=[2.0, 5.0], time_intervals=[[0, 4]])
    )
    record = selected.event_selection
    assert record["energy_range_kev"] == [2.0, 5.0]
    assert record["pi_range"] is None
    assert record["time_intervals"] == [[0.0, 4.0]]
    assert record["parent_n_events"] == 10
    assert record["n_events"] == 2
    assert [[float(start), float(stop)] for start, stop in record["effective_gti"]] == [
        [0.0, 4.0]
    ]
    snapshot = input_snapshot("ev", selected, "dataset")
    assert snapshot["selection"] == record
    assert snapshot["n_events"] == 2


def test_selection_keeps_timing_metadata():
    events = _events(energy=np.arange(10, dtype=float))
    events.mjdref = 55000.5
    events.mission = "nustar"
    events.dt = 0.25
    selected = apply_event_selection(events, EventSelection(energy_range=[0, 5]))
    assert selected.mjdref == 55000.5
    assert selected.mission == "nustar"
    assert selected.dt == 0.25


# --- errors --------------------------------------------------------------


def test_energy_cut_without_energy_column_suggests_pi_range():
    events = _events(pi=np.arange(10))
    with pytest.raises(EventSelectionError, match="PI range"):
        apply_event_selection(events, EventSelection(energy_range=[0.5, 2.0]))


def test_pi_cut_without_pi_column_is_reported():
    events = _events(energy=np.arange(10, dtype=float))
    with pytest.raises(EventSelectionError, match="no PI column"):
        apply_event_selection(events, EventSelection(pi_range=[0, 5]))


def test_detector_cut_without_detector_column_is_reported():
    events = _events(energy=np.ones(10))
    with pytest.raises(EventSelectionError, match="no detector ID column"):
        apply_event_selection(events, EventSelection(detector_ids=[0]))


def test_selection_leaving_zero_events_is_reported():
    events = _events(energy=np.arange(10, dtype=float))
    with pytest.raises(EventSelectionError, match="leaves no events"):
        apply_event_selection(events, EventSelection(energy_range=[50.0, 60.0]))


def test_time_selection_outside_the_gtis_is_reported():
    events = _events(energy=np.arange(10, dtype=float))
    with pytest.raises(EventSelectionError, match="does not overlap"):
        apply_event_selection(events, EventSelection(time_intervals=[[20.0, 30.0]]))


# --- state, projects and science -----------------------------------------


def test_state_copy_applies_selection_without_touching_stored_events():
    state = StateManager()
    state.add_event_data("ev", _events(energy=np.arange(10, dtype=float)))
    selected, dataset_id = state.copy_event_data_with_identity(
        "ev", selection=EventSelection(energy_range=[0.0, 3.0])
    )
    assert len(selected.time) == 3
    assert dataset_id == state.get_event_identity("ev")
    assert len(state.get_event_data("ev").time) == 10
    unselected, _ = state.copy_event_data_with_identity("ev")
    assert len(unselected.time) == 10


def test_selection_record_round_trips_through_project_codec():
    events = _events(energy=np.arange(10, dtype=float))
    selected = apply_event_selection(events, EventSelection(energy_range=[1.0, 4.0]))
    restored = decode(encode(selected))
    assert restored.event_selection == selected.event_selection
    np.testing.assert_array_equal(restored.energy, selected.energy)


def _monol():
    return EventList.read(str(REPOSITORY_DATA / "monol_testA.evt"), fmt="ogip")


@pytest.mark.parametrize("edges", [(1.0, 3.0, 10.0, 80.0), (0.0, 5.0, 100.0)])
def test_disjoint_bands_partition_the_union(edges):
    events = _monol()
    union = apply_event_selection(
        events, EventSelection(energy_range=[edges[0], edges[-1]])
    )
    counts = [
        len(
            apply_event_selection(events, EventSelection(energy_range=[low, high])).time
        )
        for low, high in zip(edges[:-1], edges[1:])
    ]
    assert sum(counts) == len(union.time)


def test_band_light_curves_sum_to_the_union_light_curve():
    events = _monol()
    soft = apply_event_selection(events, EventSelection(energy_range=[1.0, 5.0]))
    hard = apply_event_selection(events, EventSelection(energy_range=[5.0, 80.0]))
    both = apply_event_selection(events, EventSelection(energy_range=[1.0, 80.0]))
    edges = np.arange(80000000.0, 80001026.0, 8.0)
    soft_lc = np.histogram(soft.time, edges)[0]
    hard_lc = np.histogram(hard.time, edges)[0]
    both_lc = np.histogram(both.time, edges)[0]
    np.testing.assert_array_equal(soft_lc + hard_lc, both_lc)


@pytest.mark.parametrize("kind", ["quantity", "column"])
@pytest.mark.parametrize("unit", ["keV", "eV"])
def test_project_energy_axis_matches_stingray_after_reopen(kind, unit):
    from astropy import units as u
    from astropy.table import Column
    from services.data_service import DataService
    from services.spectrum_service import SpectrumService
    from stingray import AveragedPowerspectrum
    from tests.mission_rxte import reference_events

    events = reference_events()
    original = events.energy.copy()
    # Use the same mission energies expressed in two compatible physical units.
    measured = (original * u.keV).to(unit)
    events.energy = measured if kind == "quantity" else Column(measured, name="ENERGY")
    state = StateManager()
    state.add_event_data("m82", decode(encode(events)))
    data = DataService(state)
    energy_range = [3.0, 10.0]
    selection = EventSelection(energy_range=energy_range)
    selected = reference_events().filter_energy_range(energy_range)
    direct = AveragedPowerspectrum.from_lightcurve(
        selected.to_lc(0.125), segment_size=8, norm="leahy", silent=True
    )
    times = events.time[(original >= 3) & (original < 10)]
    np.testing.assert_array_equal(selected.time, times)
    preview = data.preview_event_selection("m82", selection)
    assert preview["success"], preview["message"]
    assert preview["data"]["n_events"] == len(times)
    np.testing.assert_allclose(
        preview["data"]["energy_coverage"],
        [selected.energy.min(), selected.energy.max()],
        rtol=1e-14,
    )
    info = data.get_event_list_info("m82")
    assert info["success"], info["message"]
    np.testing.assert_allclose(
        info["data"]["energy_range"], [original.min(), original.max()], rtol=1e-14
    )
    photons, _ = state.copy_event_data_with_identity("m82", selection)
    np.testing.assert_array_equal(photons.time, times)
    np.testing.assert_allclose(photons.energy, selected.energy, rtol=1e-14)
    result = SpectrumService(state).create_averaged_power_spectrum(
        "m82", 0.125, 8, "leahy", selection=selection, output_name="band"
    )
    assert result["success"], result["message"]
    product = state.get_spectrum_data("band")
    source = product.result_identity["inputs"][0]
    assert source["energy_input_unit"] == unit
    assert source["energy_range_unit"] == "keV"
    assert source["selection"]["energy_range_kev"] == energy_range
    np.testing.assert_allclose(
        source["energy_range"],
        [selected.energy.min(), selected.energy.max()],
        rtol=1e-14,
    )
    np.testing.assert_array_equal(product.power, direct.power)
    all_photons, _ = state.copy_event_data_with_identity("m82")
    np.testing.assert_array_equal(all_photons.energy, original)
    assert state.get_event_data("m82").energy.unit == measured.unit
    np.testing.assert_array_equal(
        np.asarray(state.get_event_data("m82").energy), measured.value
    )


@pytest.mark.parametrize("column", ["energy", "pi"])
@pytest.mark.parametrize("limit", [64, 2])
def test_masked_mission_previews_keep_row_positions_and_valid_coverage(column, limit):
    import json
    from services.data_service import DataService
    from tests.mission_rxte import reference_events

    events = reference_events()
    rejected = events.pi >= limit
    original = getattr(events, column)
    setattr(events, column, np.ma.masked_where(rejected, original))
    state = StateManager()
    state.add_event_data("m82", events)
    service = DataService(state)
    stop = np.flatnonzero(rejected)[0] + 8
    preview = service.get_event_list_full_preview("m82", time_limit=int(stop))
    summary = service.get_event_list_info("m82")
    selection = service.preview_event_selection("m82", EventSelection(detector_ids=[2]))
    values = original[~rejected]
    bounds = [values.min().item(), values.max().item()] if len(values) else None
    for result in (summary, preview, selection):
        assert result["success"], result["message"]
        json.dumps(result["data"], allow_nan=False)
    assert preview["data"][column + "_range"] == bounds
    assert summary["data"].get(column + "_range") == bounds
    assert selection["data"][column + "_coverage"] == bounds
    assert selection["data"]["n_events"] == 3518
    validation = {item["type"]: item for item in preview["data"]["validation_issues"]}
    assert validation["masked_" + column]["count"] == int(rejected.sum())
    assert validation["negative_" + column]["total"] == len(values)
    assert validation["negative_" + column]["status"] == ("pass" if len(values) else "skip")
    assert preview["data"][column + "_preview"] == [
        None if hidden else value.item()
        for value, hidden in zip(original[:stop], rejected[:stop], strict=True)
    ]
    np.testing.assert_array_equal(getattr(events, column).mask, rejected)


@pytest.mark.parametrize("method", ["color", "rms"])
def test_energy_resolved_analysis_refuses_missing_channels(method):
    from services.color_service import ColorService
    from services.varenergy_service import VarEnergyService
    from tests.mission_rxte import reference_events

    events = reference_events()
    events.energy = np.ma.masked_where(events.pi >= 64, events.energy)
    state = StateManager()
    state.add_event_data("m82", events)
    if method == "color":
        result = ColorService(state).color_evolution(
            "m82", [1.0, 5.0], [5.0, 80.0], [1.0, 80.0], segment_size=8.0
        )
    else:
        result = VarEnergyService(state).rms_spectrum(
            "m82", 0.125, 8, 0.125, 3.5, 1, 80, n_bands=2
        )
    assert not result["success"] and "masked" in result["message"], result["message"]


def _measured_channels():
    """Compare loaded events to an independent OGIP read on identical GTIs."""
    from tests.mission_rxte import load_observation, reference_events

    state = StateManager()
    load_observation(state)
    raw = reference_events()
    start, stop = raw.gti[0]
    inside = (raw.time >= start) & (raw.time < stop)
    events = raw.apply_mask(inside, inplace=False)
    events.gti = raw.gti
    assert len(events.time) == 3415
    return state, events


@pytest.mark.parametrize("use_pi", [False, True])
def test_measured_rxte_color_matches_stingray_and_counts(use_pi):
    from services.color_service import ColorService

    state, events = _measured_channels()
    soft, hard, total = [1, 5], [5, 80], [1, 80]
    if use_pi:
        soft, hard, total = [2, 12], [12, 180], [2, 180]
    result = ColorService(state).color_evolution(
        "m82", soft, hard, total, segment_size=8.0, use_pi=use_pi
    )
    assert result["success"], result["message"]
    data = result["data"]
    assert data["band_unit"] == ("PI" if use_pi else "keV")
    events.dt = 0  # Segment photon times, even on older Stingray releases.
    starts, stops, ratio, error = events.get_color_evolution(
        [soft, hard], segment_size=8.0, use_pi=use_pi
    )
    _, _, rate, rate_error = events.get_intensity_evolution(
        total, segment_size=8.0, use_pi=use_pi
    )
    edges = events.gti[0, 0] + np.arange(13) * 8
    for key, actual, expected in (
        ("start", starts, edges[:-1]),
        ("stop", stops, edges[1:]),
        ("time", (starts + stops) / 2, edges[:-1] + 4),
    ):
        np.testing.assert_array_equal(data[key], actual)
        np.testing.assert_array_equal(actual, expected)
    channels = events.pi if use_pi else events.energy

    def counts(band):
        times = events.time[(channels >= band[0]) & (channels < band[1])]
        return np.diff(np.searchsorted(times, edges))

    low, high = counts(soft), counts(hard)
    np.testing.assert_array_equal(low + high, counts(total))
    assert np.all(low > 0) and np.all(high > 0)
    for key, actual, expected in (
        ("color1", ratio, high / low),
        ("color1_error", error, high / low * (1 / np.sqrt(low) + 1 / np.sqrt(high))),
        ("intensity", rate, (low + high) / 8),
        ("intensity_error", rate_error, np.sqrt(low + high) / 8),
    ):
        np.testing.assert_array_equal(data[key], actual)
        np.testing.assert_allclose(actual, expected, rtol=2e-15, atol=0)


def test_measured_rxte_rms_matches_stingray_and_fourier_sum():
    from services.varenergy_service import VarEnergyService
    from stingray.varenergyspectrum import RmsSpectrum

    state, events = _measured_channels()
    result = VarEnergyService(state).rms_spectrum(
        "m82", 0.125, 8, 0.125, 3.5, 1, 80, n_bands=2
    )
    assert result["success"], result["message"]
    data = result["data"]
    direct = RmsSpectrum(
        events, energy_spec=[1, 40.5, 80], freq_interval=[0.125, 3.5],
        bin_time=0.125, segment_size=8, norm="frac",
    )
    assert data["norm"] == "frac" and data["freq_range"] == [0.125, 3.5]
    np.testing.assert_array_equal(data["energy"], [20.75, 60.25])
    for key in ("energy", "spectrum", "spectrum_error"):
        np.testing.assert_array_equal(data[key], getattr(direct, key))

    # 12 complete 8-s segments, harmonics 1..27. Sum the DFT directly,
    # including the same absolute residual and error convention as Stingray.
    edges = events.gti[0, 0] + np.arange(12 * 64 + 1) / 8
    kernel = np.exp(-2j * np.pi * np.outer(np.arange(64), np.arange(1, 28)) / 64)
    for i, (lo, hi) in enumerate(((1, 40.5), (40.5, 80))):
        times = events.time[(events.energy >= lo) & (events.energy < hi)]
        counts = np.diff(np.searchsorted(times, edges)).reshape(12, 64)
        rate = counts.sum() / 96
        power = np.mean(np.abs(counts @ kernel) ** 2) * 2 / 8
        noise = np.sqrt(2 * rate * 27 / 8)
        rms = np.sqrt(abs(power - 2 * rate) * 27 / 8)
        error = np.sqrt((rms**4 + noise**4 + 2 * rms * noise) / (4 * 12 * 27 * rms**2))
        np.testing.assert_allclose(
            [data["spectrum"][i], data["spectrum_error"][i]],
            [rms / rate, error / rate], rtol=2e-12, atol=0,
        )
