"""Verify a real frozen PSD fitting worker, project round trip and exports.

The host interpreter drives HTTP and independent numeric readers only. The
tested executable receives an empty PATH, private working/cache directories,
and freshly generated test credentials that are never recorded in the report.
"""

from __future__ import annotations

import argparse
from contextlib import contextmanager
import hashlib
import json
import os
from pathlib import Path
import re
import secrets
import signal
import socket
import subprocess
import sys

from astropy.io import fits
from astropy.table import Table
from astropy import units as u
import httpx
import numpy as np
import psutil
from scipy.special import gammaln

from build_backend import validate_frozen_architecture
from check_packaged_backend import (
    cleanup_windows_frozen_server,
    close_frozen_parent_watchdog,
    live_owned_children,
    measured_observation,
    process_identity,
    start_frozen_parent_watchdog,
    stop_frozen_server,
    wait_for,
)

ROOT = Path(__file__).resolve().parents[1]


@contextmanager
def frozen_server(executable, directory, checks):
    directory.mkdir()
    working = directory / "working-directory"
    empty_path = directory / "empty-path"
    working.mkdir()
    empty_path.mkdir()
    session, issuer = secrets.token_urlsafe(48), secrets.token_urlsafe(48)
    environment = {
        "PATH": str(empty_path),
        "MPLBACKEND": "Agg",
        "MPLCONFIGDIR": str(directory / "matplotlib-cache"),
        "XDG_CACHE_HOME": str(directory / "cache"),
        "NUMBA_CACHE_DIR": str(directory / "numba-cache"),
        "STINGRAY_BACKEND_SESSION_SECRET": session,
        "STINGRAY_FILE_GRANT_SECRET": issuer,
        "STINGRAY_EXPLORER_VERSION": json.loads((ROOT / "package.json").read_text())[
            "version"
        ],
    }
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as candidate:
        candidate.bind(("127.0.0.1", 0))
        port = candidate.getsockname()[1]
    identities = []
    log = directory / "backend.log"
    process = None
    watched_parent = None
    try:
        with log.open("w") as stream:
            if sys.platform == "win32":
                cache = directory / "cache"
                cache.mkdir()
                watched_parent = start_frozen_parent_watchdog(
                    working, empty_path, cache, environment
                )
            process = subprocess.Popen(
                [str(executable), str(port)],
                cwd=working,
                env=environment,
                stdout=stream,
                stderr=subprocess.STDOUT,
                start_new_session=sys.platform != "win32",
            )

            def announced():
                assert process.poll() is None, "Frozen server exited before readiness"
                match = re.search(
                    r"^BACKEND_PORT:(\d+)$", log.read_text(), re.MULTILINE
                )
                return int(match.group(1)) if match else None

            assert wait_for(announced, bool, "frozen model server", 240) == port
            with httpx.Client(
                base_url=f"http://127.0.0.1:{port}",
                headers={"x-stingray-session": session},
                timeout=120,
                trust_env=False,
            ) as client:
                wait_for(
                    lambda: client.get("/health").status_code,
                    lambda value: value == 200,
                    "authenticated frozen model server",
                    240,
                )

                def grant(path, access):
                    response = client.post(
                        "/internal/file-grants/issue",
                        json={"path": str(path), "access": access},
                        headers={"x-stingray-grant-issuer": issuer},
                    )
                    response.raise_for_status()
                    return response.json()

                def capture_children():
                    try:
                        children = psutil.Process(process.pid).children(recursive=True)
                    except psutil.NoSuchProcess:
                        return []
                    for child in children:
                        try:
                            identities.append(process_identity(child))
                        except psutil.NoSuchProcess:
                            pass
                    return children

                yield client, grant, capture_children
            capture_children()
            shutdown = stop_frozen_server(
                process, executable, identities, watched_parent
            )
            checks.append(
                {
                    "name": f"{directory.name} server and children quit cleanly",
                    "status": "passed",
                    "shutdown": shutdown,
                }
            )
    finally:
        if process is not None and sys.platform == "win32":
            cleanup_windows_frozen_server(process, identities)
        elif process is not None:
            # The server owns this new process group. It can leave a worker or
            # resource tracker behind even if the server itself exits before
            # the next child census, so clean the group on early failures too.
            def group_exists():
                try:
                    os.killpg(process.pid, 0)
                    return True
                except ProcessLookupError:
                    return False

            if group_exists():
                os.killpg(process.pid, signal.SIGTERM)
            try:
                process.wait(timeout=5)
            except subprocess.TimeoutExpired:
                os.killpg(process.pid, signal.SIGKILL)
                process.wait(timeout=5)
            if group_exists():
                try:
                    wait_for(
                        group_exists, lambda value: not value, "owned process group", 5
                    )
                except AssertionError:
                    try:
                        os.killpg(process.pid, signal.SIGKILL)
                    except ProcessLookupError:
                        pass
        # Target only captured, still-identical processes if a failed assertion
        # interrupted the normal scientific shutdown path.
        if sys.platform != "win32":
            for identity in identities:
                try:
                    child = psutil.Process(identity["pid"])
                    if child.create_time() == identity["created_at"]:
                        child.kill()
                except psutil.NoSuchProcess:
                    pass
        close_frozen_parent_watchdog(watched_parent)


