"""Shared Utility safety helpers and state semantics."""

from tests.file_grants import sign_grant, rename_pinned
from tests.mission_rxte import OBSERVATION, observed_window, reference_events
from tests.mission_nicer import OBSERVATION as NICER, checked_observation as checked_nicer
from tests.mission_session import grant, grant_session as grant_session

import copy
import json
import os
import secrets
import shutil
import sys
import time
from collections import deque
from concurrent.futures import ThreadPoolExecutor
from contextlib import contextmanager
from decimal import Decimal

import numpy as np
import pytest
from astropy import units as u
from astropy.table import MaskedColumn, Table
from astropy.utils.masked import Masked
from astropy.io import fits
from services.state_manager import StateManager
from services.utility_helpers import (
    FILE_GRANT_MAX_FUTURE_SECONDS,
    FILE_GRANT_SECRET_ENV,
    FILE_GRANT_TTL_SECONDS,
    FILE_GRANT_VERSION,
    issue_file_grant,
    json_safe,
    open_verified_read_grant,
    open_verified_write_grant,
    validate_derived_name,
    validate_finite_array,
    verify_file_grant,
)
from services import utility_helpers


def _measured_files(tmp_path):
    selected, adjacent = tmp_path / "selected.evt.gz", tmp_path / "adjacent.evt.gz"
    shutil.copyfile(OBSERVATION, selected)
    shutil.copyfile(NICER, adjacent)
    return selected, adjacent


def _install_test_authority():
    # Only the disposable grant child receives this fresh test-owned authority.
    secret = secrets.token_hex(32)
    os.environ[FILE_GRANT_SECRET_ENV] = secret
    return secret


def test_file_grant_is_bound_to_exact_path_and_access(tmp_path, grant_session):
    grant_session.submit(_grant_exact_path, tmp_path).result(timeout=60)


def _grant_exact_path(tmp_path):
    selected, adjacent = _measured_files(tmp_path)
    token = grant(selected, "read")
    assert verify_file_grant(str(selected), token, access="read", must_exist=True) == selected.resolve()
    with pytest.raises(PermissionError, match="does not match"):
        verify_file_grant(str(adjacent), token, access="read", must_exist=True)
    with pytest.raises(PermissionError, match="does not match"):
        verify_file_grant(str(selected), token, access="write", must_exist=False)


def test_file_grant_rejects_expired_or_missing_secret(tmp_path, grant_session):
    grant_session.submit(_expired_or_missing, tmp_path).result(timeout=60)


def _expired_or_missing(tmp_path):
    selected, _ = _measured_files(tmp_path)
    secret = _install_test_authority()
    expired = sign_grant(secret, selected, "read", expires=int(time.time()) - 1)
    with pytest.raises(PermissionError, match="expired"):
        verify_file_grant(str(selected), expired, access="read", must_exist=True)
    try:
        del os.environ[FILE_GRANT_SECRET_ENV]
        with pytest.raises(PermissionError, match="not launched by Electron"):
            verify_file_grant(str(selected), expired, access="read", must_exist=True)
    finally:
        os.environ[FILE_GRANT_SECRET_ENV] = secret


def test_python_issuer_creates_native_grants_with_fixed_ttl(tmp_path, grant_session):
    grant_session.submit(_actual_fixed_ttl, tmp_path).result(timeout=60)


def _actual_fixed_ttl(tmp_path):
    selected, _ = _measured_files(tmp_path)
    before = int(time.time())
    issued = issue_file_grant(str(selected), access="read")
    after = int(time.time())
    assert issued.path == selected.resolve()
    assert before + FILE_GRANT_TTL_SECONDS <= issued.expires_at <= after + FILE_GRANT_TTL_SECONDS
    version = "v3" if os.name == "nt" else FILE_GRANT_VERSION
    assert issued.grant.startswith(f"{version}.{issued.expires_at}.")
    assert verify_file_grant(str(issued.path), issued.grant, access="read", must_exist=True) == issued.path


def test_file_grant_rejects_malformed_future_and_weak_secret(tmp_path, grant_session):
    grant_session.submit(_malformed_future_and_weak, tmp_path).result(timeout=60)


