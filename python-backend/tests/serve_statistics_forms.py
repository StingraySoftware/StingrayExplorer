"""Constrained real loopback routes for measured scalar and colour forms."""

import asyncio
from contextlib import redirect_stdout
import json
from pathlib import Path
import socket
import sys

from fastapi import FastAPI, Request, Response
import uvicorn

from routes.data_routes import list_event_lists
from routes.statistics_routes import router as statistics_routes
from routes.timing_routes import calculate_power_colors
from services.state_manager import StateManager
from tests.test_nicer_positive_power_colors import NAME, measured_events, requests


async def run():
    mode = sys.argv[1]
    assert mode in {"statistics", "colors"}
    state = StateManager()
    app = FastAPI(docs_url=None, redoc_url=None, openapi_url=None)
    app.state.state_manager = state
    app.state.performance_monitor = None
    statistics = "/api/utilities/statistics/"
    allowed = {}
    if mode == "statistics":
        capture = json.loads(
            (
                Path(__file__).parents[2] / "src/test/missionStatisticsWorkbench.json"
            ).read_bytes()
        )
        app.include_router(statistics_routes, prefix=statistics.rstrip("/"))
        for case in capture["cases"].values():
            allowed.setdefault(statistics + case["route"], []).append(case["request"])
        # A finite raw field whose multiplication by the declared averaging
        # does not fit binary64 exercises a genuine scientific-domain refusal.
        allowed[statistics + "pds/evaluate"].append(
            dict(capture["cases"]["pds_eval"]["request"], power=1e308)
        )
    else:
        state.add_event_data(NAME, measured_events())
        app.add_api_route("/api/data/", list_event_lists, methods=["GET"])
        app.add_api_route(
            "/api/timing/power-colors", calculate_power_colors, methods=["POST"]
        )
        exact = json.loads(json.dumps(requests(state)))
        allowed["/api/timing/power-colors"] = [exact]
    hold = False
    release = asyncio.Event()
    submissions = 0

    @app.middleware("http")
    async def restrict(request: Request, call_next):
        nonlocal hold, submissions
        if (
            request.headers.get("host") != f"127.0.0.1:{port}"
            or "origin" in request.headers
        ):
            return Response(status_code=403)
        if request.method == "POST":
            if not 0 < int(request.headers.get("content-length", 0)) <= 4096:
                return Response(status_code=403)
            if await request.json() not in allowed.get(request.url.path, []):
                return Response(status_code=422)
            submissions += 1
            response = await call_next(request)
            if hold and request.url.path == statistics + "gaussian":
                hold = False
                print("response held", file=sys.__stdout__, flush=True)
                await release.wait()
            return response
        return await call_next(request)

    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        port = sock.getsockname()[1]
        server = uvicorn.Server(
            uvicorn.Config(app, access_log=False, log_level="warning")
        )
        serving = asyncio.create_task(server.serve(sockets=[sock]))
        while not server.started:
            if serving.done():
                await serving
                raise RuntimeError("Measured statistics server failed to start")
            await asyncio.sleep(0.01)
        print(port, file=sys.__stdout__, flush=True)
        try:
            while command := await asyncio.to_thread(sys.stdin.readline):
                action = command.strip()
                if action == "hold-gaussian" and mode == "statistics":
                    release.clear()
                    hold = True
                    print("armed", file=sys.__stdout__, flush=True)
                elif action == "release":
                    hold = False
                    release.set()
                elif action == "count":
                    print(f"submissions {submissions}", file=sys.__stdout__, flush=True)
                else:
                    raise ValueError("Unexpected renderer control command")
        finally:
            release.set()
            server.should_exit = True
            await serving


if __name__ == "__main__":
    with redirect_stdout(sys.stderr):
        asyncio.run(run())
