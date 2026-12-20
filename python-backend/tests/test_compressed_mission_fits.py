"""Bounded compression for genuine FITS response and event products."""

import bz2
import gzip
import io
import lzma
import struct
import sys
import zipfile
from hashlib import sha256

import numpy as np
import pytest
from astropy.io import fits
from stingray.io import pi_to_energy

from services.data_service import COPY_CHUNK_SIZE, DataService, _decoded_event_stream, _spooled_copy
from services.io_utility_service import IOUtilityService
from services.state_manager import StateManager
from services.utility_helpers import MAX_FITS_INSPECT_BYTES, MAX_RMF_BYTES, open_verified_read_grant
from tests.mission_nicer import OBSERVATION, checked_observation
from tests.mission_nustar import observation_path
from tests.mission_rxte import OBSERVATION as RXTE_OBSERVATION, checked_observation as checked_rxte
from tests.mission_session import grant, grant_session as grant_session
from tests.test_native_lzw_transport import (
    COMPRESSED as RXTE_LZW,
    COMPRESSED_SHA256 as RXTE_LZW_SHA256,
    MEASURED_RMF,
    MEASURED_RMF_SHA256,
)
from tests.test_io_utility_service import (
    XRISM_PI,
    XRISM_RMF,
    actual_nustar_state,
    actual_response,
    measured_response_copy,
)


# The existing fixtures are verified against the complete original decoded
# observation. They only change its compression, so native hosts do not need
# the operating system UNIX compress encoder to exercise the real decoder.
NICER_LZW = OBSERVATION.with_suffix(".Z")
NICER_LZW_SHA256 = "82f4504accfacf4f92baf69ed36fa090ef3a18cb7c83c2f80a7045992f63f7e1"
LZW_EVENT_FIXTURES = {
    "2b65f275f24f1b8f35726b88333ece2946f0141e5b72199495df934006575011": (
        NICER_LZW, NICER_LZW_SHA256,
    ),
    "eacf49b9740968dc591f66e25fea32f9657812f381f3acb6c2ada221f22a3aaf": (
        RXTE_LZW, RXTE_LZW_SHA256,
    ),
}
MEASURED_RMF_DECODED_SHA256 = "e684ebe8afd29290e4d61c6383024cb3a097093bfba262045d31edc5a546e6bf"


def _require_lzw():
    pytest.importorskip("uncompresspy")


def _checked_lzw_bytes(path, expected):
    compressed = path.read_bytes()
    assert sha256(compressed).hexdigest() == expected
    assert compressed.startswith(b"\x1f\x9d") and 9 <= compressed[2] & 0x1f <= 16
    return compressed


def _lzw_event(plain):
    path, digest = LZW_EVENT_FIXTURES[sha256(plain).hexdigest()]
    return _checked_lzw_bytes(path, digest)


def _zip_compress(data):
    with io.BytesIO() as output:
        with zipfile.ZipFile(output, "w", compression=zipfile.ZIP_DEFLATED) as archive:
            archive.writestr("events.evt", data)
        return output.getvalue()


ENCODERS = {
    "gzip": gzip.compress, "bzip2": bz2.compress, "xz": lzma.compress,
}
SUFFIXES = {"gzip": ".gz", "bzip2": ".bz2", "xz": ".xz", "lzw": ".Z"}
EVENT_ENCODERS = {**ENCODERS, "lzw": _lzw_event, "zip": _zip_compress}


@pytest.mark.parametrize("codec", [*ENCODERS, "lzw"])
def test_compressed_response_inspection_and_calibration_match_real_bounds(
    tmp_path, codec, grant_session
):
    if codec == "lzw":
        _require_lzw()
    observation_path()
    grant_session.submit(_compressed_response_workflow, tmp_path, codec).result(timeout=90)


def _compressed_response_workflow(tmp_path, codec):
    response, (channels, lower, upper) = actual_response()
    plain = tmp_path / "response.rmf"
    compressed = tmp_path / f"response.rmf{SUFFIXES[codec]}"
    if codec == "lzw":
        from uncompresspy import LZWFile

        encoded = _checked_lzw_bytes(MEASURED_RMF, MEASURED_RMF_SHA256)
        # Reproduce the exact independently decoded compact response as the
        # direct FITS reference. Regenerated FITS checksum comments can differ.
        with LZWFile(io.BytesIO(encoded), mode="rb", save_checkpoints=False) as reader:
            decoded = reader.read()
        assert len(decoded) == 92160
        assert sha256(decoded).hexdigest() == MEASURED_RMF_DECODED_SHA256
        plain.write_bytes(decoded)
        with fits.open(plain) as hdus:
            assert all(hdu.verify_checksum() == hdu.verify_datasum() == 1 for hdu in hdus)
            for column, original in zip(("CHANNEL", "E_MIN", "E_MAX"), (channels, lower, upper), strict=True):
                np.testing.assert_array_equal(hdus["EBOUNDS"].data[column], original)
        compressed.write_bytes(encoded)
    else:
        measured_response_copy(plain)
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