def _malformed_future_and_weak(tmp_path):
    selected, _ = _measured_files(tmp_path)
    secret = _install_test_authority()
    malformed_grants = (
        "v1.1.2.3." + "0" * 64,
        "v2." + "9" * 10_000 + ".2.3." + "0" * 64,
        "v2." + "9" * 21 + ".2.3." + "0" * 64,
        "v2.123.\u0661.3." + "0" * 64,
    )
    for malformed in malformed_grants:
        with pytest.raises(PermissionError, match="malformed"):
            verify_file_grant(str(selected), malformed, access="read", must_exist=True)
    future = sign_grant(secret, selected, "read", expires=int(time.time()) + FILE_GRANT_MAX_FUTURE_SECONDS + 100)
    with pytest.raises(PermissionError, match="expiry is invalid"):
        verify_file_grant(str(selected), future, access="read", must_exist=True)
    try:
        os.environ[FILE_GRANT_SECRET_ENV] = "too-short"
        with pytest.raises(PermissionError, match="strong per-launch secret"):
            verify_file_grant(str(selected), future, access="read", must_exist=True)
    finally:
        os.environ[FILE_GRANT_SECRET_ENV] = secret


def test_read_grant_pins_identity_and_open_descriptor(tmp_path, grant_session):
    grant_session.submit(_descriptor_pins_identity, tmp_path).result(timeout=60)


def _descriptor_pins_identity(tmp_path):
    selected, replacement = _measured_files(tmp_path)
    original = selected.read_bytes()
    token = grant(selected, "read")
    os.replace(replacement, selected)
    with pytest.raises(PermissionError, match="identity changed"):
        verify_file_grant(str(selected), token, access="read", must_exist=True)
    shutil.copyfile(OBSERVATION, selected)
    shutil.copyfile(NICER, replacement)
    token = grant(selected, "read")
    with open_verified_read_grant(str(selected), token) as granted:
        if os.name == "nt":
            rename_pinned(selected, tmp_path / "blocked-original.evt.gz")
        else:
            os.replace(replacement, selected)
        assert granted.stream.read() == original
        assert granted.size_bytes == len(original)


@contextmanager
def _profile(observer):
    previous = sys.getprofile()
    sys.setprofile(observer)
    try:
        yield
    finally:
        sys.setprofile(previous)


@pytest.mark.skipif(os.name != "posix", reason="POSIX open race; Windows retains NTFS handles")
def test_read_grant_rejects_swap_between_path_check_and_descriptor_open(tmp_path, grant_session):
    grant_session.submit(_actual_read_open_race, tmp_path).result(timeout=60)


def _actual_read_open_race(tmp_path):
    selected, replacement = _measured_files(tmp_path)
    token = grant(selected, "read")
    swapped = []

    def observe(frame, event, result):
        if event == "return" and frame.f_code is verify_file_grant.__code__ and result == selected.resolve() and not swapped:
            # The genuine verifier has completed, but the native open has not.
            os.replace(replacement, selected)
            swapped.append(True)

    with _profile(observe), pytest.raises(PermissionError, match="identity changed"), open_verified_read_grant(str(selected), token):
        pass
    assert swapped == [True] and selected.read_bytes() == NICER.read_bytes()


def test_write_grant_is_bound_to_selected_parent_directory(tmp_path, grant_session):
    grant_session.submit(_actual_write_parent, tmp_path).result(timeout=60)


def _actual_write_parent(tmp_path):
    selected_parent = tmp_path / "selected-parent"
    selected_parent.mkdir()
    shutil.copyfile(OBSERVATION, selected_parent / "existing.evt.gz")
    destination = selected_parent / "export.json"
    token = grant(destination, "write")
    original_parent = tmp_path / "original-parent"
    selected_parent.rename(original_parent)
    selected_parent.mkdir()
    shutil.copyfile(NICER, selected_parent / "existing.evt.gz")
    with pytest.raises(PermissionError, match="directory identity changed"):
        verify_file_grant(str(destination), token, access="write", must_exist=False)
    assert not destination.exists()
    assert (original_parent / "existing.evt.gz").read_bytes() == OBSERVATION.read_bytes()


