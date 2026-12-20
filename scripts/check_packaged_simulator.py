"""Verify real frozen Cox simulation and independent injection-recovery exports.

Host Python orchestrates authenticated HTTP, observes owned child processes and
reads scientific exports independently. The tested executable has an empty
tool PATH and private working/cache directories. Existing credentials and
environment files are never read.
"""

from __future__ import annotations

import argparse
from functools import lru_cache
import hashlib
import importlib.util
import json
import os
from pathlib import Path
import sys

from astropy import units as u
import httpx
import numpy as np

from build_backend import validate_frozen_architecture
from check_packaged_backend import live_owned_children, wait_for
from check_packaged_modeling import frozen_server, post
from check_packaged_posterior import read_export, wait_for_sampling_job


ROOT = Path(__file__).resolve().parents[1]


def source_hash(path):
    return hashlib.sha256(Path(path).read_bytes()).hexdigest()


def independent_reader():
    """Load the separately maintained numerical acceptance reader only."""
    source = ROOT / "e2e" / "check_simulator_exports.py"
    specification = importlib.util.spec_from_file_location(
        "simulator_export_reader", source
    )
    module = importlib.util.module_from_spec(specification)
    specification.loader.exec_module(module)
    return module, source_hash(source)


def get(client, path, **parameters):
    response = client.get(path, params=parameters)
    response.raise_for_status()
    payload = response.json()
    assert payload["success"], payload.get("message")
    return payload["data"]


def export_product(
    client, grant, directory, product, extension, *, object_type="analysis_result"
):
    destination = directory / f"{product['name']}.{extension}"
    selected = grant(destination, "write")
    exported = post(
        client,
        "/api/utilities/io/export",
        {
            "object_type": object_type,
            "object_name": product["name"],
            "expected_result_id": product["result_id"],
            "format": extension,
            "destination_path": selected["path"],
            "destination_grant": selected["grant"],
        },
    )
    assert exported["verified"] is True
    return destination, *read_export(destination, extension)


def same_table(left, right):
    assert left.colnames == right.colnames
    for column in left.colnames:
        np.testing.assert_array_equal(left[column], right[column])
        assert u.Unit(left[column].unit or "") == u.Unit(right[column].unit or "")


@lru_cache(maxsize=1)
def measured_rate_anchors():
    """Preserve the historical stress controls using real M82 rate conditions."""
    sys.path.insert(0, str(ROOT / "python-backend"))
    try:
        from tests.mission_rxte import OBSERVATION, SHA256, observed_window
        from tests.rxte_simulator_cases import (
            conditional_measured_rate,
            sparse_measured_rate,
        )

        bright = conditional_measured_rate(3.9375, 4.0)
        # A modeled transmission of 64e-6 applied to the measured single
        # photon in 64 s gives the historical deliberately faint scenario.
        sparse = sparse_measured_rate()
        faint = sparse * 64e-6
        assert bright == 128.0 and faint == 0.000001
        measured = observed_window(((3.9375, 4.0),))
        assert len(measured.time) == 8
        assert source_hash(OBSERVATION) == SHA256
        return {
            "source_sha256": SHA256,
            "mission": str(measured.mission),
            "instrument": str(measured.instr),
            "object": "M82_ULX",
            "obs_id": None,
            "date_obs": "2009-12-18T23:51:44",
            "mjdref": str(measured.mjdref),
            "timesys": str(measured.timesys),
            "timeref": str(measured.timeref),
            "bright": {"interval_s": [3.9375, 4.0], "photons": 8, "mean_rate": bright},
            "faint": {
                "interval_s": [0.0, 64.0],
                "pi_range": [165, 166],
                "photons": 1,
                "measured_rate": sparse,
                "modeled_transmission": 64e-6,
                "mean_rate": faint,
            },
        }
    finally:
        sys.path.pop(0)


