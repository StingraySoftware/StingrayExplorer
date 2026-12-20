"""Exercise an actual frozen backend without a developer runtime on its PATH.

The Python interpreter verifies a real observation and drives HTTP. The
tested executable receives its own isolated working directory and
environment, and must start both the server and real spawned scientific jobs.
No existing environment files or application credentials are inspected.
"""

from __future__ import annotations

import argparse
from hashlib import sha256
import json
import os
from pathlib import Path
import platform
import re
import secrets
import shutil
import signal
import socket
import subprocess
import sys
import time

from astropy import units as u
from astropy.table import Table
import httpx
import numpy as np
import psutil
from build_backend import validate_frozen_architecture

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


def stop_frozen_server(process, executable, identities, watched_parent=None):
    """Require an observed normal exit and no surviving owned children."""
    root = psutil.Process(process.pid)
    identity = process_identity(root)
    actual_executable = Path(root.exe()).resolve(strict=True)
    assert actual_executable == executable.resolve(strict=True), (
        f"Expected bundled backend process, found {actual_executable}"
    )
    if watched_parent is not None:
        # Windows does not deliver SIGTERM as a graceful Python signal.
        # Exercise the actual Electron parent-lifetime watchdog instead.
        watched_parent.stdin.close()
        assert watched_parent.wait(timeout=10) == 0
    else:
        process.terminate()
    exit_code = process.wait(timeout=20)
    assert exit_code == 0, f"Unexpected backend exit code {exit_code}"

    def remaining():
        alive = set(live_owned_children(identities))
        if sys.platform != "win32":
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
        "mechanism": "parent_watchdog" if watched_parent is not None else "sigterm",
        "captured_owned_children": [
            {"pid": pid, "created_at": created_at}
            for pid, created_at in child_identities
        ],
        "remaining_owned_children": survivors,
    }


def measured_observation(destination):
    sys.path.insert(0, str(ROOT / "python-backend"))
    try:
        from tests.mission_rxte import OBSERVATION, SHA256, reference_events

        measured = reference_events()
        shutil.copyfile(OBSERVATION, destination)
        assert sha256(destination.read_bytes()).hexdigest() == SHA256
    finally:
        sys.path.pop(0)
    return measured, SHA256


def check_measured_grid(measured, parameters, result):
    """Compare direct and independent Fourier calculations on the same GTI."""
    from stingray import DynamicalPowerspectrum

    dt = parameters["dt"]
    segment_size = parameters["segment_size"]
    direct = DynamicalPowerspectrum(
        measured.to_lc(dt), segment_size=segment_size, norm="frac"
    )
    bins = int(segment_size / dt)
    segments = int((measured.gti[0, 1] - measured.gti[0, 0]) / segment_size)
    times = measured.time - measured.gti[0, 0]
    counts = np.diff(np.searchsorted(times, np.arange(segments * bins + 1) * dt))
    blocks = counts.reshape(segments, bins)
    assert blocks.sum() == 3311
    expected = (
        2
        * dt
        * abs(np.fft.rfft(blocks, axis=1)[:, 1:-1]) ** 2
        / (bins * blocks.mean() ** 2)
    )
    np.testing.assert_array_equal(result["freq"], direct.freq)
    np.testing.assert_array_equal(result["time"], direct.time)
    np.testing.assert_allclose(result["dyn_ps"], direct.dyn_ps, rtol=2e-12, atol=2e-15)
    np.testing.assert_allclose(result["dyn_ps"], expected.T, rtol=2e-12, atol=2e-15)


def check_exported_grid(path, result):
    table = Table.read(path, format="hdf5", path="stingray_explorer/table")
    matrix = np.asarray(result["dyn_ps"])
    frequency_indices = np.asarray(table["frequency_index"], dtype=int)
    time_indices = np.asarray(table["time_index"], dtype=int)
    assert len(table) == matrix.size
    assert np.all((0 <= frequency_indices) & (frequency_indices < matrix.shape[0]))
    assert np.all((0 <= time_indices) & (time_indices < matrix.shape[1]))
    assert len(set(zip(frequency_indices, time_indices, strict=True))) == matrix.size
    reconstructed = np.empty_like(matrix)
    reconstructed[frequency_indices, time_indices] = table["power"]
    np.testing.assert_array_equal(reconstructed, matrix)
    np.testing.assert_array_equal(
        table["freq"], np.asarray(result["freq"])[frequency_indices]
    )
    np.testing.assert_array_equal(
        table["time"], np.asarray(result["time"])[time_indices]
    )
    assert table["freq"].unit == u.Hz and table["time"].unit == u.s
    assert table["power"].unit == u.Hz**-1
    assert table.meta["result_identity"]["result_id"] == result["result_id"]


