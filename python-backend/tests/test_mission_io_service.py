"""Tests for Mission-Specific I/O service and route contracts."""

from __future__ import annotations

from tests.mission_rxte import OBSERVATION, observed_window, reference_events
from tests.mission_astrosat import OBSERVATION as CRAB_OBSERVATION, checked_rows
from tests.mission_session import grant, grant_session as grant_session
from tests import mission_nicer, mission_rxte_compressed
from tests.mission_channel_references import measured_pi, independent_rough_energy_kev

import json
import hashlib
from decimal import Decimal

import numpy as np
import pytest
import routes.mission_io_routes as mission_routes
import services.mission_io_service as mission_module
from astropy.io import fits
from pydantic import ValidationError
from routes.mission_io_routes import MissionIdentifyRequest, RoughPiConversionRequest
from services.mission_io_service import MissionIOService
from services.state_manager import StateManager
from stingray import EventList
from stingray.mission_support import (
    get_rough_conversion_function,
    mission_specific_event_interpretation,
    read_mission_info,
)


def _rxte_epoch_header():
    with fits.open(OBSERVATION) as hdus:
        header = hdus["XTE_SE"].header.copy()
    epoch = header["MJDREFI"] + header["MJDREFF"] + (
        header["TSTART"] + header["TIMEZERO"] + 0.5 * header["TIMEDEL"]
    ) / 86400
    return header, epoch


@pytest.fixture()
def service(state_manager) -> MissionIOService:
    return MissionIOService(state_manager)


def test_runtime_capability_list_uses_database_and_separates_support(service):
    result = service.list_capabilities()

    assert result["success"] is True
    raw_database = read_mission_info()
    assert result["data"]["raw_database_entry_count"] == len(raw_database)
    assert result["data"]["mission_count"] == len(
        {name.casefold() for name in raw_database}
    )
    rows = {row["mission"].casefold(): row for row in result["data"]["missions"]}
    assert rows["nicer"]["rough_pi_to_energy"]["status"] == "supported"
    assert rows["swift"]["rough_pi_to_energy"]["status"] == "unsupported"
    assert rows["xte"]["rough_pi_to_energy"]["status"] == "conditional"
    assert rows["xte"]["rough_pi_to_energy"]["epoch_mjd_domain"] == {
        "minimum_exclusive": 50_081.0,
        "maximum_inclusive": 55_931.0,
    }
    assert rows["xte"]["mapping"]["detector_column"] == "PCUID"
    assert rows["xte"]["modes"]["PCA"] == read_mission_info("XTE")["PCA"]["modes"]
    assert rows["xte"]["modes"]["HEXTE"] == read_mission_info("XTE")["HEXTE"]["modes"]
    assert set(rows["astrosat"]["modes"]["SXT"]) == {"BM", "CM", "FW", "PC", "PW"}
    assert rows["xte"]["specialized_interpretation"]["supported"] is True
    assert (
        sum(
            row["specialized_interpretation"]["supported"]
            for row in result["data"]["missions"]
        )
        == 1
    )
    assert "do not imply" in result["data"]["support_note"]
    assert result["data"]["provenance"]["operation"] == ("mission_io.list_capabilities")
    assert result["data"]["provenance"]["read_only"] is True
    json.dumps(result, allow_nan=False)


def test_selected_mission_mapping_honors_instrument_and_mode(service):
    result = service.get_mission_info("XTE", instrument="PCA", mode="E_125US_64M_0_1S")

    assert result["success"] is True
    assert result["data"]["mapping"]["event_hdu"] == "XTE_SE"
    assert result["data"]["mapping"]["energy_or_channel_column"] == "PHA"
    assert result["data"]["mapping"]["detector_column"] == "PCUID"
    assert result["data"]["available_modes"] == read_mission_info("XTE")["PCA"]["modes"]
    assert result["data"]["capabilities"]["rough_pi_to_energy"] == {
        "status": "conditional",
        "approximate": True,
        "dependencies": ["instrument=PCA", "epoch_mjd", "detector_id"],
        "epoch_mjd_domain": {
            "minimum_exclusive": 50_081.0,
            "maximum_inclusive": 55_931.0,
        },
    }
    assert result["data"]["provenance"]["operation"] == ("mission_io.get_mission_info")
    assert result["data"]["provenance"]["parameters"] == {
        "requested_mission": "XTE",
        "resolved_mission": "XTE",
        "instrument": "PCA",
        "mode": "E_125US_64M_0_1S",
    }
    json.dumps(result, allow_nan=False)

    unsupported_instrument = service.get_mission_info("XTE", instrument="HEXTE")
    assert unsupported_instrument["success"] is True
    assert (
        unsupported_instrument["data"]["capabilities"]["specialized_interpretation"][
            "supported"
        ]
        is False
    )
    assert unsupported_instrument["data"]["capabilities"]["rough_pi_to_energy"] == {
        "status": "unsupported",
        "approximate": False,
        "dependencies": [],
        "epoch_mjd_domain": None,
    }
    assert any(
        "limited to PCA" in warning for warning in unsupported_instrument["warnings"]
    )


@pytest.mark.parametrize(
    ("instrument", "mode", "message"),
    [
        ("NOT_AN_INSTRUMENT", None, "not defined for XTE"),
        ("PCA", "NOT_A_MODE", "not defined for XTE/PCA"),
        (None, "NOT_A_MODE", "requires an instrument selection for XTE"),
    ],
)
def test_selected_mission_mapping_rejects_unknown_runtime_choices(
    service, instrument, mode, message
):
    result = service.get_mission_info("XTE", instrument=instrument, mode=mode)

    assert result["success"] is False
    assert result["error"] is None
    assert message in result["message"]


def test_selected_mission_mapping_accepts_nested_runtime_mode(service):
    result = service.get_mission_info("ASTROSAT", instrument="SXT", mode="BM")

    assert result["success"] is True
    assert result["data"]["instrument"] == "SXT"
    assert result["data"]["mode"] == "BM"
    assert set(result["data"]["available_modes"]) == {"BM", "CM", "FW", "PC", "PW"}


