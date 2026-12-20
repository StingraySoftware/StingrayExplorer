"""Bounded real log delivery using measured RXTE load and warning paths."""

import asyncio
from contextlib import aclosing, suppress
import logging
import warnings

import numpy as np
import pytest

from services.analysis_helpers import collect_warnings
from services.scientific_compatibility import compatible_event_lightcurve
from tests.mission_session import grant_session as grant_session, run_async
from tests.test_job_stream_delivery import mission_jobs
from utils.log_stream import LogStreamManager


async def next_log(stream):
    event = await asyncio.wait_for(anext(stream), 10)
    assert event["type"] == "log"
    return event


async def logs(stream, count):
    return [await next_log(stream) for _ in range(count)]


async def load_measured(session, name):
    job = await asyncio.to_thread(session.submit, name, start=123, count=17)
    await asyncio.to_thread(session.verify, job, name, 123, 17)
    return job.id


def job_logs(job_id):
    return [f"Submitted local load job {job_id}", f"Local load job {job_id} completed"]


async def wait_for_job(records, job_id):
    async with asyncio.timeout(10):
        while not all(message in [record["message"] for record in records] for message in job_logs(job_id)):
            await asyncio.sleep(0.01)


def ordered_unique(events):
    identifiers = [event["id"] for event in events]
    sequences = [int(identifier.rsplit(":", 1)[1]) for identifier in identifiers]
    assert sequences == sorted(set(sequences))
    assert len(set(identifiers)) == len(events)


async def check_slow_reader():
    manager = LogStreamManager(max_queue_size=8, max_history=4)
    root = logging.getLogger()
    previous_level = root.level
    root.setLevel(logging.INFO)
    try:
        with mission_jobs(max_workers=2) as session:
            requested, width = 0.06250001, 0.0625
            measured = session.reference
            # Compare the real upstream calculation at the effective detector
            # width. Older Stingray releases do not warn when binning events,
            # while recent versions may report even an exact clock multiple.
            with warnings.catch_warnings(record=True) as direct_notices:
                warnings.simplefilter("always")
                direct = measured.to_lc(dt=width)
            with warnings.catch_warnings(record=True) as expected_notices:
                warnings.simplefilter("always")
                expected = compatible_event_lightcurve(measured, requested)
            assert direct.dt == expected.dt == width
            np.testing.assert_array_equal(expected.time, direct.time)
            np.testing.assert_array_equal(expected.counts, direct.counts)
            edges = measured.gti[0, 0] + np.arange(len(expected.counts) + 1) * width
            np.testing.assert_array_equal(
                expected.counts, np.diff(np.searchsorted(measured.time, edges))
            )
            expected_messages = [str(item.message) for item in expected_notices]
            assert all(
                str(item.message) in expected_messages for item in direct_notices
            )
            assert any(
                "time resolution" in message and f"dt ({width})" in message
                for message in expected_messages
            )
            manager.install(logging.INFO)
            async with (
                aclosing(manager.stream_logs()) as fast,
                aclosing(manager.stream_logs()) as slow,
            ):
                first_fast = await next_log(fast)
                first_slow = await next_log(slow)
                assert first_fast == first_slow
                fast_records = [first_fast]

                async def consume():
                    async for event in fast:
                        if event["type"] == "log":
                            fast_records.append(event)

                reader = asyncio.create_task(consume())
                try:
                    jobs = []
                    for index in range(8):
                        job_id = await load_measured(session, f"log-cap-{index}")
                        jobs.append(job_id)
                        await wait_for_job(fast_records, job_id)
                    # No further real input is being published. The fast
                    # reader drained all its records; a blocked reader owns
                    # only its bounded suffix, not the active reader's queue.
                    assert all(
                        [record["message"] for record in fast_records if job_id in record["message"]] == job_logs(job_id)
                        for job_id in jobs
                    )
                    assert manager.active_connections == 2
                    assert manager.queue_size == 8
                    slow_records = await logs(slow, 8)
                    assert slow_records == fast_records[-8:]
                    ordered_unique(fast_records)
                    assert manager.queue_size == 0

                    async with aclosing(manager.stream_logs()) as newcomer:
                        assert await logs(newcomer, 4) == fast_records[-4:]
                        assert manager.active_connections == 3
                        # Run the actual application binning adapter under
                        # the installed hook. Retain every real warning, including
                        # optional upstream diagnostics when the release emits them.
                        with warnings.catch_warnings():
                            warnings.simplefilter("always")
                            lc = compatible_event_lightcurve(measured, requested)
                        assert lc.dt == width
                        np.testing.assert_array_equal(lc.time, direct.time)
                        np.testing.assert_array_equal(lc.counts, direct.counts)
                        warning_slow = await logs(slow, len(expected_messages))
                        warning_new = await logs(newcomer, len(expected_messages))
                        assert warning_slow == warning_new
                        for event, message in zip(
                            warning_slow, expected_messages, strict=True
                        ):
                            assert event["level"] == "warn"
                            assert event["message"].endswith(message)
                        async with asyncio.timeout(10):
                            while fast_records[-1]["id"] != warning_slow[-1]["id"]:
                                await asyncio.sleep(0.01)
                        assert fast_records[-len(warning_slow) :] == warning_slow
                        # The application's installed warning hook must also
                        # remain compatible with scientific response capture.
                        installed_hook = warnings.showwarning
                        advisories = []
                        with collect_warnings(advisories):
                            repeated = compatible_event_lightcurve(measured, requested)
                        np.testing.assert_array_equal(repeated.time, direct.time)
                        np.testing.assert_array_equal(repeated.counts, direct.counts)
                        assert repeated.dt == width

                        def clock_key(message):
                            return message.replace(
                                ". Using a multiple of that as dt (",
                                ". Using a multiple as dt (",
                            )

                        assert [clock_key(message) for message in advisories] == list(
                            dict.fromkeys(
                                clock_key(message) for message in expected_messages
                            )
                        )
                        assert warnings.showwarning is installed_hook
                finally:
                    reader.cancel()
                    with suppress(asyncio.CancelledError):
                        await reader
            assert manager.active_connections == 0
            manager.uninstall()
            assert manager.queue_size == 0
    finally:
        manager.uninstall()
        root.setLevel(previous_level)


