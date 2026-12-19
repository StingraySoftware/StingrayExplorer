"""Private loopback project service using genuine RXTE observations and project grants."""

import asyncio
from contextlib import redirect_stdout
from hashlib import sha256
import json
from pathlib import Path
import socket
import sys
from tempfile import TemporaryDirectory

from fastapi import FastAPI, Request, Response
import numpy as np
import uvicorn

from routes.project_routes import router
from services.project_service import ProjectService
from services.spectrum_service import SpectrumService
from services.state_manager import StateManager
from tests.mission_rxte import observed_window
from tests.mission_session import _start_session, grant


def require(response):
    assert response["success"], response["message"]
    return response["data"]


def create_archive(directory, key, band, dt):
    """Use a genuine measured event selection and check the absolute FFT result."""
    state = StateManager()
    name = f"m82-{key}"
    output = f"power-{key}"
    events = observed_window(pi=band)
    state.add_event_data(name, events)
    inputs = {"event_list_name": name, "dt": dt, "norm": "leahy", "output_name": output}
    response = SpectrumService(state).create_power_spectrum(**inputs)
    spectrum = require(response)
    native = state.get_spectrum_data(output)
    edges = np.arange(0, 64 + dt, dt)
    counts = np.histogram(events.time, bins=edges)[0]
    expected = 2 * np.abs(np.fft.rfft(counts)[1:-1]) ** 2 / len(events.time)
    np.testing.assert_allclose(native.power, expected, rtol=2e-13, atol=1e-12)
    identity = native.result_identity
    assert spectrum["result_id"] == identity["result_id"]
    record = {
        "result": spectrum,
        "resultInputs": inputs,
        "resultIdentity": {
            "resultId": identity["result_id"],
            "backendGeneration": None,
            "backendSessionId": identity["backend_session_id"],
            "completedAt": identity["created_at"],
        },
        "warnings": response["warnings"],
        "stale": False,
    }
    workspace = {
        "version": 1,
        "fields": {"QuickLook/PowerSpectrum:dt": f"{dt} unfinished", "QuickLook/PowerSpectrum:eventList": name},
        "path": "/quicklook/power-spectrum",
    }
    path = directory / f"project-{key}.srproj"
    require(ProjectService(state).save(str(path), grant(path, "write"), {"Power Spectrum": record}, workspace))
    digest = sha256(path.read_bytes()).hexdigest()
    return path, {"record": record, "workspace": workspace, "digest": digest, "datasetId": state.get_event_identity(name)}


async def execute(directory):
    sources = {
        "a": create_archive(directory, "a", (0, 64), 0.125),
        "b": create_archive(directory, "b", (64, 256), 0.25),
    }
    state = StateManager()
    app = FastAPI()
    app.state.state_manager = state
    app.include_router(router, prefix="/api/projects")
    held = asyncio.Event()
    release = asyncio.Event()
    hold_next = False
    open_count = 0

    @app.middleware("http")
    async def restrict(request: Request, call_next):
        nonlocal hold_next, open_count
        if request.headers.get("host") != f"127.0.0.1:{port}" or "origin" in request.headers:
            return Response(status_code=403)
        route = request.url.path
        if request.method == "GET" and route == "/api/projects/status":
            return await call_next(request)
        if request.method != "POST" or route != "/api/projects/open":
            return Response(status_code=403)
        body = await request.json()
        allowed = {str(path) for path, _ in sources.values()}
        if body.get("file_path") not in allowed:
            return Response(status_code=403)
        open_count += 1
        response = await call_next(request)
        if hold_next:
            hold_next = False
            held.set()
            await asyncio.wait_for(release.wait(), 20)
        return response

    async def control(command):
        nonlocal hold_next
        action = command["action"]
        if action == "reset":
            assert not hold_next
            state.clear_all()
            return {"status": state.workspace_status(), "openCount": open_count}
        if action == "source":
            path, reference = sources[command["key"]]
            return {"source": {"path": str(path), "grant": grant(path, "read")}, **reference}
        if action == "hold-open":
            assert not hold_next
            held.clear()
            release.clear()
            hold_next = True
            return True
        if action == "wait-open":
            await asyncio.wait_for(held.wait(), 20)
            return True
        if action == "release-open":
            release.set()
            return True
        if action == "inspect":
            identities = {}
            for key, (path, reference) in sources.items():
                assert sha256(path.read_bytes()).hexdigest() == reference["digest"]
                stored = state.get_spectrum_data(f"power-{key}")
                if stored is not None:
                    identities[key] = {
                        "id": stored.result_identity["result_id"],
                        "source": state.get_event_identity(f"m82-{key}"),
                        "power": stored.power.tolist(),
                        "freq": stored.freq.tolist(),
                    }
            return {"openCount": open_count, "identities": identities, "status": state.workspace_status()}
        raise ValueError(f"Unknown control command: {action}")

    server = uvicorn.Server(uvicorn.Config(app, log_level="warning", access_log=False, lifespan="off"))
    with socket.socket() as listener:
        listener.bind(("127.0.0.1", 0))
        listener.listen()
        port = listener.getsockname()[1]
        task = asyncio.create_task(server.serve(sockets=[listener]))
        try:
            while not server.started:
                if task.done():
                    await task
                    raise RuntimeError("Private workspace service stopped at startup")
                await asyncio.sleep(.01)
            print(port, file=sys.__stdout__, flush=True)
            while line := await asyncio.to_thread(sys.stdin.readline):
                response = await control(json.loads(line))
                print(json.dumps(response, allow_nan=False), file=sys.__stdout__, flush=True)
        finally:
            release.set()
            server.should_exit = True
            await task


if __name__ == "__main__":
    _start_session()
    with TemporaryDirectory(prefix="stingray-project-commands-") as temp, redirect_stdout(sys.stderr):
        asyncio.run(execute(Path(temp)))