@pytest.mark.skipif(os.name != "posix", reason="POSIX parent open race; Windows retains NTFS handles")
def test_write_grant_rejects_swap_between_path_check_and_parent_open(tmp_path, grant_session):
    grant_session.submit(_actual_write_open_race, tmp_path).result(timeout=60)


def _actual_write_open_race(tmp_path):
    selected_parent = tmp_path / "selected-parent"
    selected_parent.mkdir()
    shutil.copyfile(OBSERVATION, selected_parent / "existing.evt.gz")
    destination = selected_parent / "export.json"
    token = grant(destination, "write")
    moved_parent = tmp_path / "moved-parent"
    swapped = []
    opened_descriptors = []

    def observe(frame, event, result):
        if (event == "return" and frame.f_code is utility_helpers._verify_file_grant_at_time.__code__
                and result == destination.resolve() and not swapped):
            selected_parent.rename(moved_parent)
            selected_parent.mkdir()
            shutil.copyfile(NICER, selected_parent / "existing.evt.gz")
            swapped.append(True)
        if event == "c_call" and result is os.fstat and frame.f_code is open_verified_write_grant.__wrapped__.__code__:
            # Read the actual newly opened descriptor from the native path;
            # after refusal it must be closed by the existing finally clause.
            if "descriptor" in frame.f_locals:
                opened_descriptors.append(frame.f_locals["descriptor"])

    with _profile(observe), pytest.raises(PermissionError, match="directory identity changed"), open_verified_write_grant(str(destination), token):
        pass
    assert swapped == [True] and len(opened_descriptors) == 1
    with pytest.raises(OSError):
        os.fstat(opened_descriptors[0])
    assert not destination.exists()
    assert (moved_parent / "existing.evt.gz").read_bytes() == OBSERVATION.read_bytes()


def test_state_snapshot_is_detached_and_add_if_absent_is_atomic():
    state = StateManager()
    source = observed_window()
    original_times, original_gti = source.time.copy(), source.gti.copy()
    state.add_event_data("source", source)
    snapshot = state.copy_event_data("source")
    snapshot.time[0] = original_times[-1]
    snapshot.gti[0, 0] = original_gti[0, 1]
    np.testing.assert_array_equal(source.time, original_times)
    np.testing.assert_array_equal(source.gti, original_gti)
    assert not np.shares_memory(source.time, snapshot.time)

    competing = [source.apply_mask(slice(index, index+2)) for index in range(32)]

    def add(product):
        return state.add_event_data_if_absent("derived", product)

    with ThreadPoolExecutor(max_workers=8) as pool:
        outcomes = list(pool.map(add, competing))
    assert outcomes.count(True) == 1 and outcomes.count(False) == 31
    winner = competing[outcomes.index(True)]
    np.testing.assert_array_equal(state.get_event_data("derived").time, winner.time)


def _measured_header():
    with fits.open(OBSERVATION, memmap=False) as hdus:
        return hdus["XTE_SE"].header.copy()


def _measured_table(count=1):
    measured = reference_events()
    return Table({"value": measured.pi[:count].copy()})


def _oversized_header():
    return _measured_header().tostring()


def _reject_before_copy(state, name, *, match="operation size cap", observer=None, **caps):
    calls = []

    def observe(frame, event, result):
        if event == "call" and frame.f_code is copy.deepcopy.__code__:
            calls.append(frame.f_locals["x"])
        if observer:
            observer(frame, event, result)

    # Passive observation of the actual copy entry point, rather than a
    # replacement implementation. The real preflight must refuse first.
    with _profile(observe), pytest.raises(ValueError, match=match):
        state.copy_analysis_result(name, **caps)
    assert not calls


def test_state_row_cap_rejects_sized_sequence_before_iteration():
    from services.state_manager import _precopy_metrics

    values = reference_events().pi[:3].tolist()
    state = StateManager()
    state.add_analysis_result("oversized", {"value": values})
    traversed = []

    def observe(frame, event, result):
        if event == "call" and frame.f_code is _precopy_metrics.__code__ and type(frame.f_locals["value"]) is int:
            traversed.append(frame.f_locals["value"])

    _reject_before_copy(state, "oversized", match="has 3 rows; the operation cap is 2",
                        observer=observe, max_rows=2, max_cells=100, max_bytes=10_000)
    assert not traversed