def recipe(*, mean_rate=None, events=True, gapped=True):
    if mean_rate is None:
        mean_rate = measured_rate_anchors()["bright"]["mean_rate"]
    return {
        "duration": 32.0,
        "dt": 1 / 64,
        "mean_rate": mean_rate,
        "red_rms": 0.05,
        "red_timescale": 2.0,
        "qpo_rms": 0.1,
        "qpo_frequency": 8.0,
        "qpo_fwhm": 1.0,
        "segment_size": 4.0,
        "gti": [[0.0, 12.0], [16.0, 32.0]] if gapped else None,
        "generate_events": events,
    }


def fit_parameters():
    return {
        "noise": {"value": 2.0, "lower": 0.001, "upper": 100.0, "fixed": False},
        "continuum_amplitude": {
            "value": 0.0,
            "lower": 0.0,
            "upper": 0.0,
            "fixed": True,
        },
        "continuum_index": {
            "value": 1.0,
            "lower": 1.0,
            "upper": 1.0,
            "fixed": True,
        },
        "lorentzian_amplitude": {
            "value": 1.0,
            "lower": 0.0,
            "upper": 100.0,
            "fixed": False,
        },
        "lorentzian_frequency": {
            "value": 8.0,
            "lower": 6.0,
            "upper": 10.0,
            "fixed": False,
        },
        "lorentzian_fwhm": {
            "value": 1.0,
            "lower": 0.25,
            "upper": 2.0,
            "fixed": False,
        },
    }


def recovery_request(observation, *, zero=False):
    return {
        "observation_name": observation["name"],
        "expected_observation_id": observation["result_id"],
        "output_name": "frozen_zero_recovery" if zero else "frozen_recovery",
        "calibration_trials": 32 if zero else 64,
        "null_trials": 32,
        "injection_trials": 32,
        "injection_rms": [0.1] if zero else [0.1, 0.25],
        "alpha": 0.05,
        "min_freq": 6.0,
        "max_freq": 10.0,
        "parameters": fit_parameters(),
        "localization_tolerance_hz": 1.0,
        "seed": 2026111612 if zero else 2026111611,
        "max_iterations": 200,
        "starts": 3,
        "background": True,
    }


def renderer_state(result, request):
    return {
        "result": result,
        "resultInputs": request,
        "resultIdentity": {
            "resultId": result["result_id"],
            "backendGeneration": 1,
            "backendSessionId": result["backend_session_id"],
            "completedAt": result["created_at"],
        },
        "warnings": result["warnings"],
        "stale": False,
    }


def native_objects(client, observation):
    base = observation["name"]
    curve = get(client, f"/api/lightcurve/{base}_lc")
    events = next(
        row for row in get(client, "/api/data/") if row["name"] == f"{base}_events"
    )
    spectrum = next(
        row for row in get(client, "/api/spectrum/") if row["name"] == f"{base}_psd"
    )
    return {
        "lightcurve": curve,
        "events": {"name": events["name"], "result_id": events["dataset_id"]},
        "spectrum": spectrum,
    }


