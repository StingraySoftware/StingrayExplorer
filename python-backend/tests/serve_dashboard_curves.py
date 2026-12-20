"""Private source renderer route coverage over two real mission observations."""

import asyncio
from contextlib import redirect_stdout
from copy import deepcopy
import json
from pathlib import Path
import socket
import subprocess
import sys
from tempfile import TemporaryDirectory

import numpy as np
import uvicorn
from fastapi import FastAPI, Request, Response
from scipy.stats import poisson
from scipy.special import xlogy

from routes import (
    dashboard_routes,
    data_routes,
    job_routes,
    lightcurve_routes,
    modeling_routes,
    project_routes,
    result_routes,
)
from services.data_service import DataService
from services.job_manager import JobManager
from services.job_memory import JobMemoryBudget
from services.state_manager import StateManager
from tests.mission_worker_stdio import isolated_worker_standard_input
from tests.mission_dashboard import observations, independent_dashboard
from tests.mission_rxte import observed_window
from tests.mission_session import _start_session, grant
from tests.test_curve_likelihood import band_contrast

POST = {
    "/api/dashboard/run",
    "/api/dashboard/save",
    "/api/dashboard/open",
    "/api/dashboard/replay",
    "/api/projects/save",
    "/api/projects/open",
    "/api/data/selection-preview",
    "/api/lightcurve/from-event-list",
    "/api/lightcurve/weighted",
    "/api/modeling/lightcurve",
}
GET = {"/api/data/", "/api/lightcurve/", "/api/results/stored"}
FILES = {"config.json", "report.json", "dashboard.srproj", "replay.py"}


def references(inputs, gaussian, counting):
    m82 = inputs["M82"]
    edges = np.arange(65)
    counts = np.histogram(m82.time, edges, weights=m82.pi_contrast)[0]
    errors = np.sqrt(np.histogram(m82.time, edges, weights=m82.pi_contrast**2)[0])
    direct_events = deepcopy(m82)
    direct_events.pi_contrast_sq = direct_events.pi_contrast**2
    direct = direct_events.to_binned_timeseries(
        1.0, array_attrs=["pi_contrast", "pi_contrast_sq"]
    )
    np.testing.assert_array_equal(direct.time, edges[:-1] + 0.5)
    np.testing.assert_array_equal(direct.pi_contrast, counts)
    np.testing.assert_allclose(np.sqrt(direct.pi_contrast_sq), errors, rtol=1e-14)
    t = np.asarray(gaussian.time - gaussian.time[0], float)
    y = np.asarray(gaussian.counts / gaussian.dt, dtype=float)
    cov = np.diag(
        np.asarray(gaussian.counts_err / gaussian.dt, dtype=float) ** 2
    ) + 1.3**2 * np.exp(-np.abs(t[:, None] - t[None, :]) / 2.1)
    w = np.linalg.solve(cov, np.ones(len(y)))
    mean = w @ y / w.sum()
    root = np.linalg.cholesky(cov)
    resid = np.linalg.solve(root, y - mean)
    density = -0.5 * (np.log(2 * np.pi) + resid**2) - np.log(root.diagonal())
    n = np.asarray(counting.counts, dtype=float)
    p = float(n.mean())
    dt = float(counting.dt)
    mu = p / dt
    dev = p - n + xlogy(n, n / p)
    return {
        "dashboard": {
            name: independent_dashboard(events) for name, events in inputs.items()
        },
        "weighted": {
            "time": (edges[:-1] + 0.5).tolist(),
            "counts": counts.tolist(),
            "errors": errors.tolist(),
        },
        "ou": {
            "offset": t.tolist(),
            "rate": y.tolist(),
            "predicted_rate": (y - root.diagonal() * resid).tolist(),
            "mean_rate": float(mean),
            "mean_error": float(w.sum() ** -0.5),
            "residual": resid.tolist(),
            "log_likelihood": float(density.sum()),
            "log_density": density.tolist(),
        },
        "poisson": {
            "offset": (counting.time - counting.time[0]).astype(float).tolist(),
            "rate": (n / dt).tolist(),
            "predicted_rate": [mu] * len(n),
            "mean_rate": mu,
            "mean_error": float(np.sqrt(n.sum()) / (len(n) * dt)),
            "residual": (np.sign(n - p) * np.sqrt(2 * np.maximum(dev, 0))).tolist(),
            "log_likelihood": float(poisson.logpmf(n, p).sum()),
            "log_density": poisson.logpmf(n, p).tolist(),
        },
    }