def test_state_byte_cap_rejects_string_without_full_utf8_encoding():
    header = _oversized_header()
    state = StateManager()
    state.add_analysis_result("oversized metadata", {"metadata": {"header": header}})
    encoded_full = []

    def observe(frame, event, result):
        if event == "c_call" and getattr(result, "__name__", None) == "encode" and getattr(result, "__self__", None) is header:
            encoded_full.append(True)

    _reject_before_copy(state, "oversized metadata", observer=observe, max_rows=10, max_cells=100, max_bytes=64)
    assert not encoded_full


def test_state_byte_cap_counts_column_metadata_before_deepcopy():
    table = _measured_table()
    table["value"].meta["header"] = _oversized_header()
    state = StateManager()
    state.add_analysis_result("column metadata", table)
    _reject_before_copy(state, "column metadata", max_rows=10, max_cells=100, max_bytes=128)


def _masked_pi():
    measured = reference_events()
    channels = measured.pi[:1024].astype(np.uint8)
    # Deliberately mask a measured PI selection to exercise null storage;
    # this table is an adversarial export input, not a new observing product.
    return channels, channels < 64


def test_state_byte_cap_counts_mask_storage_before_deepcopy():
    channels, mask = _masked_pi()
    table = Table()
    table["value"] = MaskedColumn(channels, mask=mask, fill_value=255)
    state = StateManager()
    state.add_analysis_result("masked column", table)
    _reject_before_copy(state, "masked column", max_rows=2_000, max_cells=2_000, max_bytes=1_500)


def _metadata_unit(length):
    # Deliberately oversized custom unit metadata based on the actual source
    # identity. Scientific values and the original FITS header are unchanged.
    target = _measured_header()["OBJECT"]
    repeated = (target * length)[:length]
    return u.def_unit("state_" + repeated)


@pytest.mark.parametrize("field", ["description", "format", "unit", "fill_value"])
def test_state_byte_cap_counts_all_column_semantics_before_deepcopy(field):
    header = _oversized_header()
    if field == "fill_value":
        column = MaskedColumn(np.asarray([float(reference_events().pi[0])], dtype=object),
                              mask=[True], fill_value=header)
        table = Table([column], names=["value"])
    else:
        table = _measured_table()
        if field == "description":
            table["value"].description = header
        elif field == "format":
            # Pad the real numeric channel format using actual FITS card
            # padding. This tests malformed/oversized formatting metadata.
            table["value"].format = "%d" + "".join(character for character in header if character == " ")[:512]
        else:
            table["value"].unit = _metadata_unit(512)
    state = StateManager()
    state.add_analysis_result(f"column {field}", table)
    _reject_before_copy(state, f"column {field}", max_rows=10, max_cells=100, max_bytes=128)


def test_state_byte_cap_counts_quantity_unit_before_deepcopy():
    measured = observed_window()
    table = _measured_table()
    table.meta["exposure"] = u.Quantity(np.diff(measured.gti[0]).item(), _metadata_unit(10_000))
    state = StateManager()
    state.add_analysis_result("quantity unit", table)
    _reject_before_copy(state, "quantity unit", max_rows=10, max_cells=100, max_bytes=1_000)


def test_state_byte_cap_counts_ndarray_subclass_state_before_deepcopy():
    measured = reference_events()
    value = np.asarray(measured.pi[:1]).view(np.recarray)
    value.header = _oversized_header()
    state = StateManager()
    state.add_analysis_result("array subclass", {"value": value})
    _reject_before_copy(state, "array subclass", max_rows=10, max_cells=100, max_bytes=1_000)


def test_state_byte_cap_counts_plain_masked_array_storage_before_deepcopy():
    channels, mask = _masked_pi()
    value = np.ma.array(channels, mask=mask, fill_value=255)
    state = StateManager()
    state.add_analysis_result("plain masked array", {"value": value})
    _reject_before_copy(state, "plain masked array", max_rows=2_000, max_cells=2_000, max_bytes=1_500)


