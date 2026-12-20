"""Contract tests for format-independent secure publication."""

from __future__ import annotations

import os
import time

import pytest

from tests.mission_session import grant_session as grant_session

import services.secure_publication as publication_module
from services.secure_publication import open_secure_publication
from services.utility_helpers import (
    FILE_GRANT_SECRET_ENV,
    SECURE_DIR_FD_OPERATIONS_SUPPORTED,
    issue_file_grant,
)

requires_posix_publication = pytest.mark.skipif(
    os.name != "posix" or not SECURE_DIR_FD_OPERATIONS_SUPPORTED,
    reason="POSIX descriptor-relative publication primitives are required",
)


def _write_grant(path) -> str:
    return issue_file_grant(str(path), access="write").grant


@requires_posix_publication
def test_posix_publication_contract_writes_reopens_and_publishes(tmp_path, grant_session):
    grant_session.submit(_posix_contract, tmp_path).result(timeout=60)


def _measured_artifact():
    from tests.mission_rxte import OBSERVATION, checked_observation

    checked_observation()
    return OBSERVATION.read_bytes()


def _posix_contract(tmp_path):
    import sys

    destination = tmp_path / "artifact.evt.gz"
    measured = _measured_artifact()
    flushed = []

    def observe(frame, event, arg):
        if event == "c_call" and arg is os.fsync:
            if frame.f_code.co_filename == publication_module.__file__:
                flushed.append(frame.f_locals["descriptor"])

    with open_secure_publication(str(destination), _write_grant(destination)) as publication:
        assert publication.path == destination.resolve()
        assert publication.filename == destination.name
        publication.revalidate("destination changed")
        publication.assert_destination_available()
        publication.reserve_staging(".evt.gz")
        expected_descriptor = publication._writer_descriptor
        previous = sys.getprofile()
        try:
            sys.setprofile(observe)
            with publication.open_writer("wb", encoding=None) as stream:
                stream.write(measured)
                with pytest.raises(RuntimeError, match="writer is already active"):
                    with publication.open_writer("wb", encoding=None):
                        pass
        finally:
            sys.setprofile(previous)
        assert flushed == [expected_descriptor]
        with publication.open_reader("rb", encoding=None) as stream:
            assert stream.read() == measured
            with pytest.raises(RuntimeError, match="reader is already active"):
                with publication.open_reader("rb", encoding=None):
                    pass
        assert publication.verified_size() == len(measured)
        assert publication.publish() == []

    assert destination.read_bytes() == measured
    assert list(tmp_path.glob(".stingray-export-*")) == []


@requires_posix_publication
def test_posix_publication_writer_supports_seekable_read_write_stream(tmp_path, grant_session):
    grant_session.submit(_seekable_writer, tmp_path).result(timeout=60)


def _seekable_writer(tmp_path):
    import h5py
    import numpy as np
    from tests.mission_rxte import reference_events

    measured = reference_events()
    destination = tmp_path / "artifact.hdf5"
    with open_secure_publication(str(destination), _write_grant(destination)) as publication:
        publication.reserve_staging(".hdf5")
        with publication.open_writer("w+b", encoding=None) as stream:
            assert stream.seekable() and stream.readable() and stream.writable()
            with h5py.File(stream, "w") as archive:
                archive.create_dataset("time", data=measured.time)
                archive.create_dataset("pi", data=measured.pi)
                archive.create_dataset("gti", data=measured.gti)
            stream.seek(0)
            assert stream.read(8) == b"\x89HDF\r\n\x1a\n"
        with publication.open_reader("rb", encoding=None) as stream:
            with h5py.File(stream, "r") as archive:
                np.testing.assert_array_equal(archive["time"], measured.time)
                np.testing.assert_array_equal(archive["pi"], measured.pi)
                np.testing.assert_array_equal(archive["gti"], measured.gti)
        publication.verified_size()
        publication.publish()
    with h5py.File(destination, "r") as archive:
        np.testing.assert_array_equal(archive["time"], measured.time)
        np.testing.assert_array_equal(archive["pi"], measured.pi)
        np.testing.assert_array_equal(archive["gti"], measured.gti)


def _grant_expiring_at(path, expiry):
    from secrets import token_hex
    from tests.file_grants import sign_grant

    # Fresh disposable session credential; never read the inherited credential.
    credential = token_hex(32)
    os.environ[FILE_GRANT_SECRET_ENV] = credential
    issued = issue_file_grant(str(path), access="write", secret=credential)
    assert str(issued.path) == str(path.resolve())
    return sign_grant(credential, path, "write", expires=expiry)


@requires_posix_publication
def test_posix_publication_uses_fixed_grant_admission_time(tmp_path, grant_session):
    grant_session.submit(_fixed_admission_time, tmp_path).result(timeout=60)


def _fixed_admission_time(tmp_path):
    destination = tmp_path / "long-running.evt.gz"
    measured = _measured_artifact()
    expiry = int(time.time()) + 5
    grant = _grant_expiring_at(destination, expiry)
    with open_secure_publication(str(destination), grant) as publication:
        publication.reserve_staging(".evt.gz")
        with publication.open_writer("wb", encoding=None) as stream:
            stream.write(measured)
        time.sleep(max(0, expiry + 1 - time.time()))
        assert int(time.time()) > expiry
        with pytest.raises(PermissionError, match="expired"):
            with open_secure_publication(str(destination), grant):
                pass
        with publication.open_reader("rb", encoding=None) as stream:
            assert stream.read() == measured
        publication.verified_size()
        publication.publish()
    assert destination.read_bytes() == measured


@requires_posix_publication
def test_posix_publication_rejects_grant_expired_before_admission(tmp_path, grant_session):
    grant_session.submit(_expired_before_admission, tmp_path).result(timeout=60)


def _expired_before_admission(tmp_path):
    destination = tmp_path / "expired.evt.gz"
    expired_grant = _grant_expiring_at(destination, int(time.time()) - 1)
    with pytest.raises(PermissionError, match="expired"):
        with open_secure_publication(str(destination), expired_grant):
            pytest.fail("An expired grant must not be admitted")
    assert not destination.exists()
    assert list(tmp_path.glob(".stingray-export-*")) == []


@requires_posix_publication
def test_posix_publication_refuses_a_late_existing_target(tmp_path, grant_session):
    grant_session.submit(_late_target, tmp_path).result()


def _late_target(tmp_path):
    from tests.mission_astrosat import OBSERVATION as crab, checked_rows
    from tests.mission_rxte import OBSERVATION as m82, checked_observation

    checked_rows()
    checked_observation()
    destination = tmp_path / "events.fits"
    with pytest.raises(FileExistsError, match="already exists"):
        with open_secure_publication(
            str(destination),
            _write_grant(destination),
        ) as publication:
            publication.assert_destination_available()
            publication.reserve_staging(".fits")
            with publication.open_writer("wb", encoding=None) as stream:
                stream.write(crab.read_bytes())
            with publication.open_reader("rb", encoding=None) as stream:
                assert stream.read() == crab.read_bytes()
            assert publication.verified_size() == crab.stat().st_size
            with destination.open("xb") as file:
                file.write(m82.read_bytes())
            publication.publish()

    assert destination.read_bytes() == m82.read_bytes()
    assert list(tmp_path.glob(".stingray-export-*")) == []