@pytest.mark.parametrize("codec", EVENT_ENCODERS)
def test_real_fits_decoder_exact_byte_limit_and_cancellation(tmp_path, codec, grant_session):
    if codec == "lzw":
        _require_lzw()
    grant_session.submit(_real_decoder_limits, tmp_path, codec).result(timeout=60)


def _real_decoder_limits(tmp_path, codec):
    checked_observation()
    plain = gzip.decompress(OBSERVATION.read_bytes())
    assert len(plain) > 1024**2
    path = tmp_path / "nicer.evt"
    path.write_bytes(EVENT_ENCODERS[codec](plain))
    options = dict(allow_zip=codec == "zip")
    with (
        open_verified_read_grant(str(path), grant(path, "read")) as selected,
        _spooled_copy(selected, max_bytes=len(plain)) as retained,
    ):
        with pytest.raises(ValueError, match="Decompressed event input exceeds"):
            with _decoded_event_stream(retained, fmt="fits", max_bytes=len(plain) - 1, **options):
                pytest.fail("The decoded limit must reject before yielding a stream")
        with _decoded_event_stream(retained, fmt="fits", max_bytes=len(plain), **options) as decoded:
            assert decoded.read() == plain
        checks = 0

        def cancellation_check():
            nonlocal checks
            checks += 1
            return checks == 2

        with pytest.raises(InterruptedError, match="cancelled"):
            with _decoded_event_stream(
                retained, fmt="ogip", cancellation_check=cancellation_check,
                **options,
            ):
                pytest.fail("Cancellation must stop transport decoding")
        assert checks == 2
        assert not retained.closed


@pytest.mark.parametrize("codec", ["bzip2", "xz", "lzw", "zip"])
def test_disguised_compressed_observation_keeps_full_and_partial_selections(
    tmp_path, codec, grant_session,
):
    if codec == "lzw":
        _require_lzw()
    grant_session.submit(_disguised_nicer_selections, tmp_path, codec).result(timeout=90)


def _disguised_nicer_selections(tmp_path, codec):
    times, channels, detectors, gtis = checked_observation()
    path = tmp_path / "nicer.evt"
    path.write_bytes(EVENT_ENCODERS[codec](gzip.decompress(OBSERVATION.read_bytes())))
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


def _zip64_member_descriptor(payload, declared_size):
    """Re-encode the real member's size in a ZIP64 central-directory field."""
    data = bytearray(payload)
    end = data.rfind(b"PK\x05\x06")
    assert end + 22 == len(data)
    directory_size, directory_start = struct.unpack_from("<II", data, end + 12)
    assert data[directory_start:directory_start + 4] == b"PK\x01\x02"
    name_size, extra_size = struct.unpack_from("<HH", data, directory_start + 28)
    assert extra_size == 0
    struct.pack_into("<I", data, directory_start + 24, 0xffffffff)
    extra = struct.pack("<HHQ", 1, 8, declared_size)
    struct.pack_into("<H", data, directory_start + 30, len(extra))
    name_end = directory_start + 46 + name_size
    data[name_end:name_end] = extra
    struct.pack_into("<I", data, end + len(extra) + 12, directory_size + len(extra))
    return data


def _zip64_end_records(payload):
    """Write valid ZIP64 directory end records for a one-member archive."""
    data = bytearray(payload)
    end = data.rfind(b"PK\x05\x06")
    assert end + 22 == len(data)
    directory_size, directory_start = struct.unpack_from("<II", data, end + 12)
    zip64 = struct.pack(
        "<4sQ2H2L4Q", b"PK\x06\x06", 44, 45, 45, 0, 0, 1, 1,
        directory_size, directory_start,
    )
    locator = struct.pack("<4sLQL", b"PK\x06\x07", 0, end, 1)
    struct.pack_into("<HHII", data, end + 8, 0xffff, 0xffff, 0xffffffff, 0xffffffff)
    data[end:end] = zip64 + locator
    return data


def _repeated_zip_directory(payload):
    """Repeat one genuine member's directory record, without copying its payload."""
    data = bytearray(payload)
    end = data.rfind(b"PK\x05\x06")
    assert end + 22 == len(data)
    directory_size, directory_start = struct.unpack_from("<II", data, end + 12)
    record = data[directory_start:end]
    assert len(record) == directory_size
    entries = COPY_CHUNK_SIZE // directory_size + 1
    assert 1 < entries < 0xffff
    repeated = record * entries
    data[directory_start:end] = repeated
    new_end = directory_start + len(repeated)
    struct.pack_into("<HHI", data, new_end + 8, entries, entries, len(repeated))
    return data