def test_state_byte_cap_counts_large_python_int_before_deepcopy():
    # Deliberately mis-encode actual original compressed FITS bytes as one
    # oversized Python integer. This exercises the admission bound without
    # pretending it is a scientific numeric column.
    oversized = int.from_bytes(OBSERVATION.read_bytes()[:2048], "big")
    state = StateManager()
    state.add_analysis_result("large integer", {"value": reference_events().pi[:1].tolist(), "metadata": {"large": oversized}})
    _reject_before_copy(state, "large integer", max_rows=10, max_cells=100, max_bytes=200)


def test_state_byte_cap_counts_masked_object_payload_before_deepcopy():
    from types import SimpleNamespace

    payload = SimpleNamespace(header=_oversized_header(), pi=int(reference_events().pi[0]))
    value = Masked(np.asarray([payload], dtype=object), mask=[True])
    state = StateManager()
    state.add_analysis_result("masked object payload", {"value": value})
    _reject_before_copy(state, "masked object payload", max_rows=10, max_cells=100, max_bytes=128)


def test_state_rejects_structured_object_payload_before_deepcopy():
    values = np.empty(1, dtype=[("x", object)])
    values["x"][0] = _measured_header()
    table = Table()
    table["structured"] = values
    state = StateManager()
    state.add_analysis_result("structured object", table)
    _reject_before_copy(state, "structured object", match="structured dtype with object references",
                        max_rows=10, max_cells=100, max_bytes=1_000)


def test_common_validation_and_json_sanitizing():
    measured = reference_events().pi[:3].tolist()
    assert validate_derived_name("derived-events") is None
    assert validate_derived_name(" ../unsafe") is not None
    array, error = validate_finite_array(measured, label="values")
    assert error is None and np.array_equal(array, measured)
    assert "values[1]" in validate_finite_array([measured[0], np.nan], label="values")[1]
    assert "booleans" in validate_finite_array([measured[0], True], label="values")[1]
    assert "complex" in validate_finite_array([measured[0], complex(measured[1], measured[2])], label="values")[1]
    assert "text values" in validate_finite_array([measured[0], str(measured[1])], label="values")[1]
    assert "text" in validate_finite_array(str(measured[0]), label="values")[1]
    assert "mapping" in validate_finite_array({measured[0]: measured[1]}, label="values")[1]
    assert "booleans" in validate_finite_array(True, label="values")[1]

    warnings = []
    payload = json_safe({"finite": np.float64(measured[0]), "scalar_array": np.asarray(float(measured[1])),
                         "bad": [np.inf, np.nan], "complex": complex(measured[1], measured[2]),
                         "bad_decimal": Decimal("Infinity")}, warnings)
    assert payload == {"finite": float(measured[0]), "scalar_array": float(measured[1]),
                       "bad": [None, None], "complex": None, "bad_decimal": None}
    assert warnings
    json.dumps(payload, allow_nan=False)


def test_finite_array_caps_generators_before_unbounded_materialization():
    measured = reference_events().pi[:100].tolist()
    consumed = []

    def oversized_values():
        for value in measured:
            consumed.append(value)
            yield value

    array, error = validate_finite_array(oversized_values(), label="values", max_size=2)
    assert array is None
    assert error == "values contains at least 3 values; the cap is 2"
    assert consumed == measured[:3]
    valid, valid_error = validate_finite_array((value for value in measured[:2]), label="values", max_size=2)
    assert valid_error is None
    np.testing.assert_array_equal(valid, measured[:2])


def test_finite_array_uses_sized_preflight_before_iteration():
    values = deque(reference_events().pi[:4].tolist())
    iterations = []

    def observe(frame, event, result):
        if event == "c_call" and result is iter and frame.f_code is validate_finite_array.__code__:
            iterations.append(True)

    with _profile(observe):
        array, error = validate_finite_array(values, label="values", max_size=3)
    assert array is None
    assert error == "values contains 4 values; the cap is 3"
    assert not iterations


def test_json_sanitizing_aggregates_large_nonfinite_array_warnings():
    _, measured, _, _ = checked_nicer()
    damaged = measured[:10_000].astype(float)
    damaged[:] = np.nan  # deliberately invalidate actual channel data
    warnings = []
    payload = json_safe(damaged, warnings, "large_array")
    assert payload == [None] * 10_000
    assert warnings == ["large_array contains 10,000 non-finite values represented as null; first at large_array[0]"]
    json.dumps(payload, allow_nan=False)
