"""Rejoin real detector partitions and compare every row with the FITS source."""

import numpy as np
import pytest

from services.derived_events import DerivedEventService
from services.event_splits import EventSplitRequest, EventSplitService
from services.project_service import decode, encode
from services.scientific_compatibility import stored_gti
from services.state_manager import StateManager
from tests.mission_astrosat import checked_rows, crab_events
from tests.mission_rxte import reference_events


def detectors():
    state = StateManager()
    state.add_event_data("crab", crab_events())
    result = EventSplitService(state).run(
        EventSplitRequest(
            event_list_name="crab",
            expected_dataset_id=state.get_event_identity("crab"),
            prefix="laxpc",
            method="detector",
        )
    )
    assert result["success"], result["message"]
    return state, [entry["name"] for entry in result["data"]["products"]]


@pytest.mark.parametrize("mode", ["measured", "partial", "absent"])
def test_crab_join_preserves_row_alignment_and_channel_masks(mode):
    state, names = detectors()
    first, second = [state.get_event_data(name) for name in names]
    if mode == "partial":
        first.energy = np.ma.masked_where(first.energy >= 10, first.energy)
        second.energy = np.ma.masked_where(second.energy < 10, second.energy)
    if mode == "absent":
        second.energy = None

    times, energy, ids = checked_rows()
    reference = first.join(second, strategy="infer")
    result = DerivedEventService(state).derive_joined(names, "rejoined")
    assert result["success"], result["message"]
    output = state.get_event_data("rejoined")
    assert stored_gti(output) is None
    assert [parent["dataset_id"] for parent in output.event_lineage["parents"]] == [
        state.get_event_identity(name) for name in names
    ]
    assert set(output.array_attrs()) == set(reference.array_attrs())
    # Sort ties by detector to compare to the original independent FITS order.
    expected = np.lexsort((ids, times))
    actual = np.lexsort((output.detector_id, output.time))
    missing = (ids == 2) if mode == "absent" else np.ma.getmaskarray(energy)
    if mode == "partial":
        missing = ((ids == 1) & (energy >= 10)) | ((ids == 2) & (energy < 10))
        assert np.count_nonzero(missing) == 596
    for events in (output, decode(encode(output))):
        np.testing.assert_array_equal(events.time, reference.time)
        np.testing.assert_array_equal(events.detector_id, reference.detector_id)
        np.testing.assert_array_equal(events.time[actual], times[expected])
        np.testing.assert_array_equal(events.detector_id[actual], ids[expected])
        np.testing.assert_array_equal(
            np.ma.getmaskarray(events.energy)[actual], missing[expected]
        )
        np.testing.assert_array_equal(
            np.asarray(events.energy), np.asarray(reference.energy)
        )
        np.testing.assert_array_equal(
            np.asarray(events.energy)[actual][~missing[expected]],
            energy[expected][~missing[expected]],
        )
    assert stored_gti(first) is stored_gti(second) is None


@pytest.mark.parametrize("column", ["time", "gti"])
def test_join_refuses_missing_clock_rows_before_publication(column):
    state = StateManager()
    raw = reference_events()
    left, right = [
        raw.filter_energy_range(band, use_pi=True) for band in ([0, 64], [64, 256])
    ]
    if column == "time":
        left.time = np.ma.masked_where(left.pi < 5, left.time)
    else:
        left._gti = np.ma.masked_equal(left.gti, left.gti[0, 1])
    assert np.ma.is_masked(getattr(left, column))
    state.add_event_data("soft", left)
    state.add_event_data("hard", right)
    before = state.event_catalog()[1]
    result = DerivedEventService(state).derive_joined(["soft", "hard"], "all")
    assert not result["success"], result["message"]
    assert "masked" in result["message"].lower()
    assert state.event_catalog()[1] == before


def test_three_rxte_bands_rejoin_with_their_masks_and_extra_columns():
    from astropy.io import fits
    from tests.mission_rxte import OBSERVATION

    raw = reference_events()
    with fits.open(OBSERVATION) as hdus:
        anode = hdus["XTE_SE"].data["ANODEID"].copy()
    # A user column with the same name as a temporary column must survive.
    raw.join_mask_0 = anode
    state = StateManager()
    bands = {"soft": [0, 16], "mid": [16, 64], "hard": [64, 256]}
    for name, band in bands.items():
        events = raw.filter_energy_range(band, use_pi=True)
        events.energy = np.ma.masked_where(events.pi == events.pi.min(), events.energy)
        state.add_event_data(name, events)
    result = DerivedEventService(state).derive_joined(list(bands), "rejoined")
    assert result["success"], result["message"]
    joined = state.get_event_data("rejoined")
    assert len(joined.time) == 3518
    for field in ("time", "pi", "energy", "detector_id", "gti", "join_mask_0"):
        np.testing.assert_array_equal(
            np.asarray(getattr(joined, field)), getattr(raw, field)
        )
    excluded = [state.get_event_data(name).pi.min() for name in bands]
    np.testing.assert_array_equal(joined.energy.mask, np.isin(raw.pi, excluded))
    assert set(joined.array_attrs()) == set(raw.array_attrs())
    assert all(
        set(state.get_event_data(name).array_attrs()) == set(raw.array_attrs())
        for name in bands
    )


def test_rxte_join_aligns_epochs_even_inside_stingray_relative_tolerance():
    raw = reference_events()
    low = raw.filter_energy_range([0, 64], use_pi=True)
    high = raw.filter_energy_range([64, 256], use_pi=True)
    # Express the same TDB arrivals with an origin three hours later.
    later = high.change_mjdref(high.mjdref + 0.125)
    np.testing.assert_array_equal(later.time + 10800, high.time)
    np.testing.assert_array_equal(later.gti + 10800, high.gti)
    state = StateManager()
    state.add_event_data("low", low)
    state.add_event_data("later", later)
    result = DerivedEventService(state).derive_joined(["low", "later"], "combined")
    assert result["success"], result["message"]
    combined = state.get_event_data("combined")
    direct = low.join(later.change_mjdref(low.mjdref), strategy="infer")
    for field in (
        "time",
        "gti",
        "energy",
        "pi",
        "mjdref",
        "timesys",
        "timeref",
        "ephem",
    ):
        np.testing.assert_array_equal(getattr(combined, field), getattr(raw, field))
        np.testing.assert_array_equal(getattr(combined, field), getattr(direct, field))
    np.testing.assert_array_equal(later.time, high.time - 10800)
    np.testing.assert_array_equal(later.gti, high.gti - 10800)
    shifts = combined.event_lineage["parameters"]["epoch_shifts"]
    assert shifts == [
        {
            "name": "later",
            "source_mjdref": str(np.longdouble(later.mjdref)),
            "target_mjdref": str(np.longdouble(low.mjdref)),
            "offset_s": "10800.0",
        }
    ]
    restored = decode(encode(combined))
    assert restored.event_lineage == combined.event_lineage
    np.testing.assert_array_equal(restored.time, raw.time)


def test_join_refuses_mixed_tdb_and_utc_without_publishing():
    state = StateManager()
    state.add_event_data("m82", reference_events())
    state.add_event_data("crab", crab_events())
    before = state.event_catalog()[1]
    result = DerivedEventService(state).derive_joined(["m82", "crab"], "mixed")
    assert not result["success"], result["message"]
    assert "TIMESYS" in result["message"]
    assert state.event_catalog()[1] == before