@requires_posix_publication
def test_posix_publication_cleans_owned_staging_after_writer_failure(tmp_path, grant_session):
    grant_session.submit(_writer_failure, tmp_path).result(timeout=60)


def _writer_failure(tmp_path):
    import resource
    import signal

    destination = tmp_path / "artifact.evt.gz"
    measured = _measured_artifact()
    original_size = resource.getrlimit(resource.RLIMIT_FSIZE)
    original_signal = signal.signal(signal.SIGXFSZ, signal.SIG_IGN)
    try:
        resource.setrlimit(resource.RLIMIT_FSIZE, (128, original_size[1]))
        with pytest.raises(OSError, match="File too large"):
            with open_secure_publication(str(destination), _write_grant(destination)) as publication:
                publication.assert_destination_available()
                publication.reserve_staging(".evt.gz")
                with publication.open_writer("wb", encoding=None) as stream:
                    remaining = measured
                    while remaining:
                        written = stream.write(remaining)
                        remaining = remaining[written:]
    finally:
        resource.setrlimit(resource.RLIMIT_FSIZE, original_size)
        signal.signal(signal.SIGXFSZ, original_signal)
    assert not destination.exists()
    assert not list(tmp_path.glob(".stingray-export-*"))


@requires_posix_publication
def test_posix_publication_enforces_verified_lifecycle(tmp_path, grant_session):
    grant_session.submit(_verified_lifecycle, tmp_path).result(timeout=60)


def _verified_lifecycle(tmp_path):
    destination = tmp_path / "artifact.evt.gz"
    measured = _measured_artifact()
    with open_secure_publication(str(destination), _write_grant(destination)) as publication:
        with pytest.raises(RuntimeError, match="has not completed verification"):
            publication.publish()
        publication.reserve_staging(".evt.gz")
        with pytest.raises(RuntimeError, match="has not completed"):
            with publication.open_reader("rb", encoding=None):
                pass
        with pytest.raises(RuntimeError, match="has not completed verification"):
            publication.publish()
        with publication.open_writer("wb", encoding=None) as stream:
            stream.write(measured)
        with publication.open_reader("rb", encoding=None) as stream:
            assert stream.read() == measured
        with pytest.raises(RuntimeError, match="reader already completed"):
            with publication.open_reader("rb", encoding=None):
                pass
        publication.verified_size()
        publication.publish()
        with pytest.raises(RuntimeError, match="already published"):
            publication.publish()
    assert destination.read_bytes() == measured


@requires_posix_publication
def test_posix_writer_stream_construction_closes_descriptor_once(tmp_path, grant_session):
    grant_session.submit(_stream_construction_failure, tmp_path).result(timeout=60)


def _stream_construction_failure(tmp_path):
    import errno
    import sys

    # A real directory descriptor cannot become a FileIO data stream. Exercise
    # the actual helper used by secure publication without substituting FileIO.
    directory_descriptor = os.open(tmp_path, os.O_RDONLY | os.O_DIRECTORY)
    closed = []

    def observe(frame, event, arg):
        if event == "c_call" and arg is os.close and frame.f_locals.get("descriptor") == directory_descriptor:
            closed.append(directory_descriptor)

    previous = sys.getprofile()
    try:
        sys.setprofile(observe)
        with pytest.raises(IsADirectoryError):
            with publication_module._descriptor_stream(directory_descriptor, "rb", encoding=None):
                pass
    finally:
        sys.setprofile(previous)
    assert closed == [directory_descriptor]
    with pytest.raises(OSError) as exc:
        os.fstat(directory_descriptor)
    assert exc.value.errno == errno.EBADF

    # Also exercise a genuine construction failure after FileIO creation on
    # the actual publication writer: an unsupported text codec.
    destination = tmp_path / "artifact.evt"
    with open_secure_publication(str(destination), _write_grant(destination)) as publication:
        publication.reserve_staging(".evt")
        descriptor = publication._writer_descriptor
        with pytest.raises(LookupError):
            with publication.open_writer("w", encoding="unrecognized-observatory-codec"):
                pass
        with pytest.raises(OSError) as exc:
            os.fstat(descriptor)
        assert exc.value.errno == errno.EBADF
    assert not destination.exists()
    assert not list(tmp_path.glob(".stingray-export-*"))


@requires_posix_publication
def test_posix_invalid_stream_modes_close_transferred_descriptors(tmp_path, grant_session):
    grant_session.submit(_invalid_stream_modes, tmp_path).result(timeout=60)


def _invalid_stream_modes(tmp_path):
    import errno
    import sys

    measured = _measured_artifact()
    closed = []
    transferred = []

    def observe(frame, event, arg):
        if frame.f_code is publication_module._descriptor_stream.__wrapped__.__code__:
            if event == "call" and frame.f_locals["mode"] == "invalid":
                transferred.append(frame.f_locals["descriptor"])
            if event == "c_call" and arg is os.close:
                closed.append(frame.f_locals["descriptor"])

    previous = sys.getprofile()
    writer_destination = tmp_path / "invalid-writer.evt.gz"
    with open_secure_publication(str(writer_destination), _write_grant(writer_destination)) as publication:
        publication.reserve_staging(".evt.gz")
        writer_descriptor = publication._writer_descriptor
        try:
            sys.setprofile(observe)
            with pytest.raises(ValueError, match="Unsupported secure publication stream"):
                with publication.open_writer("invalid", encoding=None):
                    pass
        finally:
            sys.setprofile(previous)
        assert transferred == closed == [writer_descriptor]
        with pytest.raises(OSError) as exc:
            os.fstat(writer_descriptor)
        assert exc.value.errno == errno.EBADF

    reader_destination = tmp_path / "invalid-reader.evt.gz"
    with open_secure_publication(str(reader_destination), _write_grant(reader_destination)) as publication:
        publication.reserve_staging(".evt.gz")
        with publication.open_writer("wb", encoding=None) as stream:
            stream.write(measured)
        closed.clear()
        transferred.clear()
        try:
            sys.setprofile(observe)
            with pytest.raises(ValueError, match="Unsupported secure publication stream"):
                with publication.open_reader("invalid", encoding=None):
                    pass
        finally:
            sys.setprofile(previous)
        assert len(transferred) == 1 and closed == transferred
        with pytest.raises(OSError) as exc:
            os.fstat(transferred[0])
        assert exc.value.errno == errno.EBADF

    assert not writer_destination.exists() and not reader_destination.exists()
    assert not list(tmp_path.glob(".stingray-export-*"))


@pytest.mark.skipif(os.name in {"posix", "nt"}, reason="Requires an actual unsupported OS")
def test_secure_publication_fails_closed_without_a_platform_adapter(tmp_path):
    destination = tmp_path / "artifact.evt.gz"
    with pytest.raises(NotImplementedError, match="not supported"):
        with open_secure_publication(str(destination), "unused"):
            pytest.fail("An unsupported platform must not yield a publication")


