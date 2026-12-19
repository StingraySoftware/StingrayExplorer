"""Bounded compression for genuine FITS response and event products."""

import bz2
import gzip
import lzma
import sys
from hashlib import sha256

import numpy as np
import pytest
from astropy.io import fits
from stingray.io import pi_to_energy

from services.data_service import DataService, _decoded_event_stream, _spooled_copy
from services.io_utility_service import IOUtilityService
from services.state_manager import StateManager
from services.utility_helpers import MAX_RMF_BYTES, open_verified_read_grant
from tests.mission_nicer import OBSERVATION, checked_observation
from tests.mission_nustar import observation_path
from tests.mission_session import grant, grant_session as grant_session
from tests.test_io_utility_service import (
    XRISM_PI,
    XRISM_RMF,
    actual_nustar_state,
    actual_response,
    measured_response_copy,
)


ENCODERS = {"gzip": gzip.compress, "bzip2": bz2.compress, "xz": lzma.compress}
SUFFIXES = {"gzip": ".gz", "bzip2": ".bz2", "xz": ".xz"}


@pytest.mark.parametrize("codec", ENCODERS)
def test_compressed_response_inspection_and_calibration_match_real_bounds(
    tmp_path, codec, grant_session
):
    observation_path()
    grant_session.submit(_compressed_response_workflow, tmp_path, codec).result(timeout=90)


def _compressed_response_workflow(tmp_path, codec):
    response, (channels, lower, upper) = actual_response()
    plain = tmp_path / "response.rmf"
    measured_response_copy(plain)
    compressed = tmp_path / f"response.rmf{SUFFIXES[codec]}"
    compressed.write_bytes(ENCODERS[codec](plain.read_bytes()))
    # Legacy file extensions can conceal the compression. The magic bytes
    # must choose the same bounded reader in either case.
    disguised = tmp_path / "disguised.rmf"
    disguised.write_bytes(compressed.read_bytes())

    state = actual_nustar_state()
    source = state.get_event_data("events")
    original_energy = source.energy.copy()
    service = IOUtilityService(state)
    direct = service.inspect_file(str(plain), grant(plain, "read"))
    assert direct["success"], direct
    reference = service.inspect_rmf(str(plain), grant(plain, "read"), channel=64)
    assert reference["success"], reference
    for path in (compressed, disguised):
        token = grant(path, "read")
        file_result = service.inspect_file(str(path), token)
        assert file_result["success"], file_result
        assert file_result["data"]["supported"]
        assert file_result["data"]["hdus"] == direct["data"]["hdus"]
        assert file_result["data"]["provenance"]["parameters"]["compressed_input"]
        result = service.inspect_rmf(str(path), token, channel=64)
        assert result["success"], result
        for key in ("ebounds_sha256", "channel_count", "response_identity", "preview_rows"):
            assert result["data"][key] == reference["data"][key]
        selected = source.pi[:128]
        calibrated = service.convert_pi_values(selected.tolist(), str(path), token)
        assert calibrated["success"], calibrated
        actual = np.asarray([row["energy"] for row in calibrated["data"]["rows"]])
        indices = np.searchsorted(channels, selected)
        expected = (lower[indices].astype(float) + upper[indices]) / 2
        np.testing.assert_array_equal(actual, expected)
        np.testing.assert_allclose(
            actual, pi_to_energy(selected, str(response)), rtol=np.finfo(np.float32).eps / 2,
            atol=0,
        )

    saved = service.convert_event_list(
        "events", str(disguised), grant(disguised, "read"), save_as="calibrated",
        expected_dataset_id=state.get_event_identity("events"),
    )
    assert saved["success"], saved
    derived = state.get_event_data("calibrated")
    positions = np.searchsorted(channels, source.pi)
    np.testing.assert_array_equal(derived.energy, (lower[positions].astype(float) + upper[positions]) / 2)
    np.testing.assert_array_equal(derived.time, source.time)
    np.testing.assert_array_equal(derived.gti, source.gti)
    np.testing.assert_array_equal(derived.pi, source.pi)
    assert state.get_event_identity("calibrated") != state.get_event_identity("events")

    # The import path independently reads the compressed response before
    # publishing a derived event list. Preserve the measured GTIs and PI.
    events_path = tmp_path / "selected.ecsv"
    export = service.export_object(
        "event_list", "events", "ecsv", str(events_path), grant(events_path, "write")
    )
    assert export["success"], export
    imported = DataService(state).load_event_list(
        str(events_path), "restored", file_grant=grant(events_path, "read"),
        rmf_file=str(disguised), rmf_grant=grant(disguised, "read"),
    )
    assert imported["success"], imported
    restored = state.get_event_data("restored")
    np.testing.assert_array_equal(restored.energy, (lower[positions].astype(float) + upper[positions]) / 2)
    np.testing.assert_array_equal(restored.time, source.time)
    np.testing.assert_array_equal(restored.pi, source.pi)
    np.testing.assert_array_equal(restored.gti, source.gti)
    np.testing.assert_array_equal(source.energy, original_energy)

    # Actual OGIP import previously attempted another upstream calibration
    # on the original response stream after reading its validated bounds.
    # Select the same measured detector rows directly in the mission FITS
    # file, with matching detector provenance and untouched time/GTI records.
    selected_fits = tmp_path / "det3.evt"
    with fits.open(observation_path()) as hdus:
        events = hdus["EVENTS"]
        rows = events.data["DET_ID"] == 3
        assert np.count_nonzero(rows) == len(source.time)
        events.data = events.data[rows]
        events.header["DETNAM"] = "DET3"
        hdus.writeto(selected_fits, checksum=True)
    ogip = DataService(state).load_event_list(
        str(selected_fits), "ogip", file_grant=grant(selected_fits, "read"),
        rmf_file=str(disguised), rmf_grant=grant(disguised, "read"),
    )
    assert ogip["success"], ogip
    native = state.get_event_data("ogip")
    np.testing.assert_array_equal(native.energy, derived.energy)
    np.testing.assert_array_equal(native.time, source.time)
    np.testing.assert_array_equal(native.pi, source.pi)
    np.testing.assert_array_equal(native.detector_id, source.detector_id)
    np.testing.assert_array_equal(native.gti, source.gti)
    assert native.rmf_conversion_provenance["parameters"]["ebounds_sha256"] == (
        derived.rmf_conversion_provenance["parameters"]["ebounds_sha256"]
    )


