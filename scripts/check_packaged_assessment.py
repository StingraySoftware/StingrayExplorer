"""Exercise real frozen PSD assessment workers and complete trial exports.

Host Python creates a synthetic FITS observation, orchestrates authenticated
HTTP and independently reads numerical exports. The tested application has an
empty tool PATH and private working/cache directories. No existing application
credentials or environment files are read.
"""

from __future__ import annotations

import argparse
import hashlib
import importlib.util
import json
import os
from pathlib import Path
import platform

from astropy import units as u
import httpx
import numpy as np

from check_packaged_backend import create_fixture, live_owned_children, wait_for
from check_packaged_modeling import frozen_server, post
from check_packaged_posterior import (
    export_posterior,
    read_export,
    wait_for_sampling_job,
)


ROOT = Path(__file__).resolve().parents[1]


def independent_reader():
    """Load only the separately maintained numerical acceptance reader."""
    source = ROOT / "e2e" / "check_assessment_exports.py"
    specification = importlib.util.spec_from_file_location(
        "assessment_export_reader", source
    )
    module = importlib.util.module_from_spec(specification)
    specification.loader.exec_module(module)
    return module, hashlib.sha256(source.read_bytes()).hexdigest()


def export_assessment(client, grant, directory, assessment, extension):
    destination = directory / f"assessment.{extension}"
    selected = grant(destination, "write")
    response = post(
        client,
        "/api/utilities/io/export",
        {
            "object_type": "analysis_result",
            "object_name": assessment["name"],
            "expected_result_id": assessment["result_id"],
            "format": extension,
            "destination_path": selected["path"],
            "destination_grant": selected["grant"],
        },
    )
    assert response["verified"] is True
    return destination, *read_export(destination, extension)


def wait_for_worker(client, capture, executable, job_id, *, running=False):
    completed, identities = wait_for_sampling_job(
        client, capture, executable, job_id, running=running
    )
    return completed, identities


def result(client, job_id):
    response = client.get(f"/api/jobs/{job_id}/result")
    response.raise_for_status()
    payload = response.json()
    assert payload["success"], payload.get("message")
    return payload["data"]


def fit_request(spectrum, *, alternative=False):
    common = {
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
    }
    if alternative:
        common.update(
            lorentzian_amplitude={
                "value": 0.1,
                "lower": 0.0,
                "upper": 5.0,
                "fixed": False,
            },
            lorentzian_frequency={
                "value": 22.0,
                "lower": 20.0,
                "upper": 24.0,
                "fixed": False,
            },
            lorentzian_fwhm={
                "value": 0.5,
                "lower": 0.125,
                "upper": 2.0,
                "fixed": False,
            },
        )
    return {
        "name": spectrum["name"],
        "expected_result_id": spectrum["result_id"],
        "output_name": "frozen_alternative_fit" if alternative else "frozen_null_fit",
        "model": (
            "power_law_lorentzian_constant" if alternative else "power_law_constant"
        ),
        "parameters": common,
        "min_freq": 20.0,
        "max_freq": 24.0,
        "max_iterations": 1000,
        "starts": 3,
        "background": False,
    }