def _interrupt_project_save(destination, checkpoint):
    """Stop a real writer without unwinding its context managers."""
    import sys

    from tests.mission_rxte import load_observation
    from tests.mission_session import _start_session
    from services.project_service import ProjectService
    from services.state_manager import StateManager

    _start_session()
    state = StateManager()
    load_observation(state, "photons")
    grant = _write_grant(destination)

    def interrupt(frame, event, function):
        if (
            frame.f_code is publication_module.PosixSecurePublication.publish.__code__
            and function is os.link
            and event == checkpoint
        ):
            os._exit(73)

    sys.setprofile(interrupt)
    try:
        ProjectService(state_manager=state).save(str(destination), grant, {})
    finally:
        sys.setprofile(None)
    raise AssertionError("Atomic publication checkpoint was never reached")


@requires_posix_publication
@pytest.mark.parametrize("checkpoint", ["c_call", "c_return"], ids=["before", "after"])
def test_project_abrupt_exit_at_atomic_link(tmp_path, checkpoint, grant_session):
    grant_session.submit(_abrupt_exit, tmp_path, checkpoint).result()


def _abrupt_exit(tmp_path, checkpoint):
    from tests.mission_rxte import load_observation, reference_events
    import multiprocessing

    import numpy as np
    from services.project_service import ProjectService
    from services.state_manager import StateManager

    destination = tmp_path / "session.srproj"
    child = multiprocessing.get_context("spawn").Process(
        target=_interrupt_project_save, args=(destination, checkpoint)
    )
    child.start()
    try:
        child.join(timeout=60)
        assert child.exitcode == 73
    finally:
        if child.is_alive():
            child.kill()
            child.join()
        child.close()

    staging, = tmp_path.glob(".stingray-export-*")
    assert staging.stat().st_mode & 0o077 == 0
    state = StateManager()
    service = ProjectService(state_manager=state)
    if checkpoint == "c_call":
        assert not destination.exists()
        # A retry must use its own private staging area.
        load_observation(state, "photons")
        assert service.save(str(destination), _write_grant(destination), {})["success"]
        assert staging.is_dir()
    else:
        grant = issue_file_grant(str(destination), access="read").grant
        assert service.reopen(str(destination), grant)["success"]
        np.testing.assert_array_equal(
            state.get_event_data("photons").time, reference_events().time
        )
        original = destination.read_bytes()
        assert not service.save(str(destination), _write_grant(destination), {})["success"]
        assert destination.read_bytes() == original


@requires_posix_publication
def test_project_save_reports_incomplete_cleanup_without_deleting_other_files(
    tmp_path, grant_session
):
    grant_session.submit(_incomplete_cleanup, tmp_path).result()


def _incomplete_cleanup(tmp_path):
    from tests.mission_rxte import OBSERVATION, load_observation
    import sys

    from services.project_service import ProjectService
    from services.state_manager import StateManager

    destination = tmp_path / "session.srproj"
    state = StateManager()
    load_observation(state)
    service = ProjectService(state_manager=state)

    def add_other_file(frame, event, function):
        if (
            frame.f_code is publication_module.PosixSecurePublication.publish.__code__
            and event == "c_return"
            and function is os.link
        ):
            staging, = tmp_path.glob(".stingray-export-*")
            with (staging / "unrelated").open("xb") as file:
                file.write(OBSERVATION.read_bytes())

    previous = sys.getprofile()
    sys.setprofile(add_other_file)
    try:
        receipt = service.save(str(destination), _write_grant(destination), {})
    finally:
        sys.setprofile(previous)
    staging, = tmp_path.glob(".stingray-export-*")
    assert (staging / "unrelated").read_bytes() == OBSERVATION.read_bytes()
    assert receipt["success"] and destination.stat().st_size == receipt["data"]["bytes"]
    assert "private staging" in receipt["message"]
    assert receipt["data"]["warnings"][0] in receipt["message"]


def test_dashboard_config_roundtrip_no_overwrite_and_invalid_input(tmp_path, grant_session):
    grant_session.submit(_dashboard_config_roundtrip, tmp_path).result()


def _dashboard_config_roundtrip(tmp_path):
    from models.dashboard import DashboardConfig
    from services.dashboard_files import read_config, write_dashboard
    from tests.test_dashboard import CONFIG

    path = tmp_path / "layout.json"
    config = DashboardConfig.model_validate(CONFIG)

    def read():
        return read_config(str(path), issue_file_grant(str(path), access="read").grant)

    size, warnings = write_dashboard(str(path), _write_grant(path), config)
    assert size == path.stat().st_size and not warnings
    assert read() == config
    original = path.read_bytes()
    with pytest.raises(FileExistsError):
        write_dashboard(str(path), _write_grant(path), config)
    assert path.read_bytes() == original
    assert not list(tmp_path.glob(".stingray-export-*"))
    with pytest.raises(PermissionError):
        read_config(str(path), _write_grant(path))
    for raw, error in [
        (b'{"version":1,"version":2}', "Duplicate"),
        (b'{"version":2}', "Invalid dashboard"),
        (b" " * 65537, "64 KiB"),
    ]:
        path.write_bytes(raw)
        with pytest.raises(ValueError, match=error):
            read()


def test_dashboard_report_verified_export_and_project_roundtrip(tmp_path, grant_session):
    grant_session.submit(_dashboard_report_roundtrip, tmp_path).result()