def test_compressed_rmf_decoded_byte_cap_precedes_fits_reader(tmp_path, grant_session):
    grant_session.submit(_compressed_rmf_decoded_byte_cap, tmp_path).result(timeout=90)


def _compressed_rmf_decoded_byte_cap(tmp_path):
    response, _ = actual_response()
    plain = tmp_path / "response.rmf"
    measured_response_copy(plain)
    # Deliberately corrupt a genuine response envelope by repeating a
    # measured MATRIX byte block in concatenated gzip members. This is a
    # negative format control, not a valid additional response matrix.
    with fits.open(response) as source:
        matrix_start = source["MATRIX"].fileinfo()["datLoc"]
    block_size = 1024**2
    with response.open("rb") as source:
        source.seek(matrix_start + 60 * block_size)
        measured_block = source.read(block_size)
    assert len(measured_block) == block_size
    member = gzip.compress(measured_block, compresslevel=1, mtime=0)
    path = tmp_path / "oversized.rmf"
    members = MAX_RMF_BYTES // block_size + 1
    with path.open("xb") as target:
        target.write(gzip.compress(plain.read_bytes(), mtime=0))
        for _ in range(members):
            target.write(member)
    assert path.stat().st_size < MAX_RMF_BYTES < plain.stat().st_size + members * block_size
    token = grant(path, "read")
    entered = []

    def observe(frame, event, result):
        if event == "call" and frame.f_code is fits.open.__code__:
            entered.append(True)
            # Stop the pre-fix reader before it can process the unbounded
            # envelope; the profile hook observes real code entry.
            raise AssertionError("FITS reader entered before decoded size validation")

    previous = sys.getprofile()
    try:
        sys.setprofile(observe)
        result = IOUtilityService(StateManager()).inspect_rmf(str(path), token)
    finally:
        sys.setprofile(previous)
    assert entered == []
    assert not result["success"], result
    assert "Decompressed RMF input exceeds" in result["message"], result


@pytest.mark.parametrize("codec", ENCODERS)
def test_real_fits_decoder_exact_byte_limit_and_cancellation(tmp_path, codec, grant_session):
    grant_session.submit(_real_decoder_limits, tmp_path, codec).result(timeout=60)


def _real_decoder_limits(tmp_path, codec):
    checked_observation()
    plain = gzip.decompress(OBSERVATION.read_bytes())
    assert len(plain) > 1024**2
    path = tmp_path / "nicer.evt"
    path.write_bytes(ENCODERS[codec](plain))
    with (
        open_verified_read_grant(str(path), grant(path, "read")) as selected,
        _spooled_copy(selected, max_bytes=len(plain)) as retained,
    ):
        with pytest.raises(ValueError, match="Decompressed event input exceeds"):
            with _decoded_event_stream(retained, fmt="fits", max_bytes=len(plain) - 1):
                pytest.fail("The decoded limit must reject before yielding a stream")
        with _decoded_event_stream(retained, fmt="fits", max_bytes=len(plain)) as decoded:
            assert decoded.read() == plain
        checks = 0

        def cancellation_check():
            nonlocal checks
            checks += 1
            return checks == 2

        with pytest.raises(InterruptedError, match="cancelled"):
            with _decoded_event_stream(
                retained, fmt="ogip", cancellation_check=cancellation_check,
            ):
                pytest.fail("Cancellation must stop transport decoding")
        assert checks == 2
        assert not retained.closed


