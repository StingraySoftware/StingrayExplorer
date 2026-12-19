"""EventSelection request model, its application to a detached copy, and lineage."""

import numpy as np
import pytest
from pydantic import ValidationError

from models.event_selection import EventSelection
from services.event_selection import EventSelectionError, apply_event_selection
from services.project_service import decode, encode
from services.spectrum_products import input_snapshot
from services.state_manager import StateManager
from tests.mission_rxte import load_observation, reference_events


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
    assert EventSelection(detector_ids=[2, 1, 2]).detector_ids == [1, 2]


def test_empty_selection_reports_no_criteria():
    assert EventSelection().is_empty()
    assert not EventSelection(pi_range=[0, 10]).is_empty()


# --- application ---------------------------------------------------------


def test_no_selection_returns_the_same_events():
    events = reference_events()
    assert apply_event_selection(events, None) is events
    assert apply_event_selection(events, EventSelection()) is events


def test_energy_selection_is_half_open_and_leaves_input_untouched():
    events = reference_events()
    times, energy = events.time.copy(), events.energy.copy()
    # Both edges are measured values. The upper one must stay out.
    band = [2.81, 4.09]
    assert np.count_nonzero(energy == band[0]) == 55
    assert np.count_nonzero(energy == band[1]) == 48
    keep = (energy >= band[0]) & (energy < band[1])
    selected = apply_event_selection(events, EventSelection(energy_range=band))
    direct = events.filter_energy_range(band)
    np.testing.assert_array_equal(selected.energy, energy[keep])
    np.testing.assert_array_equal(selected.time, times[keep])
    np.testing.assert_array_equal(selected.time, direct.time)
    np.testing.assert_array_equal(events.time, times)
    np.testing.assert_array_equal(events.energy, energy)
    assert getattr(events, "event_selection", None) is None


def test_pi_selection_uses_the_pi_column():
    events = reference_events()
    selected = apply_event_selection(events, EventSelection(pi_range=[3, 6]))
    direct = events.filter_energy_range([3, 6], use_pi=True)
    keep = (events.pi >= 3) & (events.pi < 6)
    np.testing.assert_array_equal(np.unique(selected.pi), [3, 4, 5])
    np.testing.assert_array_equal(selected.pi, events.pi[keep])
    np.testing.assert_array_equal(selected.energy, events.energy[keep])
    np.testing.assert_array_equal(selected.time, direct.time)


@pytest.mark.parametrize("detectors", [[1], [2], [1, 2]])
def test_detector_selection_keeps_requested_detectors(detectors):
    from tests.mission_astrosat import crab_events

    events = crab_events()
    keep = np.isin(events.detector_id, detectors)
    selected = apply_event_selection(events, EventSelection(detector_ids=detectors))
    direct = (
        events.filter_detector_id(detectors)
        if hasattr(events, "filter_detector_id")
        else events.apply_mask(keep, inplace=False)
    )
    for field in ("time", "detector_id", "energy"):
        np.testing.assert_array_equal(getattr(selected, field), getattr(events, field)[keep])
        np.testing.assert_array_equal(getattr(selected, field), getattr(direct, field))
    assert selected.event_selection["detector_ids"] == detectors
    assert len(events.time) == 1000


@pytest.mark.parametrize("mode", ["detector", "time", "both"])
def test_crab_preview_distinguishes_available_and_kept_detectors(mode):
    from services.data_service import DataService
    from services.utility_helpers import GrantedReadFile
    from tests.mission_astrosat import OBSERVATION, checked_rows

    times, energy, ids = checked_rows()
    state = StateManager()
    service = DataService(state)
    with OBSERVATION.open("rb") as stream:
        source = GrantedReadFile(OBSERVATION, stream, OBSERVATION.stat().st_size)
        response = service.load_event_list(str(OBSERVATION), "crab", _file_source=source)
    assert response["success"], response["message"]
    if mode == "detector":
        selection = EventSelection(detector_ids=[2])
        keep = ids == 2
    elif mode == "time":
        # Entirely before the first event from detector 2.
        selection = EventSelection(time_intervals=[[times[0], times[10]]])
        keep = times < times[10]
    else:
        selection = EventSelection(detector_ids=[2, 1])
        keep = np.isin(ids, [1, 2])
    preview = service.preview_event_selection("crab", selection)
    assert preview["success"], preview["message"]
    data = preview["data"]
    assert data["n_events"] == np.count_nonzero(keep)
    assert data["detector_ids"] == [1, 2]
    assert data["detector_coverage"] == np.unique(ids[keep]).tolist()
    assert data["exposure_inferred"] is True
    assert state.get_event_data("crab")._gti is None
    assert data["energy_coverage"] == [energy[keep].min(), energy[keep].max()]
    if mode == "time":
        assert data["exposure"] == times[10] - times[0] == 0.020199954509735107


