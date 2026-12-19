"""Private API acceptance server for actual named and unnamed mission calculations."""

import asyncio
from contextlib import redirect_stdout
import json
from pathlib import Path
import socket
import sys

from fastapi import FastAPI, Request, Response
import uvicorn

from routes import correlation_routes, deadtime_routes, result_routes, varenergy_routes
from services.state_manager import StateManager
from tests.mission_astrosat import detector_pair
from tests.mission_rxte import load_observation
from tests.mission_session import _start_session
from tests.rxte_correlation_cases import correlation_cases


async def execute():
    root = Path(__file__).resolve().parents[2] / "src/test"
    state = StateManager()
    load_observation(state)
    identity = state.get_event_identity("m82")
    app = FastAPI(docs_url=None, redoc_url=None, openapi_url=None)
    app.state.state_manager = state
    app.state.performance_monitor = None
    inputs = {}

    for label, route, handler, capture in (
        ("rms", "rms-spectrum", varenergy_routes.rms_spectrum, "rxteRms"),
        ("lag", "lag-spectrum", varenergy_routes.lag_spectrum, "rxteLag"),
        ("excess", "excess-variance", varenergy_routes.excess_variance, "rxteVariance"),
        ("variable", "variable-energy-spectrum", varenergy_routes.variable_energy_spectrum, "rxteVariable"),
        ("covariance", "covariance-spectrum", varenergy_routes.covariance_spectrum, "rxteCovariance"),
        ("average", "avg-covariance-spectrum", varenergy_routes.avg_covariance_spectrum, "rxteAvgCovariance"),
        ("colours", "color-evolution", varenergy_routes.color_evolution, "rxteColor"),
    ):
        params = json.loads((root / (capture + ".json")).read_bytes())["default"]["request"]
        params["expected_dataset_id"] = identity
        inputs[label] = ("/api/varenergy/" + route, params)
        app.add_api_route(inputs[label][0], handler, methods=["POST"])

    # Independently measured disjoint bands from the same observation.
    correlations = correlation_cases(state)
    for label, handler in (("auto", correlation_routes.auto_correlation), ("cross", correlation_routes.cross_correlation)):
        inputs[label] = (f"/api/correlation/{label}-correlation", correlations[label])
        app.add_api_route(inputs[label][0], handler, methods=["POST"])

    # Separate physical LAXPC detector streams from the actual Crab observation.
    streams = dict(zip(("laxpc_1", "laxpc_2"), detector_pair(), strict=True))
    for name, photons in streams.items():
        state.add_event_data(name, photons)
    capture = json.loads((root / "crabDeadtime.json").read_bytes())["views"]
    for label, route, handler, view in (
        ("pds", "pds-correction", deadtime_routes.pds_correction, "Dead-time PDS Correction"),
        ("fad", "fad-correction", deadtime_routes.fad_correction, "FAD Correction"),
    ):
        params = capture[view]["resultInputs"].copy()
        params.pop("operation")
        params.pop("output_name")
        if label == "pds":
            params["expected_dataset_id"] = state.get_event_identity(params["event_list_name"])
        else:
            params["expected_dataset_ids"] = [state.get_event_identity(params[f"event_list_{i}_name"]) for i in (1, 2)]
        inputs[label] = ("/api/deadtime/" + route, params)
        app.add_api_route(inputs[label][0], handler, methods=["POST"])
    app.add_api_route("/api/results/stored", result_routes.list_stored_results, methods=["GET"])

    # Check the literal HTTP body from the production TypeScript client, not
    # the Pydantic-normalized model (where absent and null can coincide).
    allowed = {
        route: (params, dict(params, output_name=f"kept {label}"))
        for label, (route, params) in inputs.items()
    }

    @app.middleware("http")
    async def restrict(request: Request, call_next):
        if request.headers.get("host") != f"127.0.0.1:{port}" or "origin" in request.headers:
            return Response(status_code=403)
        route = request.url.path
        if request.method == "GET" and route == "/api/results/stored":
            return await call_next(request)
        if request.method != "POST" or route not in allowed:
            return Response(status_code=403)
        if await request.json() not in allowed[route]:
            return Response(status_code=422)
        return await call_next(request)

    with socket.socket() as listener:
        listener.bind(("127.0.0.1", 0))
        listener.listen()
        port = listener.getsockname()[1]
        server = uvicorn.Server(uvicorn.Config(app, log_level="warning", access_log=False, lifespan="off"))
        task = asyncio.create_task(server.serve(sockets=[listener]))
        try:
            while not server.started:
                if task.done():
                    await task
                    raise RuntimeError("Stored-request service stopped at startup")
                await asyncio.sleep(.01)
            print(json.dumps({"port": port, "inputs": {label: params for label, (_, params) in inputs.items()}}), file=sys.__stdout__, flush=True)
            await asyncio.to_thread(sys.stdin.read)
        finally:
            server.should_exit = True
            await task


if __name__ == "__main__":
    _start_session()
    with redirect_stdout(sys.stderr):
        asyncio.run(execute())
