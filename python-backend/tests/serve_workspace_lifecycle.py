"""Loopback workspace lifecycle qualification with real mission data and routes."""

import asyncio
from contextlib import contextmanager, redirect_stdout
import json
import logging
from pathlib import Path
import socket
import sys
import tempfile
import threading
from zipfile import ZipFile

from fastapi import FastAPI, Request, Response
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse
import uvicorn

from main import _bounded_validation_errors
from routes import data_routes, job_routes, mission_io_routes, project_routes, spectrum_routes, statistics_routes
from routes import log_routes
from services.event_selection import EventSelectionError
from services.project_service import decode
from tests.mission_worker_stdio import isolated_worker_standard_input
from tests.mission_rxte import OBSERVATION, reference_events
from tests.mission_session import _start_session, grant
from tests.test_job_stream_delivery import mission_jobs
from utils.log_stream import log_stream_manager


@contextmanager
def capture_renderer_logs(enabled):
    if not enabled:
        yield
        return
    root = logging.getLogger()
    previous_level = root.level
    root.setLevel(logging.INFO)
    log_stream_manager.install(logging.INFO)
    try:
        yield
    finally:
        log_stream_manager.uninstall()
        root.setLevel(previous_level)


async def run(*, renderer_common=False):
    _start_session()
    with capture_renderer_logs(renderer_common), mission_jobs(max_workers=2) as session, tempfile.TemporaryDirectory(prefix="stingray-workspace-") as temporary:
        state, manager = session.state, session.manager
        app = FastAPI(docs_url=None, redoc_url=None, openapi_url=None)
        app.state.state_manager = state
        app.state.job_manager = manager
        app.state.performance_monitor = None
        root = Path(temporary)
        read_grants = set()
        write_grants = {}
        submitted = {}
        request_log = []
        armed = None
        arrived = asyncio.Event()
        release = asyncio.Event()
        stream_limit = None
        stream_closed = asyncio.Event()
        stream_connected = asyncio.Event()
        stream_gate = asyncio.Event()
        stream_gate.set()
        log_drop_first = False

        @app.exception_handler(EventSelectionError)
        async def event_selection_error(_request, exception):
            return JSONResponse(status_code=422, content={"detail": str(exception)})

        @app.exception_handler(RequestValidationError)
        async def validation_error(_request, exception):
            return JSONResponse(status_code=422, content={"detail": _bounded_validation_errors(exception)})

        @app.get("/api/jobs/stream")
        async def controlled_stream(request: Request):
            response = await job_routes.stream_job_updates(request)
            original = response.body_iterator

            async def chunks():
                index = 0
                try:
                    async for frame in original:
                        stream_connected.set()
                        await stream_gate.wait()
                        index += 1
                        # Both newline conventions are valid SSE. This is the
                        # actual unmodified JSON published by the job route.
                        yield frame.replace("\n", "\r\n") if index % 2 == 0 else frame
                        if stream_limit is not None and index >= stream_limit:
                            break
                finally:
                    await original.aclose()
                    stream_closed.set()

            response.body_iterator = chunks()
            return response

        routes = {
            ("GET", "/api/data/"): data_routes.list_event_lists,
            ("GET", "/api/projects/status"): project_routes.project_status,
            ("POST", "/api/projects/save"): project_routes.save_project,
            ("GET", "/api/jobs/"): job_routes.list_jobs,
            ("GET", "/api/jobs/active"): job_routes.get_active_jobs,
            ("GET", "/api/jobs/resources"): job_routes.get_job_resources,
            ("POST", "/api/jobs/check-name"): job_routes.check_name_conflict,
            ("POST", "/api/jobs/submit-load"): job_routes.submit_load_job,
            ("POST", "/api/data/load"): data_routes.load_event_list,
            ("POST", "/api/data/derived/filter"): data_routes.derive_filtered,
            ("POST", "/api/spectrum/power-spectrum"): spectrum_routes.create_power_spectrum,
            ("POST", "/api/spectrum/dynamical-power-spectrum"): spectrum_routes.create_dynamical_power_spectrum,
            ("POST", "/api/utilities/statistics/gaussian"): statistics_routes.gaussian_significance,
            ("POST", "/api/utilities/mission-io/convert-pi"): mission_io_routes.convert_pi_to_energy,
        }
        for (method, path), route in routes.items():
            app.add_api_route(path, route, methods=[method])
        if renderer_common:
            async def controlled_log_stream(request: Request):
                nonlocal log_drop_first
                response = await log_routes.stream_logs(request)
                if log_drop_first:
                    log_drop_first = False
                    original = response.body_iterator

                    async def close_before_delivery():
                        # The actual backend produces a frame, but transport
                        # EOF occurs before any event reaches the renderer.
                        try:
                            await anext(original)
                        finally:
                            await original.aclose()
                        yield b""

                    response.body_iterator = close_before_delivery()
                return response

            for path, route in (("/api/logs/stream", controlled_log_stream), ("/api/logs/status", log_routes.get_log_status)):
                app.add_api_route(path, route, methods=["GET"])
                routes[("GET", path)] = route
        app.add_api_route("/api/jobs/{job_id}", job_routes.get_job, methods=["GET"])
        app.add_api_route("/api/jobs/{job_id}/partials", job_routes.get_job_partials, methods=["GET"])
        app.add_api_route("/api/jobs/{job_id}/result", job_routes.get_job_result, methods=["GET"])
        app.add_api_route("/api/jobs/{job_id}/cancel", job_routes.cancel_job, methods=["POST"])
        app.add_api_route("/api/data/{name}", data_routes.delete_event_list, methods=["DELETE"])

        async def allowed(request):
            method, path = request.method, request.url.path
            if method == "GET" and (path == "/api/jobs/stream" or (method, path) in routes):
                return True
            if path.startswith("/api/jobs/") and (method, path) not in routes:
                fragments = path.removeprefix("/api/jobs/").split("/")
                return manager.get_job(fragments[0]) is not None and (
                    method == "GET" and (len(fragments) == 1 or fragments[1:] in (["result"], ["partials"]))
                    or method == "POST" and fragments[1:] == ["cancel"]
                )
            if method == "DELETE" and path == "/api/data/workspace-filter":
                return True
            if method != "POST" or (method, path) not in routes:
                return False
            if not 0 < int(request.headers.get("content-length", 0)) <= 300_000:
                return False
            body = await request.json()
            source = dict(event_list_name="m82", expected_dataset_id=state.get_event_identity("m82"))
            if path == "/api/projects/save":
                return body.get("destination_grant") == write_grants.get(body.get("destination_path")) and body.get("destination_path") in write_grants
            if path == "/api/jobs/check-name":
                return body == {"name": "candidate"}
            if path in {"/api/jobs/submit-load", "/api/data/load"}:
                if body.get("file_path") != str(OBSERVATION) or body.get("file_grant") not in read_grants:
                    return False
                expected = dict(file_path=str(OBSERVATION), file_grant=body["file_grant"])
                if path == "/api/jobs/submit-load":
                    return body == dict(expected, name="workspace-background", use_partial_loading=True, partial_mode="event_count", event_start_index=123, event_count=17)
                return body == dict(expected, name="workspace-direct")
            if path == "/api/data/derived/filter":
                return body == dict(source, output_name="workspace-filter", selection={"pi_range": [4, 8]})
            if path == "/api/utilities/statistics/gaussian":
                return body == {"probability": 2}
            if path == "/api/spectrum/power-spectrum":
                return body == dict(event_list_name="pi_only", expected_dataset_id=state.get_event_identity("pi_only"), dt=0.125, selection={"energy_range": [0.5, 2]})
            if path == "/api/utilities/mission-io/convert-pi":
                return body == dict(source, epoch_mjd=-1)
            if path == "/api/spectrum/dynamical-power-spectrum":
                return body in [
                    dict(source, dt=0.06250001, segment_size=8.01, norm="leahy", output_name=name, background=True)
                    for name in ("workspace-spectrum", "workspace-cancel")
                ]
            return False

        @app.middleware("http")
        async def restrict(request: Request, call_next):
            nonlocal armed
            if request.headers.get("host") != f"127.0.0.1:{port}" or "origin" in request.headers or not await allowed(request):
                return Response(status_code=403)
            path = request.url.path
            request_log.append({"path": path, "query": request.url.query, "method": request.method, "accept": request.headers.get("accept")})
            hold = armed if armed and armed[:2] == (request.method, path) else None
            if hold:
                armed = None
                if hold[2] == "before":
                    arrived.set()
                    await release.wait()
            response = await call_next(request)
            if hold and hold[2] != "before":
                if hold[2] == "headers":
                    arrived.set()
                    await release.wait()
                else:
                    original = response.body_iterator

                    async def delayed_body():
                        try:
                            arrived.set()
                            await release.wait()
                            async for chunk in original:
                                yield chunk
                        finally:
                            await original.aclose()

                    response.body_iterator = delayed_body()
            return response

        async def load(name, paused=False, full=False):
            count = len(session.reference.time) if full else 17
            start = 0 if full else 123
            job = await asyncio.to_thread(session.submit, name, paused=paused, start=start, count=count)
            submitted[name] = job
            if not paused:
                await asyncio.to_thread(session.verify, job, name, start, count)
            return job.to_dict()

        async def command(data):
            nonlocal armed, stream_limit, log_drop_first
            action = data["action"]
            name = data.get("name")
            if action == "arm":
                assert armed is None
                assert (
                    (data["method"], data["path"]) in routes
                    or (data["method"] == "POST" and data["path"].endswith("/cancel"))
                    or (data["method"] == "DELETE" and data["path"] == "/api/data/workspace-filter")
                )
                assert data["part"] in {"before", "headers", "body"}
                arrived.clear()
                release.clear()
                armed = (data["method"], data["path"], data["part"])
                return True
            if action == "wait-held":
                await asyncio.wait_for(arrived.wait(), 20)
                return True
            if action == "release":
                release.set()
                return True
            if action == "requests":
                return request_log.copy()
            if action == "log-drop-first" and renderer_common:
                log_drop_first = True
                return True
            if action == "load":
                return await load(name, data.get("paused", False), name == "m82")
            if action == "failed-load" and renderer_common:
                # The actual selected EventList has no photon at this index.
                job = await asyncio.to_thread(session.submit, name, start=len(session.reference.time))
                await asyncio.to_thread(session.drained, job)
                assert job.status.value == "failed"
                return job.to_dict()
            if action == "finish":
                job = submitted[name]
                if name in session.gates:
                    session.release(name)
                await asyncio.to_thread(session.drained, job)
                return job.to_dict()
            if action == "pause-load":
                session.gates[name] = (threading.Event(), threading.Event())
                return True
            if action == "release-load":
                session.release(name)
                return True
            if action == "drain":
                job = manager.get_job(data["id"])
                assert job is not None
                await asyncio.to_thread(session.drained, job)
                return job.to_dict()
            if action == "identity":
                return state.get_event_identity(name)
            if action == "pi-source":
                # Real measured uncalibrated PI channels, intentionally lacking
                # the optional derived energy representation for a negative request.
                events = reference_events()
                events.energy = None
                state.add_event_data("pi_only", events)
                return state.get_event_identity("pi_only")
            if action == "read-selection":
                token = grant(OBSERVATION, "read")
                read_grants.add(token)
                return {"file_path": str(OBSERVATION), "file_grant": token}
            if action == "picker-selection" and renderer_common:
                from tests.mission_nicer import OBSERVATION as NICER_OBSERVATION
                from services.utility_helpers import issue_file_grant

                assert data["mission"] in {"rxte", "nicer"}
                path = OBSERVATION if data["mission"] == "rxte" else NICER_OBSERVATION
                selected = issue_file_grant(str(path), access="read")
                if data["mission"] == "rxte":
                    read_grants.add(selected.grant)
                return {"path": str(selected.path), "grant": selected.grant}
            if action == "picker-failure" and renderer_common:
                # The approved file disappeared before native authorization.
                # Exercise the actual issuer's rejection, not a fake dialog error.
                from services.utility_helpers import issue_file_grant

                try:
                    issue_file_grant(str(root / "removed-observation.evt"), access="read")
                except (ValueError, OSError) as exc:
                    return {"error": str(exc)}
                raise AssertionError("A nonexistent selected observation was authorized")
            if action == "save-selection":
                path = root / f"workspace-{len(write_grants)}.srproj"
                token = grant(path, "write")
                write_grants[str(path)] = token
                return {"path": str(path), "grant": token}
            if action == "saved-workspace":
                path = Path(data["path"])
                assert str(path) in write_grants
                with ZipFile(path) as archive:
                    assert archive.testzip() is None
                    return decode(json.loads(archive.read("manifest.json"))["workspace"])
            if action == "stream-limit":
                stream_limit = data["count"]
                assert stream_limit == 2
                return True
            if action == "stream-pause":
                stream_connected.clear()
                stream_closed.clear()
                stream_gate.clear()
                return True
            if action == "stream-held":
                await asyncio.wait_for(stream_connected.wait(), 10)
                return True
            if action == "stream-release":
                stream_gate.set()
                return True
            if action == "stream-closed":
                await asyncio.wait_for(stream_closed.wait(), 10)
                return manager.active_connections
            if action == "connections":
                return manager.active_connections
            raise ValueError("Unexpected workspace control command")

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
                    raise RuntimeError("Workspace lifecycle backend did not start")
                await asyncio.sleep(0.01)
            print(port, file=sys.__stdout__, flush=True)
            try:
                while line := await asyncio.to_thread(sys.stdin.readline):
                    result = await command(json.loads(line))
                    print(json.dumps(result), file=sys.__stdout__, flush=True)
            finally:
                release.set()
                stream_gate.set()
                for _, released in session.gates.values():
                    released.set()
                server.should_exit = True
                await running


if __name__ == "__main__":
    with isolated_worker_standard_input(), redirect_stdout(sys.stderr):
        asyncio.run(run())