def test_time_intervals_and_extra_gti_restrict_events_and_exposure():
    events = reference_events()
    t = float(events.gti[0, 0])
    selected = apply_event_selection(
        events,
        EventSelection(time_intervals=[[t + 1, t + 6]], gti=[[t, t + 3], [t + 4, t + 9]]),
    )
    elapsed = events.time - t
    keep = ((elapsed >= 1) & (elapsed < 3)) | ((elapsed >= 4) & (elapsed < 6))
    np.testing.assert_array_equal(selected.time, events.time[keep])
    np.testing.assert_array_equal(selected.gti, [[t + 1, t + 3], [t + 4, t + 6]])


def test_selection_record_describes_exactly_what_was_applied():
    state = StateManager()
    events = load_observation(state)
    t = float(events.gti[0, 0])
    request = EventSelection(energy_range=[2, 5], time_intervals=[[t, t + 4]])
    selected, identity = state.copy_event_data_with_identity("m82", request)
    record = selected.event_selection
    assert record["energy_range_kev"] == [2.0, 5.0]
    assert record["pi_range"] is None
    assert record["time_intervals"] == [[t, t + 4]]
    assert record["parent_n_events"] == 3518
    assert record["n_events"] == 74
    keep = (
        (events.energy >= 2) & (events.energy < 5)
        & (events.time >= t) & (events.time < t + 4)
    )
    np.testing.assert_array_equal(selected.time, events.time[keep])
    assert [[float(start), float(stop)] for start, stop in record["effective_gti"]] == [
        [t, t + 4]
    ]
    snapshot = input_snapshot("m82", selected, identity)
    assert snapshot["selection"] == record
    assert snapshot["dataset_id"] == state.get_event_identity("m82")
    assert snapshot["n_events"] == 74


def test_selection_keeps_timing_metadata():
    events = reference_events()
    selected = apply_event_selection(events, EventSelection(energy_range=[0, 5]))
    for key in ("mjdref", "mission", "instr", "dt", "timesys", "timeref", "ephem"):
        assert getattr(selected, key) == getattr(events, key)
    assert selected.dt == 2**-20


# --- errors --------------------------------------------------------------


def test_energy_cut_without_energy_column_suggests_pi_range():
    events = reference_events()
    events.energy = None  # Retain the measured PI channel only.
    with pytest.raises(EventSelectionError, match="PI range"):
        apply_event_selection(events, EventSelection(energy_range=[0.5, 2.0]))


def test_pi_cut_without_pi_column_is_reported():
    from tests.mission_astrosat import crab_events

    events = crab_events()
    assert events.pi is None
    with pytest.raises(EventSelectionError, match="no PI column"):
        apply_event_selection(events, EventSelection(pi_range=[0, 5]))


def test_detector_cut_without_detector_column_is_reported():
    events = reference_events()
    events.detector_id = None
    with pytest.raises(EventSelectionError, match="no detector ID column"):
        apply_event_selection(events, EventSelection(detector_ids=[2]))


def test_selection_leaving_zero_events_is_reported():
    events = reference_events()
    with pytest.raises(EventSelectionError, match="leaves no events"):
        apply_event_selection(events, EventSelection(energy_range=[0, events.energy.min()]))


def test_time_selection_outside_the_gtis_is_reported():
    events = reference_events()
    stop = float(events.gti[-1, 1])
    with pytest.raises(EventSelectionError, match="does not overlap"):
        apply_event_selection(events, EventSelection(time_intervals=[[stop, stop + 10]]))


# --- state, projects and science -----------------------------------------


def test_state_copy_applies_selection_without_touching_stored_events():
    state = StateManager()
    source = load_observation(state)
    selected, dataset_id = state.copy_event_data_with_identity(
        "m82", selection=EventSelection(energy_range=[0.0, 3.0])
    )
    assert len(selected.time) == 131
    np.testing.assert_array_equal(selected.time, source.time[source.energy < 3])
    assert dataset_id == state.get_event_identity("m82")
    assert len(state.get_event_data("m82").time) == 3518
    unselected, _ = state.copy_event_data_with_identity("m82")
    np.testing.assert_array_equal(unselected.time, reference_events().time)


def test_selection_record_round_trips_through_project_codec():
    events = reference_events()
    selected = apply_event_selection(events, EventSelection(energy_range=[1.0, 4.0]))
    restored = decode(encode(selected))
    assert restored.event_selection == selected.event_selection
    for field in ("energy", "time", "pi", "detector_id", "gti"):
        np.testing.assert_array_equal(getattr(restored, field), getattr(selected, field))


@pytest.mark.parametrize("edges", [(1.0, 3.0, 10.0, 80.0), (0.0, 5.0, 100.0)])
def test_disjoint_bands_partition_the_union(edges):
    events = reference_events()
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
    events = reference_events()
    soft = apply_event_selection(events, EventSelection(energy_range=[1.0, 5.0]))
    hard = apply_event_selection(events, EventSelection(energy_range=[5.0, 80.0]))
    both = apply_event_selection(events, EventSelection(energy_range=[1.0, 80.0]))
    edges = events.gti[0, 0] + np.arange(793) / 8
    soft_lc = np.histogram(soft.time, edges)[0]
    hard_lc = np.histogram(hard.time, edges)[0]
    both_lc = np.histogram(both.time, edges)[0]
    np.testing.assert_array_equal(soft_lc + hard_lc, both_lc)
    np.testing.assert_array_equal(both_lc, events.filter_energy_range([1, 80]).to_lc(0.125).counts)


