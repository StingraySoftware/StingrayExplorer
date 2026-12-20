"""Dedicated loopback SSE harness with real granted RXTE load jobs."""

import asyncio
from contextlib import redirect_stdout, suppress
import json
import socket
import sys
import threading

from fastapi import FastAPI, Request, Response
import uvicorn

from routes.data_routes import list_event_lists
from routes.correlation_routes import auto_correlation
from routes.job_routes import cancel_job, get_job, get_job_partials, get_job_result, stream_job_updates
from routes.mission_io_routes import convert_pi_to_energy
from routes.spectrum_routes import create_dynamical_power_spectrum
from services.job_manager import MAX_COMPLETED_JOBS, MAX_STREAM_UPDATES
from tests.mission_worker_stdio import isolated_worker_standard_input
from tests.mission_rxte import OBSERVATION
from tests.mission_session import _start_session, grant
from tests.test_job_stream_delivery import mission_jobs


async def _next_chunk(iterator, stopped):
    next_chunk = asyncio.create_task(anext(iterator))
    stop = asyncio.create_task(stopped.wait())
    try:
        await asyncio.wait((next_chunk, stop), return_when=asyncio.FIRST_COMPLETED)
        if stopped.is_set():
            raise StopAsyncIteration
        return await next_chunk
    finally:
        for task in (next_chunk, stop):
            if not task.done():
                task.cancel()
        for task in (next_chunk, stop):
            with suppress(asyncio.CancelledError, StopAsyncIteration):
                await task


