"""Disposable loopback pulsar renderer backend with genuine measured observations."""

import asyncio
from contextlib import redirect_stdout
import socket
import sys

from fastapi import FastAPI, Request, Response
import uvicorn

from routes.data_routes import list_event_lists
from routes.job_routes import cancel_job, get_job, get_job_result, list_jobs
from routes.lightcurve_routes import list_lightcurves
from routes.pulsar_routes import fold_pulsar, get_pulsar_result, list_pulsar_results, pulsar_phaseogram, search_pulsar
from services.data_service import DataService
from services.job_manager import JobManager
from services.state_manager import StateManager
from tests.mission_nicer import load_observation as load_nicer
from tests.mission_nustar import EPOCH, FREQUENCY, magnetar_events


async def run():
    state = StateManager()
    state.add_event_data("magnetar", magnetar_events())
    load_nicer(state)
    identity = state.get_event_identity("magnetar")
    manager = JobManager(state, DataService(state), max_workers=1)
    app = FastAPI(docs_url=None, redoc_url=None, openapi_url=None)
    app.state.state_manager = state
    app.state.performance_monitor = None
    app.state.job_manager = manager
    app.add_api_route("/api/data/", list_event_lists, methods=["GET"])
    app.add_api_route("/api/lightcurve/", list_lightcurves, methods=["GET"])
    app.add_api_route("/api/jobs/", list_jobs, methods=["GET"])
    app.add_api_route("/api/jobs/{job_id}", get_job, methods=["GET"])
    app.add_api_route("/api/jobs/{job_id}/result", get_job_result, methods=["GET"])
    app.add_api_route("/api/jobs/{job_id}/cancel", cancel_job, methods=["POST"])
    app.add_api_route("/api/pulsar/search", search_pulsar, methods=["POST"])
    app.add_api_route("/api/pulsar/fold", fold_pulsar, methods=["POST"])
    app.add_api_route("/api/pulsar/phaseogram", pulsar_phaseogram, methods=["POST"])
    app.add_api_route("/api/pulsar/results", list_pulsar_results, methods=["GET"])
    app.add_api_route("/api/pulsar/results/{name}", get_pulsar_result, methods=["GET"])
    common = dict(
        event_list_name="magnetar", expected_event_list_id=identity,
        nbin=32, background=True,
    )
    epoch = EPOCH + ".000000000000001"
    expected_search = dict(
        common, output_name="nustar_search", reference_time=epoch,
        frequency_min=FREQUENCY - 60e-6, frequency_max=FREQUENCY + 60e-6,
        frequency_count=121, nharm=2, method="z2_n", refine_peak=True,
    )

    @app.middleware("http")
    async def restrict(request: Request, call_next):
        if request.headers.get("host") != f"127.0.0.1:{port}" or "origin" in request.headers:
            return Response(status_code=403)
        path = request.url.path
        if path.startswith("/api/jobs/") and path != "/api/jobs/":
            parts = path.split("/")[3:]
            if not parts or manager.get_job(parts[0]) is None:
                return Response(status_code=403)
            if request.method == "GET" and (len(parts) == 1 or parts[1:] == ["result"]):
                return await call_next(request)
            if request.method == "POST" and parts[1:] == ["cancel"]:
                return await call_next(request)
            return Response(status_code=403)
        if request.method == "POST":
            if not 0 < int(request.headers.get("content-length", 0)) <= 4096:
                return Response(status_code=403)
            if path == "/api/pulsar/search":
                accepted = expected_search
            elif path in ("/api/pulsar/fold", "/api/pulsar/phaseogram"):
                # The exact fitted frequency and original timing solution
                # must have come from this session's completed search.
                product = state.get_analysis_result("nustar_search")
                if not product or product.get("refinement", {}).get("status") != "fitted":
                    return Response(status_code=403)
                frequency = product["refinement"]["frequency"]
                if path.endswith("/fold"):
                    accepted = [
                        dict(common, output_name="nustar_fold", reference_time=epoch, frequency=frequency),
                        dict(common, output_name="nustar_default", reference_time=None, frequency=frequency),
                    ]
                else:
                    accepted = dict(common, output_name="nustar_phaseogram", reference_time=epoch, frequency=frequency, nt=20)
            else:
                return Response(status_code=403)
            if await request.json() not in (accepted if isinstance(accepted, list) else [accepted]):
                return Response(status_code=422)
        return await call_next(request)

    try:
        with socket.socket() as sock:
            requested_port = int(sys.argv[1]) if len(sys.argv) > 1 else 0
            if requested_port and not 1024 <= requested_port <= 65535:
                raise ValueError("Invalid local pulsar backend port")
            if sys.platform != "win32":
                sock.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
            sock.bind(("127.0.0.1", requested_port))
            port = sock.getsockname()[1]
            server = uvicorn.Server(uvicorn.Config(app, access_log=False, log_level="warning"))
            task = asyncio.create_task(server.serve(sockets=[sock]))
            while not server.started:
                if task.done():
                    await task
                    raise RuntimeError("NuSTAR renderer backend did not start")
                await asyncio.sleep(.01)
            print(port, file=sys.__stdout__, flush=True)
            try:
                await asyncio.to_thread(sys.stdin.read)
            finally:
                server.should_exit = True
                await task
    finally:
        await asyncio.to_thread(manager.shutdown)


if __name__ == "__main__":
    # Keep stdout exclusively for the port handshake.
    with redirect_stdout(sys.stderr):
        asyncio.run(run())
