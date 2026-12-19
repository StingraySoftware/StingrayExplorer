"""Cancellation, integrity and failures during real mission input transfer."""

from multiprocessing.reduction import ForkingPickler
import threading

from astropy.io import fits
import numpy as np
import psutil
import pytest

from services.data_service import DataService
from services.process_jobs import run_process_job
from services.state_manager import StateManager
from services.utility_helpers import GrantedReadFile
from tests.mission_nicer import OBSERVATION, checked_observation

TARGET = "services.event_splits:partition"


def _nicer_payload():
    times, channels, detectors, intervals = checked_observation()
    columns = [
        "RAWX", "RAWY", "PHA", "PHA_FAST", "DET_ID", "DEADTIME", "EVENT_FLAGS",
        "TICK", "MPU_A_TEMP", "MPU_UNDER_COUNT", "PI_FAST", "PI_RATIO",
    ]
    state = StateManager()
    with OBSERVATION.open("rb") as stream:
        response = DataService(state).load_event_list(
            str(OBSERVATION), "nicer", additional_columns=columns,
            _file_source=GrantedReadFile(OBSERVATION, stream, OBSERVATION.stat().st_size),
        )
    assert response["success"], response["message"]
    events = state.get_event_data("nicer")
    np.testing.assert_array_equal(events.time, times)
    np.testing.assert_array_equal(events.pi, channels)
    np.testing.assert_array_equal(events.detector_id, detectors)
    np.testing.assert_array_equal(events.gti, intervals)
    with fits.open(OBSERVATION) as hdus:
        for column in columns:
            np.testing.assert_array_equal(getattr(events, column.lower()), hdus["EVENTS"].data[column])
    payload = {
        "events": events,
        "request": dict(
            event_list_name="nicer", expected_dataset_id=state.get_event_identity("nicer"),
            prefix="transfer", method="detector",
        ),
    }
    return payload


def test_cancel_is_observed_during_serialization():
    payload = _nicer_payload()
    serializing = threading.Event()
    cancellation_seen = threading.Event()
    observed = []

    def observe(frame, event, result):
        if (
            event == "call" and frame.f_code is ForkingPickler.dumps.__func__.__code__
            and frame.f_locals["obj"] is payload
        ):
            serializing.set()
            observed.append(cancellation_seen.wait(timeout=10))

    def should_cancel():
        if not serializing.is_set():
            return False
        cancellation_seen.set()
        return True

    previous = threading.getprofile()
    threading.setprofile(observe)
    partials = []
    try:
        outcome = run_process_job(TARGET, payload, should_cancel=should_cancel, on_partial=partials.append)
    finally:
        cancellation_seen.set()
        threading.setprofile(previous)
    assert observed == [True]
    assert outcome.status == "cancelled"
    assert not partials and outcome.result is None
    assert not psutil.pid_exists(outcome.worker_pid)


def test_pipe_failure_preserves_the_serialization_error():
    payload = _nicer_payload()
    # The deliberately invalid auxiliary metadata must not conceal the
    # original serialization exception or fabricate a successful transfer.
    payload["events"].unsupported_metadata = threading.Lock()
    with pytest.raises(TypeError, match="pickle"):
        run_process_job(TARGET, payload)


def test_large_payload_arrives_intact():
    payload = _nicer_payload()
    assert len(ForkingPickler.dumps(payload)) > 4 * 1024**2
    progress = []
    outcome = run_process_job(TARGET, payload, on_progress=lambda fraction, message: progress.append(fraction))
    assert outcome.status == "completed", outcome
    source = payload["events"]
    unique = np.unique(source.detector_id)
    assert len(unique) == len(outcome.result) == len(progress) == 52
    assert progress == sorted(progress)
    assert not outcome.partials
    for index, detector in enumerate(unique, 1):
        product = outcome.result[f"transfer_{index:02}"]
        mask = source.detector_id == detector
        for key in ("time", *source.array_attrs()):
            np.testing.assert_array_equal(getattr(product, key), getattr(source, key)[mask])
        np.testing.assert_array_equal(product.gti, source.gti)
        assert product.mjdref == source.mjdref and product.timesys == source.timesys
        parent, = product.event_lineage["parents"]
        assert parent["dataset_id"] == payload["request"]["expected_dataset_id"]
    assert sum(len(product.time) for product in outcome.result.values()) == 88403


@pytest.mark.parametrize("reason", ["cancelled", "memory_exceeded"])
def test_full_pipe_keeps_cancellation_and_memory_checks_live(reason):
    from services.process_jobs import CONTEXT, _transfer_input
    from tests.process_job_targets import hold_input_pipe

    payload = _nicer_payload()
    receiver, sender = CONTEXT.Pipe(duplex=False)
    writing = CONTEXT.Event()
    reader = CONTEXT.Process(target=hold_input_pipe, args=(receiver, writing))
    reader.start()
    receiver.close()
    try:
        # A real OS process waits after observing actual NICER payload bytes,
        # exercising an obstructed pipe without any dependency substitution.
        with sender:
            outcome = _transfer_input(
                reader, sender, payload,
                lambda: reason == "cancelled" and writing.is_set(),
                1 if reason == "memory_exceeded" else 0,
            )
        assert outcome.status == reason
        if reason == "cancelled":
            assert writing.is_set()
        assert not reader.is_alive()
    finally:
        if reader.is_alive():
            reader.kill()
        reader.join(timeout=5)
        reader.close()