def _dashboard_report_roundtrip(tmp_path):
    import json
    from copy import deepcopy

    from pydantic import ValidationError
    from models.dashboard import DashboardReport, DashboardRun
    from services.dashboard_files import write_dashboard
    from services.dashboard_service import DashboardService
    from services.data_service import DataService
    from services.job_manager import JobManager
    from services.project_service import ProjectService
    from services.state_manager import StateManager
    from tests.mission_rxte import observed_window
    from tests.test_dashboard import CONFIG
    from tests.test_process_jobs import _wait_for_condition

    state = StateManager()
    events = observed_window()
    state.add_event_data("example", events)
    source = {"name": "example", "dataset_id": state.get_event_identity("example")}
    request = {"config": CONFIG, "observations": [source]}
    manager = JobManager(state, DataService(state), max_workers=1)
    try:
        submitted = DashboardService(state).submit(manager, DashboardRun(**request))
        assert submitted["success"], submitted
        job_id = submitted["data"]["job_id"]
        job = manager.get_job(job_id)
        _wait_for_condition(lambda: job.status.value in ("completed", "failed", "cancelled"))
        assert job.status.value == "completed", job.error
        report = manager.get_analysis_output(job_id)["response"]["data"]
        assert report["failures"] == 0
        assert list(report["observations"][0]["panels"]) == CONFIG["panels"]
    finally:
        manager.shutdown()
    destination = tmp_path / "report.json"
    document = DashboardReport.model_validate(report)
    write_dashboard(str(destination), _write_grant(destination), document)
    assert json.loads(destination.read_bytes()) == report
    record = {
        "result": report,
        "resultIdentity": {
            "resultId": report["result_id"],
            "backendSessionId": state.session_id,
            "backendGeneration": 1,
            "completedAt": report["created_at"],
        },
        "resultInputs": request,
    }
    renderer = {"QuickLook dashboard": record}
    archive = tmp_path / "two.srproj"
    saved = ProjectService(state).save(str(archive), _write_grant(archive), renderer)
    assert saved["success"], saved
    opened = ProjectService(StateManager()).reopen(
        str(archive), issue_file_grant(str(archive), access="read").grant
    )
    assert opened["success"], opened
    assert opened["data"]["renderer"] == renderer

    import subprocess
    import sys
    from pathlib import Path
    from services.dashboard_files import write_replay_script
    from services.dashboard_replay import replay

    script = tmp_path / "replay.py"
    write_replay_script(str(script), _write_grant(script), document)
    assert source["dataset_id"] not in script.read_text()
    with pytest.raises(FileExistsError):
        write_replay_script(str(script), _write_grant(script), document)
    with pytest.raises(ValueError, match="does not contain"):
        replay(archive, "0" * 64)
    run = subprocess.run(
        [sys.executable, "-I", "-B", script, Path(__file__).resolve().parents[1], archive],
        cwd=tmp_path, capture_output=True, timeout=60, check=False,
    )
    assert run.returncode == 0, run.stderr
    # Replay output can include platform-encoded diagnostics. The completion
    # receipt is ASCII, so check the captured bytes without decoding streams.
    assert run.stdout is not None, "Replay subprocess stdout was not captured"
    assert b"Reproduced 3 panels" in run.stdout

    damaged = deepcopy(report)
    damaged["observations"][0]["dataset_id"] = "replacement"
    with pytest.raises(ValidationError, match="identity mismatch"):
        DashboardReport.model_validate(damaged)
    damaged = deepcopy(report)
    damaged["observations"][0]["panels"]["power"]["data"]["freq"].pop()
    with pytest.raises(ValidationError, match="Unaligned"):
        DashboardReport.model_validate(damaged)


@requires_posix_publication
def test_curve_pair_export_and_reopen(tmp_path, grant_session):
    grant_session.submit(_curve_pair_export_and_reopen, tmp_path).result()


def _curve_pair_export_and_reopen(tmp_path):
    import numpy as np
    from astropy.table import Table

    from services.curve_pairs import CurvePairRequest, CurvePairService
    from services.io_utility_service import IOUtilityService
    from services.project_service import ProjectService
    from services.state_manager import StateManager
    from tests.test_curve_pairs import install

    state = StateManager()
    args, _, _ = install(state)
    service = CurvePairService(state)
    for operation in ("averaged_cross_spectrum", "time_lags", "coherence"):
        response = service.run(CurvePairRequest(
            **args, operation=operation, segment_size=2, output_name=operation,
        ))
        assert response["success"], response
    project = tmp_path / "pairs.srproj"
    saved = ProjectService(state).save(str(project), _write_grant(project), {})
    assert saved["success"], saved
    target = StateManager()
    opened = ProjectService(target).reopen(
        str(project), issue_file_grant(str(project), access="read").grant
    )
    assert opened["success"], opened
    for operation, column in (
        ("averaged_cross_spectrum", "power_real"),
        ("time_lags", "phase_lags"),
        ("coherence", "coherence"),
    ):
        kind = "spectrum" if operation == "averaged_cross_spectrum" else "analysis_result"
        path = tmp_path / f"{operation}.ecsv"
        io = IOUtilityService(target)
        catalogue = io.list_exportable_objects()["data"]["objects"]
        entry, = [item for item in catalogue if item["name"] == operation]
        result = io.export_object(
            kind, operation, "ecsv", str(path), _write_grant(path),
            expected_result_id=entry["result_id"],
        )
        assert result["success"], result
        table = Table.read(path, format="ascii.ecsv")
        if kind == "spectrum":
            before = state.get_spectrum_data(operation)
            expected = before.power.real
            assert table.meta["result_id"] == before.result_identity["result_id"]
        else:
            before = state.get_analysis_result(operation)
            expected = before[column]
            assert target.get_analysis_result(operation)["provenance"] == before["provenance"]
        np.testing.assert_array_equal(table[column], expected)


@requires_posix_publication
def test_dynamical_diagnostics_reopen_and_export(tmp_path, grant_session):
    grant_session.submit(_dynamical_diagnostics_reopen_and_export, tmp_path).result()


def _dynamical_diagnostics_reopen_and_export(tmp_path):
    import numpy as np
    from astropy.table import Table

    from services.dynamical_diagnostics import DiagnosticRequest, DiagnosticService
    from services.io_utility_service import IOUtilityService
    from services.project_service import ProjectService
    from services.state_manager import StateManager
    from tests.test_dynamical_diagnostics import install

    state = StateManager()
    args, _, _ = install(state)
    service = DiagnosticService(state)
    methods = {
        "rebin": {"frequency_factor": 2, "time_factor": 2},
        "ridge": {"freq_min": 1, "freq_max": 5},
        "shift_add": {"freq_min": 1, "freq_max": 5, "half_width": 2},
        "band_rms": {"freq_min": 1, "freq_max": 5, "noise_density": 0.02},
    }
    for method, params in methods.items():
        response = service.run(DiagnosticRequest(
            **args, **params, method=method, output_name=method
        ))
        assert response["success"], response
    project = tmp_path / "dynamic.srproj"
    saved = ProjectService(state).save(str(project), _write_grant(project), {})
    assert saved["success"], saved
    target = StateManager()
    opened = ProjectService(target).reopen(
        str(project), issue_file_grant(str(project), access="read").grant
    )
    assert opened["success"], opened
    io = IOUtilityService(target)
    catalogue = io.list_exportable_objects()["data"]["objects"]
    for method in methods:
        path = tmp_path / f"{method}.ecsv"
        entry, = [item for item in catalogue if item["name"] == method]
        exported = io.export_object(
            "analysis_result", method, "ecsv", str(path), _write_grant(path),
            expected_result_id=entry["result_id"],
        )
        assert exported["success"], exported
        table = Table.read(path, format="ascii.ecsv")
        original = state.get_analysis_result(method)
        assert target.get_analysis_result(method)["provenance"] == original["provenance"]
        assert original["provenance"]["input_source"]["result_id"] == args["expected_result_id"]
        for key in original["metadata"]["units"]:
            expected = original[key]
            if key == "rms":
                np.testing.assert_array_equal(np.ma.getmaskarray(table[key]), [v is None for v in expected])
            else:
                np.testing.assert_array_equal(table[key], expected)


@requires_posix_publication
def test_curve_transforms_project_and_scientific_exports(tmp_path, grant_session):
    grant_session.submit(_curve_transforms_project_and_scientific_exports, tmp_path).result()


