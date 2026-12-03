"""Exercise an actual frozen backend without a developer runtime on its PATH.

The Python interpreter running this checker only creates fixtures and drives
HTTP. The tested executable receives its own isolated working directory and
environment, and must start both the server and real spawned scientific jobs.
No existing environment files or application credentials are inspected.
"""

from __future__ import annotations

import argparse
import importlib.util
import json
import os
from pathlib import Path
import platform
import re
import secrets
import signal
import socket
import subprocess
import sys
import time

from astropy.io import fits
import httpx
import numpy as np
import psutil

ROOT = Path(__file__).resolve().parents[1]


def wait_for(operation, predicate, description, timeout=120):
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        value = operation()
        if predicate(value):
            return value
        time.sleep(0.05)
    raise AssertionError(f"Timed out waiting for {description}")


def process_identity(process):
    return {"pid": process.pid, "created_at": process.create_time()}


def live_owned_children(identities):
    remaining = []
    for identity in identities:
        try:
            process = psutil.Process(identity["pid"])
            if (
                process.create_time() == identity["created_at"]
                and process.status() != psutil.STATUS_ZOMBIE
            ):
                remaining.append(process.pid)
        except psutil.NoSuchProcess:
            pass
    return remaining


def stop_frozen_server(process, executable, identities):
    """Require an observed normal exit and an empty owned process group."""
    root = psutil.Process(process.pid)
    identity = process_identity(root)
    actual_executable = Path(root.exe()).resolve(strict=True)
    assert actual_executable == executable.resolve(strict=True), (
        f"Expected bundled backend process, found {actual_executable}"
    )
    process.terminate()
    exit_code = process.wait(timeout=20)
    assert exit_code == 0, f"Unexpected backend exit code {exit_code}"

    def remaining():
        alive = set(live_owned_children(identities))
        for child in psutil.process_iter(attrs=["pid", "status"]):
            try:
                if (
                    os.getpgid(child.pid) == process.pid
                    and child.info["status"] != psutil.STATUS_ZOMBIE
                ):
                    alive.add(child.pid)
            except (ProcessLookupError, PermissionError, psutil.NoSuchProcess):
                pass
        return sorted(alive)

    survivors = wait_for(
        remaining, lambda value: not value, "owned frozen process cleanup", 20
    )
    child_identities = sorted(
        {(item["pid"], item["created_at"]) for item in identities}
    )
    return {
        "root": {**identity, "executable": str(actual_executable)},
        "exit_code": exit_code,
        "captured_owned_children": [
            {"pid": pid, "created_at": created_at}
            for pid, created_at in child_identities
        ],
        "remaining_owned_children": survivors,
    }


def create_fixture(destination):
    spec = importlib.util.spec_from_file_location(
        "workspace_fixture", ROOT / "e2e/create_workspace_fixture.py"
    )
    fixture = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(fixture)
    fixture.create_fixture(destination)
    # A fine synthetic instrument clock also permits a substantial cancellation
    # workload without manufacturing millions of input photons.
    with fits.open(destination, mode="update") as document:
        document["EVENTS"].header["TIMEDEL"] = 1 / 16_384
        for hdu in document:
            hdu.add_checksum()
        document.flush(output_verify="exception")