@pytest.mark.parametrize("kind", ["quantity", "column"])
@pytest.mark.parametrize("unit", ["keV", "eV"])
def test_project_energy_axis_matches_stingray_after_reopen(kind, unit):
    from astropy import units as u
    from astropy.table import Column
    from services.data_service import DataService
    from services.spectrum_service import SpectrumService
    from stingray import AveragedPowerspectrum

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
    assert selection["data"]["exposure_inferred"] is False
    assert selection["data"]["detector_coverage"] == [2]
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
    from tests.check_rxte_walkthrough import good_photons

    state = StateManager()
    load_observation(state)
    return state, good_photons(reference_events())


@pytest.mark.parametrize("use_pi", [False, True])
def test_measured_rxte_color_matches_stingray_and_counts(use_pi):
    from services.color_service import ColorService
    from tests.check_rxte_walkthrough import check_color

    state, events = _measured_channels()
    soft, hard, total = [1, 5], [5, 80], [1, 80]
    if use_pi:
        soft, hard, total = [2, 12], [12, 180], [2, 180]
    result = ColorService(state).color_evolution(
        "m82", soft, hard, total, segment_size=8.0, use_pi=use_pi
    )
    assert result["success"], result["message"]
    check_color(result["data"], events, soft, hard, total, use_pi)


def test_measured_rxte_rms_matches_stingray_and_fourier_sum():
    from services.varenergy_service import VarEnergyService
    from tests.check_rxte_walkthrough import check_rms

    state, events = _measured_channels()
    result = VarEnergyService(state).rms_spectrum(
        "m82", 0.125, 8, 0.125, 3.5, 1, 80, n_bands=2
    )
    assert result["success"], result["message"]
    check_rms(result["data"], events)


def test_crab_repeated_table_projection_preserves_absent_gtis():
    from services.io_utility_service import _export_table_for_object
    from services.scientific_compatibility import stored_gti
    from tests.mission_astrosat import crab_events

    events = crab_events()
    for precision in (False, True):
        table = _export_table_for_object(
            events, "event_list", preserve_timing_precision=precision
        )
        np.testing.assert_array_equal(table["time"], events.time)
        assert table.meta["gti_status"] == "missing" and "gti" not in table.meta
        assert stored_gti(events) is None


@pytest.mark.parametrize("operation", ["filter", "sort", "deadtime"])
def test_crab_derived_product_preserves_absent_gtis(operation):
    from services.derived_events import DerivedEventService
    from services.scientific_compatibility import stored_gti
    from tests.mission_astrosat import crab_events

    state = StateManager()
    events = crab_events()
    state.add_event_data("crab", events)
    service = DerivedEventService(state)
    direct = crab_events()
    if operation == "filter":
        selection = EventSelection(detector_ids=[2])
        result = service.derive_filtered("crab", selection, "child")
        direct = direct.apply_mask(direct.detector_id == 2, inplace=False)
    elif operation == "sort":
        result = service.derive_sorted("crab", "child")
        direct = direct.sort(inplace=False)
    else:
        result = service.derive_deadtime("crab", 0.0001, "child")
        direct = direct.apply_deadtime(0.0001, inplace=False)
    assert result["success"], result["message"]
    child = state.get_event_data("child")
    for item in (child, decode(encode(child))):
        for key in ("time", "energy", "detector_id"):
            np.testing.assert_array_equal(getattr(item, key), getattr(direct, key))
        assert stored_gti(item) is None
        if operation == "filter":
            assert item.event_lineage["parameters"]["selection"]["exposure_inferred"]
    assert stored_gti(events) is None


@pytest.mark.parametrize("cut", ["time_intervals", "gti"])
def test_crab_inferred_stop_includes_last_arrival_only_if_requested(cut):
    from services.scientific_compatibility import stored_gti
    from tests.mission_astrosat import checked_rows, crab_events

    times, energy, ids = checked_rows()
    for stop in (times[-1] + 0.01, times[-1]):
        events = crab_events()
        selection = EventSelection(**{cut: [[times[0], stop]]})
        selected = apply_event_selection(events, selection)
        keep = (times >= times[0]) & (times < stop)
        for key, values in (("time", times), ("energy", energy), ("detector_id", ids)):
            np.testing.assert_array_equal(getattr(selected, key), values[keep])
        assert stored_gti(events) is None
        assert selected.event_selection["exposure_inferred"]
        assert selected.time[-1] < selected.gti[-1, 1] <= stop
        assert selected.gti[-1, 1] <= np.nextafter(np.longdouble(times[-1]), np.longdouble(np.inf))