def test_identify_loaded_event_list_reports_each_source(service, state_manager):
    event_list = mission_nicer.reference_events().apply_mask(slice(0, 2))
    event_list.header = None  # exercise real EventList attributes without header fallback
    event_list.mission = "nicer"
    event_list.mode = "PHOTON"
    state_manager.add_event_data("events", event_list)

    result = service.identify_source(event_list_name="events")

    assert result["success"] is True
    assert result["data"]["mission"] == {
        "value": "NICER",
        "raw_value": "nicer",
        "source": "EventList.mission",
        "source_type": "event_list_attribute",
        "inferred": False,
        "override": False,
        "database_supported": True,
    }
    assert result["data"]["instrument"]["source"] == "EventList.instr"
    assert result["data"]["mode"]["source"] == "EventList.mode"
    assert result["data"]["mapping"]["energy_or_channel_column"] == "PI"
    assert result["data"]["timing_metadata"]["mjdref"]["source"] == "EventList.mjdref"
    assert result["data"]["provenance"]["operation"] == "mission_io.identify_source"
    assert result["data"]["provenance"]["input_source"]["name"] == "events"
    json.dumps(result, allow_nan=False)


def test_identification_does_not_apply_generic_mapping_to_unknown_runtime_mode(
    service, state_manager
):
    source = observed_window(pi=(0, 64)).apply_mask(slice(0, 2))
    source.header = None
    source.mode = "NOT_A_MODE"  # intentionally corrupt the observing mode only
    state_manager.add_event_data("unknown-xte-mode", source)

    identified = service.identify_source(event_list_name="unknown-xte-mode")

    assert identified["success"] is True
    assert identified["data"]["mapping"] is None
    assert "not defined for XTE/PCA" in identified["data"]["mapping_validation_error"]
    assert any("no generic fallback" in item for item in identified["warnings"])

    converted = service.convert_pi_to_energy(
        event_list_name="unknown-xte-mode",
        epoch_mjd=55_930.0,
        detector_ids=[0],
    )
    assert converted["success"] is False
    assert "not defined for XTE/PCA" in converted["message"]


def test_missing_metadata_is_explicit_and_missing_only_overrides_are_labelled(
    service, state_manager
):
    unidentified = mission_nicer.reference_events().apply_mask(slice(0, 2))
    unidentified.header = None
    unidentified.mission = unidentified.instr = unidentified.mode = None
    state_manager.add_event_data("unknown", unidentified)

    missing = service.identify_source(event_list_name="unknown")
    assert missing["success"] is True
    assert missing["data"]["mission"]["source_type"] == "missing"
    assert any("Mission metadata is missing" in item for item in missing["warnings"])
    assert missing["data"]["warnings"] == missing["warnings"]

    overridden = service.identify_source(
        event_list_name="unknown",
        mission_override="nicer",
        instrument_override="XTI",
        mode_override="PHOTON",
    )
    assert overridden["success"] is True
    for key in ("mission", "instrument", "mode"):
        assert overridden["data"][key]["source_type"] == "override"
        assert overridden["data"][key]["override"] is True
    assert overridden["data"]["mission"]["value"] == "NICER"

    state_manager.add_event_data("known", mission_nicer.reference_events().apply_mask(slice(0, 1)))
    conflict = service.identify_source(event_list_name="known", mission_override="XMM")
    assert conflict["success"] is False
    assert "only when" in conflict["message"]
    assert conflict["error"] is None


def test_unknown_mission_is_distinct_from_missing_or_operation_unsupported(
    service, state_manager
):
    info = service.get_mission_info("NOT-A-REAL-MISSION")
    assert info["success"] is False
    assert "not present" in info["message"]

    source = mission_nicer.reference_events().apply_mask(slice(0, 1))
    source.header = None
    source.mission = "NOT-A-REAL-MISSION"
    source.instr = "UNKNOWN-INSTRUMENT"
    state_manager.add_event_data("unknown-mission", source)
    identified = service.identify_source(event_list_name="unknown-mission")

    assert identified["success"] is True
    assert identified["data"]["mission"]["database_supported"] is False
    assert identified["data"]["mapping"] is None
    assert any("not present" in warning for warning in identified["warnings"])
    json.dumps(identified, allow_nan=False)


@pytest.mark.parametrize("mission", ["NUSTAR", "XMM", "NICER", "IXPE", "AXAF"])
def test_simple_rough_conversions_match_public_stingray(service, mission):
    if mission == "NICER":
        _, channels, _, _ = mission_nicer.checked_observation()
        pi_values = channels[:32].tolist()
        independent = np.asarray(pi_values) / 100
    else:
        pi_values = measured_pi(mission)
        independent = independent_rough_energy_kev(mission)
    result = service.convert_pi_to_energy(pi_values=pi_values, mission_override=mission)

    try:
        expected = get_rough_conversion_function(mission)(np.asarray(pi_values))
    except ValueError:
        assert not result["success"]
        assert "conversion" in result["message"].lower()
        return
    assert result["success"], result["message"]
    actual = np.array([row["energy_kev"] for row in result["data"]["rows"]])
    np.testing.assert_array_equal(actual, expected)
    np.testing.assert_allclose(actual, independent, rtol=2e-15, atol=1e-14)
    assert result["data"]["energy_unit"] == "keV"
    assert result["data"]["approximate"] is True
    assert result["data"]["conversion_type"] == "rough_approximate"
    assert result["data"]["precise_calibration"]["location"] == "General I/O"
    assert "APPROXIMATE" in result["data"]["label"]
    assert "RMF" in result["warnings"][0]
    assert result["data"]["warnings"] == result["warnings"]


def test_xte_conversion_matches_public_function_and_requires_dependencies(service):
    event = reference_events()
    pi_values = event.pi[:32]
    with fits.open(OBSERVATION, memmap=False) as hdus:
        detectors = hdus["XTE_SE"].data["PCUID"][:32].copy()
    _, epoch = _rxte_epoch_header()
    result = service.convert_pi_to_energy(
        pi_values=pi_values.tolist(),
        mission_override="XTE",
        instrument_override="PCA",
        epoch_mjd=epoch,
        detector_ids=detectors.tolist(),
    )

    expected = get_rough_conversion_function("XTE", "PCA", epoch)(
        pi_values, detector_id=detectors
    )
    assert result["success"] is True
    np.testing.assert_allclose(
        [row["energy_kev"] for row in result["data"]["rows"]], expected
    )
    assert result["data"]["dependencies"]["epoch_mjd"]["source"] == "request.epoch_mjd"
    assert (
        result["data"]["dependencies"]["detector_id"]["source"]
        == "request.detector_ids"
    )

    missing_epoch = service.convert_pi_to_energy(
        pi_values=pi_values[:1].tolist(),
        mission_override="XTE",
        instrument_override="PCA",
        detector_ids=detectors[:1].tolist(),
    )
    assert missing_epoch["success"] is False
    assert "epoch" in missing_epoch["message"].lower()

    missing_detector = service.convert_pi_to_energy(
        pi_values=pi_values[:1].tolist(),
        mission_override="XTE",
        instrument_override="PCA",
        epoch_mjd=epoch,
    )
    assert missing_detector["success"] is False
    assert "detector" in missing_detector["message"].lower()