def _curve_transforms_project_and_scientific_exports(tmp_path):
    import numpy as np
    from astropy.table import Table

    from services.io_utility_service import IOUtilityService
    from services.project_service import ProjectService
    from services.state_manager import StateManager
    from tests.test_curve_transforms import apply, install
    from tests.extended_precision import rebuild_column

    state = StateManager()
    args = install(state)
    parts = apply(state, args, "split", "pieces")
    base = state.get_lightcurve_data("base")
    origin = base.gti[0, 0]
    apply(state, args, "trim", "trimmed", start=origin + 0.25, stop=origin + 5.75)
    apply(state, args, "shift", "shifted", offset=4)
    apply(state, args, "epoch", "epoch", mjdref=float(base.mjdref) + 1)
    apply(state, dict(
        name="pieces_01", expected_result_id=parts[0]["result_id"],
        second_name="pieces_02", second_result_id=parts[1]["result_id"],
    ), "join", "combined")
    project = tmp_path / "curves.srproj"
    saved = ProjectService(state).save(str(project), _write_grant(project), {})
    assert saved["success"], saved
    target = StateManager()
    opened = ProjectService(target).reopen(
        str(project), issue_file_grant(str(project), access="read").grant
    )
    assert opened["success"], opened
    io = IOUtilityService(target)
    for name in ("trimmed", "pieces_01", "pieces_02", "combined", "shifted", "epoch"):
        original = state.get_lightcurve_data(name)
        curve = target.get_lightcurve_data(name)
        assert original.result_identity == curve.result_identity
        np.testing.assert_array_equal(curve.gti, original.gti)
        assert curve.mjdref == original.mjdref
        path = tmp_path / f"{name}.ecsv"
        result = io.export_object(
            "lightcurve", name, "ecsv", str(path), _write_grant(path),
            expected_result_id=original.result_identity["result_id"],
        )
        assert result["success"], result
        table = Table.read(path, format="ascii.ecsv")
        assert table.meta["result_identity"] == original.result_identity
        for key in ("time", "counts", "counts_err", "frac_exp", "bg_counts", "bg_ratio"):
            expected = getattr(original, key)
            np.testing.assert_array_equal(getattr(curve, key), expected)
            if f"{key}_residual1" in table.colnames:
                np.testing.assert_array_equal(table[key], np.asarray(expected, dtype=np.float64))
            np.testing.assert_array_equal(rebuild_column(table, key), expected)


@requires_posix_publication
def test_curve_segment_export_masks_after_reopen(tmp_path, grant_session):
    grant_session.submit(_curve_segment_export, tmp_path).result(timeout=60)


def _curve_segment_export(tmp_path):
    import numpy as np
    from astropy.table import Table

    from services.curve_segments import SegmentRequest, SegmentService
    from services.io_utility_service import IOUtilityService
    from services.project_service import ProjectService
    from services.state_manager import StateManager
    from tests.test_curve_segments import install

    state = StateManager()
    args = install(state)
    result = SegmentService(state).run(SegmentRequest(**args, output_name="rates"))
    assert result["success"], result
    project = tmp_path / "variability.srproj"
    saved = ProjectService(state).save(str(project), _write_grant(project), {})
    assert saved["success"], saved
    target = StateManager()
    opened = ProjectService(target).reopen(
        str(project), issue_file_grant(str(project), access="read").grant
    )
    assert opened["success"], opened
    path = tmp_path / "rates.ecsv"
    exported = IOUtilityService(target).export_object(
        "analysis_result", "rates", "ecsv", str(path), _write_grant(path),
        expected_result_id=result["stored_result"]["result_id"],
    )
    assert exported["success"], exported
    original = state.get_analysis_result("rates")
    assert target.get_analysis_result("rates")["provenance"] == original["provenance"]
    assert original["provenance"]["input_source"]["result_id"] == args["expected_result_id"]
    table = Table.read(path, format="ascii.ecsv")
    for key in original["metadata"]["units"]:
        values = original[key]
        mask = np.array([v is None for v in values])
        np.testing.assert_array_equal(np.ma.getmaskarray(table[key]), mask)
        np.testing.assert_array_equal(table[key][~mask], [v for v in values if v is not None])


@requires_posix_publication
def test_gti_mask_history_and_export_after_reopen(tmp_path, grant_session):
    grant_session.submit(_gti_mask_export, tmp_path).result(timeout=60)


def _gti_mask_export(tmp_path):
    import numpy as np
    from astropy.table import Table

    from services.gti_service import GTIService
    from services.io_utility_service import IOUtilityService
    from services.project_service import ProjectService
    from services.state_manager import StateManager
    from tests.mission_rxte import observed_window

    state = StateManager()
    source = observed_window(intervals=((0, 4), (6, 10)))
    state.add_event_data("source", source)
    result = GTIService(state).save_masked("source", [[2, 8]], "filtered")
    assert result["success"], result
    project = tmp_path / "masked.srproj"
    saved = ProjectService(state).save(str(project), _write_grant(project), {})
    assert saved["success"], saved
    target = StateManager()
    opened = ProjectService(target).reopen(
        str(project), issue_file_grant(str(project), access="read").grant
    )
    assert opened["success"], opened
    filtered = target.get_event_data("filtered")
    assert filtered.event_lineage == state.get_event_data("filtered").event_lineage
    assert filtered.event_lineage["parents"][0]["dataset_id"] == target.get_event_identity("source")
    np.testing.assert_array_equal(filtered.gti, [[2, 4], [6, 8]])
    path = tmp_path / "filtered.ecsv"
    exported = IOUtilityService(target).export_object(
        "event_list", "filtered", "ecsv", str(path), _write_grant(path),
        expected_result_id=result["data"]["destination_dataset_id"],
    )
    assert exported["success"], exported
    table = Table.read(path, format="ascii.ecsv")
    selected = ((source.time >= 2) & (source.time < 4)) | ((source.time >= 6) & (source.time < 8))
    for key in ("time", "pi", "energy"):
        np.testing.assert_array_equal(table[key], getattr(source, key)[selected])


@requires_posix_publication
def test_gti_csv_condition_project_roundtrip_and_grants(tmp_path, grant_session):
    grant_session.submit(_gti_csv_roundtrip, tmp_path).result(timeout=60)


