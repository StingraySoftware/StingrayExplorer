"""Private measured RXTE modeling service for fit and MCMC renderer checks."""

import asyncio
from contextlib import redirect_stdout
import json
import re
import socket
import sys

from fastapi import FastAPI, Request, Response
import numpy as np
from stingray import AveragedPowerspectrum
import uvicorn

from models.event_selection import EventSelection
from routes.job_routes import cancel_job, get_job, get_job_result
from routes.modeling_routes import compare_psd_fits, fit_psd, get_psd_fit, list_psd_fits, list_psd_inputs
from routes.posterior_routes import (
    get_psd_posterior, list_posterior_fit_inputs, list_psd_posteriors, sample_psd_posterior,
)
from services.data_service import DataService
from services.job_manager import JobManager
from services.modeling_service import ModelingService
from services.posterior_service import PosteriorService
from services.spectrum_service import SpectrumService
from services.state_manager import StateManager
from tests.mission_worker_stdio import isolated_worker_standard_input
from tests.mission_rxte import load_observation, reference_events


SPECTRUM = "original-averaged-psd"
PEER = "original-averaged-peer"


def parameter(value, lower, upper, fixed=False):
    return dict(value=value, lower=lower, upper=upper, fixed=fixed)


def create_spectrum(state, name, selection=None, *, dt=1 / 64, segment=4):
    result = SpectrumService(state).create_averaged_power_spectrum(
        "m82", dt=dt, segment_size=segment, norm="leahy", output_name=name,
        selection=selection,
    )
    assert result["success"], result
    stored = state.get_spectrum_data(name)
    observed = reference_events()
    if selection and selection.pi_range:
        lower, upper = selection.pi_range
        observed = observed.apply_mask((observed.pi >= lower) & (observed.pi < upper))
    direct = AveragedPowerspectrum.from_events(
        observed, dt=dt, segment_size=segment, norm="leahy", silent=True,
    )
    n = round(segment / dt)
    counts = np.diff(np.searchsorted(observed.time, observed.gti[0, 0] + np.arange(direct.m * n + 1) * dt))
    fft = np.fft.rfft(counts.reshape(direct.m, n), axis=1)[:, 1:-1]
    independent = 2 * np.sum(abs(fft)**2, axis=0) / counts.sum()
    assert stored.m == direct.m
    np.testing.assert_array_equal(stored.freq, np.fft.rfftfreq(n, dt)[1:-1])
    for value in (stored, direct):
        np.testing.assert_allclose(value.power, independent, rtol=2e-13, atol=1e-12)
        np.testing.assert_allclose(value.power_err, independent / np.sqrt(direct.m), rtol=2e-13, atol=1e-12)
    return stored


def make_fit(state, spectrum, name, **settings):
    source = state.get_spectrum_data(spectrum)
    request = dict(
        name=spectrum, expected_result_id=source.result_identity["result_id"],
        output_name=name, model="constant", parameters={"noise": parameter(2, 0.01, 10)},
        min_freq=float(source.freq[0]), max_freq=float(source.freq[-1]), starts=3, background=False,
    )
    result = ModelingService(state).fit({**request, **settings})
    assert result["success"], result
    assert result["data"]["convergence"]["success"], result["data"]["convergence"]
    return state.get_analysis_result(name)


def prepare_state():
    state = StateManager()
    load_observation(state, "m82")
    create_spectrum(state, SPECTRUM)
    create_spectrum(state, PEER, EventSelection(pi_range=(0, 64)))
    service = SpectrumService(state)
    rebinned = service.rebin_spectrum(SPECTRUM, 1.5, output_name="fractional-rebin")
    assert rebinned["success"], rebinned
    cross = service.create_cross_spectrum(
        "m82", "m82", 1 / 64, "leahy", "complex-spectrum",
        EventSelection(pi_range=(0, 64)), EventSelection(pi_range=(64, 256)),
    )
    assert cross["success"], cross
    make_fit(state, SPECTRUM, "stored-fit-a")
    make_fit(state, PEER, "stored-fit-b")
    make_fit(state, SPECTRUM, "all-fixed-fit", parameters={"noise": parameter(2, 2, 2, True)})
    create_spectrum(state, "stale-spectrum", EventSelection(pi_range=(64, 256)))
    make_fit(state, "stale-spectrum", "legacy-fit")
    assert state.remove_spectrum_data("stale-spectrum")
    make_fit(
        state, SPECTRUM, "complex-stored-fit", model="power_law_lorentzian_constant",
        min_freq=.5, max_freq=12.5,
        parameters={
            "noise": parameter(2, .01, 10),
            "continuum_amplitude": parameter(.2, .2, .2, True),
            "continuum_index": parameter(1, .1, 3),
            "lorentzian_amplitude": parameter(1, .01, 40),
            "lorentzian_frequency": parameter(5, 5, 5, True),
            "lorentzian_fwhm": parameter(.8, .05, 2),
        },
    )
    create_spectrum(state, "wide-spectrum", dt=1 / 1024, segment=64)
    make_fit(state, "wide-spectrum", "wide-fit", max_freq=312.5)
    assert len(state.get_analysis_result("wide-fit")["freq"]) == 20_000
    return state