def test_valid_zip64_member_preserves_genuine_event_selection(tmp_path, grant_session):
    grant_session.submit(_valid_zip64_member, tmp_path).result(timeout=60)


def _valid_zip64_member(tmp_path):
    times, pi, detectors, gtis = checked_observation()
    plain = gzip.decompress(OBSERVATION.read_bytes())
    with io.BytesIO() as output:
        with zipfile.ZipFile(output, "w", compression=zipfile.ZIP_DEFLATED) as archive:
            with archive.open("events.evt", mode="w", force_zip64=True) as member:
                member.write(plain)
        payload = output.getvalue()
    path = tmp_path / "nicer.evt.zip"
    path.write_bytes(_zip64_end_records(_zip64_member_descriptor(payload, len(plain))))
    with zipfile.ZipFile(path) as archive:
        member, = archive.infolist()
        assert member.file_size == len(plain)
        assert archive.read(member) == plain
    state = StateManager()
    result = DataService(state).load_event_list_by_event_count(
        str(path), "nicer", start_index=123, count=478, file_grant=grant(path, "read"),
    )
    assert result["success"], result
    restored = state.get_event_data("nicer")
    rows = slice(123, 601)
    np.testing.assert_array_equal(restored.time, times[rows])
    np.testing.assert_array_equal(restored.pi, pi[rows])
    np.testing.assert_array_equal(restored.detector_id, detectors[rows])
    np.testing.assert_array_equal(restored.gti, gtis)


@pytest.mark.parametrize("damage", ["oversized", "multiple-members", "oversized-directory"])
def test_zip_event_archives_refuse_invalid_real_envelopes_before_fits_reader(
    tmp_path, damage, grant_session,
):
    grant_session.submit(_invalid_real_zip_envelope, tmp_path, damage).result(timeout=60)


def _invalid_real_zip_envelope(tmp_path, damage):
    checked_observation()
    plain = gzip.decompress(OBSERVATION.read_bytes())
    path = tmp_path / "invalid.evt"
    if damage == "oversized":
        path.write_bytes(_zip64_member_descriptor(_zip_compress(plain), MAX_FITS_INSPECT_BYTES + 1))
        with zipfile.ZipFile(path) as archive:
            assert archive.infolist()[0].file_size == MAX_FITS_INSPECT_BYTES + 1
        message = "Decompressed event input exceeds"
    elif damage == "oversized-directory":
        path.write_bytes(_repeated_zip_directory(_zip_compress(plain)))
        with zipfile.ZipFile(path) as archive:
            assert len(archive.infolist()) > 1
        message = "ZIP event archive directory exceeds"
    else:
        checked_rxte()
        with zipfile.ZipFile(path, "x", compression=zipfile.ZIP_DEFLATED) as archive:
            archive.writestr("nicer.evt", plain)
            archive.writestr("rxte.evt", gzip.decompress(RXTE_OBSERVATION.read_bytes()))
        message = "exactly one FITS file"
    assert path.stat().st_size < MAX_FITS_INSPECT_BYTES
    state = StateManager()
    service = DataService(state)
    before = state.workspace_status()
    entered = []

    def observe(frame, event, result):
        if event == "call" and frame.f_code is fits.open.__code__:
            entered.append(True)
            raise AssertionError("FITS reader entered before ZIP admission")

    previous = sys.getprofile()
    try:
        sys.setprofile(observe)
        with pytest.raises(ValueError, match=message):
            service.load_event_list(str(path), "full", file_grant=grant(path, "read"))
        with pytest.raises(ValueError, match=message):
            service.load_event_list_by_event_count(
                str(path), "rows", start_index=123, count=478, file_grant=grant(path, "read")
            )
    finally:
        sys.setprofile(previous)
    assert entered == []
    assert state.workspace_status() == before


def test_lzw_invalid_code_width_rejected_before_decoder(tmp_path, grant_session):
    _require_lzw()
    grant_session.submit(_invalid_lzw_header, tmp_path).result(timeout=60)


def _invalid_lzw_header(tmp_path):
    actual_response()
    encoded = bytearray(_checked_lzw_bytes(MEASURED_RMF, MEASURED_RMF_SHA256))
    assert len(encoded) > 3 and encoded[2] & 0x1f <= 16
    # UNIX compress defines a maximum dictionary code width of 16 bits.
    # This adversarial header must not reach the variable-width decoder.
    encoded[2] = (encoded[2] & 0xe0) | 31
    path = tmp_path / "invalid.rmf"
    path.write_bytes(encoded)
    service = IOUtilityService(StateManager())
    result = service.inspect_rmf(str(path), grant(path, "read"))
    assert not result["success"], result
    assert "Invalid UNIX compress LZW code width" in result["message"], result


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