@pytest.mark.parametrize(
    ("epoch_mjd", "success"),
    [
        (50_081.0, False),
        (50_081.000001, True),
        (55_931.0, True),
        (55_931.000001, False),
    ],
)
def test_xte_conversion_enforces_installed_calibration_epoch_domain(
    service, epoch_mjd, success
):
    event = reference_events()
    with fits.open(OBSERVATION, memmap=False) as hdus:
        detector = hdus["XTE_SE"].data["PCUID"][:1].tolist()
    result = service.convert_pi_to_energy(
        pi_values=event.pi[:1].tolist(),
        mission_override="XTE",
        instrument_override="PCA",
        epoch_mjd=epoch_mjd,  # explicitly stress the published calibration domain
        detector_ids=detector,
    )

    assert result["success"] is success
    if not success:
        assert "50081 < MJD <= 55931" in result["message"]
        assert result["error"] is None


def test_xte_non_pca_and_database_only_mission_are_actionably_unsupported(service):
    event = reference_events()
    _, epoch = _rxte_epoch_header()
    with fits.open(OBSERVATION, memmap=False) as hdus:
        detector = hdus["XTE_SE"].data["PCUID"][:1].tolist()
    hexte = service.convert_pi_to_energy(
        pi_values=event.pi[:1].tolist(),
        mission_override="XTE",
        instrument_override="HEXTE",  # intentionally incompatible override for actual PCA
        epoch_mjd=epoch,
        detector_ids=detector,
    )
    assert hexte["success"] is False
    assert "PCA only" in hexte["message"]

    swift = service.convert_pi_to_energy(pi_values=measured_pi("SWIFT"), mission_override="SWIFT")
    assert swift["success"] is False
    assert "No public rough" in swift["message"]


def test_conversion_validates_channels_and_caps_before_work(service):
    _, measured, _, _ = mission_nicer.checked_observation()
    invalid = measured[:2].astype(float)
    invalid[1] = np.nan
    assert not service.convert_pi_to_energy(pi_values=invalid, mission_override="NICER")["success"]
    invalid[1] = measured[1] + 0.5
    fractional = service.convert_pi_to_energy(pi_values=invalid, mission_override="NICER")
    assert not fractional["success"]
    assert "integer channel" in fractional["message"]
    invalid[1] = -measured[1]
    negative = service.convert_pi_to_energy(pi_values=invalid, mission_override="NICER")
    assert not negative["success"]
    assert "non-negative" in negative["message"]

    _, actual = mission_rxte_compressed.checked_channels(mission_rxte_compressed.LARGE)
    capped = service.convert_pi_to_energy(pi_values=actual, mission_override="XTE")
    assert not capped["success"]
    assert "cap is 100,000" in capped["message"]


def test_non_finite_upstream_energies_become_null_with_warning():
    _, measured, _, _ = mission_nicer.checked_observation()
    channels = measured[:3]
    direct = get_rough_conversion_function("NICER")(channels)
    # Deliberately corrupt two measured converted values at the validation
    # boundary. No installed scientific dependency is replaced or intercepted.
    damaged = np.asarray(direct, dtype=float).copy()
    damaged[:2] = [np.nan, np.inf]
    warnings = []
    rows, error = mission_module._rough_energy_preview(channels, damaged, None, warnings)
    assert error is None
    assert [row["energy_kev"] for row in rows] == [None, None, direct[2]]
    assert any("represent" in warning and "null" in warning for warning in warnings)
    json.dumps(rows, allow_nan=False)


def test_axaf_rejects_channel_zero_and_negative_approximate_energy(service):
    channels = measured_pi("AXAF")
    channels[0] = 0  # deliberately malformed 1-based Chandra channel
    result = service.convert_pi_to_energy(pi_values=channels, mission_override="AXAF")

    assert result["success"] is False
    assert result["error"] is None
    assert "must be at least 1" in result["message"]
    assert "non-negative" in result["message"]


def test_epoch_is_explicitly_unused_for_epoch_independent_conversion(service):
    _, channels, _, _ = mission_nicer.checked_observation()
    result = service.convert_pi_to_energy(
        pi_values=channels[:2], mission_override="NICER", epoch_mjd=55_555.0
    )

    assert result["success"] is True
    dependency = result["data"]["dependencies"]["epoch_mjd"]
    assert dependency["used"] is False
    assert dependency["value"] is None
    assert dependency["requested_value"] == 55_555.0
    assert any("not used" in warning for warning in result["warnings"])
    assert result["data"]["provenance"]["parameters"]["epoch_mjd"] is None
    assert result["data"]["provenance"]["parameters"]["requested_epoch_mjd"] == 55_555.0


def test_loaded_event_snapshot_caps_and_channel_alignment(service, state_manager):
    _, channels = mission_rxte_compressed.checked_channels(mission_rxte_compressed.LARGE)
    with fits.open(mission_rxte_compressed.LARGE, memmap=False) as hdus:
        measured = hdus["XTE_SE"]
        header = measured.header
        count = mission_module.MAX_ARRAY_INPUT + 1
        times = measured.data["TIME"][:count].copy() + header["TIMEZERO"]
        oversized = EventList(
            time=times, pi=channels[:count].copy(), mission="XTE", instr="PCA",
            mjdref=header["MJDREFI"] + header["MJDREFF"],
            timesys=header["TIMESYS"], timeref=header["TIMEREF"],
        )
    state_manager.add_event_data("oversized", oversized)
    capped = service.convert_pi_to_energy(event_list_name="oversized")
    assert not capped["success"]
    assert "operation cap is 100,000" in capped["message"]

    misaligned = mission_nicer.reference_events().apply_mask(slice(0, 2))
    misaligned.pi = misaligned.pi[:1].copy()  # deliberately damage measured alignment
    state_manager.add_event_data("misaligned", misaligned)
    rejected = service.convert_pi_to_energy(event_list_name="misaligned", save_as="must-not-exist")
    assert not rejected["success"]
    assert "2 time value(s) but 1 PI/channel value(s)" in rejected["message"]
    assert state_manager.get_event_data("must-not-exist") is None


