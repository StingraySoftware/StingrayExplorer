"""Run just the mission form routes on loopback for the renderer integration test."""

import asyncio
from contextlib import redirect_stdout
import json
from pathlib import Path
import socket
import sys

from fastapi import FastAPI, Request, Response
from stingray.varenergyspectrum import CovarianceSpectrum
import uvicorn

from routes.data_routes import list_event_lists
from routes.varenergy_routes import avg_covariance_spectrum
from services.state_manager import StateManager
from tests.mission_rxte import load_observation


async def run():
    # Keep the packaged app and its private workspace entirely separate.
    # Expose no file, job or management endpoints. Only the exact recorded
    # read-only requests with this session's observation ID are permitted.
    state = StateManager()
    load_observation(state)
    identity = state.get_event_identity("m82")
    root = Path(__file__).resolve().parents[2]
    saved = json.loads((root / "src/test/rxteAvgCovariance.json").read_bytes())
    allowed = [
        dict(saved[key]["request"], expected_dataset_id=identity)
        for key in ("default", "reference", "failed", "undefined", "single")
    ]
    app = FastAPI(docs_url=None, redoc_url=None, openapi_url=None)
    app.state.state_manager = state
    app.state.performance_monitor = None
    endpoint = "/api/varenergy/avg-covariance-spectrum"
    app.add_api_route("/api/data/", list_event_lists, methods=["GET"])
    app.add_api_route(endpoint, avg_covariance_spectrum, methods=["POST"])

    @app.middleware("http")
    async def restrict(request: Request, call_next):
        if (
            request.headers.get("host") != f"127.0.0.1:{port}"
            or "origin" in request.headers
        ):
            return Response(status_code=403)
        if request.method == "POST":
            if (
                request.url.path != endpoint
                or not 0 < int(request.headers.get("content-length", 0)) <= 4096
            ):
                return Response(status_code=403)
            if await request.json() not in allowed:
                return Response(status_code=422)
        return await call_next(request)

    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        port = sock.getsockname()[1]
        server = uvicorn.Server(
            uvicorn.Config(app, access_log=False, log_level="warning")
        )
        running = asyncio.create_task(server.serve(sockets=[sock]))
        while not server.started:
            if running.done():
                await running
                raise RuntimeError("Mission form service did not start")
            await asyncio.sleep(0.01)
        policy = (
            "threshold"
            if hasattr(CovarianceSpectrum, "check_phot_per_segment")
            else "legacy"
        )
        print(port, policy, file=sys.__stdout__, flush=True)
        try:
            # EOF also closes the listener if the test worker exits early.
            await asyncio.to_thread(sys.stdin.readline)
        finally:
            server.should_exit = True
            await running


if __name__ == "__main__":
    with redirect_stdout(sys.stderr):
        asyncio.run(run())