def check_backend(executable: Path, output: Path):
    if sys.platform not in {"darwin", "linux"}:
        raise ValueError("The packaged-beta smoke currently certifies POSIX hosts")
    executable = executable.resolve(strict=True)
    receipt = json.loads((executable.parent / "build-receipt.json").read_text())
    assert receipt["platform"] == sys.platform, "Frozen platform must match host"
    assert receipt["architecture"] == platform.machine(), "Frozen CPU must match host"
    output.mkdir(parents=True, exist_ok=False)
    isolated = output / "isolated-working-directory"
    isolated.mkdir()
    empty_path = output / "empty-path"
    empty_path.mkdir()
    cache = isolated / "cache"
    cache.mkdir()
    observation = output / "synthetic-observation.evt"
    create_fixture(observation)
    version = json.loads((ROOT / "package.json").read_text())["version"]
    # These are generated test-only credentials. Neither values nor headers are
    # written to logs or reports, and no developer environment is inherited.
    session = secrets.token_urlsafe(48)
    issuer = secrets.token_urlsafe(48)
    environment = {
        "PATH": str(empty_path),
        "MPLBACKEND": "Agg",
        "MPLCONFIGDIR": str(cache / "matplotlib"),
        "XDG_CACHE_HOME": str(cache),
        "NUMBA_CACHE_DIR": str(cache / "numba"),
        "STINGRAY_BACKEND_SESSION_SECRET": session,
        "STINGRAY_FILE_GRANT_SECRET": issuer,
        "STINGRAY_EXPLORER_VERSION": version,
    }
    checks = []
    identities = []
    process = None
    log = output / "backend.log"

    def record(name, **details):
        checks.append({"name": name, "status": "passed", **details})
        print(f"PASS {name}", flush=True)

    try:
        with log.open("w") as stream:
            # Avoid the desktop's default port when this check runs beside
            # independent acceptance. Only our child announces readiness after
            # successfully binding; a competing bind fails closed.
            with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as candidate:
                candidate.bind(("127.0.0.1", 0))
                requested_port = candidate.getsockname()[1]
            process = subprocess.Popen(
                [str(executable), str(requested_port)],
                cwd=isolated,
                env=environment,
                stdout=stream,
                stderr=subprocess.STDOUT,
                start_new_session=True,
            )

            def announced_port():
                assert process.poll() is None, "Frozen backend exited before readiness"
                match = re.search(
                    r"^BACKEND_PORT:(\d+)$", log.read_text(), re.MULTILINE
                )
                return int(match.group(1)) if match else None

            port = wait_for(
                announced_port, lambda value: value is not None, "frozen listener", 240
            )
            with httpx.Client(
                base_url=f"http://127.0.0.1:{port}",
                headers={"x-stingray-session": session},
                timeout=120,
                trust_env=False,
            ) as client:

                def ready():
                    try:
                        return client.get("/health").status_code == 200
                    except httpx.TransportError:
                        return False

                wait_for(ready, bool, "authenticated server startup", 240)
                record("frozen backend starts with empty PATH and isolated cwd")
                unauthenticated = httpx.get(
                    f"http://127.0.0.1:{port}/api/projects/status", trust_env=False
                )
                assert unauthenticated.status_code == 401
                record("state routes retain session authentication")

                def post(path, body):
                    response = client.post(path, json=body)
                    response.raise_for_status()
                    payload = response.json()
                    assert payload.get("success"), payload.get("message", path)
                    return payload.get("data")

                def grant(path, access):
                    granted = client.post(
                        "/internal/file-grants/issue",
                        json={"path": str(path), "access": access},
                        headers={"x-stingray-grant-issuer": issuer},
                    )
                    granted.raise_for_status()
                    return granted.json()

                selected = grant(observation, "read")
                post(
                    "/api/data/load",
                    {
                        "file_path": selected["path"],
                        "file_grant": selected["grant"],
                        "name": "packaged_observation",
                        "fmt": "ogip",
                    },
                )
                record("real granted FITS import succeeds")
                parameters = {
                    "event_list_name": "packaged_observation",
                    "dt": 1 / 128,
                    "segment_size": 4.0,
                    "norm": "frac",
                }
                direct = post(
                    "/api/spectrum/dynamical-power-spectrum",
                    {**parameters, "output_name": "direct"},
                )
                submitted = post(
                    "/api/spectrum/dynamical-power-spectrum",
                    {**parameters, "output_name": "spawned", "background": True},
                )

                def job(job_id):
                    identities.extend(
                        process_identity(child)
                        for child in psutil.Process(process.pid).children(
                            recursive=True
                        )
                    )
                    response = client.get(f"/api/jobs/{job_id}")
                    response.raise_for_status()
                    return response.json()["data"]

                completed = wait_for(
                    lambda: job(submitted["job_id"]),
                    lambda value: (
                        value["status"] in {"completed", "failed", "cancelled"}
                    ),
                    "frozen scientific worker completion",
                    240,
                )
                assert completed["status"] == "completed", completed.get("error")
                result = client.get(f"/api/jobs/{submitted['job_id']}/result").json()
                assert result["success"], result.get("message")
                for field in ("freq", "time", "dyn_ps"):
                    np.testing.assert_array_equal(result["data"][field], direct[field])
                assert completed["partial_count"] >= 1
                record("real frozen spawn worker matches direct scientific arrays")
                destination = grant(output / "spawned-spectrum.hdf5", "write")
                exported = post(
                    "/api/utilities/io/export",
                    {
                        "object_type": "spectrum",
                        "object_name": "spawned",
                        "format": "hdf5",
                        "destination_path": destination["path"],
                        "destination_grant": destination["grant"],
                        "expected_result_id": result["data"]["result_id"],
                    },
                )
                assert exported["verified"] is True
                assert exported["result_id"] == result["data"]["result_id"]
                record("compiled HDF5 export round trip retains frozen worker identity")

                cancelled = post(
                    "/api/spectrum/dynamical-power-spectrum",
                    {
                        **parameters,
                        "dt": 1 / 16_384,
                        "segment_size": 8.0,
                        "output_name": "cancelled",
                        "background": True,
                    },
                )
                running = wait_for(
                    lambda: job(cancelled["job_id"]),
                    lambda value: (
                        value["progress"] >= 0.05
                        or value["status"] in {"completed", "failed", "cancelled"}
                    ),
                    "actual frozen cancellation worker startup",
                    240,
                )
                assert running["status"] == "running", running
                post(f"/api/jobs/{cancelled['job_id']}/cancel", {})
                stopped = wait_for(
                    lambda: job(cancelled["job_id"]),
                    lambda value: (
                        value["status"] in {"completed", "failed", "cancelled"}
                    ),
                    "frozen worker cancellation",
                )
                assert stopped["status"] == "cancelled", stopped
                products = client.get("/api/spectrum/").json()
                assert products["success"]
                assert "cancelled" not in {item["name"] for item in products["data"]}
                record("cancelling a running frozen worker publishes no result")

            identities.extend(
                process_identity(child)
                for child in psutil.Process(process.pid).children(recursive=True)
            )
            shutdown = stop_frozen_server(process, executable, identities)
            record(
                "graceful shutdown leaves no owned workers or resource tracker",
                shutdown=shutdown,
            )
        report = {
            "schema": "stingray-explorer.packaged-backend-smoke.v1",
            "status": "passed",
            "platform": platform.platform(),
            "backend_receipt": receipt,
            "checks": checks,
            "external_runtime_path": False,
            "remaining_owned_children": 0,
        }
        (output / "result.json").write_text(json.dumps(report, indent=2) + "\n")
        return report
    except BaseException as error:
        (output / "result.json").write_text(
            json.dumps(
                {"status": "failed", "checks": checks, "error": str(error)}, indent=2
            )
            + "\n"
        )
        raise
    finally:
        if process is not None:
            try:
                identities.extend(
                    process_identity(child)
                    for child in psutil.Process(process.pid).children(recursive=True)
                )
            except psutil.NoSuchProcess:
                pass
            try:
                os.killpg(process.pid, signal.SIGTERM)
            except ProcessLookupError:
                pass
            try:
                process.wait(timeout=5)
            except subprocess.TimeoutExpired:
                os.killpg(process.pid, signal.SIGKILL)
                process.wait(timeout=5)
            if live_owned_children(identities):
                try:
                    os.killpg(process.pid, signal.SIGKILL)
                except ProcessLookupError:
                    pass


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--executable", required=True, type=Path)
    parser.add_argument("--output", required=True, type=Path)
    arguments = parser.parse_args()
    check_backend(arguments.executable, arguments.output.resolve())


if __name__ == "__main__":
    main()
