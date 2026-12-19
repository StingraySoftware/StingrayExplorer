"""Private loopback GTI and Misc form acceptance over measured RXTE M82 data."""

import asyncio
from contextlib import redirect_stdout
import json
import socket
import sys

import numpy as np
import uvicorn
from astropy.stats import poisson_conf_interval
from fastapi import FastAPI, Request, Response
from stingray.utils import baseline_als, create_window, equal_count_energy_ranges

from routes import data_routes, gti_routes, misc_routes
from services.state_manager import StateManager
from tests.mission_rxte import observed_window
from tests.mission_utilities import measured_curve, measured_matrix, measured_energies


GTI = "/api/utilities/gti/"
MISC = "/api/utilities/misc/"
POST_ROUTES = {
    *(GTI + route for route in ("inspect", "validate", "set-operation", "bad-time-intervals",
                             "mask/preview", "mask/save", "segment/fixed", "segment/exposure")),
    *(MISC + route for route in ("rebin/linear", "rebin/logarithmic", "baseline", "window",
                              "sampling/optimal-bin-time", "sampling/nearest-power-of-two",
                              "sampling/segment-size", "errors/poisson", "errors/standard", "energy-ranges")),
}
GET_ROUTES = {"/api/data/", MISC + "capabilities"}


def _reference():
    x, counts, errors = measured_curve(8, 1)
    x_grid, counts_grid, errors_grid = measured_curve(20, 0.1)
    x_grid -= x_grid[0]
    matrix = measured_matrix(3, 2, 0.5).astype(float)
    energies = measured_energies(16)
    lower, upper = poisson_conf_interval(counts, interval="frequentist-confidence", sigma=1)
    corrected, baseline = baseline_als(x, counts, lam=1e11, p=0.001, niter=10, return_baseline=True)
    events = observed_window(((0, 10), (12, 20)))
    return {
        "x": x.tolist(), "counts": counts.tolist(), "errors": errors.tolist(),
        "grid_x": x_grid.tolist(), "grid_counts": counts_grid.tolist(), "grid_errors": errors_grid.tolist(),
        "matrix": matrix.tolist(), "mean": matrix.mean(axis=0).tolist(),
        "sem": (matrix.std(axis=0, ddof=1) / np.sqrt(len(matrix))).tolist(),
        "energies": energies.tolist(), "energy_edges": equal_count_energy_ranges(energies, 4).tolist(),
        "poisson": ((upper-lower)/2).tolist(), "corrected": corrected.tolist(),
        "baseline": baseline.tolist(), "blackmann": create_window(len(counts), "blackmann").tolist(),
        "time": events.time.astype(float).tolist(), "gti": events.gti.astype(float).tolist(),
        "mask": ((events.time >= 1) & (events.time < 10)).tolist(),
        "mjdref": float(events.mjdref),
    }


def _seed(state):
    for name in state.list_event_names():
        assert state.remove_event_data(name)
    state.add_event_data("obs1", observed_window(((0, 10), (12, 20))))
    state.add_event_data("existing", observed_window(((24, 26),)))


async def run():
    state = StateManager()
    _seed(state)
    reference = _reference()
    app = FastAPI(docs_url=None, redoc_url=None, openapi_url=None)
    app.state.state_manager = state
    app.state.performance_monitor = None
    app.include_router(gti_routes.router, prefix=GTI[:-1])
    app.include_router(misc_routes.router, prefix=MISC[:-1])
    app.add_api_route("/api/data/", data_routes.list_event_lists, methods=["GET"])
    requests = []
    hold = None
    release = asyncio.Event()
    release.set()

    @app.middleware("http")
    async def restrict(request: Request, call_next):
        nonlocal hold
        if request.headers.get("host") != f"127.0.0.1:{port}" or "origin" in request.headers:
            return Response(status_code=403)
        route = request.url.path
        if request.method == "POST":
            if route not in POST_ROUTES or not 0 < int(request.headers.get("content-length", 0)) <= 65536:
                return Response(status_code=403)
            requests.append({"path": route, "body": await request.json()})
        elif request.method == "GET" and route in GET_ROUTES:
            requests.append({"path": route, "body": None})
        else:
            return Response(status_code=403)
        response = await call_next(request)
        if hold == route:
            hold = None
            print(f"held {route} {response.status_code}", file=sys.__stdout__, flush=True)
            await asyncio.wait_for(release.wait(), timeout=30)
        return response

    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        port = sock.getsockname()[1]
        server = uvicorn.Server(uvicorn.Config(app, access_log=False, log_level="warning"))
        running = asyncio.create_task(server.serve(sockets=[sock]))
        while not server.started:
            if running.done():
                await running
                raise RuntimeError("Utility loopback service did not start")
            await asyncio.sleep(.01)
        print(port, file=sys.__stdout__, flush=True)
        try:
            while command := await asyncio.to_thread(sys.stdin.readline):
                action = command.strip()
                if action == "seed":
                    _seed(state)
                    requests.clear()
                    reply = "seeded"
                elif action == "clear":
                    for name in state.list_event_names():
                        assert state.remove_event_data(name)
                    reply = "cleared"
                elif action == "reference":
                    reply = json.dumps(reference, allow_nan=False)
                elif action == "submissions":
                    reply = json.dumps(requests, allow_nan=False)
                elif action == "replace-source":
                    state.add_event_data("obs1", observed_window(((30, 40),)))
                    reply = state.get_event_identity("obs1")
                elif action == "remove-source":
                    assert state.remove_event_data("obs1")
                    reply = "removed"
                elif action == "race-name":
                    assert state.add_event_data_if_absent("race-name", observed_window(((25, 27),)))
                    reply = "created"
                elif action.startswith("hold "):
                    hold = action.partition(" ")[2]
                    assert hold in POST_ROUTES | GET_ROUTES
                    release.clear()
                    reply = "armed"
                elif action == "release":
                    release.set()
                    hold = None
                    reply = "released"
                elif action == "derived-reference":
                    events = state.get_event_data("derived")
                    assert events is not None
                    reply = json.dumps({"time": events.time.astype(float).tolist(), "gti": events.gti.tolist(),
                                        "id": state.get_event_identity("derived")})
                elif action == "shutdown-listener":
                    server.should_exit = True
                    await running
                    reply = "listener closed"
                elif action == "dense-source":
                    events = observed_window(((0, 64),))
                    edges = np.linspace(0, 64, 2 * 5001 + 1)
                    gtis = np.column_stack((edges[::2][:-1], edges[::2][:-1] + (edges[1]-edges[0])/2))
                    index = np.searchsorted(gtis[:, 0], events.time, side="right") - 1
                    keep = (index >= 0) & (events.time < gtis[np.maximum(index, 0), 1])
                    selected = events.apply_mask(keep, inplace=False)
                    selected.gti = gtis
                    state.add_event_data("dense", selected)
                    reply = "dense"
                else:
                    raise ValueError(f"Unknown control command: {action!r}")
                print(reply, file=sys.__stdout__, flush=True)
        finally:
            release.set()
            server.should_exit = True
            await running


if __name__ == "__main__":
    with redirect_stdout(sys.stderr):
        asyncio.run(run())
