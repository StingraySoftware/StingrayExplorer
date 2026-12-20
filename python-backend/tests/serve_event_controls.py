"""Private real EventList catalogue and selection routes for renderer controls."""

import asyncio
from contextlib import redirect_stdout
from copy import deepcopy
import hashlib
import json
import os
from pathlib import Path
import secrets
import socket
import sys

import numpy as np
import uvicorn
from astropy.io import fits
from fastapi import FastAPI, Request, Response

from routes.data_routes import (
    derive_deadtime,
    derive_filtered,
    derive_joined,
    derive_sorted,
    get_event_list_info,
    list_event_lists,
    preview_event_selection,
)
from services.data_service import DataService
from services.event_selection import EventSelectionError
from services.state_manager import StateManager
from services.utility_helpers import GrantedReadFile
from tests.mission_paths import MISSION_OBSERVATIONS
from tests.mission_rxte import load_observation


NUPATH = MISSION_OBSERVATIONS / "nustar" / "30001023002"
FIXTURES = Path(__file__).with_name("fixtures")
NUSHA = {
    "A": "16bb367ef24254782b87a1995da1d217be49ad0726f29d54d411467f9948c80a",
    "B": "1ce9a7e73f9f7a322cef97ebd8957f60578a9382a28d0aff97a56717b0f70496",
}


def load_nustar(service, module):
    filename = f"nu30001023002{module}01_cl.evt.gz"
    path = next(
        (p for p in (FIXTURES / filename, NUPATH / filename) if p.is_file()), None
    )
    if path is None:
        return
    assert hashlib.sha256(path.read_bytes()).hexdigest() == NUSHA[module]
    with fits.open(path) as hdus:
        assert all(hdu.verify_checksum() == hdu.verify_datasum() == 1 for hdu in hdus)
    with path.open("rb") as stream:
        result = service.load_event_list(
            str(path),
            f"fpm{module.lower()}",
            _file_source=GrantedReadFile(path, stream, path.stat().st_size),
        )
    assert result["success"], result


def observations():
    state = StateManager()
    load_observation(state, "m82")
    m82 = deepcopy(state.get_event_data("m82"))
    soft = m82.apply_mask(np.asarray(m82.pi < 64))
    hard = m82.apply_mask(np.asarray(m82.pi >= 64))
    no_pi = deepcopy(m82)
    no_pi.pi = None
    no_energy = deepcopy(m82)
    no_energy.energy = None
    service = DataService(state)
    load_nustar(service, "A")
    load_nustar(service, "B")
    originals = dict(state.get_event_data())
    originals.update(
        {
            "m82-soft": soft,
            "m82-hard": hard,
            "without-pi": no_pi,
            "without-energy": no_energy,
        }
    )
    return originals


def stable_state(state, originals):
    state.clear_all()
    for name, events in originals.items():
        state.add_event_data(name, deepcopy(events))


def selection_reference(state, name, low, high):
    events = state.get_event_data(name)
    if events is None or events.energy is None:
        raise ValueError("An actual calibrated source is required")
    energy = np.asarray(events.energy)
    mask = (energy >= low) & (energy < high)
    kept = energy[mask]
    detectors = getattr(events, "detector_id", None)
    return {
        "n_events": int(mask.sum()),
        "parent_n_events": len(events.time),
        "energy_coverage": [float(kept.min()), float(kept.max())]
        if len(kept)
        else None,
        "detector_coverage": np.unique(np.asarray(detectors)[mask]).tolist()
        if detectors is not None
        else None,
        "exposure": float(np.sum(np.diff(events.gti, axis=1))),
    }


