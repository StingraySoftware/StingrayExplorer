"""Private loopback assessment controls over measured RXTE M82 photons."""

import asyncio
from contextlib import redirect_stdout
from copy import deepcopy
import json
import socket
import sys
import time

from fastapi import FastAPI, Request, Response
import uvicorn

from routes.assessment_routes import router as assessment_routes
from routes.job_routes import cancel_job, get_job, get_job_result
from services.assessment_service import AssessmentService
from services.data_service import DataService
from services.job_manager import JobManager
from services.job_memory import JobMemoryBudget
from services.modeling_service import ModelingService
from services.posterior_service import PosteriorService
from services.spectrum_service import SpectrumService
from tests.mission_worker_stdio import isolated_worker_standard_input
from tests.mission_assessment import assessment_fits


def _success(result):
    assert result["success"], result
    return result["data"]


def assessment_workspace():
    """Use published fit and posterior records, never fabricated catalogue entries."""
    state = assessment_fits()
    model = ModelingService(state)
    sampler = PosteriorService(state)
    spectrum_service = SpectrumService(state)
    null_fit = state.get_analysis_result("null_fit")
    null_request = null_fit["settings"]["requested"]
    alternative = state.get_analysis_result("alternative_fit")
    alternative_request = alternative["settings"]["requested"]
    _success(
        model.fit(dict(null_request, output_name="peer_null_fit", background=False))
    )
    fixed_parameters = dict(alternative_request["parameters"])
    fixed_centroid = fixed_parameters["lorentzian_frequency"]["value"]
    fixed_parameters["lorentzian_frequency"] = {
        "value": fixed_centroid,
        "lower": fixed_centroid,
        "upper": fixed_centroid,
        "fixed": True,
    }
    _success(
        model.fit(
            dict(
                alternative_request,
                output_name="fixed_template",
                parameters=fixed_parameters,
                background=False,
            )
        )
    )
    posterior_request = {
        "fit_name": "null_fit",
        "expected_fit_id": null_fit["result_id"],
        "output_name": "null_posterior",
        "priors": {"noise": {"kind": "log_uniform", "lower": 0.5, "upper": 5.0}},
        "walkers": 8,
        "warmup_steps": 500,
        "sample_steps": 5000,
        "seed": 2026111506,
        "predictive_draws": 32,
        "background": False,
    }
    full = _success(sampler.sample(posterior_request))
    assert (
        full["diagnostics"]["status"] == "adequate" and full["diagnostics"]["reliable"]
    )
    short = _success(
        sampler.sample(
            dict(
                posterior_request,
                output_name="short_posterior",
                walkers=4,
                warmup_steps=20,
                sample_steps=40,
            )
        )
    )
    assert not short["diagnostics"]["reliable"]

    # A real fit remains in the catalogue after its original spectrum is
    # withdrawn, with a reason supplied by the production eligibility check.
    detached = _success(
        spectrum_service.create_averaged_power_spectrum(
            "events",
            dt=0.125,
            segment_size=8,
            norm="leahy",
            output_name="withdrawn_spectrum",
        )
    )
    _success(
        model.fit(
            dict(
                null_request,
                name="withdrawn_spectrum",
                expected_result_id=detached["result_id"],
                output_name="withdrawn_null_fit",
                background=False,
            )
        )
    )
    assert state.remove_spectrum_data("withdrawn_spectrum")

    # The 1/4096 s bins are aligned to the measured photons' 2^-20 s clock.
    # The declared 0.125–1024.125 Hz band contains 8,193 original centers.
    high = _success(
        spectrum_service.create_averaged_power_spectrum(
            "events",
            dt=1 / 4096,
            segment_size=8,
            norm="leahy",
            output_name="wide_spectrum",
        )
    )
    _success(
        model.fit(
            dict(
                null_request,
                name="wide_spectrum",
                expected_result_id=high["result_id"],
                output_name="wide_null_fit",
                min_freq=0.125,
                max_freq=1024.125,
                background=False,
            )
        )
    )
    assert len(state.get_analysis_result("wide_null_fit")["freq"]) == 8193

    catalog = _success(AssessmentService(state).list_inputs())
    fits = {item["name"]: item for item in catalog["fits"]}
    posteriors = {item["name"]: item for item in catalog["posteriors"]}
    assert all(
        fits[name]["eligible"]
        for name in ("null_fit", "peer_null_fit", "alternative_fit", "fixed_template")
    )
    assert not fits["withdrawn_null_fit"]["eligible"]
    assert not fits["wide_null_fit"]["eligible"]
    assert (
        posteriors["null_posterior"]["eligible"]
        and not posteriors["short_posterior"]["eligible"]
    )
    return state


