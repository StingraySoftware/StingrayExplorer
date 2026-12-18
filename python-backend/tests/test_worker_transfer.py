"""Cancellation and failures during the real spawned worker input transfer."""

import threading

import numpy as np
import psutil
import pytest

from services.process_jobs import run_process_job

TARGET = "tests.process_job_targets:staged"


def test_cancel_is_observed_during_serialization():
    serializing = threading.Event()
    cancellation_seen = threading.Event()
    observed = []

    class MeasuredInput:
        def __reduce__(self):
            serializing.set()
            observed.append(cancellation_seen.wait(timeout=5))
            return int, (42,)

    def should_cancel():
        if not serializing.is_set():
            return False
        cancellation_seen.set()
        return True

    partials = []
    outcome = run_process_job(
        TARGET, {"value": MeasuredInput(), "array": np.arange(2**19)},
        should_cancel=should_cancel, on_partial=partials.append,
    )
    assert observed == [True]
    assert outcome.status == "cancelled"
    assert not partials and outcome.result is None
    assert not psutil.pid_exists(outcome.worker_pid)


def test_pipe_failure_preserves_the_serialization_error():
    with pytest.raises(TypeError, match="pickle"):
        run_process_job(TARGET, {"value": threading.Lock()})


def test_large_payload_arrives_intact():
    values = np.arange(2**19, dtype=np.float64) / 16
    outcome = run_process_job(TARGET, {"value": values})
    assert outcome.status == "completed"
    np.testing.assert_array_equal(outcome.result["done"], values * 2)
    assert outcome.partials == [{"step": i} for i in range(3)]


@pytest.mark.parametrize("reason", ["cancelled", "memory_exceeded"])
def test_full_pipe_keeps_cancellation_and_memory_checks_live(reason):
    from services.process_jobs import CONTEXT, _transfer_input
    from tests.process_job_targets import hold_input_pipe

    receiver, sender = CONTEXT.Pipe(duplex=False)
    writing = CONTEXT.Event()
    reader = CONTEXT.Process(target=hold_input_pipe, args=(receiver, writing))
    reader.start()
    receiver.close()
    try:
        # The reader observes real bytes, then stalls. A synchronous send
        # would wait for its timeout without checking either stop condition.
        with sender:
            outcome = _transfer_input(
                reader, sender, np.arange(2**19),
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