async def run():
    originals = observations()
    state = StateManager()
    stable_state(state, originals)
    service = DataService(state)
    # Import the actual production selection error handler using fresh
    # child-only credentials. No caller credential is reused or inspected.
    session = secrets.token_urlsafe(32)
    grant = secrets.token_urlsafe(32)
    os.environ["STINGRAY_BACKEND_SESSION_SECRET"] = session
    os.environ["STINGRAY_FILE_GRANT_SECRET"] = grant
    from main import create_app

    production = create_app(session_secret=session, file_grant_secret=grant)
    app = FastAPI(docs_url=None, redoc_url=None, openapi_url=None)
    app.add_exception_handler(
        EventSelectionError, production.exception_handlers[EventSelectionError]
    )
    app.state.state_manager = state
    app.state.performance_monitor = None
    app.add_api_route("/api/data/", list_event_lists, methods=["GET"])
    app.add_api_route("/api/data/{name}", get_event_list_info, methods=["GET"])
    app.add_api_route(
        "/api/data/selection-preview", preview_event_selection, methods=["POST"]
    )
    app.add_api_route("/api/data/derived/filter", derive_filtered, methods=["POST"])
    app.add_api_route("/api/data/derived/join", derive_joined, methods=["POST"])
    app.add_api_route("/api/data/derived/sort", derive_sorted, methods=["POST"])
    app.add_api_route("/api/data/derived/deadtime", derive_deadtime, methods=["POST"])
    allowed_posts = {
        "/api/data/selection-preview",
        *(
            f"/api/data/derived/{operation}"
            for operation in ("filter", "join", "sort", "deadtime")
        ),
    }
    list_reads = 0
    submissions = []
    hold_list = False
    release = asyncio.Event()

    @app.middleware("http")
    async def restrict(request: Request, call_next):
        nonlocal list_reads, hold_list
        if (
            request.headers.get("host") != f"127.0.0.1:{port}"
            or "origin" in request.headers
        ):
            return Response(status_code=403)
        path = request.url.path
        if request.method == "POST":
            if (
                path not in allowed_posts
                or not 0 < int(request.headers.get("content-length", 0)) <= 4096
            ):
                return Response(status_code=403)
            submissions.append([path, await request.json()])
        elif request.method == "GET":
            if path == "/api/data/":
                list_reads += 1
            elif not path.startswith("/api/data/") or "/" in path.removeprefix(
                "/api/data/"
            ):
                return Response(status_code=403)
        else:
            return Response(status_code=403)
        response = await call_next(request)
        if hold_list and request.method == "GET" and path == "/api/data/":
            hold_list = False
            print(
                f"held catalogue {response.status_code}",
                file=sys.__stdout__,
                flush=True,
            )
            await release.wait()
        return response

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
                raise RuntimeError("Event control loopback did not start")
            await asyncio.sleep(0.01)
        print(port, file=sys.__stdout__, flush=True)
        try:
            while line := await asyncio.to_thread(sys.stdin.readline):
                command = line.strip()
                if command == "reset":
                    stable_state(state, originals)
                    list_reads = 0
                    submissions.clear()
                    reply = "reset"
                elif command == "empty":
                    state.clear_all()
                    reply = "empty"
                elif command == "damage-catalogue":
                    damaged = deepcopy(originals["m82"])
                    # Intentionally corrupt a genuine record to exercise the
                    # production listing-error response, then discard it.
                    damaged.time = None
                    state.add_event_data("damaged", damaged)
                    result = service.list_event_lists()
                    assert not result["success"], result
                    reply = result["error"] or result["message"]
                elif command == "requests":
                    reply = json.dumps(
                        {"list_reads": list_reads, "submissions": submissions}
                    )
                elif command == "hold-list":
                    release.clear()
                    hold_list = True
                    reply = "armed"
                elif command == "release":
                    hold_list = False
                    release.set()
                    reply = "released"
                elif command == "replace-m82":
                    state.add_event_data("m82", deepcopy(originals["m82-soft"]))
                    reply = state.get_event_identity("m82")
                elif command == "legacy-m82":
                    # Replay legacy absent identity metadata with the actual
                    # measured event data and ordinary registered list route.
                    state.add_event_data_with_identity(
                        "m82", deepcopy(originals["m82"]), None
                    )
                    reply = "legacy"
                elif command == "identify-m82":
                    state.add_event_data("m82", deepcopy(originals["m82"]))
                    reply = state.get_event_identity("m82")
                elif command.startswith("remove "):
                    assert state.remove_event_data(command.partition(" ")[2])
                    reply = "removed"
                elif command.startswith("reference "):
                    _, name, low, high = command.split()
                    reply = json.dumps(
                        selection_reference(state, name, float(low), float(high))
                    )
                else:
                    raise ValueError(f"Unknown event control command {command!r}")
                print(reply, file=sys.__stdout__, flush=True)
        finally:
            release.set()
            server.should_exit = True
            await running


if __name__ == "__main__":
    with redirect_stdout(sys.stderr):
        asyncio.run(run())