def test_identification_snapshot_is_bounded(service, state_manager):
    from tests.test_io_utility_service import NICER_TUTORIAL, tutorial_rows

    if not NICER_TUTORIAL.is_file():
        pytest.skip("Optional verified NICER spectral timing tutorial observation unavailable")
    state_manager.add_event_data("large-identification", tutorial_rows(mission_module.MAX_EXPORT_ROWS + 1))
    result = service.identify_source(event_list_name="large-identification")
    assert not result["success"]
    assert "operation cap is 2,000,000" in result["message"]


def test_derived_event_is_atomic_immutable_and_carries_serializable_provenance(
    service, state_manager
):
    source = reference_events()
    source.energy = None
    source.notes = "original note"
    state_manager.add_event_data("source", source)
    source_time = source.time.copy()
    source_pi = source.pi.copy()

    result = service.convert_pi_to_energy(event_list_name="source", save_as="derived")

    assert result["success"] is True
    assert result["data"]["saved_event_list"] == "derived"
    np.testing.assert_array_equal(source.time, source_time)
    np.testing.assert_array_equal(source.pi, source_pi)
    assert source.energy is None
    assert source.notes == "original note"

    derived = state_manager.get_event_data("derived")
    np.testing.assert_array_equal(derived.pi, source_pi)
    epoch = result["data"]["dependencies"]["epoch_mjd"]["value"]
    expected = get_rough_conversion_function("XTE", "PCA", epoch)(
        source_pi, detector_id=source.detector_id
    )
    np.testing.assert_array_equal(derived.energy, expected)
    np.testing.assert_array_equal(derived.time, source_time)
    np.testing.assert_array_equal(derived.gti, source.gti)
    np.testing.assert_array_equal(derived.detector_id, source.detector_id)
    assert result["data"]["preview_truncated"] is True
    assert not np.shares_memory(derived.pi, source.pi)
    assert derived.mission_io_conversion_type == "rough_approximate"
    attached = json.loads(derived.mission_io_provenance_json)
    assert attached["input_source"] == {"type": "loaded_event_list", "name": "source"}
    assert attached["conversion_type"] == "rough_approximate"
    assert attached["source_dataset_id"] == state_manager.get_event_identity("source")
    assert result["data"]["saved_dataset_id"] == state_manager.get_event_identity("derived")
    assert derived.event_lineage["parents"][0]["dataset_id"] == state_manager.get_event_identity("source")
    assert "APPROXIMATE" in derived.notes
    json.dumps(result, allow_nan=False)

    duplicate = service.convert_pi_to_energy(
        event_list_name="source", save_as="derived"
    )
    assert duplicate["success"] is False
    assert "already exists" in duplicate["message"]
    assert state_manager.get_event_data("derived") is derived


def test_loaded_xte_derives_epoch_and_preserves_detector_ids(service, state_manager):
    source = reference_events()
    # A measured column-only extract with no declared observation range.
    source.header = None
    source.t_start = None
    source._gti = None
    state_manager.add_event_data("xte", source)

    result = service.convert_pi_to_energy(event_list_name="xte")

    assert result["success"] is True
    derived_epoch = float(source.mjdref) + float(source.time.min()) / 86400.0
    assert result["data"]["dependencies"]["epoch_mjd"]["value"] == derived_epoch
    expected = get_rough_conversion_function("XTE", "PCA", derived_epoch)(
        source.pi, detector_id=source.detector_id
    )
    rows = result["data"]["rows"]
    assert len(rows) == 500
    np.testing.assert_array_equal([row["energy_kev"] for row in rows], expected[:len(rows)])
    assert "EventList.mjdref" in result["data"]["dependencies"]["epoch_mjd"]["source"]


@pytest.mark.parametrize("direction", [-1, 1])
def test_loaded_xte_ignores_start_range_from_another_reference_epoch(
    service, state_manager, direction,
):
    source = observed_window()
    # Reproduce the stale range that Stingray 2.2 retains when rebasing.
    # Remove the original header to exercise the stored EventList fallback.
    source.header = None
    raw = reference_events()
    shift = raw.mjdref - source.mjdref
    source.t_start = float(source.gti[0, 0]) - direction * shift * 86400
    source.t_stop = float(source.gti[0, 1]) - direction * shift * 86400
    state_manager.add_event_data("rebased", source)
    result = service.convert_pi_to_energy(event_list_name="rebased", save_as="derived")
    assert result["success"], result["message"]
    epoch = float(source.mjdref)
    dependency = result["data"]["dependencies"]["epoch_mjd"]
    assert dependency["value"] == epoch
    assert "EventList._gti start" in dependency["source"]
    assert any("outside the measured time range" in warning for warning in result["warnings"])
    derived = state_manager.get_event_data("derived")
    np.testing.assert_array_equal(
        derived.energy,
        get_rough_conversion_function("XTE", "PCA", epoch)(
            source.pi, detector_id=source.detector_id
        ),
    )
    assert source.t_start != 0
    assert source.t_stop != 64


def test_xte_requested_detector_ids_are_saved_and_reproducibly_provenanced(
    service, state_manager
):
    source = reference_events().apply_mask(slice(0, 17))
    detector_ids = source.detector_id.copy()
    source.detector_id = None
    epoch = float(source.mjdref) + float(source.time.min()) / 86400.0
    state_manager.add_event_data("xte-no-detectors", source)

    result = service.convert_pi_to_energy(
        event_list_name="xte-no-detectors",
        epoch_mjd=epoch,
        detector_ids=detector_ids.tolist(),
        save_as="xte-with-detectors",
    )

    assert result["success"] is True
    derived = state_manager.get_event_data("xte-with-detectors")
    np.testing.assert_array_equal(derived.detector_id, detector_ids)
    np.testing.assert_array_equal(
        derived.energy,
        get_rough_conversion_function("XTE", "PCA", epoch)(
            source.pi, detector_id=detector_ids
        ),
    )
    assert source.detector_id is None
    parameters = json.loads(derived.mission_io_provenance_json)["parameters"]
    detector_provenance = parameters["detector_ids"]
    assert detector_provenance["source"] == "request.detector_ids"
    assert detector_provenance["count"] == len(detector_ids)
    assert detector_provenance["values"] == detector_ids.tolist()
    assert detector_provenance["preview_truncated"] is False
    expected_digest = hashlib.sha256(
        np.asarray(detector_ids, dtype="<i8").tobytes(order="C")
    ).hexdigest()
    assert detector_provenance["sha256_int64_le"] == expected_digest