def check_assessment(executable, output):
    if os.name != "posix":
        raise ValueError(
            "The frozen PSD-assessment smoke currently certifies POSIX hosts"
        )
    executable = executable.resolve(strict=True)
    receipt = json.loads((executable.parent / "build-receipt.json").read_text())
    assert receipt["architecture"] == platform.machine()
    assert receipt["versions"]["emcee"] == "3.1.6"
    output.mkdir(parents=True, exist_ok=False)
    observation = output / "assessment-observation.evt"
    create_fixture(observation)
    checks = []
    report = {
        "schema": "stingray-explorer.packaged-assessment-smoke.v1",
        "status": "running",
        "backend_receipt": receipt,
        "checks": checks,
        "host_python_role": "Fixture creation, HTTP orchestration and independent numerical export readers only",
        "harness_source_sha256": hashlib.sha256(
            Path(__file__).read_bytes()
        ).hexdigest(),
    }
    project = output / "assessment-project.srproj"

    def record(name, **details):
        checks.append({"name": name, "status": "passed", **details})
        print(f"PASS {name}", flush=True)

    try:
        reader, reader_sha256 = independent_reader()
        report["independent_reader_sha256"] = reader_sha256
        with frozen_server(executable, output / "original", checks) as (
            client,
            grant,
            capture,
        ):
            catalog = client.get("/api/modeling/assessment/inputs")
            catalog.raise_for_status()
            assert catalog.json()["success"]
            unauthenticated = httpx.get(
                str(client.base_url.join("/api/modeling/assessment/inputs")),
                trust_env=False,
            )
            assert unauthenticated.status_code == 401
            record("frozen PSD assessment routes retain session authentication")
            selected = grant(observation, "read")
            post(
                client,
                "/api/data/load",
                {
                    "file_path": selected["path"],
                    "file_grant": selected["grant"],
                    "name": "assessment_observation",
                    "fmt": "ogip",
                },
            )
            spectrum = post(
                client,
                "/api/spectrum/averaged-power-spectrum",
                {
                    "event_list_name": "assessment_observation",
                    "dt": 1 / 128,
                    "segment_size": 8.0,
                    "norm": "leahy",
                    "output_name": "assessment_source",
                },
            )
            null_fit = post(client, "/api/modeling/fit", fit_request(spectrum))
            alternative_fit = post(
                client, "/api/modeling/fit", fit_request(spectrum, alternative=True)
            )
            np.testing.assert_array_equal(null_fit["freq"], alternative_fit["freq"])
            np.testing.assert_array_equal(null_fit["power"], alternative_fit["power"])
            assert null_fit["parent"] == alternative_fit["parent"]
            for name, fitted in (("null", null_fit), ("alternative", alternative_fit)):
                (output / f"{name}-fit.json").write_text(
                    json.dumps(fitted, indent=2) + "\n"
                )
            record(
                "real granted FITS and matching frozen fits establish exact assessment parents",
                bins=len(null_fit["freq"]),
                m=null_fit["m"],
                alternative_free_parameters=4,
            )
            posterior_request = {
                "fit_name": null_fit["name"],
                "expected_fit_id": null_fit["result_id"],
                "output_name": "frozen_assessment_null_posterior",
                "priors": {
                    "noise": {"kind": "log_uniform", "lower": 0.5, "upper": 5.0}
                },
                "walkers": 8,
                "warmup_steps": 300,
                "sample_steps": 3000,
                "seed": 2026111505,
                "predictive_draws": 32,
                "background": True,
            }
            submitted = post(client, "/api/modeling/sample", posterior_request)
            completed, workers = wait_for_worker(
                client, capture, executable, submitted["job_id"]
            )
            assert completed["status"] == "completed", completed.get("error")
            posterior = result(client, submitted["job_id"])
            assert posterior["diagnostics"]["status"] == "adequate"
            assert posterior["diagnostics"]["reliable"] is True
            assert posterior["display"]["full_chain_diagnostics_verified"] is True
            wait_for(
                lambda: live_owned_children(workers),
                lambda children: not children,
                "completed frozen null-posterior child cleanup",
                20,
            )
            posterior_export = output / "null-posterior"
            posterior_export.mkdir()
            export_posterior(client, grant, posterior_export, posterior, "json")
            record("actual frozen sampler supplies a verified adequate null posterior")
            request = {
                "null_fit_name": null_fit["name"],
                "expected_null_fit_id": null_fit["result_id"],
                "alternative_fit_name": alternative_fit["name"],
                "expected_alternative_fit_id": alternative_fit["result_id"],
                "posterior_name": posterior["name"],
                "expected_posterior_id": posterior["result_id"],
                "output_name": "frozen_psd_assessment",
                "simulations": 32,
                "seed": 2026111511,
                "max_iterations": 200,
                "starts": 3,
                "background": True,
            }
            submitted = post(client, "/api/modeling/assess", request)
            completed, workers = wait_for_worker(
                client, capture, executable, submitted["job_id"]
            )
            assert completed["status"] == "completed", completed.get("error")
            assessment = result(client, submitted["job_id"])
            assert assessment["schema"] == "stingray-explorer.psd-assessment-view.v1"
            assert assessment["display"]["export_full_trials_available"] is True
            assert assessment["display"]["full_calibration_verified"] is True
            assert assessment["display"]["original_trials"] == request["simulations"]
            assert len(assessment["freq"]) <= 512
            assert len(assessment["trials"]["index"]) <= 512
            for key, parent in (
                ("null_fit", null_fit),
                ("alternative_fit", alternative_fit),
                ("null_posterior", posterior),
            ):
                assert assessment[key] == {
                    name: parent[name]
                    for name in ("name", "result_id", "backend_session_id")
                }
            assert assessment["source_spectrum"] == null_fit["parent"]
            assert assessment["result_id"] not in {
                null_fit["result_id"],
                alternative_fit["result_id"],
                posterior["result_id"],
                spectrum["result_id"],
            }
            summary_path = output / "expected-assessment.json"
            summary_path.write_text(json.dumps(assessment, indent=2) + "\n")
            wait_for(
                lambda: live_owned_children(workers),
                lambda children: not children,
                "completed frozen assessment child cleanup",
                20,
            )
            record(
                "actual frozen assessment worker completes the declared multidimensional search"
            )
            original_directory = output / "original-export"
            original_directory.mkdir()
            baseline_path, original_table, original_metadata = export_assessment(
                client, grant, original_directory, assessment, "json"
            )
            # The independent reader is shared with native acceptance, not with
            # the application's likelihood, codec or product validator.
            oracle = reader.validate_exports(
                baseline_path,
                output / "null-fit.json",
                output / "alternative-fit.json",
                summary_path,
                {"json": baseline_path},
                posterior_path=posterior_export / "posterior.json",
            )
            assert oracle["successful_trials"] == request["simulations"]
            assert oracle["failed_trials"] == 0
            record(
                "full frozen trials satisfy independent Gamma, refit-statistic and tail-count oracles",
                **oracle,
            )

            template_request = fit_request(spectrum, alternative=True)
            template_request["output_name"] = "frozen_fixed_template_fit"
            for name in ("lorentzian_frequency", "lorentzian_fwhm"):
                template_request["parameters"][name]["fixed"] = True
            template_fit = post(client, "/api/modeling/fit", template_request)
            template_fit_path = output / "template-fit.json"
            template_fit_path.write_text(json.dumps(template_fit, indent=2) + "\n")
            template_assessment_request = {
                **request,
                "alternative_fit_name": template_fit["name"],
                "expected_alternative_fit_id": template_fit["result_id"],
                "output_name": "frozen_fixed_template_assessment",
                "seed": 2026111512,
                "max_iterations": 500,
                "starts": 1,
            }
            submitted = post(
                client, "/api/modeling/assess", template_assessment_request
            )
            completed, workers = wait_for_worker(
                client, capture, executable, submitted["job_id"]
            )
            assert completed["status"] == "completed", completed.get("error")
            template_assessment = result(client, submitted["job_id"])
            assert template_assessment["status"] == "complete"
            template_summary_path = output / "expected-template-assessment.json"
            template_summary_path.write_text(
                json.dumps(template_assessment, indent=2) + "\n"
            )
            template_directory = output / "template-original"
            template_directory.mkdir()
            template_baseline, template_table, template_metadata = export_assessment(
                client, grant, template_directory, template_assessment, "json"
            )
            template_oracle = reader.validate_exports(
                template_baseline,
                output / "null-fit.json",
                template_fit_path,
                template_summary_path,
                {"json": template_baseline},
                posterior_path=posterior_export / "posterior.json",
            )
            assert template_oracle["successful_trials"] == 32
            assert template_oracle["failed_trials"] == 0
            wait_for(
                lambda: live_owned_children(workers),
                lambda children: not children,
                "completed frozen fixed-template child cleanup",
                20,
            )
            record(
                "a real fixed-template control completes every replicated fit and independent tail check",
                **template_oracle,
            )

            cancelled_request = {
                **request,
                "output_name": "cancelled_frozen_assessment",
                "simulations": 2048,
            }
            submitted = post(client, "/api/modeling/assess", cancelled_request)
            running, workers = wait_for_worker(
                client, capture, executable, submitted["job_id"], running=True
            )
            assert running["status"] == "running", running.get("error")
            post(client, f"/api/jobs/{submitted['job_id']}/cancel", {})
            stopped = wait_for(
                lambda: client.get(f"/api/jobs/{submitted['job_id']}").json()["data"],
                lambda value: value["status"] in {"cancelled", "failed", "completed"},
                "frozen assessment cancellation",
                30,
            )
            assert stopped["status"] == "cancelled", stopped.get("error")
            wait_for(
                lambda: live_owned_children(workers),
                lambda children: not children,
                "cancelled frozen assessment child cleanup",
                20,
            )
            catalog = client.get("/api/modeling/assessments")
            catalog.raise_for_status()
            assert cancelled_request["output_name"] not in {
                item["name"] for item in catalog.json()["data"]
            }
            record(
                "cancelling the actual frozen assessment publishes no replacement product"
            )
            renderer = {
                "PSD Assessment": {
                    "result": assessment,
                    "resultInputs": request,
                    "resultIdentity": {
                        "resultId": assessment["result_id"],
                        "backendGeneration": 1,
                        "backendSessionId": assessment["backend_session_id"],
                        "completedAt": assessment["created_at"],
                    },
                    "warnings": assessment["warnings"],
                    "stale": False,
                }
            }
            workspace = {
                "version": 1,
                "fields": {"packagedAssessmentUnsentSeed": "2026111599"},
                "path": "/modeling/comparison",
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
                "the full assessment and its renderer view save with a separate unsent draft"
            )

        project_digest = hashlib.sha256(project.read_bytes()).hexdigest()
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
            restored = client.get(
                f"/api/modeling/assessments/{assessment['name']}",
                params={"expected_result_id": assessment["result_id"]},
            )
            restored.raise_for_status()
            assert restored.json()["success"]
            assert restored.json()["data"] == assessment
            jobs = client.get("/api/jobs/")
            jobs.raise_for_status()
            assert jobs.json()["success"] and jobs.json()["data"] == []
            record(
                "a fresh frozen server restores the exact assessment and draft without recomputation"
            )
            exported_paths = {}
            for extension in ("ecsv", "json", "fits"):
                directory = output / f"reopened-{extension}"
                directory.mkdir()
                path, table, metadata = export_assessment(
                    client, grant, directory, assessment, extension
                )
                exported_paths[extension] = path
                assert table.colnames == original_table.colnames
                for column in table.colnames:
                    np.testing.assert_array_equal(table[column], original_table[column])
                    assert u.Unit(table[column].unit or "") == u.Unit(
                        original_table[column].unit or ""
                    )
                assert metadata == original_metadata
                record(
                    f"fresh-reopened full {extension.upper()} preserves every trial, unit and metadata value"
                )
            oracle = reader.validate_exports(
                baseline_path,
                output / "null-fit.json",
                output / "alternative-fit.json",
                summary_path,
                exported_paths,
                posterior_path=posterior_export / "posterior.json",
            )
            record(
                "all reopened trial exports pass independent reconstruction", **oracle
            )
            template_restored = client.get(
                f"/api/modeling/assessments/{template_assessment['name']}",
                params={"expected_result_id": template_assessment["result_id"]},
            )
            template_restored.raise_for_status()
            assert template_restored.json()["success"]
            assert template_restored.json()["data"] == template_assessment
            directory = output / "template-reopened"
            directory.mkdir()
            template_reopened, table, metadata = export_assessment(
                client, grant, directory, template_assessment, "json"
            )
            assert table.colnames == template_table.colnames
            for column in table.colnames:
                np.testing.assert_array_equal(table[column], template_table[column])
            assert metadata == template_metadata
            reader.validate_exports(
                template_baseline,
                output / "null-fit.json",
                template_fit_path,
                template_summary_path,
                {"json": template_reopened},
                posterior_path=posterior_export / "posterior.json",
            )
            record(
                "fresh project reopen preserves the complete fixed-template control and all trial rows"
            )
            assert hashlib.sha256(project.read_bytes()).hexdigest() == project_digest
        assert independent_reader()[1] == reader_sha256
        assert (
            hashlib.sha256(Path(__file__).read_bytes()).hexdigest()
            == report["harness_source_sha256"]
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
    check_assessment(arguments.executable, arguments.output.resolve())


if __name__ == "__main__":
    main()