def post(client, path, body):
    response = client.post(path, json=body)
    response.raise_for_status()
    payload = response.json()
    assert payload.get("success"), payload.get("message", path)
    return payload["data"]


def measured_psd_reference(measured, dt, segment_size):
    """Independent histogram/FFT and direct Stingray on the same RXTE GTI."""
    import stingray
    from stingray import AveragedPowerspectrum

    from numpy.fft import rfft, rfftfreq

    start, stop = measured.gti[0]
    bins = int(segment_size / dt)
    segments = int((stop - start) / segment_size)
    edges = np.arange(segments * bins + 1) * dt
    counts = np.diff(np.searchsorted(measured.time - start, edges))
    assert segments == 12 and counts.sum() == 3311
    blocks = counts.reshape(segments, bins)
    frequency = rfftfreq(bins, dt)[1:-1]
    power = 2 * np.sum(abs(rfft(blocks, axis=1)) ** 2, axis=0)[1:-1] / counts.sum()
    direct = AveragedPowerspectrum.from_lightcurve(
        measured.to_lc(dt), segment_size=segment_size, norm="leahy", silent=True
    )
    assert direct.m == segments
    np.testing.assert_array_equal(direct.freq, frequency)
    np.testing.assert_allclose(direct.power, power, rtol=2e-12, atol=1e-12)
    np.testing.assert_allclose(
        direct.power_err, power / np.sqrt(segments), rtol=2e-12, atol=1e-12
    )
    details = {
        "mission": str(measured.mission),
        "instrument": str(measured.instr),
        "object": "M82_ULX",
        "date_obs": "2009-12-18T23:51:44",
        "obs_id": None,
        "timesys": str(measured.timesys),
        "timeref": str(measured.timeref),
        "mjdref": str(measured.mjdref),
        "gti": [[str(start), str(stop)]],
        "input_photons": len(measured.time),
        "used_photons": int(counts.sum()),
        "dt": dt,
        "segment_size": segment_size,
        "segments": segments,
        "frequency_bins": len(frequency),
        "normalization": "leahy",
        "stingray_reference_version": stingray.__version__,
    }
    return direct, details


def measured_parent(
    client,
    grant,
    observation,
    measured,
    directory,
    *,
    event_name,
    output_name,
    dt=1 / 128,
    segment_size=8.0,
):
    """Import the real mission file and qualify its frozen parent spectrum."""
    selected = grant(observation, "read")
    loaded = post(
        client,
        "/api/data/load",
        {
            "file_path": selected["path"],
            "file_grant": selected["grant"],
            "name": event_name,
            "fmt": "ogip",
        },
    )
    assert loaded["n_events"] == len(measured.time) == 3518
    parent = post(
        client,
        "/api/spectrum/averaged-power-spectrum",
        {
            "event_list_name": event_name,
            "dt": dt,
            "segment_size": segment_size,
            "norm": "leahy",
            "output_name": output_name,
        },
    )
    direct, evidence = measured_psd_reference(measured, dt, segment_size)
    assert parent["norm"] == "leahy" and parent["n_averaged"] == direct.m
    assert parent["inputs"][0]["name"] == event_name
    np.testing.assert_array_equal(parent["freq"], direct.freq)
    np.testing.assert_allclose(parent["power"], direct.power, rtol=2e-12, atol=1e-12)
    # Full native export retains the uncertainties absent from the plot view.
    path = directory / "measured-parent.ecsv"
    destination = grant(path, "write")
    exported = post(
        client,
        "/api/utilities/io/export",
        {
            "object_type": "spectrum",
            "object_name": output_name,
            "expected_result_id": parent["result_id"],
            "format": "ecsv",
            "destination_path": destination["path"],
            "destination_grant": destination["grant"],
        },
    )
    assert exported["verified"] is True
    table = Table.read(path, format="ascii.ecsv")
    assert table.meta["result_identity"]["result_id"] == parent["result_id"]
    np.testing.assert_array_equal(table["freq"], direct.freq)
    np.testing.assert_allclose(table["power"], direct.power, rtol=2e-12, atol=1e-12)
    np.testing.assert_allclose(
        table["power_err"], direct.power_err, rtol=2e-12, atol=1e-12
    )
    np.testing.assert_array_equal(table["n_averaged"], np.full(len(table), direct.m))
    assert table["freq"].unit == u.Hz
    for column in ("power", "power_err"):
        assert u.Unit(table[column].unit or "") == u.dimensionless_unscaled
    evidence.update(
        result_id=parent["result_id"],
        source_dataset_id=parent["inputs"][0]["dataset_id"],
        power_max_absolute_difference=float(
            np.max(abs(np.asarray(parent["power"]) - direct.power))
        ),
        error_max_absolute_difference=float(
            np.max(abs(np.asarray(table["power_err"]) - direct.power_err))
        ),
    )
    return parent, evidence