def _gti_csv_roundtrip(tmp_path):
    import csv
    from hashlib import sha256

    from services.gti_files import ExportTable, ImportTable, export_table, import_table
    from services.gti_tables import Condition, condition_intervals
    from services.project_service import ProjectService
    from services.state_manager import StateManager
    import numpy as np
    from stingray import Lightcurve
    from tests.mission_rxte import observed_window
    from tests.test_gti_tables import rows

    state = StateManager()
    dt = 1 / 16
    events = observed_window(intervals=((0, 4), (6, 10)))
    edges = np.arange(161) * dt
    counts = np.histogram(events.time, bins=edges)[0]
    curve = Lightcurve(edges[:-1] + dt / 2, counts, dt=dt, gti=events.gti,
                       mjdref=events.mjdref, skip_checks=True)
    curve.timesys, curve.timeref = events.timesys, events.timeref
    state.add_lightcurve_data("windows", curve)
    request = Condition(name="windows", expected_result_id=state.get_lightcurve_identity("windows"),
                        quantity="rate", minimum=16, maximum=48)
    expected = []
    for i, count in enumerate(counts):
        start, stop = edges[i:i+2]
        if count < 1 or count >= 3 or not any(lo <= start < stop <= hi for lo, hi in events.gti):
            continue
        if expected and expected[-1][1] == start:
            expected[-1][1] = stop
        else:
            expected.append([start, stop])
    assert len(expected) > 1
    data = condition_intervals(state, request)
    project = tmp_path / "windows.srproj"
    saved = ProjectService(state).save(str(project), _write_grant(project), {})
    assert saved["success"], saved
    restored = StateManager()
    opened = ProjectService(restored).reopen(
        str(project), issue_file_grant(str(project), access="read").grant
    )
    assert opened["success"], opened
    reopened = condition_intervals(restored, request)
    assert rows(data) == rows(reopened)
    assert data["metadata"] == reopened["metadata"]
    path = tmp_path / "windows.csv"
    target = ExportTable(path=str(path), grant=_write_grant(path),
                         gtis=rows(reopened), metadata=reopened["metadata"])
    receipt = export_table(target)
    raw = path.read_bytes()
    assert receipt["verified"] and sha256(raw).hexdigest() == receipt["sha256"]
    assert str(tmp_path).encode() not in raw
    records = csv.DictReader(raw.decode("ascii").splitlines()[1:])
    assert [[float(r["START"]), float(r["STOP"])] for r in records] == expected
    with pytest.raises((OSError, ValueError)):
        export_table(target)
    assert path.read_bytes() == raw
    source = ImportTable(path=str(path), grant=issue_file_grant(str(path), access="read").grant)
    imported = import_table(source)
    assert imported["metadata"] == data["metadata"]
    assert rows(imported) == rows(data)
    assert imported["provenance"]["input_source"]["sha256"] == receipt["sha256"]
    other = tmp_path / "other.csv"
    other.write_bytes(raw)
    with pytest.raises((OSError, ValueError)):
        import_table(source.model_copy(update={"path": str(other)}))
    with pytest.raises((OSError, ValueError)):
        export_table(target.model_copy(update={"path": str(tmp_path / "different.csv")}))
    assert not (tmp_path / "different.csv").exists()


@requires_posix_publication
def test_split_event_project_and_columns(tmp_path, grant_session):
    grant_session.submit(_split_event_project, tmp_path).result(timeout=60)


def _split_event_project(tmp_path):
    import numpy as np
    from astropy.table import Table

    from services.event_splits import EventSplitRequest, EventSplitService
    from services.io_utility_service import IOUtilityService
    from services.project_service import ProjectService
    from services.state_manager import StateManager
    from tests.test_event_splits import STEP, install

    state = StateManager()
    args = install(state)
    for method in ("detector", "gti", "time"):
        request = EventSplitRequest(
            **{**args, "prefix": method}, method=method, duration=2 * STEP if method == "time" else None
        )
        result = EventSplitService(state).run(request)
        assert result["success"], result
    project = tmp_path / "partitions.srproj"
    saved = ProjectService(state).save(str(project), _write_grant(project), {})
    assert saved["success"], saved
    restored = StateManager()
    opened = ProjectService(restored).reopen(
        str(project), issue_file_grant(str(project), access="read").grant
    )
    assert opened["success"], opened
    assert state.event_catalog()[1] == restored.event_catalog()[1]
    for name in restored.list_event_names():
        if name in {"source", "excerpt"}:
            continue
        events = restored.get_event_data(name)
        original = state.get_event_data(name)
        assert events.event_lineage == original.event_lineage
        np.testing.assert_array_equal(events.gti, original.gti)
        for key in ("time", "pi", "energy", "detector_id", "anode"):
            np.testing.assert_array_equal(getattr(events, key), getattr(original, key))
        if not len(events.time):
            continue
        path = tmp_path / (name + ".ecsv")
        exported = IOUtilityService(restored).export_object(
            "event_list", name, "ecsv", str(path), _write_grant(path),
            expected_result_id=restored.get_event_identity(name),
        )
        assert exported["success"], exported
        table = Table.read(path, format="ascii.ecsv")
        for key in ("time", "pi", "energy", "detector_id", "anode"):
            np.testing.assert_array_equal(table[key], getattr(original, key))
        assert table.meta["event_lineage"] == original.event_lineage


@requires_posix_publication
def test_exposure_correction_project_and_ecsv(tmp_path, grant_session):
    grant_session.submit(_exposure_correction_project_and_ecsv, tmp_path).result()


def _exposure_correction_project_and_ecsv(tmp_path):
    import numpy as np
    from astropy.table import Table

    from services.io_utility_service import IOUtilityService
    from services.project_service import ProjectService
    from services.state_manager import StateManager
    from tests.test_curve_transforms import apply, install

    state = StateManager()
    args = install(state)
    product, = apply(state, args, "exposure", "scaled", min_exposure=.75)
    project = tmp_path / "corrected.srproj"
    saved = ProjectService(state).save(str(project), _write_grant(project), {})
    assert saved["success"], saved
    restored = StateManager()
    opened = ProjectService(restored).reopen(
        str(project), issue_file_grant(str(project), access="read").grant
    )
    assert opened["success"], opened
    curve = restored.get_lightcurve_data("scaled")
    assert curve.result_identity == state.get_lightcurve_data("scaled").result_identity
    base = state.get_lightcurve_data("base")
    np.testing.assert_array_equal(curve.gti, base.gti[0, 0] + np.array([[1, 2.5], [4, 6]]))
    path = tmp_path / "scaled.ecsv"
    exported = IOUtilityService(restored).export_object(
        "lightcurve", "scaled", "ecsv", str(path), _write_grant(path),
        expected_result_id=product["result_id"],
    )
    assert exported["success"], exported
    table = Table.read(path, format="ascii.ecsv")
    pick = np.array([2, 3, 4, 8, 9, 10, 11])
    fractions = base.frac_exp[pick]
    np.testing.assert_allclose(table["counts"], base.counts[pick] / fractions)
    np.testing.assert_allclose(table["counts_err"], np.sqrt(base.counts[pick]) / fractions)
    np.testing.assert_allclose(table["input_frac_exp"], fractions)


@requires_posix_publication
def test_curve_background_project_and_ecsv(tmp_path, grant_session):
    grant_session.submit(_curve_background_project_and_ecsv, tmp_path).result()