def check_simulator(executable, output):
    if os.name != "posix" and sys.platform != "win32":
        raise ValueError("Unsupported native packaged simulator smoke platform")
    executable = executable.resolve(strict=True)
    receipt = json.loads((executable.parent / "build-receipt.json").read_text())
    validate_frozen_architecture(receipt, executable)
    output.mkdir(parents=True, exist_ok=False)
    checks = []
    scientific_posts = []
    report = {
        "schema": "stingray-explorer.packaged-simulator-smoke.v1",
        "status": "running",
        "backend_receipt": receipt,
        "checks": checks,
        "scientific_posts": scientific_posts,
        "host_python_role": "Measured rate verification, authenticated HTTP orchestration, owned-process observation and independent numerical export readers only",
        "measured_rate_anchors": measured_rate_anchors(),
        "harness_source_sha256": source_hash(__file__),
    }

    def record(name, **details):
        checks.append({"name": name, "status": "passed", **details})
        print(f"PASS {name}", flush=True)

    def scientific_post(client, path, request):
        scientific_posts.append({"path": path, "request": request})
        return post(client, path, request)

    def completed_worker(client, capture, submitted):
        completed, workers = wait_for_sampling_job(
            client, capture, executable, submitted["job_id"]
        )
        assert completed["status"] == "completed", completed.get("error")
        result = get(client, f"/api/jobs/{submitted['job_id']}/result")
        wait_for(
            lambda: live_owned_children(workers),
            lambda children: not children,
            "completed frozen simulator child cleanup",
            20,
        )
        return result

    project = output / "simulator-project.srproj"
    products = {}
    requests = {}
    baselines = {}
    summaries = {}
    originals = {}
    try:
        reader, reader_sha256 = independent_reader()
        report["independent_reader_sha256"] = reader_sha256
        with frozen_server(executable, output / "original", checks) as (
            client,
            grant,
            capture,
        ):
            configuration = get(client, "/api/simulator/configuration")
            assert configuration
            unauthorized = httpx.get(
                str(client.base_url.join("/api/simulator/configuration")),
                trust_env=False,
            )
            assert unauthorized.status_code == 401
            record("frozen simulator routes retain authenticated-session protection")
            record(
                "measured RXTE M82 rates condition the declared simulator and faint control",
                **report["measured_rate_anchors"],
            )
            original_exports = output / "original-exports"
            original_exports.mkdir()
            generation_request = {
                "output_name": "frozen_observation",
                "recipe": recipe(),
                "seed": 2026111605,
                "background": True,
            }
            observation = completed_worker(
                client,
                capture,
                scientific_post(client, "/api/simulator/generate", generation_request),
            )
            assert (
                observation["schema"]
                == "stingray-explorer.simulated-observation-view.v1"
            )
            assert observation["display"]["original_bins"] == 2048
            assert observation["display"]["full_record_verified"] is True
            assert observation["display"]["export_full_product_available"] is True
            assert len(observation["time"]) <= 1024
            assert observation["psd"]["data"]["m"] == 7
            assert len(observation["psd"]["data"]["freq"]) <= 512
            products["observation"] = observation
            requests["observation"] = generation_request
            objects = native_objects(client, observation)
            for role, native in objects.items():
                assert native["name"] == observation["native_outputs"][role]["name"]
                assert (
                    native["result_id"]
                    == observation["native_outputs"][role]["result_id"]
                )
            related_paths = {}
            for role, native in objects.items():
                kind = "event_list" if role == "events" else role
                path, _, _ = export_product(
                    client, grant, original_exports, native, "json", object_type=kind
                )
                related_paths[role] = path
            record(
                "actual frozen generation atomically publishes native counts, arrivals and averaged PSD",
                bins=2048,
                gti=[[0.0, 12.0], [16.0, 32.0]],
                complete_segments=7,
                native_outputs={role: row["name"] for role, row in objects.items()},
            )
            path, table, metadata = export_product(
                client, grant, original_exports, observation, "json"
            )
            assert len(table) == 2048
            summary = output / "expected-observation.json"
            summary.write_text(json.dumps(observation, indent=2) + "\n")
            generation_oracle = reader.validate_exports(
                path, summary, {"json": path}, related_paths=related_paths
            )
            baselines["observation"], summaries["observation"] = path, summary
            originals["observation"] = (table, metadata)
            record(
                "full frozen observation independently replays all seeded rate, count and event streams",
                **generation_oracle,
            )

            # This ordinary fitted product demonstrates that the generated
            # native PSD is admitted by the existing scientific workflow.
            fitted = scientific_post(
                client,
                "/api/modeling/fit",
                {
                    "name": objects["spectrum"]["name"],
                    "expected_result_id": objects["spectrum"]["result_id"],
                    "output_name": "frozen_generated_psd_fit",
                    "model": "power_law_lorentzian_constant",
                    "parameters": fit_parameters(),
                    "min_freq": 6.0,
                    "max_freq": 10.0,
                    "max_iterations": 1000,
                    "starts": 3,
                    "background": False,
                },
            )
            fit_path = output / "generated-psd-fit.json"
            fit_path.write_text(json.dumps(fitted, indent=2) + "\n")
            related_paths["fit"] = fit_path
            record(
                "the generated native PSD remains usable by the ordinary four-free-parameter fitter"
            )

            request = recovery_request(observation)
            recovery = completed_worker(
                client,
                capture,
                scientific_post(client, "/api/simulator/recover", request),
            )
            assert recovery["schema"] == "stingray-explorer.qpo-recovery-view.v1"
            assert recovery["display"]["original_trials"] == 160
            assert recovery["display"]["full_record_verified"] is True
            assert recovery["display"]["export_full_product_available"] is True
            assert len(recovery["trials"]["index"]) <= 512
            products["recovery"], requests["recovery"] = recovery, request
            path, table, metadata = export_product(
                client, grant, original_exports, recovery, "json"
            )
            assert len(table) == 160
            assert np.any(np.asarray(table["success"], dtype=bool))
            summary = output / "expected-recovery.json"
            summary.write_text(json.dumps(recovery, indent=2) + "\n")
            related_paths["observation"] = baselines["observation"]
            recovery_oracle = reader.validate_exports(
                path, summary, {"json": path}, related_paths=related_paths
            )
            baselines["recovery"], summaries["recovery"] = path, summary
            originals["recovery"] = (table, metadata)
            record(
                "a real frozen recovery retains disjoint calibration, held-out null and injected trial trajectories",
                **recovery_oracle,
            )

            # Extremely faint, reproducibly zero realizations must be retained
            # as invalid PSDs, never redrawn or silently dropped from m.
            zero_request = {
                "output_name": "frozen_zero_observation",
                "recipe": recipe(
                    mean_rate=measured_rate_anchors()["faint"]["mean_rate"],
                    events=False,
                    gapped=False,
                ),
                "seed": 2026111606,
                "background": True,
            }
            zero_observation = completed_worker(
                client,
                capture,
                scientific_post(client, "/api/simulator/generate", zero_request),
            )
            products["zero_observation"], requests["zero_observation"] = (
                zero_observation,
                zero_request,
            )
            path, table, metadata = export_product(
                client, grant, original_exports, zero_observation, "json"
            )
            assert np.sum(np.asarray(table["counts"], dtype=np.int64)) == 0
            assert zero_observation["warnings"]
            assert zero_observation["psd"]["data"] is None
            assert zero_observation["native_outputs"]["spectrum"] is None
            assert zero_observation["native_outputs"]["events"] is None
            zero_curve = get(client, f"/api/lightcurve/{zero_observation['name']}_lc")
            assert (
                zero_curve["result_id"]
                == zero_observation["native_outputs"]["lightcurve"]["result_id"]
            )
            assert zero_curve["n_bins"] == 2048
            assert not np.any(zero_curve["counts"])
            assert f"{zero_observation['name']}_psd" not in {
                row["name"] for row in get(client, "/api/spectrum/")
            }
            summary = output / "expected-zero-observation.json"
            summary.write_text(json.dumps(zero_observation, indent=2) + "\n")
            reader.validate_exports(path, summary, {"json": path})
            baselines["zero_observation"], summaries["zero_observation"] = path, summary
            originals["zero_observation"] = (table, metadata)
            record(
                "zero-count complete segments preserve counts and warnings without publishing a biased PSD"
            )
            zero_recovery_request = recovery_request(zero_observation, zero=True)
            zero_recovery = completed_worker(
                client,
                capture,
                scientific_post(
                    client, "/api/simulator/recover", zero_recovery_request
                ),
            )
            products["zero_recovery"], requests["zero_recovery"] = (
                zero_recovery,
                zero_recovery_request,
            )
            path, table, metadata = export_product(
                client, grant, original_exports, zero_recovery, "json"
            )
            assert len(table) == 96
            assert not np.any(np.asarray(table["success"], dtype=bool))
            assert not np.any(np.asarray(table["decision_valid"], dtype=bool))
            assert zero_recovery["threshold"]["status"] == "unavailable"
            summary = output / "expected-zero-recovery.json"
            summary.write_text(json.dumps(zero_recovery, indent=2) + "\n")
            zero_oracle = reader.validate_exports(
                path,
                summary,
                {"json": path},
                related_paths={"observation": baselines["zero_observation"]},
            )
            baselines["zero_recovery"], summaries["zero_recovery"] = path, summary
            originals["zero_recovery"] = (table, metadata)
            record(
                "failed zero-count trials retain every requested denominator and withhold point decisions",
                **zero_oracle,
            )

            cancelled_request = {
                **request,
                "output_name": "cancelled_frozen_recovery",
                "calibration_trials": 256,
                "null_trials": 128,
                "injection_trials": 128,
                "max_iterations": 1000,
            }
            submitted = scientific_post(
                client, "/api/simulator/recover", cancelled_request
            )
            running, workers = wait_for_sampling_job(
                client, capture, executable, submitted["job_id"], running=True
            )
            assert running["status"] == "running", running.get("error")
            post(client, f"/api/jobs/{submitted['job_id']}/cancel", {})
            stopped = wait_for(
                lambda: get(client, f"/api/jobs/{submitted['job_id']}"),
                lambda value: value["status"] in {"cancelled", "failed", "completed"},
                "frozen recovery cancellation",
                30,
            )
            assert stopped["status"] == "cancelled", stopped.get("error")
            wait_for(
                lambda: live_owned_children(workers),
                lambda value: not value,
                "cancelled frozen recovery child cleanup",
                20,
            )
            assert cancelled_request["output_name"] not in {
                row["name"] for row in get(client, "/api/simulator/recoveries")
            }
            assert (
                get(
                    client,
                    f"/api/simulator/recoveries/{recovery['name']}",
                    expected_result_id=recovery["result_id"],
                )
                == recovery
            )
            record(
                "cancelling the actual frozen recovery publishes no partial replacement"
            )

            cancelled_generation = {
                "output_name": "cancelled_frozen_observation",
                "recipe": {
                    **recipe(events=False, gapped=False),
                    "duration": 4096.0,
                },
                "seed": 2026111613,
                "background": True,
            }
            submitted = scientific_post(
                client, "/api/simulator/generate", cancelled_generation
            )
            running, workers = wait_for_sampling_job(
                client, capture, executable, submitted["job_id"], running=True
            )
            assert running["status"] == "running", running.get("error")
            post(client, f"/api/jobs/{submitted['job_id']}/cancel", {})
            stopped = wait_for(
                lambda: get(client, f"/api/jobs/{submitted['job_id']}"),
                lambda value: value["status"] in {"cancelled", "failed", "completed"},
                "frozen generation cancellation",
                30,
            )
            assert stopped["status"] == "cancelled", stopped.get("error")
            wait_for(
                lambda: live_owned_children(workers),
                lambda value: not value,
                "cancelled frozen generation child cleanup",
                20,
            )
            cancelled_base = cancelled_generation["output_name"]
            assert cancelled_base not in {
                row["name"] for row in get(client, "/api/simulator/observations")
            }
            assert f"{cancelled_base}_lc" not in {
                row["name"] for row in get(client, "/api/lightcurve/")
            }
            assert f"{cancelled_base}_psd" not in {
                row["name"] for row in get(client, "/api/spectrum/")
            }
            assert f"{cancelled_base}_events" not in {
                row["name"] for row in get(client, "/api/data/")
            }
            assert (
                get(
                    client,
                    f"/api/simulator/observations/{observation['name']}",
                    expected_result_id=observation["result_id"],
                )
                == observation
            )
            record(
                "cancelling actual frozen generation publishes none of its atomic native outputs"
            )

            renderer = {
                "Simulator/Observation": renderer_state(
                    observation, generation_request
                ),
                "Simulator/Injection Recovery": renderer_state(recovery, request),
            }
            workspace = {
                "version": 1,
                "fields": {"packagedSimulatorUnsentSeed": "2026111699"},
                "path": "/simulator",
            }
            selected = grant(project, "write")
            post(
                client,
                "/api/projects/save",
                {
                    "destination_path": selected["path"],
                    "destination_grant": selected["grant"],
                    "renderer": renderer,
                    "workspace": workspace,
                },
            )
            record(
                "full generated and recovery products save with native outputs and a separate unsent draft"
            )

        project_digest = source_hash(project)
        before_reopen_posts = len(scientific_posts)
        with frozen_server(executable, output / "reopened", checks) as (
            client,
            grant,
            capture,
        ):
            selected = grant(project, "read")
            reopened = post(
                client,
                "/api/projects/open",
                {"file_path": selected["path"], "file_grant": selected["grant"]},
            )
            assert reopened["renderer"] == renderer
            assert reopened["workspace"] == workspace
            assert get(client, "/api/jobs/") == []
            for role, product in products.items():
                catalog = (
                    "observations" if role.endswith("observation") else "recoveries"
                )
                restored = get(
                    client,
                    f"/api/simulator/{catalog}/{product['name']}",
                    expected_result_id=product["result_id"],
                )
                assert restored == product
            record(
                "a fresh frozen server restores exact bounded views, identities and drafts with no jobs"
            )
            reopened_native = native_objects(client, observation)
            assert {key: row["result_id"] for key, row in reopened_native.items()} == {
                key: row["result_id"] for key, row in objects.items()
            }
            related_reopened = {}
            native_directory = output / "reopened-native"
            native_directory.mkdir()
            for role, native in reopened_native.items():
                kind = "event_list" if role == "events" else role
                path, _, _ = export_product(
                    client, grant, native_directory, native, "json", object_type=kind
                )
                related_reopened[role] = path
            related_reopened["fit"] = fit_path
            record(
                "fresh reopen preserves native light-curve, event and PSD identities"
            )
            restored_zero_curve = get(
                client, f"/api/lightcurve/{zero_observation['name']}_lc"
            )
            assert restored_zero_curve == zero_curve
            for role, product in products.items():
                paths = {}
                for extension in ("ecsv", "json", "fits"):
                    directory = output / f"reopened-{role}-{extension}"
                    directory.mkdir()
                    path, table, metadata = export_product(
                        client, grant, directory, product, extension
                    )
                    original_table, original_metadata = originals[role]
                    same_table(original_table, table)
                    assert original_metadata == metadata
                    if extension == "json":
                        assert path.read_bytes() == baselines[role].read_bytes()
                    paths[extension] = path
                related = (
                    dict(related_reopened)
                    if role in {"observation", "recovery"}
                    else {}
                )
                if role.endswith("recovery"):
                    parent = (
                        "zero_observation"
                        if role.startswith("zero_")
                        else "observation"
                    )
                    related["observation"] = baselines[parent]
                oracle = reader.validate_exports(
                    baselines[role], summaries[role], paths, related_paths=related
                )
                record(
                    f"fresh-reopened {role} preserves every full row and independent replay across ECSV, JSON and FITS",
                    **oracle,
                )
            assert len(scientific_posts) == before_reopen_posts
            assert get(client, "/api/jobs/") == []
            assert source_hash(project) == project_digest
            record(
                "reopen and exports submit no scientific work and leave the saved project bytes unchanged"
            )
        assert independent_reader()[1] == reader_sha256
        assert source_hash(__file__) == report["harness_source_sha256"]
        report.update(
            status="passed",
            remaining_owned_children=0,
            scientific_posts_after_reopen=0,
            project_sha256=project_digest,
        )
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
    check_simulator(arguments.executable, arguments.output.resolve())


if __name__ == "__main__":
    main()