@pytest.mark.parametrize("codec", ["bzip2", "xz"])
def test_disguised_compressed_observation_keeps_full_and_partial_selections(
    tmp_path, codec, grant_session,
):
    grant_session.submit(_disguised_nicer_selections, tmp_path, codec).result(timeout=90)


def _disguised_nicer_selections(tmp_path, codec):
    times, channels, detectors, gtis = checked_observation()
    path = tmp_path / "nicer.evt"
    path.write_bytes(ENCODERS[codec](gzip.decompress(OBSERVATION.read_bytes())))
    options = dict(file_path=str(path), file_grant=grant(path, "read"))
    state = StateManager()
    data = DataService(state)
    full = data.load_event_list(name="full", **options)
    assert full["success"], full
    partial = data.load_event_list_by_event_count(
        name="rows", start_index=123, count=478, **options
    )
    assert partial["success"], partial
    start = float(gtis[0, 0] + 1)
    stop = float(gtis[0, 0] + 20)
    cropped = data.load_event_list_by_time_range(
        name="interval", start_time=start, end_time=stop, time_origin="absolute", **options,
    )
    assert cropped["success"], cropped
    for name, rows, expected_gti in (
        ("full", slice(None), gtis),
        ("rows", slice(123, 601), gtis),
        ("interval", (times >= start) & (times < stop), [[start, stop]]),
    ):
        events = state.get_event_data(name)
        np.testing.assert_array_equal(events.time, times[rows])
        np.testing.assert_array_equal(events.pi, channels[rows])
        np.testing.assert_array_equal(events.detector_id, detectors[rows])
        np.testing.assert_array_equal(events.gti, expected_gti)


def test_official_compressed_xrism_response_has_measured_midpoint_parity(grant_session):
    compressed = XRISM_RMF.with_suffix(".rmf.gz")
    if not all(path.is_file() for path in (compressed, XRISM_RMF, XRISM_PI)):
        pytest.skip("Optional verified XRISM Resolve 201114010 archive products unavailable")
    grant_session.submit(_xrism_compressed_response, compressed).result(timeout=90)


def _xrism_compressed_response(compressed):
    assert sha256(compressed.read_bytes()).hexdigest() == "f2e0389ad6b392f9ed29df508d57b815b616a7b33bc75cbcfdc4aa5436a4e94c"
    assert sha256(XRISM_RMF.read_bytes()).hexdigest() == "bd44fd475b8ca82da62a9d5b250d0bb54e58bf0752a9490dfa2da490e9a14e94"
    assert sha256(XRISM_PI.read_bytes()).hexdigest() == "00a1eb088aeaa85ffe7ff1841c9014da650f385889f7c58de4a9bad63d043915"
    with fits.open(XRISM_RMF) as hdus:
        assert all(hdu.verify_checksum() == hdu.verify_datasum() == 1 for hdu in hdus)
        bounds = hdus["EBOUNDS"]
        assert bounds.header["OBS_ID"] == "201114010"
        channels, lower, upper = [bounds.data[key].copy() for key in ("CHANNEL", "E_MIN", "E_MAX")]
    with fits.open(XRISM_PI) as hdus:
        assert all(hdu.verify_checksum() == hdu.verify_datasum() == 1 for hdu in hdus)
        spectrum = hdus["SPECTRUM"]
        assert spectrum.header["OBS_ID"] == "201114010"
        np.testing.assert_array_equal(spectrum.data["CHANNEL"], channels)
        selected = np.flatnonzero(spectrum.data["COUNTS"] > 0)[:128]
    assert len(channels) == 60000 and len(selected) == 128
    expected = (lower[selected].astype(float) + upper[selected]) / 2
    service = IOUtilityService(StateManager())
    token = grant(compressed, "read")
    inspected = service.inspect_rmf(str(compressed), token, channel=int(channels[selected[0]]))
    assert inspected["success"], inspected
    assert inspected["data"]["channel_count"] == 60000
    assert inspected["data"]["energy_unit"] == "keV"
    assert inspected["data"]["preview_rows"][0]["energy_midpoint"] == expected[0]
    converted = service.convert_pi_values(channels[selected].tolist(), str(compressed), token)
    assert converted["success"], converted
    actual = [row["energy"] for row in converted["data"]["rows"]]
    np.testing.assert_array_equal(actual, expected)
    np.testing.assert_allclose(
        actual, pi_to_energy(channels[selected], str(XRISM_RMF)),
        rtol=np.finfo(lower.dtype).eps / 2, atol=0,
    )