def _curve_background_project_and_ecsv(tmp_path):
    import numpy as np
    from astropy.table import Table

    from services.io_utility_service import IOUtilityService
    from services.project_service import ProjectService
    from services.state_manager import StateManager
    from tests.test_curve_corrections import background_pair
    from tests.test_curve_transforms import apply

    state = StateManager()
    args = background_pair(state)
    product, = apply(state, args, "subtract_background", "net")
    from services.lightcurve_service import LightcurveService

    rebinned = LightcurveService(state).rebin_lightcurve("net", 2, "coarse")
    assert rebinned["success"], rebinned
    project = tmp_path / "subtracted.srproj"
    saved = ProjectService(state).save(str(project), _write_grant(project), {})
    assert saved["success"], saved
    restored = StateManager()
    opened = ProjectService(restored).reopen(
        str(project), issue_file_grant(str(project), access="read").grant
    )
    assert opened["success"], opened
    curve = restored.get_lightcurve_data("net")
    assert curve.result_identity == state.get_lightcurve_data("net").result_identity
    path = tmp_path / "net.ecsv"
    exported = IOUtilityService(restored).export_object(
        "lightcurve", "net", "ecsv", str(path), _write_grant(path),
        expected_result_id=product["result_id"],
    )
    assert exported["success"], exported
    table = Table.read(path, format="ascii.ecsv")
    source = state.get_lightcurve_data("source").counts
    control = state.get_lightcurve_data("sky").counts
    variance = source + control / 16
    np.testing.assert_array_equal(table["counts"], source - control / 4)
    np.testing.assert_allclose(table["counts_err"], np.sqrt(variance))
    np.testing.assert_array_equal(table["background_estimate"], control / 4)
    np.testing.assert_allclose(table["background_error"], np.sqrt(control) / 4)
    path = tmp_path / "coarse.ecsv"
    exported = IOUtilityService(restored).export_object(
        "lightcurve", "coarse", "ecsv", str(path), _write_grant(path),
        expected_result_id=rebinned["data"]["result_id"],
    )
    assert exported["success"], exported
    table = Table.read(path, format="ascii.ecsv")
    summed = control.reshape(-1, 2).sum(axis=1)
    np.testing.assert_array_equal(table["background_estimate"], summed / 4)
    np.testing.assert_allclose(table["background_error"], np.sqrt(summed) / 4)
    np.testing.assert_allclose(table["counts_err"], np.sqrt(variance.reshape(-1, 2).sum(axis=1)))


@requires_posix_publication
def test_curve_baseline_project_and_ecsv(tmp_path, grant_session):
    grant_session.submit(_curve_baseline_project_and_ecsv, tmp_path).result()


def _curve_baseline_project_and_ecsv(tmp_path):
    import numpy as np
    from astropy.table import Table

    from services.io_utility_service import IOUtilityService
    from services.project_service import ProjectService
    from services.state_manager import StateManager
    from tests.test_curve_corrections import baseline_source, dense_baseline
    from tests.test_curve_transforms import apply

    state = StateManager()
    args = baseline_source(state)
    product, = apply(state, args, "baseline", "residual")
    project = tmp_path / "baseline.srproj"
    saved = ProjectService(state).save(str(project), _write_grant(project), {})
    assert saved["success"], saved
    restored = StateManager()
    opened = ProjectService(restored).reopen(
        str(project), issue_file_grant(str(project), access="read").grant
    )
    assert opened["success"], opened
    curve = restored.get_lightcurve_data("residual")
    assert curve.result_identity == state.get_lightcurve_data("residual").result_identity
    path = tmp_path / "baseline.ecsv"
    exported = IOUtilityService(restored).export_object(
        "lightcurve", "residual", "ecsv", str(path), _write_grant(path),
        expected_result_id=product["result_id"],
    )
    assert exported["success"], exported
    table = Table.read(path, format="ascii.ecsv")
    counts = state.get_lightcurve_data("signal").counts
    expected = np.r_[dense_baseline(counts[:7]), dense_baseline(counts[9:])]
    np.testing.assert_allclose(table["baseline_counts"], expected, atol=1e-9)
    np.testing.assert_allclose(table["counts"], np.r_[counts[:7], counts[9:]] - expected, atol=1e-9)
    assert str(table["baseline_counts"].unit) == "ct"


@requires_posix_publication
def test_response_import_preserves_channel_mapping_through_export(tmp_path, grant_session):
    grant_session.submit(_response_import_export, tmp_path).result(timeout=60)


def _response_import_export(tmp_path):
    import hashlib
    import numpy as np
    from services.data_service import DataService
    from services.state_manager import StateManager
    from astropy.io import fits
    from astropy.table import Table
    from services.io_utility_service import IOUtilityService
    from services.project_service import ProjectService
    from tests.mission_nustar import observation_path, reference_events as nustar_events
    from tests.mission_session import grant
    from tests.test_io_utility_service import actual_response, measured_response_copy

    original_path = observation_path("A")
    measured = nustar_events("A")
    events = tmp_path / "input.evt"
    with fits.open(original_path, memmap=False) as hdus:
        table = hdus["EVENTS"]
        selected = table.data["DET_ID"] == 3
        assert selected.sum() == 7282
        measured_pi = table.data["PI"][selected].copy()
        np.testing.assert_array_equal(measured_pi, measured.pi[selected])
        table.data = table.data[selected].copy()
        hdus.writeto(events, checksum=True)
    response = tmp_path / "response.rmf"
    _, (channels, lo, hi) = actual_response()
    lo, hi = lo.astype(float), hi.astype(float)
    measured_response_copy(response, rows=slice(None, None, -1), units=("eV", "keV"),
                           mutate=lambda pi, low, high: (pi, low * 1000, high))
    # The independent oracle uses the exact values encoded in the real response.
    normalized_lo = lo * 1000 * 0.001
    expected_energy = ((normalized_lo + hi) / 2)[measured_pi]
    state = StateManager()
    result = DataService(state).load_event_list(
        str(events), "source", fmt="ogip", rmf_file=str(response),
        file_grant=grant(events, "read"), rmf_grant=grant(response, "read")
    )
    assert result["success"], result
    project = tmp_path / "source.srproj"
    saved = ProjectService(state).save(str(project), _write_grant(project), {})
    assert saved["success"], saved
    restored = StateManager()
    opened = ProjectService(restored).reopen(str(project), grant(project, "read"))
    assert opened["success"], opened
    output = tmp_path / "source.ecsv"
    exported = IOUtilityService(restored).export_object(
        "event_list", "source", "ecsv", str(output), _write_grant(output)
    )
    assert exported["success"], exported
    table = Table.read(output, format="ascii.ecsv")
    np.testing.assert_allclose(table["energy"], expected_energy, rtol=2e-15, atol=1e-14)
    np.testing.assert_array_equal(table["pi"], measured_pi)
    record = table.meta["rmf_conversion_provenance"]
    expected = hashlib.sha256(
        b"stingray-explorer.ebounds.keV.v1\0" + channels.astype("<i8").tobytes()
        + normalized_lo.astype("<f8").tobytes() + hi.astype("<f8").tobytes()
    ).hexdigest()
    assert record["parameters"]["ebounds_sha256"] == expected
    assert table.meta["energy_calibration"] == {"method": "rmf", "ebounds_sha256": expected}
    assert DataService(restored).get_event_list_info("source")["data"]["calibration"] == table.meta["energy_calibration"]


@requires_posix_publication
def test_observation_average_export_and_reopen(tmp_path, grant_session):
    grant_session.submit(_observation_average_export_and_reopen, tmp_path).result()