def check_modeling(executable, output):
    if os.name != "posix" and sys.platform != "win32":
        raise ValueError("Unsupported native packaged PSD-fit smoke platform")
    executable = executable.resolve(strict=True)
    receipt = json.loads((executable.parent / "build-receipt.json").read_text())
    validate_frozen_architecture(receipt, executable)
    output.mkdir(parents=True, exist_ok=False)
    observation = output / "rxte-m82.evt.gz"
    measured, source_sha256 = measured_observation(observation)
    checks = []
    project = output / "fitted-project.srproj"
    report = {
        "schema": "stingray-explorer.packaged-modeling-smoke.v1",
        "status": "running",
        "backend_receipt": receipt,
        "checks": checks,
        "host_python_role": "HTTP orchestration and independent numeric readers; not passed to the application",
        "mission_observation_sha256": source_sha256,
    }

    def record(name, **details):
        checks.append({"name": name, "status": "passed", **details})
        print(f"PASS {name}", flush=True)

    try:
        with frozen_server(executable, output / "original", checks) as (
            client,
            grant,
            capture,
        ):
            assert client.get("/api/modeling/spectra").status_code == 200
            unauthenticated = httpx.get(
                str(client.base_url.join("/api/modeling/spectra")), trust_env=False
            )
            assert unauthenticated.status_code == 401
            record("frozen modeling routes retain authenticated-session protection")
            parent, measured_evidence = measured_parent(
                client,
                grant,
                observation,
                measured,
                output,
                event_name="model_observation",
                output_name="model_parent",
            )
            record(
                "measured RXTE M82 frozen parent and ECSV match direct Stingray and independent FFT",
                **measured_evidence,
            )
            request = {
                "name": "model_parent",
                "expected_result_id": parent["result_id"],
                "output_name": "frozen_noise_fit",
                "model": "constant",
                "parameters": {
                    "noise": {"value": 3, "lower": 0.01, "upper": 100, "fixed": False}
                },
                "min_freq": 20,
                "max_freq": 50,
                "max_iterations": 1000,
                "starts": 3,
                "background": True,
            }
            submitted = post(client, "/api/modeling/fit", request)
            frozen_worker_seen = False
            frozen_worker_identities = []

            def job():
                nonlocal frozen_worker_seen
                for child in capture():
                    try:
                        if "--multiprocessing-fork" in child.cmdline():
                            assert Path(child.exe()).resolve() == executable
                            frozen_worker_seen = True
                            frozen_worker_identities.append(process_identity(child))
                    except (psutil.NoSuchProcess, psutil.AccessDenied):
                        pass
                response = client.get(f"/api/jobs/{submitted['job_id']}")
                response.raise_for_status()
                return response.json()["data"]

            completed = wait_for(
                job,
                lambda value: value["status"] in {"completed", "failed", "cancelled"},
                "actual frozen fitting worker",
                240,
            )
            assert completed["status"] == "completed", completed.get("error")
            assert frozen_worker_seen, (
                "The fitting calculation must run in a real frozen child"
            )
            response = client.get(f"/api/jobs/{submitted['job_id']}/result").json()
            assert response["success"], response.get("message")
            fitted = response["data"]
            assert fitted["parent"]["result_id"] == parent["result_id"]
            assert fitted["result_id"] != parent["result_id"]
            rows = {row["name"]: row for row in fitted["parameters"]}
            frequency = np.asarray(parent["freq"])
            selected_bins = (frequency >= 20) & (frequency <= 50)
            powers = np.asarray(parent["power"])[selected_bins]
            expected_noise = float(np.mean(powers))
            np.testing.assert_array_equal(fitted["freq"], frequency[selected_bins])
            np.testing.assert_array_equal(fitted["power"], powers)
            np.testing.assert_allclose(
                rows["noise"]["value"], expected_noise, rtol=1e-6
            )
            model = np.asarray(fitted["model_power"])
            np.testing.assert_allclose(model, expected_noise, rtol=1e-6)
            averages = float(parent["n_averaged"])
            np.testing.assert_allclose(
                rows["noise"]["standard_error"],
                expected_noise / np.sqrt(averages * powers.size),
                rtol=1e-5,
            )
            expected_log_likelihood = float(
                np.sum(
                    averages * np.log(averages)
                    - gammaln(averages)
                    + (averages - 1) * np.log(powers)
                    - averages * np.log(model)
                    - averages * powers / model
                )
            )
            np.testing.assert_allclose(
                fitted["statistics"]["log_likelihood"],
                expected_log_likelihood,
                rtol=1e-10,
                atol=1e-8,
            )
            record(
                "real frozen fit matches independent constant MLE and normalized Gamma likelihood",
                fit_id=fitted["result_id"],
                parent_id=parent["result_id"],
                bins=len(powers),
                temporal_averages=averages,
                expected_noise=expected_noise,
            )
            # Exercise bounded multiparameter optimization and every component
            # in the other compound preset in the frozen runtime. This checks
            # the returned curve's definition, not the significance of a QPO.
            compound_request = {
                **request,
                "output_name": "frozen_compound_fit",
                "model": "power_law_lorentzian_constant",
                "min_freq": 1,
                "max_freq": 16,
                "parameters": {
                    "noise": {"value": 2, "lower": 0.01, "upper": 20, "fixed": False},
                    "continuum_amplitude": {
                        "value": 0.1,
                        "lower": 0.001,
                        "upper": 10,
                        "fixed": True,
                    },
                    "continuum_index": {
                        "value": 1,
                        "lower": 0,
                        "upper": 4,
                        "fixed": True,
                    },
                    "lorentzian_amplitude": {
                        "value": 0.5,
                        "lower": 0.001,
                        "upper": 10000,
                        "fixed": False,
                    },
                    "lorentzian_frequency": {
                        "value": 5,
                        "lower": 4,
                        "upper": 6,
                        "fixed": True,
                    },
                    "lorentzian_fwhm": {
                        "value": 0.125,
                        "lower": 0.01,
                        "upper": 1,
                        "fixed": True,
                    },
                },
            }
            submitted = post(client, "/api/modeling/fit", compound_request)
            frozen_worker_seen = False
            completed = wait_for(
                job,
                lambda value: value["status"] in {"completed", "failed", "cancelled"},
                "frozen compound-preset worker",
                240,
            )
            assert completed["status"] == "completed", completed.get("error")
            assert frozen_worker_seen
            compound_response = client.get(
                f"/api/jobs/{submitted['job_id']}/result"
            ).json()
            assert compound_response["success"], compound_response.get("message")
            compound = compound_response["data"]
            values = {row["name"]: row["value"] for row in compound["parameters"]}
            frequency = np.asarray(compound["freq"])
            expected_curve = (
                values["noise"]
                + values["continuum_amplitude"]
                * frequency ** (-values["continuum_index"])
                + values["lorentzian_amplitude"]
                / (
                    1
                    + 4
                    * (
                        (frequency - values["lorentzian_frequency"])
                        / values["lorentzian_fwhm"]
                    )
                    ** 2
                )
            )
            np.testing.assert_allclose(
                compound["model_power"], expected_curve, rtol=1e-13
            )
            np.testing.assert_allclose(
                compound["ratio"],
                np.asarray(compound["power"]) / expected_curve,
                rtol=1e-13,
            )
            record(
                "frozen compound preset preserves peak-height Lorentzian and power-law definitions"
            )
            submitted = post(
                client,
                "/api/modeling/fit",
                {
                    **compound_request,
                    "output_name": "cancelled_frozen_fit",
                    "starts": 5,
                    "max_iterations": 3000,
                },
            )
            frozen_worker_seen = False
            frozen_worker_identities = []
            running = wait_for(
                job,
                lambda value: (
                    frozen_worker_seen
                    or value["status"] in {"completed", "failed", "cancelled"}
                ),
                "frozen fitting worker cancellation startup",
                240,
            )
            assert running["status"] == "running", running.get("error")
            post(client, f"/api/jobs/{submitted['job_id']}/cancel", {})
            cancelled = wait_for(
                job,
                lambda value: value["status"] in {"completed", "failed", "cancelled"},
                "frozen fitting worker cancellation",
            )
            assert cancelled["status"] == "cancelled", cancelled.get("error")
            wait_for(
                lambda: live_owned_children(frozen_worker_identities),
                lambda value: not value,
                "cancelled frozen fit worker disappearance",
                20,
            )
            fits_response = client.get("/api/modeling/fits").json()
            assert fits_response["success"]
            assert "cancelled_frozen_fit" not in {
                item["name"] for item in fits_response["data"]
            }
            record("cancelled frozen fitting worker publishes no fit result")
            destination = grant(project, "write")
            saved_renderer = {
                "PSD Fitting": {
                    "result": fitted,
                    "resultInputs": request,
                    "resultIdentity": {
                        "resultId": fitted["result_id"],
                        "backendGeneration": 1,
                        "backendSessionId": fitted["backend_session_id"],
                        "completedAt": fitted["created_at"],
                    },
                    "warnings": fitted["warnings"],
                    "stale": False,
                }
            }
            post(
                client,
                "/api/projects/save",
                {
                    "destination_path": destination["path"],
                    "destination_grant": destination["grant"],
                    "renderer": saved_renderer,
                    "workspace": {"version": 1, "fields": {}, "path": "/modeling/mle"},
                },
            )
            record("frozen fit and renderer snapshot save to a real project")

        original_project_digest = hashlib.sha256(project.read_bytes()).hexdigest()
        with frozen_server(executable, output / "reopened", checks) as (
            client,
            grant,
            capture,
        ):
            source = grant(project, "read")
            reopened = post(
                client,
                "/api/projects/open",
                {"file_path": source["path"], "file_grant": source["grant"]},
            )
            assert reopened["renderer"] == saved_renderer
            record(
                "fresh frozen server reopens exact fit settings, arrays, identity and warnings"
            )
            for extension in ("ecsv", "json", "fits"):
                path = output / f"reopened-fit.{extension}"
                destination = grant(path, "write")
                exported = post(
                    client,
                    "/api/utilities/io/export",
                    {
                        "object_type": "analysis_result",
                        "object_name": "frozen_noise_fit",
                        "expected_result_id": fitted["result_id"],
                        "format": extension,
                        "destination_path": destination["path"],
                        "destination_grant": destination["grant"],
                    },
                )
                assert exported["verified"] is True
                if extension == "ecsv":
                    table = Table.read(path, format="ascii.ecsv")
                    metadata = table.meta
                elif extension == "fits":
                    table = Table.read(path, format="fits", hdu=1)
                    with fits.open(path) as hdus:
                        metadata = json.loads(hdus["METADATA"].data["JSON"][0])
                else:
                    encoded = json.loads(path.read_text())
                    table = Table(encoded["columns"])
                    metadata = encoded["metadata"]
                assert metadata["result_identity"]["result_id"] == fitted["result_id"]
                for column in ("freq", "power", "model_power", "ratio"):
                    np.testing.assert_array_equal(table[column], fitted[column])
                np.testing.assert_array_equal(
                    table["m"], np.full(len(fitted["freq"]), fitted["m"])
                )
                for component, values in fitted["components"].items():
                    np.testing.assert_array_equal(
                        table[f"component_{component}"], values
                    )
                curve_keys = {"freq", "power", "model_power", "ratio", "components"}
                assert metadata["psd_fit"] == {
                    key: value for key, value in fitted.items() if key not in curve_keys
                }
                record(
                    f"reopened fit {extension.upper()} passes independent numeric and identity readback"
                )
            assert (
                hashlib.sha256(project.read_bytes()).hexdigest()
                == original_project_digest
            )
        report.update(status="passed", remaining_owned_children=0)
    except BaseException as error:
        report.update(status="failed", error=str(error))
        raise
    finally:
        (output / "result.json").write_text(json.dumps(report, indent=2) + "\n")
    return report


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--executable", required=True, type=Path)
    parser.add_argument("--output", required=True, type=Path)
    arguments = parser.parse_args()
    check_modeling(arguments.executable, arguments.output.resolve())


if __name__ == "__main__":
    main()