async def check_offline_history():
    manager = LogStreamManager(max_queue_size=8, max_history=4)
    root = logging.getLogger()
    previous_level = root.level
    root.setLevel(logging.INFO)
    try:
        with mission_jobs(max_workers=2) as session:
            manager.install(logging.INFO)
            for index in range(8):
                last = await load_measured(session, f"offline-log-{index}")
            assert manager.active_connections == 0
            assert manager.queue_size == 8
            async with aclosing(manager.stream_logs()) as initial:
                offline = await logs(initial, 8)
                ordered_unique(offline)
                assert [record["message"] for record in offline if last in record["message"]] == job_logs(last)
                assert manager.queue_size == 0
            assert manager.active_connections == 0

            async with aclosing(manager.stream_logs()) as replay:
                retained = await logs(replay, 4)
                assert retained == offline[-4:]
                assert manager.queue_size == 0
            # Leave unread records on the last connection, then publish new
            # measured work with no readers. The next replay merges both
            # retained history and the bounded undelivered suffix once.
            async with aclosing(manager.stream_logs()) as partly_read:
                await next_log(partly_read)
                latest = await load_measured(session, "unread-measured-log")
                assert 0 < manager.queue_size <= 12
            assert 0 < manager.queue_size <= 8
            async with aclosing(manager.stream_logs()) as merged:
                count = manager.queue_size
                # The generator registers on its first iteration, preserving
                # the offline suffix with no duplicate snapshot entries.
                first = await next_log(merged)
                remaining = manager.queue_size
                replayed = [first, *await logs(merged, remaining)]
                assert len(replayed) >= count
                ordered_unique(replayed)
                assert [record["message"] for record in replayed if latest in record["message"]] == job_logs(latest)
                manager.uninstall()
                assert manager.active_connections == 0 and manager.queue_size == 0
                with pytest.raises(StopAsyncIteration):
                    await anext(merged)

            manager.install(logging.INFO)
            async with aclosing(manager.stream_logs()) as restarted:
                fresh = await next_log(restarted)
                assert fresh["message"] == "Log streaming installed"
                assert fresh["id"] not in {record["id"] for record in offline + replayed}
            assert manager.active_connections == 0
            manager.uninstall()
    finally:
        manager.uninstall()
        root.setLevel(previous_level)


def test_independent_bounded_live_queues_and_real_warning(grant_session):
    grant_session.submit(run_async, check_slow_reader).result(timeout=60)


def test_offline_capacity_history_merge_and_shutdown(grant_session):
    grant_session.submit(run_async, check_offline_history).result(timeout=60)