async def run():
    state = prepare_state()
    manager = JobManager(state, DataService(state), max_workers=1)
    app = FastAPI(docs_url=None, redoc_url=None, openapi_url=None)
    app.state.state_manager = state
    app.state.job_manager = manager
    app.state.performance_monitor = None
    prefix = "/api/modeling/"
    routes = {
        "spectra": list_psd_inputs, "fits": list_psd_fits, "fits/{name}": get_psd_fit,
        "posterior/fits": list_posterior_fit_inputs, "posteriors": list_psd_posteriors,
        "posteriors/{name}": get_psd_posterior,
    }
    for path, operation in routes.items():
        app.add_api_route(prefix + path, operation, methods=["GET"])
    app.add_api_route(prefix + "fit", fit_psd, methods=["POST"])
    app.add_api_route(prefix + "sample", sample_psd_posterior, methods=["POST"])
    app.add_api_route(prefix + "compare", compare_psd_fits, methods=["POST"])
    app.add_api_route("/api/jobs/{job_id}", get_job, methods=["GET"])
    app.add_api_route("/api/jobs/{job_id}/result", get_job_result, methods=["GET"])
    app.add_api_route("/api/jobs/{job_id}/cancel", cancel_job, methods=["POST"])
    release = asyncio.Event()
    hold = None
    submissions = {"fit": [], "sample": [], "compare": []}

    @app.middleware("http")
    async def restrict(request: Request, call_next):
        nonlocal hold
        if request.headers.get("host") != f"127.0.0.1:{port}" or "origin" in request.headers:
            return Response(status_code=403)
        path = request.url.path
        if path.startswith("/api/jobs/"):
            parts = path.split("/")[3:]
            job = manager.get_job(parts[0]) if parts else None
            if job is None or not (
                request.method == "GET" and parts[1:] in ([], ["result"])
                or request.method == "POST" and parts[1:] == ["cancel"]
            ):
                return Response(status_code=403)
            response = await call_next(request)
            action = {"PSD model fit": "fit-result", "PSD posterior sampling": "sample-result"}.get(job.display_name)
            if hold is not None and hold == action and parts[1:] == ["result"]:
                hold = None
                print("held", action, response.status_code, file=sys.__stdout__, flush=True)
                await asyncio.wait_for(release.wait(), timeout=60)
            return response
        if request.method == "GET":
            if path in {prefix + item for item in routes if "{" not in item}:
                return await call_next(request)
            for kind in ("fits", "posteriors"):
                start = prefix + kind + "/"
                if path.startswith(start):
                    record = state.get_analysis_result(path.removeprefix(start))
                    if record and request.query_params.get("expected_result_id") == record["result_id"]:
                        return await call_next(request)
            return Response(status_code=403)
        if request.method != "POST" or path not in (prefix + "fit", prefix + "sample", prefix + "compare"):
            return Response(status_code=403)
        if not 0 < int(request.headers.get("content-length", 0)) <= 4096:
            return Response(status_code=403)
        body = await request.json()
        action = path.removeprefix(prefix)
        submissions[action].append(body)
        if not re.fullmatch(r"[a-z][a-z0-9_-]{0,63}", body.get("output_name", "")) or body.get("background") is not True:
            return Response(status_code=422)
        if action == "fit" and body.get("name") not in (SPECTRUM, PEER):
            return Response(status_code=422)
        if action == "sample":
            fit = state.get_analysis_result(body.get("fit_name"))
            if not fit:
                return Response(status_code=422)
            counts = [body.get(key) for key in ("walkers", "warmup_steps", "sample_steps")]
            if not all(type(count) is int and count > 0 for count in counts):
                return Response(status_code=422)
            walkers, warmup, steps = counts
            if walkers * (warmup + steps) * len(fit["freq"]) > 25_000_000:
                return Response(status_code=422)
        return await call_next(request)

    try:
        with socket.socket() as sock:
            sock.bind(("127.0.0.1", 0))
            port = sock.getsockname()[1]
            server = uvicorn.Server(uvicorn.Config(app, access_log=False, log_level="warning"))
            running = asyncio.create_task(server.serve(sockets=[sock]))
            while not server.started:
                if running.done():
                    await running
                    raise RuntimeError("Modeling form service stopped")
                await asyncio.sleep(.01)
            print(port, file=sys.__stdout__, flush=True)
            try:
                while command := await asyncio.to_thread(sys.stdin.readline):
                    action = command.strip()
                    if action == "submissions":
                        print(json.dumps(submissions), file=sys.__stdout__, flush=True)
                    elif action in ("fit-result", "sample-result"):
                        release.clear()
                        hold = action
                        print("armed", action, file=sys.__stdout__, flush=True)
                    elif action == "release":
                        release.set()
                        print("released", file=sys.__stdout__, flush=True)
                    elif action == "reset-hold":
                        hold = None
                        release.set()
                        print("reset", file=sys.__stdout__, flush=True)
                    elif action == "make-reference-posterior":
                        fit = state.get_analysis_result("stored-fit-a")
                        result = await asyncio.to_thread(PosteriorService(state).sample, dict(
                            fit_name="stored-fit-a", expected_fit_id=fit["result_id"],
                            output_name="reference-posterior", priors={"noise": {
                                "kind": "uniform", "lower": 0.01, "upper": 10,
                            }}, walkers=8, warmup_steps=400, sample_steps=4000,
                            seed=43, predictive_draws=64, background=False,
                        ))
                        assert result["success"], result
                        print("reference-ready", file=sys.__stdout__, flush=True)
                    elif action == "replace-fit":
                        assert state.remove_analysis_result("stored-fit-a")
                        make_fit(state, PEER, "stored-fit-a")
                        print("replaced", file=sys.__stdout__, flush=True)
                    elif action == "replace-spectrum":
                        assert state.remove_spectrum_data(SPECTRUM)
                        create_spectrum(state, SPECTRUM, EventSelection(pi_range=(64, 256)))
                        print("replaced", file=sys.__stdout__, flush=True)
                    else:
                        raise ValueError(f"Unknown modeling control {action}")
            finally:
                release.set()
                server.should_exit = True
                await running
    finally:
        await asyncio.to_thread(manager.shutdown)


if __name__ == "__main__":
    with isolated_worker_standard_input(), redirect_stdout(sys.stderr):
        asyncio.run(run())