def test_loaded_xte_epoch_honors_header_timeunit_days(service, state_manager):
    source = reference_events()
    # Re-encode the actual observation start, stop and resolution in days.
    header, epoch = _rxte_epoch_header()
    for key in ("TSTART", "TSTOP", "TIMEZERO", "TIMEDEL"):
        header[key] /= 86400
    header["TIMEUNIT"] = "d"
    source.header = header
    state_manager.add_event_data("xte-days", source)

    result = service.convert_pi_to_energy(event_list_name="xte-days")

    assert result["success"] is True
    assert result["data"]["dependencies"]["epoch_mjd"]["value"] == pytest.approx(
        epoch, rel=0, abs=1e-10
    )
    expected = get_rough_conversion_function("XTE", "PCA", epoch)(
        source.pi, detector_id=source.detector_id
    )
    rows = result["data"]["rows"]
    np.testing.assert_allclose([row["energy_kev"] for row in rows], expected[:len(rows)], rtol=2e-13)


def test_loaded_xte_epoch_and_timing_support_split_precision_cards(
    service, state_manager
):
    source = reference_events()
    header, epoch = _rxte_epoch_header()
    shifted = {}
    for key in ("TSTART", "TSTOP"):
        shifted[key] = Decimal(str(header[key])) - Decimal("0.25")
        integral = int(shifted[key])
        header[key + "I"] = integral
        header[key + "F"] = float(shifted[key] - integral)
        del header[key]
    del header["TIMEZERO"]
    header["TIMEZERI"] = 0
    header["TIMEZERF"] = 0.25
    source.header = header
    state_manager.add_event_data("xte-split-timing", source)

    result = service.convert_pi_to_energy(event_list_name="xte-split-timing")

    assert result["success"] is True
    assert result["data"]["dependencies"]["epoch_mjd"]["value"] == pytest.approx(
        epoch, rel=0, abs=1e-10
    )
    expected = get_rough_conversion_function("XTE", "PCA", epoch)(
        source.pi, detector_id=source.detector_id
    )
    rows = result["data"]["rows"]
    np.testing.assert_allclose([row["energy_kev"] for row in rows], expected[:len(rows)], rtol=2e-13)

    identified = service.identify_source(event_list_name="xte-split-timing")
    timing = identified["data"]["timing_metadata"]
    assert timing["tstart"]["value"] == pytest.approx(float(shifted["TSTART"]), rel=0, abs=1e-7)
    assert Decimal(timing["tstart"]["decimal"]) == shifted["TSTART"]
    assert timing["tstop"]["value"] == pytest.approx(float(shifted["TSTOP"]), rel=0, abs=1e-7)
    assert Decimal(timing["tstop"]["decimal"]) == shifted["TSTOP"]
    assert timing["timezero"]["value"] == pytest.approx(0.25)


def test_loaded_xte_epoch_prefers_event_time_reference_over_conflicting_mjd_obs(
    service, state_manager
):
    source = reference_events()
    header, epoch = _rxte_epoch_header()
    header["MJD-OBS"] = epoch - 0.1
    source.header = header
    state_manager.add_event_data("xte-conflicting-epoch", source)

    result = service.convert_pi_to_energy(event_list_name="xte-conflicting-epoch")

    assert result["success"] is True
    dependency = result["data"]["dependencies"]["epoch_mjd"]
    assert dependency["value"] == pytest.approx(epoch, rel=0, abs=1e-10)
    assert any(
        "MJD-OBS" in warning and "conflicts" in warning
        for warning in result["warnings"]
    )
    expected = get_rough_conversion_function("XTE", "PCA", epoch)(
        source.pi, detector_id=source.detector_id
    )
    rows = result["data"]["rows"]
    np.testing.assert_allclose([row["energy_kev"] for row in rows], expected[:len(rows)], rtol=2e-13)


def test_loaded_xte_epoch_prefers_explicit_event_start_over_first_event(
    service, state_manager
):
    source = reference_events()
    source.t_start = float(source.gti[0, 0])
    assert source.t_start < source.time.min()
    source.header = None
    source._gti = None
    state_manager.add_event_data("xte-explicit-start", source)

    result = service.convert_pi_to_energy(event_list_name="xte-explicit-start")

    assert result["success"] is True
    dependency = result["data"]["dependencies"]["epoch_mjd"]
    epoch = float(source.mjdref) + source.t_start / 86400
    assert dependency["value"] == epoch
    assert "EventList.t_start" in dependency["source"]
    expected = get_rough_conversion_function("XTE", "PCA", epoch)(
        source.pi, detector_id=source.detector_id
    )
    rows = result["data"]["rows"]
    np.testing.assert_array_equal([row["energy_kev"] for row in rows], expected[:len(rows)])


def test_loaded_xte_in_memory_seconds_do_not_inherit_missing_header_start_unit(
    service, state_manager,
):
    source = reference_events()
    header = fits.Header()
    header["TIMEUNIT"] = "d"
    # A generic FITS import leaves the original units in descriptive metadata
    # while normalizing the EventList's actual times to seconds.
    source.header = header
    source.t_start = float(source.gti[0, 0])
    state_manager.add_event_data("normalized", source)
    result = service.convert_pi_to_energy(event_list_name="normalized", save_as="converted")
    assert result["success"], result["message"]
    epoch = float(source.mjdref) + source.t_start / 86400
    assert result["data"]["dependencies"]["epoch_mjd"]["value"] == epoch
    expected = get_rough_conversion_function("XTE", "PCA", epoch)(
        source.pi, detector_id=source.detector_id
    )
    np.testing.assert_array_equal(state_manager.get_event_data("converted").energy, expected)


@pytest.mark.parametrize("timezero,timepixr", [(86400, 0), (0, 1)])
def test_loaded_xte_epoch_matches_stingray_timezero_and_timepixr_adjustment(
    service, state_manager, timezero, timepixr
):
    source = reference_events()
    header, expected_epoch = _rxte_epoch_header()
    for key in ("TSTART", "TSTOP"):
        header[key] += timepixr * header["TIMEDEL"] - timezero
    header["TIMEZERO"] = timezero
    header["TIMEPIXR"] = timepixr
    source.header = header
    state_manager.add_event_data(f"xte-adjusted-{expected_epoch}", source)

    result = service.convert_pi_to_energy(
        event_list_name=f"xte-adjusted-{expected_epoch}"
    )

    assert result["success"] is True
    assert result["data"]["dependencies"]["epoch_mjd"]["value"] == pytest.approx(
        expected_epoch, rel=0, abs=1e-10
    )
    expected = get_rough_conversion_function("XTE", "PCA", expected_epoch)(
        source.pi, detector_id=source.detector_id
    )
    rows = result["data"]["rows"]
    np.testing.assert_allclose([row["energy_kev"] for row in rows], expected[:len(rows)], rtol=2e-13)