def _observation_average_export_and_reopen(tmp_path):
    import numpy as np
    from astropy.table import Table

    from services.io_utility_service import IOUtilityService
    from services.observation_average import (
        ObservationAverageRequest,
        ObservationAverageService,
    )
    from services.project_service import ProjectService
    from services.state_manager import StateManager
    from tests.test_observation_average import install, reference

    state = StateManager()
    args, blocks = install(state)
    response = ObservationAverageService(state).run(ObservationAverageRequest(**args))
    assert response["success"], response
    project = tmp_path / "pool.srproj"
    saved = ProjectService(state).save(str(project), _write_grant(project), {})
    assert saved["success"], saved
    target = StateManager()
    opened = ProjectService(target).reopen(
        str(project), issue_file_grant(str(project), access="read").grant
    )
    assert opened["success"], opened
    io = IOUtilityService(target)
    catalogue = io.list_exportable_objects()["data"]["objects"]
    entry, = [item for item in catalogue if item["name"] == "pooled"]
    assert entry["result_id"] == response["data"]["result_id"]
    path = tmp_path / "pooled.ecsv"
    result = io.export_object(
        "spectrum", "pooled", "ecsv", str(path), _write_grant(path),
        expected_result_id=entry["result_id"],
    )
    assert result["success"], result
    table = Table.read(path, format="ascii.ecsv")
    expected = reference(blocks, "leahy")
    np.testing.assert_allclose(table["power"], expected)
    np.testing.assert_allclose(table["power_err"], expected / np.sqrt(6))
    np.testing.assert_array_equal(table["n_averaged"], np.full(len(expected), 6))
    np.testing.assert_array_equal(
        np.array(table.meta["gti"], float), [[0, 4], [6.25, 10.25], [20, 28], [32, 40]]
    )
    assert [row["result_id"] for row in table.meta["inputs"]] == args["expected_lightcurve_ids"]


@requires_posix_publication
def test_normalized_cross_reopen_and_export(tmp_path, grant_session):
    grant_session.submit(_normalized_cross_reopen_and_export, tmp_path).result()


def _normalized_cross_reopen_and_export(tmp_path):
    import numpy as np
    from astropy.table import Table

    from services.cross_products import CrossNormalization, CrossProductService
    from services.io_utility_service import IOUtilityService
    from services.project_service import ProjectService
    from services.state_manager import StateManager
    from tests.test_cross_products import source

    state = StateManager()
    args, powers = source(state)
    response = CrossProductService(state).renormalize_cross(
        CrossNormalization(**args, norm="frac", output_name="fractional")
    )
    assert response["success"], response
    project = tmp_path / "norm.srproj"
    saved = ProjectService(state).save(str(project), _write_grant(project), {})
    assert saved["success"], saved
    restored = StateManager()
    opened = ProjectService(restored).reopen(
        str(project), issue_file_grant(str(project), access="read").grant
    )
    assert opened["success"], opened
    path = tmp_path / "norm.ecsv"
    result = IOUtilityService(restored).export_object(
        "spectrum", "fractional", "ecsv", str(path), _write_grant(path),
        expected_result_id=response["data"]["result_id"],
    )
    assert result["success"], result
    table = Table.read(path, format="ascii.ecsv")
    np.testing.assert_allclose(table["power_real"] + 1j * table["power_imag"], powers["frac"])
    np.testing.assert_allclose(
        table["power_err_real"] + 1j * table["power_err_imag"],
        state.get_spectrum_data("fractional").power_err,
    )
    assert table.meta["provenance"]["parent_result"]["result_id"] == args["expected_result_id"]
    derived = CrossProductService(restored).renormalize_cross(CrossNormalization(
        name="fractional", expected_result_id=table.meta["result_id"], norm="abs", output_name="absolute",
    ))
    assert derived["success"], derived
    np.testing.assert_allclose(restored.get_spectrum_data("absolute").power, powers["abs"])


@requires_posix_publication
def test_cospectral_table_reopen(tmp_path, grant_session):
    grant_session.submit(_cospectral_table_reopen, tmp_path).result()


def _cospectral_table_reopen(tmp_path):
    import numpy as np
    from astropy.table import Table

    from services.cospectral_significance import CospectralRequest, CospectralService
    from services.io_utility_service import IOUtilityService
    from services.project_service import ProjectService
    from services.state_manager import StateManager
    from tests.test_cross_products import source

    state = StateManager()
    args, powers = source(state, averaged=False)
    response = CospectralService(state).run(CospectralRequest(
        **args, independent_noise=True, output_name="peaks", alpha=0.1,
    ))
    assert response["success"], response
    project = tmp_path / "peaks.srproj"
    saved = ProjectService(state).save(str(project), _write_grant(project), {})
    assert saved["success"], saved
    restored = StateManager()
    opened = ProjectService(restored).reopen(
        str(project), issue_file_grant(str(project), access="read").grant
    )
    assert opened["success"], opened
    path = tmp_path / "peaks.ecsv"
    result = IOUtilityService(restored).export_object(
        "analysis_result", "peaks", "ecsv", str(path), _write_grant(path),
        expected_result_id=response["stored_result"]["result_id"],
    )
    assert result["success"], result
    table = Table.read(path, format="ascii.ecsv")
    np.testing.assert_allclose(table["cospectrum"], powers["leahy"].real)
    for field in ("log10_p_local", "log10_p_bonferroni", "significant"):
        np.testing.assert_array_equal(table[field], response["data"][field])
    assert table.meta["provenance"]["input_source"]["result_id"] == args["expected_result_id"]


@requires_posix_publication
def test_complex_covariance_reopen(tmp_path, grant_session):
    grant_session.submit(_complex_covariance_reopen, tmp_path).result()


def _complex_covariance_reopen(tmp_path):
    import numpy as np
    from astropy.table import Table

    from services.cross_products import CovarianceRequest, CrossProductService
    from services.io_utility_service import IOUtilityService
    from services.project_service import ProjectService
    from services.state_manager import StateManager
    from tests.test_cross_products import source

    state = StateManager()
    args, _ = source(state)
    response = CrossProductService(state).complex_covariance(CovarianceRequest(
        **args, output_name="covariance",
    ))
    assert response["success"], response
    project = tmp_path / "covariance.srproj"
    saved = ProjectService(state).save(str(project), _write_grant(project), {})
    assert saved["success"], saved
    restored = StateManager()
    opened = ProjectService(restored).reopen(
        str(project), issue_file_grant(str(project), access="read").grant
    )
    assert opened["success"], opened
    path = tmp_path / "covariance.ecsv"
    result = IOUtilityService(restored).export_object(
        "analysis_result", "covariance", "ecsv", str(path), _write_grant(path),
        expected_result_id=response["stored_result"]["result_id"],
    )
    assert result["success"], result
    table = Table.read(path, format="ascii.ecsv")
    valid = np.array(response["data"]["defined"])
    assert valid.any() and not valid.all()
    for field in ("covariance_real", "covariance_imag", "error_real", "error_imag"):
        np.testing.assert_array_equal(table[field].mask, ~valid)
        np.testing.assert_allclose(table[field][valid], np.asarray(response["data"][field], float)[valid])
        assert str(table[field].unit) == "ct / s"
    assert table.meta["provenance"]["input_source"]["result_id"] == args["expected_result_id"]
    computed = CrossProductService(restored).complex_covariance(CovarianceRequest(**args))
    assert computed["success"], computed
    assert computed["data"] == response["data"]
