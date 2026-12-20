"""Private loopback for the real grouped posterior renderer regression."""

import asyncio
from contextlib import redirect_stdout
import socket
import sys

from fastapi import FastAPI, Request, Response
import uvicorn

from routes.job_routes import get_job, get_job_result
from routes.posterior_routes import (
    get_psd_posterior,
    list_posterior_fit_inputs,
    list_psd_posteriors,
    sample_psd_posterior,
)
from services.data_service import DataService
from services.job_manager import JobManager
from services.posterior_service import PosteriorService
from tests.mission_worker_stdio import isolated_worker_standard_input
from tests.mission_grouped_psd import fit_grouped, posterior_request


async def run():
    state, fit, _ = fit_grouped(0.2, True)
    sampling = dict(
        posterior_request(fit, steps=40),
        walkers=4,
        warmup_steps=20,
        output_name="grouped-ui",
        background=True,
    )
    reference = PosteriorService(state).sample(
        dict(sampling, output_name="reference", background=False)
    )
    assert reference["success"], reference
    reference_id = reference["data"]["result_id"]
    manager = JobManager(state, DataService(state), max_workers=1)
    app = FastAPI(docs_url=None, redoc_url=None, openapi_url=None)
    app.state.state_manager = state
    app.state.job_manager = manager
    app.state.performance_monitor = None
    prefix = "/api/modeling/"
    app.add_api_route(
        prefix + "posterior/fits", list_posterior_fit_inputs, methods=["GET"]
    )
    app.add_api_route(prefix + "posteriors", list_psd_posteriors, methods=["GET"])
    app.add_api_route(prefix + "posteriors/{name}", get_psd_posterior, methods=["GET"])
    app.add_api_route(prefix + "sample", sample_psd_posterior, methods=["POST"])
    app.add_api_route("/api/jobs/{job_id}", get_job, methods=["GET"])
    app.add_api_route("/api/jobs/{job_id}/result", get_job_result, methods=["GET"])

    @app.middleware("http")
    async def restrict(request: Request, call_next):
        if (
            request.headers.get("host") != f"127.0.0.1:{port}"
            or "origin" in request.headers
        ):
            return Response(status_code=403)
        path = request.url.path
        if request.method == "POST":
            if (
                path != prefix + "sample"
                or not 0 < int(request.headers.get("content-length", 0)) <= 4096
            ):
                return Response(status_code=403)
            if await request.json() != sampling:
                return Response(status_code=422)
        elif request.method == "GET":
            if path == prefix + "posteriors/reference":
                if request.query_params.get("expected_result_id") != reference_id:
                    return Response(status_code=403)
            elif path.startswith("/api/jobs/"):
                parts = path.split("/")[3:]
                if (
                    not parts
                    or manager.get_job(parts[0]) is None
                    or parts[1:] not in ([], ["result"])
                ):
                    return Response(status_code=403)
            elif path not in (prefix + "posterior/fits", prefix + "posteriors"):
                return Response(status_code=403)
        else:
            return Response(status_code=403)
        return await call_next(request)

    try:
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
                    raise RuntimeError("Grouped posterior loopback did not start")
                await asyncio.sleep(0.01)
            print(port, file=sys.__stdout__, flush=True)
            try:
                await asyncio.to_thread(sys.stdin.read)
            finally:
                server.should_exit = True
                await running
    finally:
        await asyncio.to_thread(manager.shutdown)


if __name__ == "__main__":
    with isolated_worker_standard_input(), redirect_stdout(sys.stderr):
        asyncio.run(run())