async def run(directory):
    _start_session()
    state = StateManager()
    inputs = observations()
    m82 = inputs["M82"]
    m82.pi_contrast = (m82.pi.astype(float) - np.median(m82.pi)) / 4
    for name, events in inputs.items():
        state.add_event_data(name, events)
    gaussian = band_contrast(0.125)
    counting = observed_window(((0, 8),)).to_lc(dt=0.25)
    state.add_lightcurve_data("contrast", gaussian)
    state.add_lightcurve_data("counting", counting)
    reference = references(inputs, gaussian, counting)
    manager = JobManager(
        state,
        DataService(state),
        max_workers=1,
        memory_budget=JobMemoryBudget(1, budget_bytes=1024**3),
    )
    app = FastAPI(docs_url=None, redoc_url=None, openapi_url=None)
    app.state.state_manager = state
    app.state.job_manager = manager
    app.state.performance_monitor = None
    for prefix, module in (
        ("dashboard", dashboard_routes),
        ("lightcurve", lightcurve_routes),
        ("modeling", modeling_routes),
        ("projects", project_routes),
        ("results", result_routes),
    ):
        app.include_router(module.router, prefix="/api/" + prefix)
    app.add_api_route("/api/data/", data_routes.list_event_lists, methods=["GET"])
    app.add_api_route(
        "/api/data/selection-preview",
        data_routes.preview_event_selection,
        methods=["POST"],
    )
    app.add_api_route("/api/jobs/{job_id}", job_routes.get_job, methods=["GET"])
    app.add_api_route(
        "/api/jobs/{job_id}/result", job_routes.get_job_result, methods=["GET"]
    )
    app.add_api_route(
        "/api/jobs/{job_id}/cancel", job_routes.cancel_job, methods=["POST"]
    )
    requests = []

    @app.middleware("http")
    async def restrict(request: Request, call_next):
        path = request.url.path
        if (
            request.headers.get("host") != f"127.0.0.1:{port}"
            or "origin" in request.headers
        ):
            return Response(status_code=403)
        if path.startswith("/api/jobs/"):
            parts = path.split("/")[3:]
            if (
                not parts
                or manager.get_job(parts[0]) is None
                or (request.method, parts[1:])
                not in (
                    ("GET", []),
                    ("GET", ["result"]),
                    ("POST", ["cancel"]),
                )
            ):
                return Response(status_code=403)
        elif (
            request.method == "POST"
            and path in POST
            and 0 < int(request.headers.get("content-length", 0)) <= 6 * 1024**2
        ):
            requests.append(path)
        elif request.method != "GET" or path not in GET:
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
                    raise RuntimeError("Dashboard loopback did not start")
                await asyncio.sleep(0.01)
            print(port, file=sys.__stdout__, flush=True)
            try:
                while command := await asyncio.to_thread(sys.stdin.readline):
                    action = command.strip()
                    if action == "reference":
                        reply = reference
                    elif action == "requests":
                        reply = requests
                    elif action.startswith("grant "):
                        _, name, access = action.split()
                        assert name in FILES and access in {"read", "write"}
                        path = directory / name
                        reply = {"path": str(path), "grant": grant(path, access)}
                    elif action == "verify-exported":
                        run = await asyncio.to_thread(
                            subprocess.run,
                            [
                                sys.executable,
                                "-I",
                                "-B",
                                directory / "replay.py",
                                Path(__file__).resolve().parents[1],
                                directory / "dashboard.srproj",
                            ],
                            cwd=directory,
                            capture_output=True,
                            text=True,
                            timeout=60,
                            check=False,
                        )
                        assert run.returncode == 0, run.stderr
                        reply = {
                            "output": run.stdout,
                            "report": json.loads(
                                (directory / "report.json").read_bytes()
                            ),
                        }
                    elif action == "empty-workspace":
                        state.clear_all()
                        reply = "cleared"
                    elif action == "weighted-errors":
                        curve = state.get_lightcurve_data("weighted_m82")
                        reply = {
                            "errors": curve.counts_err.tolist(),
                            "id": state.get_lightcurve_identity("weighted_m82"),
                        }
                    elif action == "replace-contrast":
                        state.add_lightcurve_data("contrast", band_contrast(90))
                        reply = state.get_lightcurve_identity("contrast")
                    else:
                        raise ValueError(f"Unknown control command: {action!r}")
                    print(
                        json.dumps(reply, allow_nan=False),
                        file=sys.__stdout__,
                        flush=True,
                    )
            finally:
                server.should_exit = True
                await running
    finally:
        manager.shutdown()


if __name__ == "__main__":
    with (
        isolated_worker_standard_input(),
        TemporaryDirectory(prefix="dashboard-renderer-") as temporary,
        redirect_stdout(sys.stderr),
    ):
        asyncio.run(run(Path(temporary)))