@pytest.mark.parametrize(
    "invalid_timing",
    [
        {"TIMEDEL": -2.0, "TIMEPIXR": 0.5},
        {"TIMEDEL": 2.0, "TIMEPIXR": 2.0},
        {"TIMEPIXR": 0.0, "TIMEDEL": None},
    ],
)
def test_loaded_xte_invalid_bin_timing_requires_explicit_epoch(
    service, state_manager, invalid_timing
):
    source = reference_events()
    header, _ = _rxte_epoch_header()
    for key, value in invalid_timing.items():
        if value is None:
            del header[key]
        else:
            header[key] = value
    source.header = header
    name = f"xte-invalid-{len(state_manager.list_event_names())}"
    state_manager.add_event_data(name, source)

    result = service.convert_pi_to_energy(event_list_name=name)

    assert result["success"] is False
    assert "requires the observation epoch" in result["message"]
    assert result["error"] is None
    if invalid_timing.get("TIMEDEL") is not None and invalid_timing["TIMEDEL"] < 0:
        assert any("TIMEDEL" in warning for warning in result["warnings"])
    if invalid_timing.get("TIMEPIXR", 0.5) > 1:
        assert any("TIMEPIXR" in warning for warning in result["warnings"])


def test_identification_omits_nonfinite_timing_cards_with_warnings(
    service, state_manager
):
    source = reference_events()
    header, _ = _rxte_epoch_header()
    header["MJD-OBS"] = "NaN"
    header["TSTART"] = "Infinity"
    header["TSTOP"] = True
    header["TIMEZERO"] = "NaN"
    source.header = header
    state_manager.add_event_data("nonfinite-timing", source)

    result = service.identify_source(event_list_name="nonfinite-timing")

    assert result["success"] is True
    timing = result["data"]["timing_metadata"]
    assert "mjd_observation" not in timing
    assert "tstart" not in timing
    assert "tstop" not in timing
    assert "timezero" not in timing
    assert timing["timedel"]["value"] == 2**-20
    assert timing["timepixr"]["value"] == 0
    assert any("MJD-OBS" in warning for warning in result["warnings"])
    assert any("TSTART" in warning for warning in result["warnings"])
    assert any("TSTOP" in warning for warning in result["warnings"])
    assert any("TIMEZERO" in warning for warning in result["warnings"])
    json.dumps(result, allow_nan=False)


def test_loaded_xte_rejects_malformed_mjdreff_for_epoch_derivation(
    service, state_manager
):
    source = reference_events()
    header, _ = _rxte_epoch_header()
    header["MJDREFF"] = "not-a-number"
    source.header = header
    state_manager.add_event_data("xte-bad-mjdreff", source)

    result = service.convert_pi_to_energy(event_list_name="xte-bad-mjdreff")

    assert result["success"] is False
    assert "requires the observation epoch" in result["message"]
    assert any("not substituted with zero" in warning for warning in result["warnings"])


def test_loaded_xte_rejects_incomplete_split_mjdref(service, state_manager):
    source = reference_events()
    header, _ = _rxte_epoch_header()
    del header["MJDREFF"]
    source.header = header
    state_manager.add_event_data("xte-incomplete-mjdref", source)

    result = service.convert_pi_to_energy(event_list_name="xte-incomplete-mjdref")

    assert result["success"] is False
    assert "requires the observation epoch" in result["message"]
    assert any("both MJDREFI and MJDREFF" in item for item in result["warnings"])


def test_identification_omits_overflowed_split_mjdref(service, state_manager):
    source = reference_events()
    source.mjdref = None
    header, _ = _rxte_epoch_header()
    header["MJDREFI"] = 1e308
    header["MJDREFF"] = 1e308
    source.header = header
    state_manager.add_event_data("overflow-mjdref", source)

    result = service.identify_source(event_list_name="overflow-mjdref")

    assert result["success"] is True
    assert "mjdref" not in result["data"]["timing_metadata"]
    assert any(
        "not representable as a finite value" in item for item in result["warnings"]
    )
    json.dumps(result, allow_nan=False)


def test_fits_identification_requires_exact_read_grant(grant_session):
    grant_session.submit(_identify_actual_grants).result(timeout=60)


def _identify_actual_grants():
    reference_events()
    checked_rows()
    selected, adjacent = OBSERVATION, CRAB_OBSERVATION
    service = MissionIOService(StateManager())
    selected_grant = grant(selected, "read")
    result = service.identify_source(file_path=str(selected), file_grant=selected_grant)
    assert result["success"] is True
    assert result["data"]["mission"]["value"] == "XTE"
    assert result["data"]["mission"]["source_type"] == "fits_header"
    assert result["data"]["source"]["path"] == str(selected.resolve())
    assert result["data"]["timing_metadata"]["mjdref"]["value"] == pytest.approx(
        49353.000696574074, rel=0, abs=1e-10
    )
    mjdref = result["data"]["timing_metadata"]["mjdref"]
    header, _ = _rxte_epoch_header()
    def card_value(key):
        return Decimal(header.cards[key].image[10:].split("/", 1)[0].strip())
    integer, fraction = card_value("MJDREFI"), card_value("MJDREFF")
    assert Decimal(mjdref["decimal"]) == integer + fraction
    assert Decimal(mjdref["components"]["integer"]["value"]) == integer
    assert Decimal(mjdref["components"]["fraction"]["value"]) == fraction

    substituted = service.identify_source(file_path=str(adjacent), file_grant=selected_grant)
    assert substituted["success"] is False
    assert "does not match" in substituted["message"]

    no_grant = service.identify_source(file_path=str(selected))
    assert no_grant["success"] is False
    assert "grant" in no_grant["message"]


def _copy_with_header_edit(source, selected, edit):
    # Deliberately change only metadata of a measured observation, in a new
    # disposable file. Avoid mmap during Astropy HDU resizing/writing.
    with fits.open(source, memmap=False) as hdus:
        edit(hdus)
        hdus.writeto(selected, checksum=True)


def _identify_file(path):
    return MissionIOService(StateManager()).identify_source(
        file_path=str(path), file_grant=grant(path, "read"),
    )