def windows_system_root():
    import ctypes

    buffer = ctypes.create_unicode_buffer(32768)
    size = ctypes.windll.kernel32.GetWindowsDirectoryW(buffer, len(buffer))
    if not 0 < size < len(buffer):
        raise OSError("Unable to locate the Windows system directory")
    return buffer.value


def start_frozen_parent_watchdog(
    working, empty_path, cache, environment, *, watch_parent=False
):
    """Use the real backend parent watchdog with a private Windows profile."""
    helper_environment = {"PATH": str(empty_path), "TMPDIR": str(cache)}
    if sys.platform == "win32":
        system_root = windows_system_root()
        profile = working / "profile"
        roaming = profile / "AppData" / "Roaming"
        local = profile / "AppData" / "Local"
        roaming.mkdir(parents=True)
        local.mkdir(parents=True)
        environment.update(
            SystemRoot=system_root,
            WINDIR=system_root,
            TEMP=str(cache),
            TMP=str(cache),
            USERPROFILE=str(profile),
            APPDATA=str(roaming),
            LOCALAPPDATA=str(local),
        )
        helper_environment["SystemRoot"] = system_root
    if sys.platform != "win32" and not watch_parent:
        return None
    watched_parent = subprocess.Popen(
        [sys.executable, "-B", "-c", "import sys; sys.stdin.buffer.read()"],
        cwd=working,
        env=helper_environment,
        stdin=subprocess.PIPE,
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
    )
    environment["STINGRAY_PARENT_PID"] = str(watched_parent.pid)
    return watched_parent


def cleanup_windows_frozen_server(process, identities):
    """Terminate only the failed check's process and captured child identities."""
    if process.poll() is None:
        try:
            children = psutil.Process(process.pid).children(recursive=True)
        except psutil.NoSuchProcess:
            children = []
        for child in children:
            try:
                identities.append(process_identity(child))
            except psutil.NoSuchProcess:
                pass
    for identity in identities:
        try:
            child = psutil.Process(identity["pid"])
            if child.create_time() == identity["created_at"]:
                child.kill()
        except psutil.NoSuchProcess:
            pass
    if process.poll() is None:
        process.kill()
        process.wait(timeout=5)


def close_frozen_parent_watchdog(watched_parent):
    if watched_parent is not None and watched_parent.poll() is None:
        watched_parent.stdin.close()
        watched_parent.wait(timeout=5)


def check_backend(executable: Path, output: Path, *, watch_parent=False):
    if sys.platform not in {"darwin", "linux", "win32"}:
        raise ValueError("Unsupported native packaged-beta smoke platform")
    executable = executable.resolve(strict=True)
    receipt = json.loads((executable.parent / "build-receipt.json").read_text())
    validate_frozen_architecture(receipt, executable)
    output.mkdir(parents=True, exist_ok=False)
    isolated = output / "isolated-working-directory"
    isolated.mkdir()
    empty_path = output / "empty-path"
    empty_path.mkdir()
    cache = isolated / "cache"
    cache.mkdir()
    observation = output / "rxte-m82.evt.gz"
    measured, observation_sha256 = measured_observation(observation)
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
    watched_parent = None
    log = output / "backend.log"

    def record(name, **details):
        checks.append({"name": name, "status": "passed", **details})
        print(f"PASS {name}", flush=True)

    try:
        with log.open("w") as stream:
            watched_parent = start_frozen_parent_watchdog(
                isolated, empty_path, cache, environment, watch_parent=watch_parent
            )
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
                start_new_session=sys.platform != "win32",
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
                loaded = post(
                    "/api/data/load",
                    {
                        "file_path": selected["path"],
                        "file_grant": selected["grant"],
                        "name": "packaged_observation",
                        "fmt": "ogip",
                    },
                )
                assert loaded["n_events"] == len(measured.time) == 3518
                record(
                    "real granted FITS import succeeds",
                    sha256=observation_sha256,
                    events=3518,
                )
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
                check_measured_grid(measured, parameters, direct)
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
                check_exported_grid(output / "spawned-spectrum.hdf5", result["data"])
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
            shutdown = stop_frozen_server(
                process, executable, identities, watched_parent
            )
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
            if sys.platform == "win32":
                cleanup_windows_frozen_server(process, identities)
            else:
                try:
                    identities.extend(
                        process_identity(child)
                        for child in psutil.Process(process.pid).children(
                            recursive=True
                        )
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
        close_frozen_parent_watchdog(watched_parent)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--executable", required=True, type=Path)
    parser.add_argument("--output", required=True, type=Path)
    arguments = parser.parse_args()
    check_backend(arguments.executable, arguments.output.resolve())


if __name__ == "__main__":
    main()