async def run():
    _start_session()
    with mission_jobs(max_workers=6) as session:
        manager = session.manager
        app = FastAPI(docs_url=None, redoc_url=None, openapi_url=None)
        app.state.state_manager = session.state
        app.state.job_manager = manager
        app.state.performance_monitor = None
        app.add_api_route("/api/data/", list_event_lists, methods=["GET"])
        analysis_path = "/api/spectrum/dynamical-power-spectrum"
        correlation_path = "/api/correlation/auto-correlation"
        conversion_path = "/api/utilities/mission-io/convert-pi"
        app.add_api_route(analysis_path, create_dynamical_power_spectrum, methods=["POST"])
        app.add_api_route(correlation_path, auto_correlation, methods=["POST"])
        app.add_api_route(conversion_path, convert_pi_to_energy, methods=["POST"])
        requests = {"job": 0, "partials": 0, "result": 0, "cancel": 0}
        delivery = asyncio.Event()
        delivery.set()
        held = asyncio.Event()
        connections = set()
        submitted = {}
        duplicate_frames = False
        history_frames = []

        @app.get("/api/jobs/stream")
        async def controlled_stream(request: Request):
            # Keep the actual route and JobManager's real iterator. Only
            # suspend delivery or close a connection at the transport edge.
            response = await stream_job_updates(request)
            original = response.body_iterator
            stopped = asyncio.Event()
            connections.add(stopped)

            async def chunks():
                first = True
                try:
                    while not stopped.is_set():
                        try:
                            chunk = await _next_chunk(original, stopped)
                        except StopAsyncIteration:
                            break
                        if not delivery.is_set():
                            held.set()
                        await delivery.wait()
                        if not stopped.is_set():
                            yield chunk
                            if duplicate_frames and json.loads(chunk[6:])["type"] in {
                                "initial_state", "job_completed", "job_failed", "job_cancelled"
                            }:
                                # Repeat the exact bytes published by the real
                                # route to exercise defensive replay handling.
                                yield chunk
                            if first:
                                first = False
                                for frame in history_frames:
                                    yield frame
                finally:
                    await original.aclose()
                    connections.discard(stopped)

            response.body_iterator = chunks()
            return response

        app.add_api_route("/api/jobs/{job_id}", get_job, methods=["GET"])
        app.add_api_route("/api/jobs/{job_id}/partials", get_job_partials, methods=["GET"])
        app.add_api_route("/api/jobs/{job_id}/result", get_job_result, methods=["GET"])
        app.add_api_route("/api/jobs/{job_id}/cancel", cancel_job, methods=["POST"])

        @app.middleware("http")
        async def restrict(request: Request, call_next):
            if (
                request.headers.get("host") != f"127.0.0.1:{port}"
                or "origin" in request.headers
            ):
                return Response(status_code=403)
            path = request.url.path
            if request.method == "GET" and path in {"/api/jobs/stream", "/api/data/"}:
                return await call_next(request)
            if request.method == "POST" and path in {analysis_path, correlation_path, conversion_path}:
                if not 0 < int(request.headers.get("content-length", 0)) <= 4096:
                    return Response(status_code=403)
                body = await request.json()
                source = dict(event_list_name="m82", expected_dataset_id=session.state.get_event_identity("m82"))
                if path == conversion_path:
                    if body != dict(source, epoch_mjd=-1):
                        return Response(status_code=403)
                    return await call_next(request)
                if path == correlation_path:
                    if body != dict(source, dt=0.125, mode="same", norm="none", output_name="hook-correlation"):
                        return Response(status_code=403)
                    return await call_next(request)
                base = dict(dt=0.06250001, segment_size=8.01, norm="leahy", background=True)
                allowed_bodies = [
                    dict(base, event_list_name="m82", expected_dataset_id=session.state.get_event_identity("m82"),
                         output_name=name)
                    for name in ("background-success", "background-cancel", "background-obsolete")
                ]
                allowed_bodies.extend([
                    dict(allowed_bodies[0], segment_size=512, output_name="background-fail"),
                    dict(base, event_list_name="missing", output_name="background-missing"),
                ])
                # Direct renderer lifecycle cases use uniquely named products
                # from the same observation, or a genuine invalid segment.
                output = body.get("output_name", "")
                if isinstance(output, str) and output.startswith("hook-spectrum-") and output.removeprefix("hook-spectrum-").isdigit():
                    allowed_bodies.extend(
                        dict(source, dt=dt, segment_size=segment, norm="leahy",
                             background=False, output_name=output)
                        for dt, segment in ((0.06250001, 8.01), (0.125, 8), (0.0625, 512))
                    )
                if body not in allowed_bodies:
                    return Response(status_code=403)
                return await call_next(request)
            if path.startswith("/api/jobs/"):
                fragments = path.removeprefix("/api/jobs/").split("/")
                job = manager.get_job(fragments[0])
                kind = fragments[1] if len(fragments) == 2 else "job" if len(fragments) == 1 else ""
                if job and job.type.value == "analysis" and (
                    (kind in {"job", "partials", "result"} and request.method == "GET")
                    or (kind == "cancel" and request.method == "POST")
                ):
                    requests[kind] += 1
                    return await call_next(request)
            return Response(status_code=403)

        def batch(name, paused):
            gate_name = name + "-ok"
            if paused:
                session.gates[gate_name] = (threading.Event(), threading.Event())
            files = [
                dict(name=part, file_path=str(OBSERVATION), file_grant=grant(OBSERVATION, "read"),
                     use_partial_loading=True, partial_mode="event_count",
                     event_start_index=start, event_count=17)
                for part, start in ((gate_name, 123), (name + "-bad", len(session.reference.time)))
            ]
            job = manager.submit_batch_load_job(files, use_same_settings=False)
            if paused:
                assert session.gates[gate_name][0].wait(15)
            return job, gate_name

        def historical_jobs():
            # The first-created load finishes after the rest, so its
            # completion order differs from the real initial snapshot order.
            oldest = session.submit("oldest", paused=True)
            for start in range(0, MAX_COMPLETED_JOBS - 1, 16):
                group = [
                    session.submit(f"history-{index}", start=index)
                    for index in range(start, min(start + 16, MAX_COMPLETED_JOBS - 1))
                ]
                for job in group:
                    session.drained(job)
                    assert job.status.value == "completed"
            cancelled = session.submit("historical-cancel", paused=True)
            assert manager.cancel_job(cancelled.id)
            session.release("historical-cancel")
            session.drained(cancelled)
            failed = session.submit("historical-fail", start=len(session.reference.time))
            session.drained(failed)
            assert failed.status.value == "failed"
            session.release("oldest")
            session.verify(oldest, "oldest")
            session._wait(lambda: len(manager.list_jobs(limit=200)) == MAX_COMPLETED_JOBS)
            blocker = session.submit("history-blocker", paused=True)
            submitted["history-blocker"] = (blocker, "history-blocker")
            return {"oldest": oldest.id, "blocker": blocker.id}

        async def capture_history():
            # Observe the actual route while historical loads run. Retain the
            # original terminal frames even before the renderer connects.
            response = await stream_job_updates(Request({"type": "http", "app": app}))
            iterator = response.body_iterator
            assert json.loads((await anext(iterator))[6:])["type"] == "initial_state"
            captured = {}

            async def observe():
                async for frame in iterator:
                    update = json.loads(frame[6:])
                    if update["type"] in {"job_completed", "job_failed", "job_cancelled"}:
                        captured[update["job"]["id"]] = frame

            observer = asyncio.create_task(observe())
            try:
                result = await asyncio.to_thread(historical_jobs)
                retained = [job for job in manager.list_jobs(limit=200) if job.is_finished]
                deadline = asyncio.get_running_loop().time() + 10
                while not all(job.id in captured for job in retained):
                    assert asyncio.get_running_loop().time() < deadline
                    await asyncio.sleep(0.01)
                # Reverse completion order exercises the renderer's bounded
                # notification cache after its actual unordered snapshot.
                recent = sorted(retained, key=lambda job: job.completed_at, reverse=True)[:80]
                history_frames.extend(captured[job.id] for job in recent)
                return result
            finally:
                observer.cancel()
                with suppress(asyncio.CancelledError):
                    await observer
                await iterator.aclose()

        async def command(data):
            nonlocal duplicate_frames
            action = data["action"]
            name = data.get("name")
            if action == "submit":
                kind = data.get("kind", "single")
                paused = data.get("paused", False)
                if kind == "batch":
                    job, gate_name = await asyncio.to_thread(batch, name, paused)
                else:
                    start = len(session.reference.time) if kind == "failed" else 123
                    job = await asyncio.to_thread(session.submit, name, paused=paused, start=start)
                    gate_name = name
                submitted[name] = (job, gate_name)
                return job.to_dict()
            if action in {"finish", "cancel"}:
                job, gate_name = submitted[name]
                if action == "cancel":
                    assert manager.cancel_job(job.id)
                if gate_name in session.gates:
                    session.release(gate_name)
                await asyncio.to_thread(session.drained, job)
                return job.to_dict()
            if action == "pause":
                held.clear()
                delivery.clear()
                # Wake the real iterator with a progress update and wait for
                # its transport pause before the terminal events are emitted.
                job, _ = submitted[name]
                assert manager._update_running_job(job, 0.2, "Processing selected events")
                await asyncio.wait_for(held.wait(), 10)
                return True
            if action == "pause-initial":
                assert not connections
                held.clear()
                delivery.clear()
                return True
            if action == "duplicate-frames":
                duplicate_frames = True
                return True
            if action == "flood":
                job, _ = submitted[name]
                count = data.get("count", MAX_STREAM_UPDATES + 8)
                assert count in {MAX_STREAM_UPDATES + 8, MAX_STREAM_UPDATES + 32}
                await asyncio.to_thread(session.flood, job, count)
                return True
            if action == "resume":
                delivery.set()
                return True
            if action == "drop":
                for stopped in list(connections):
                    stopped.set()
                delivery.set()
                deadline = asyncio.get_running_loop().time() + 10
                while connections:
                    assert asyncio.get_running_loop().time() < deadline
                    await asyncio.sleep(0.01)
                return True
            if action == "clear":
                return manager.clear_completed_job_ids()
            if action == "history":
                return await capture_history()
            if action == "analysis-source":
                count = len(session.reference.time)
                job = await asyncio.to_thread(session.submit, "m82", start=0, count=count)
                await asyncio.to_thread(session.verify, job, "m82", 0, count)
                return session.state.get_event_identity("m82")
            if action == "requests":
                return requests.copy()
            if action == "connections":
                return manager.active_connections
            raise ValueError("Unexpected job stream control command")

        with socket.socket() as sock:
            if sys.platform != "win32":
                sock.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
            requested = int(sys.argv[1]) if len(sys.argv) > 1 else 0
            assert requested == 0 or 1024 <= requested <= 65535
            sock.bind(("127.0.0.1", requested))
            port = sock.getsockname()[1]
            server = uvicorn.Server(uvicorn.Config(app, access_log=False, log_level="warning"))
            running = asyncio.create_task(server.serve(sockets=[sock]))
            while not server.started:
                if running.done():
                    await running
                    raise RuntimeError("Job stream backend did not start")
                await asyncio.sleep(0.01)
            print(port, file=sys.__stdout__, flush=True)
            try:
                while line := await asyncio.to_thread(sys.stdin.readline):
                    result = await command(json.loads(line))
                    print(json.dumps(result), file=sys.__stdout__, flush=True)
            finally:
                for stopped in list(connections):
                    stopped.set()
                delivery.set()
                server.should_exit = True
                await running


if __name__ == "__main__":
    with isolated_worker_standard_input(), redirect_stdout(sys.stderr):
        asyncio.run(run())