def _interpret_file(path):
    return MissionIOService(StateManager()).interpret_selected_fits(
        file_path=str(path), file_grant=grant(path, "read"),
    )


def _single_mjdref_case(directory):
    mission_nicer.checked_observation()
    selected = directory / "exact-mjdref.fits"
    with fits.open(mission_nicer.OBSERVATION, memmap=False) as original:
        header = original["EVENTS"].header
        exact = sum(Decimal(header.cards[key].image[10:].split("/", 1)[0].strip())
                    for key in ("MJDREFI", "MJDREFF"))

    def reencode(hdus):
        for hdu in hdus:
            if "MJDREFI" in hdu.header or "MJDREFF" in hdu.header:
                for key in ("MJDREFI", "MJDREFF", "MJDREF"):
                    hdu.header.pop(key, None)
                hdu.header.append(fits.Card.fromstring(f"MJDREF  = {exact}".ljust(80)))

    _copy_with_header_edit(mission_nicer.OBSERVATION, selected, reencode)
    result = _identify_file(selected)
    assert result["success"], result["message"]
    mjdref = result["data"]["timing_metadata"]["mjdref"]
    assert Decimal(mjdref["decimal"]) == exact
    assert mjdref["value"] == float(exact)


def test_fits_identification_preserves_raw_mjdref_card_precision(tmp_path, grant_session):
    grant_session.submit(_single_mjdref_case, tmp_path).result(timeout=60)


def _malformed_actual_fits(directory):
    mission_nicer.checked_observation()
    selected = directory / "malformed.fits"
    # The original measured source remains intact. This is an intentionally
    # corrupt file prefix with the FITS signature removed, not synthetic data.
    with mission_nicer.OBSERVATION.open("rb") as source:
        prefix = source.read(64)
    selected.write_bytes(prefix[2:])
    for result in (_identify_file(selected), _interpret_file(selected)):
        assert not result["success"]
        assert "Could not inspect" in result["message"]
        assert result["error"] is None
        json.dumps(result, allow_nan=False)


def test_malformed_fits_returns_clean_identification_and_interpretation_failures(tmp_path, grant_session):
    grant_session.submit(_malformed_actual_fits, tmp_path).result(timeout=60)


def _malformed_mjdreff_case(directory):
    selected = directory / "malformed-mjdreff.fits"

    def corrupt_fraction(hdus):
        for hdu in hdus:
            if "MJDREFF" in hdu.header:
                hdu.header["MJDREFF"] = "not-a-number"
            hdu.header.pop("MJDREF", None)

    _copy_with_header_edit(mission_nicer.OBSERVATION, selected, corrupt_fraction)
    result = _identify_file(selected)
    assert result["success"]
    assert "mjdref" not in result["data"]["timing_metadata"]
    assert any("MJDREFF" in warning and "not substituted with zero" in warning
               for warning in result["warnings"])


def test_malformed_mjdreff_is_not_substituted_with_zero(tmp_path, grant_session):
    grant_session.submit(_malformed_mjdreff_case, tmp_path).result(timeout=60)


def _too_many_actual_hdus(directory):
    selected = directory / "too-many-hdus.fits"
    # Copy the genuine RXTE HDUs and repeat a measured GTI extension to exceed
    # the real header-admission cap. No science result is calculated from this
    # deliberately malformed multi-extension container.
    with fits.open(OBSERVATION, memmap=False) as hdus:
        interval = hdus["GTI"].copy()
        for _ in range(mission_module.MAX_FITS_HDUS + 1 - len(hdus)):
            hdus.append(interval.copy())
        hdus.writeto(selected, checksum=True)
    for result in (_identify_file(selected), _interpret_file(selected)):
        assert not result["success"]
        assert "513 HDUs" in result["message"]
        assert "cap is 512" in result["message"]


def test_mission_fits_hdu_count_is_capped_before_header_iteration(tmp_path, grant_session):
    grant_session.submit(_too_many_actual_hdus, tmp_path).result(timeout=60)


def _conflicting_actual_mission(directory):
    selected = directory / "precedence.fits"

    def add_conflicting_mission(hdus):
        hdus[0].header["MISSION"] = "XMM"

    _copy_with_header_edit(mission_nicer.OBSERVATION, selected, add_conflicting_mission)
    result = _identify_file(selected)
    assert result["success"]
    assert result["data"]["mission"]["value"] == "XMM"
    assert result["data"]["mission"]["source"].endswith(".MISSION")


def test_mission_header_precedes_telescope_header(tmp_path, grant_session):
    grant_session.submit(_conflicting_actual_mission, tmp_path).result(timeout=60)


def _xte_actual_interpretation():
    selected = mission_rxte_compressed.SMALL
    original_digest = hashlib.sha256(selected.read_bytes()).hexdigest()
    local, independent = mission_rxte_compressed.checked_channels()
    with fits.open(selected, memmap=False) as hdus:
        direct_hdu = hdus["XTE_SE"].copy()
    expected_hdu = mission_specific_event_interpretation("XTE")(direct_hdu)
    expected = np.asarray(expected_hdu.data["PHA"])
    np.testing.assert_array_equal(expected, independent)
    result = _interpret_file(selected)
    assert result["success"], result["message"]
    data = result["data"]
    assert data["event_count"] == len(local) == 7535
    assert data["preview_count"] == len(data["rows"]) == 500
    np.testing.assert_array_equal([row["original_pha"] for row in data["rows"]], local[:500])
    np.testing.assert_array_equal([row["interpreted_pha"] for row in data["rows"]], independent[:500])
    assert all(row["changed"] for row in data["rows"])
    assert data["read_only"] and not data["source_modified"]
    assert data["changed_count"] == np.count_nonzero(independent != local) == 7535
    assert "does not calibrate" in result["warnings"][-1]
    assert hashlib.sha256(selected.read_bytes()).hexdigest() == original_digest
    json.dumps(result, allow_nan=False)


def test_xte_interpretation_matches_public_api_and_does_not_change_file(grant_session):
    grant_session.submit(_xte_actual_interpretation).result(timeout=60)