async def run():
    state = assessment_workspace()
    budget = JobMemoryBudget(1, budget_bytes=1024**3)
    manager = JobManager(state, DataService(state), max_workers=1, memory_budget=budget)
    app = FastAPI(docs_url=None, redoc_url=None, openapi_url=None)
    app.state.state_manager = state
    app.state.job_manager = manager
    app.state.performance_monitor = None
    app.include_router(assessment_routes, prefix="/api/modeling")
    app.add_api_route("/api/jobs/{job_id}", get_job, methods=["GET"])
    app.add_api_route("/api/jobs/{job_id}/result", get_job_result, methods=["GET"])
    app.add_api_route("/api/jobs/{job_id}/cancel", cancel_job, methods=["POST"])
    submissions = []
    hold_result = False
    release = asyncio.Event()
    memory_release = None
    replaced = {}

    @app.middleware("http")
    async def restrict(request: Request, call_next):
        nonlocal hold_result
        if (
            request.headers.get("host") != f"127.0.0.1:{port}"
            or "origin" in request.headers
        ):
            return Response(status_code=403)
        path = request.url.path
        if path.startswith("/api/jobs/"):
            parts = path.split("/")[3:]
            if not parts or manager.get_job(parts[0]) is None:
                return Response(status_code=403)
            if (request.method, parts[1:]) not in (
                ("GET", []),
                ("GET", ["result"]),
                ("POST", ["cancel"]),
            ):
                return Response(status_code=403)
        elif request.method == "POST":
            if (
                path != "/api/modeling/assess"
                or not 0 < int(request.headers.get("content-length", 0)) <= 4096
            ):
                return Response(status_code=403)
            submissions.append(await request.json())
        elif request.method != "GET" or not (
            path in ("/api/modeling/assessment/inputs", "/api/modeling/assessments")
            or path.startswith("/api/modeling/assessments/")
        ):
            return Response(status_code=403)
        response = await call_next(request)
        if (
            hold_result
            and request.method == "GET"
            and path.startswith("/api/jobs/")
            and path.endswith("/result")
        ):
            hold_result = False
            print(
                f"held {path.split('/')[-2]} {response.status_code}",
                file=sys.__stdout__,
                flush=True,
            )
            await release.wait()
        return response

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
                    raise RuntimeError("Assessment loopback did not start")
                await asyncio.sleep(0.01)
            print(port, file=sys.__stdout__, flush=True)
            try:
                while command := await asyncio.to_thread(sys.stdin.readline):
                    action = command.strip()
                    if action == "submissions":
                        reply = json.dumps(submissions)
                    elif action == "hold-result":
                        release.clear()
                        hold_result = True
                        reply = "armed"
                    elif action == "release":
                        hold_result = False
                        release.set()
                        reply = "released"
                    elif action == "reserve-worker-memory" and memory_release is None:
                        deadline = time.monotonic() + 10
                        memory_release = await asyncio.to_thread(
                            budget.acquire_worker,
                            "assessment-test-reservation",
                            budget.worker_budget_bytes,
                            lambda: time.monotonic() >= deadline,
                        )
                        if memory_release is None:
                            raise RuntimeError("Could not reserve the worker budget")
                        reply = "memory reserved"
                    elif (
                        action == "release-worker-memory" and memory_release is not None
                    ):
                        memory_release()
                        memory_release = None
                        reply = "memory released"
                    elif action.startswith("replace "):
                        name = action.partition(" ")[2]
                        assert (
                            name in {"null_fit", "alternative_fit", "null_posterior"}
                            and name not in replaced
                        )
                        original = deepcopy(state.get_analysis_result(name))
                        replaced[name] = original
                        assert state.remove_analysis_result(name)
                        requested = dict(
                            original["settings"]["requested"], background=False
                        )
                        if name == "null_posterior":
                            requested["seed"] += 1
                            replacement = await asyncio.to_thread(
                                PosteriorService(state).sample, requested
                            )
                        else:
                            replacement = await asyncio.to_thread(
                                ModelingService(state).fit, requested
                            )
                        identity = _success(replacement)["result_id"]
                        assert identity != original["result_id"]
                        reply = identity
                    elif action.startswith("restore "):
                        name = action.partition(" ")[2]
                        original = replaced.pop(name)
                        assert state.remove_analysis_result(name)
                        state.add_analysis_result(name, original)
                        reply = original["result_id"]
                    else:
                        raise ValueError(f"Unknown control command: {action!r}")
                    print(reply, file=sys.__stdout__, flush=True)
            finally:
                release.set()
                server.should_exit = True
                await running
    finally:
        if memory_release is not None:
            memory_release()
        await asyncio.to_thread(manager.shutdown)


if __name__ == "__main__":
    with isolated_worker_standard_input(), redirect_stdout(sys.stderr):
        asyncio.run(run())