def _xte_actual_failure_cases(directory):
    small = mission_rxte_compressed.SMALL
    missing_hdu = directory / "xte-missing-hdu.fits"

    def rename_science_events(hdus):
        hdus["XTE_SE"].name = "EVENTS"

    _copy_with_header_edit(small, missing_hdu, rename_science_events)
    no_hdu = _interpret_file(missing_hdu)
    assert not no_hdu["success"]
    assert "no XTE_SE extension" in no_hdu["message"]

    missing_pha = directory / "xte-missing-pha.fits"

    def rename_pha(hdus):
        hdus["XTE_SE"].columns.change_name("PHA", "MEASURED_PHA")

    _copy_with_header_edit(small, missing_pha, rename_pha)
    no_pha = _interpret_file(missing_pha)
    assert not no_pha["success"]
    assert "no PHA column" in no_pha["message"]

    large = mission_rxte_compressed.LARGE
    mission_rxte_compressed.checked_channels(large)
    too_many_rows = _interpret_file(large)
    assert not too_many_rows["success"]
    assert "contains 400,189 rows" in too_many_rows["message"]
    assert "cap is 100,000" in too_many_rows["message"]


def test_xte_interpretation_rejects_missing_hdu_pha_and_oversized_table(tmp_path, grant_session):
    grant_session.submit(_xte_actual_failure_cases, tmp_path).result(timeout=60)


def _nicer_unsupported_interpretation():
    result = _interpret_file(mission_nicer.OBSERVATION)
    assert not result["success"]
    assert "Only XTE" in result["message"]


def test_specialized_interpretation_is_xte_only(grant_session):
    grant_session.submit(_nicer_unsupported_interpretation).result(timeout=60)


def _xte_other_instrument(directory, instrument):
    selected = directory / f"xte-{instrument or 'missing'}.fits"

    def alter_instrument(hdus):
        for hdu in hdus:
            if instrument is None:
                hdu.header.pop("INSTRUME", None)
            elif "INSTRUME" in hdu.header:
                hdu.header["INSTRUME"] = instrument

    _copy_with_header_edit(mission_rxte_compressed.SMALL, selected, alter_instrument)
    result = _interpret_file(selected)
    assert not result["success"]
    assert "only PCA science-event FITS is supported" in result["message"]


@pytest.mark.parametrize("instrument", [None, "HEXTE"])
def test_xte_specialized_interpretation_requires_pca(tmp_path, grant_session, instrument):
    grant_session.submit(_xte_other_instrument, tmp_path, instrument).result(timeout=60)


def test_request_models_enforce_exact_sources_and_file_grants():
    observed = measured_pi("XMM")
    with pytest.raises(ValidationError, match="exactly one"):
        MissionIdentifyRequest()
    with pytest.raises(ValidationError, match="file_grant"):
        MissionIdentifyRequest(file_path="/selected/file.fits")
    with pytest.raises(ValidationError, match="exactly one"):
        RoughPiConversionRequest(pi_values=observed, event_list_name="events")
    with pytest.raises(ValidationError, match="save_as"):
        RoughPiConversionRequest(pi_values=observed, save_as="derived")
    with pytest.raises(ValidationError, match="finite number"):
        RoughPiConversionRequest(pi_values=[float("nan")], mission_override="NICER")
    with pytest.raises(ValidationError, match="finite number"):
        RoughPiConversionRequest(
            pi_values=reference_events().pi[:1].tolist(), mission_override="XTE", epoch_mjd=float("inf")
        )


def test_request_models_accept_existing_source_names_from_ingestion():
    long_source_name = "loaded-" + "x" * 300

    identification = MissionIdentifyRequest(event_list_name=long_source_name)
    conversion = RoughPiConversionRequest(
        event_list_name=long_source_name,
        mission_override="NICER",
    )

    assert identification.event_list_name == long_source_name
    assert conversion.event_list_name == long_source_name


@pytest.mark.asyncio
async def test_conversion_route_offloads_blocking_service_call(service):
    import asyncio
    from concurrent.futures import ThreadPoolExecutor
    import threading

    calls = []
    _, measured, _, _ = mission_nicer.checked_observation()
    channels = measured[:2].tolist()
    caller = threading.get_ident()

    def observe(frame, event, result):
        if event == "call" and frame.f_code is MissionIOService.convert_pi_to_energy.__code__:
            calls.append(threading.get_ident())

    previous = threading.getprofile()
    executor = ThreadPoolExecutor(max_workers=1)
    asyncio.get_running_loop().set_default_executor(executor)
    try:
        threading.setprofile(observe)
        request = RoughPiConversionRequest(pi_values=channels, mission_override="NICER")
        result = await mission_routes.convert_pi_to_energy(request, service)
    finally:
        executor.shutdown(wait=True)
        threading.setprofile(previous)
    assert result["success"], result["message"]
    assert len(calls) == 1 and calls[0] != caller
    np.testing.assert_array_equal([row["pi"] for row in result["data"]["rows"]], channels)
    np.testing.assert_allclose([row["energy_kev"] for row in result["data"]["rows"]], np.array(channels) / 100)


@pytest.mark.parametrize("operation", ["inspect", "preview", "save"])
def test_mission_source_replaced_after_identification(service, state_manager, operation):
    import sys

    def replace():
        state_manager.add_event_data("input", observed_window(pi=(0, 64)))

    replace()
    parent_id = state_manager.get_event_identity("input")

    def change_after_snapshot(frame, event, result):
        if event == "return" and frame.f_code is MissionIOService._identify_event_list.__code__:
            replace()

    previous = sys.getprofile()
    try:
        sys.setprofile(change_after_snapshot)
        if operation == "inspect":
            result = service.identify_source(event_list_name="input")
        else:
            result = service.convert_pi_to_energy(
                event_list_name="input", save_as="output" if operation == "save" else None
            )
    finally:
        sys.setprofile(previous)
    assert state_manager.get_event_identity("input") != parent_id
    assert not result["success"]
    assert "replaced" in result["message"]
    assert not state_manager.get_event_identity("output")


def test_mission_conversion_refuses_superseded_source_id(service, state_manager):
    state_manager.add_event_data("input", observed_window(pi=(0, 64)))
    previous = state_manager.get_event_identity("input")
    state_manager.add_event_data("input", observed_window(pi=(64, 256)))
    assert state_manager.get_event_identity("input") != previous
    params = dict(event_list_name="input", expected_dataset_id=previous)
    for result in (service.identify_source(**params), service.convert_pi_to_energy(**params, save_as="copy")):
        assert not result["success"]
        assert "replaced" in result["message"]
    assert not state_manager.get_event_identity("copy")
    with pytest.raises(ValidationError, match="dataset ID"):
        RoughPiConversionRequest(pi_values=reference_events().pi[:1].tolist(), expected_dataset_id="bad")
    with pytest.raises(ValidationError, match="dataset ID"):
        MissionIdentifyRequest(file_path="input", file_grant="test", expected_dataset_id="bad")
