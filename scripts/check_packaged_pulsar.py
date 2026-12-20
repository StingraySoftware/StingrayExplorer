"""Verify real frozen Pulsar workers, exact projects and full numeric exports.

Host Python orchestrates authenticated HTTP and independent fixture/export
readers only. The tested executable runs with an empty tool PATH, isolated
caches and synthetic per-run credentials; no credential values are recorded.
"""

from __future__ import annotations

import argparse
import hashlib
import importlib.util
import json
import os
import sys
from pathlib import Path

import httpx

from build_backend import validate_frozen_architecture
from check_packaged_backend import live_owned_children, wait_for
from check_packaged_modeling import frozen_server, post
from check_packaged_posterior import wait_for_sampling_job

ROOT = Path(__file__).resolve().parents[1]
KINDS = {
    "search": "pulsar_search",
    "fold": "pulsar_fold",
    "phaseogram": "pulsar_phaseogram",
}


def source_hash(path):
    return hashlib.sha256(Path(path).read_bytes()).hexdigest()


def load_helper(name, relative):
    path = ROOT / relative
    specification = importlib.util.spec_from_file_location(name, path)
    module = importlib.util.module_from_spec(specification)
    specification.loader.exec_module(module)
    return module


def helper_sources():
    names = [
        "scripts/check_packaged_pulsar.py",
        "scripts/check_packaged_backend.py",
        "scripts/check_packaged_modeling.py",
        "scripts/check_packaged_posterior.py",
        "scripts/build_backend.py",
        "e2e/create_pulsar_fixture.py",
        "e2e/verify_pulsar_exports.py",
    ]
    return {name: source_hash(ROOT / name) for name in names}


def get(client, path, **parameters):
    response = client.get(path, params=parameters)
    response.raise_for_status()
    payload = response.json()
    assert payload["success"], payload.get("message")
    return payload["data"]


def export_product(client, grant, directory, product, role, extension, *, native=False):
    destination = directory / f"{role}.{extension}"
    selected = grant(destination, "write")
    exported = post(
        client,
        "/api/utilities/io/export",
        {
            "object_type": "event_list" if native else "analysis_result",
            "object_name": product["name"],
            "expected_result_id": product["result_id"],
            "format": extension,
            "destination_path": selected["path"],
            "destination_grant": selected["grant"],
        },
    )
    assert exported["verified"] is True
    return destination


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


def requests_for(source, fixture):
    frequency = fixture["frequency"]
    common = {
        "event_list_name": source["name"],
        "expected_event_list_id": source["result_id"],
        "reference_time": fixture["reference_time"],
        "nbin": 64,
        "background": True,
    }
    return {
        "search": {
            **common,
            "output_name": "frozen_pulsar_search",
            "frequency_min": frequency - 60e-6,
            "frequency_max": frequency + 60e-6,
            "frequency_count": 1041,
            "method": "z2_n",
            "nharm": 2,
        },
        "fold": {
            **common,
            "output_name": "frozen_pulsar_fold",
            "frequency": fixture["frequency"],
        },
        "phaseogram": {
            **common,
            "output_name": "frozen_pulsar_phaseogram",
            "frequency": fixture["frequency"],
            "nt": 512,
        },
    }


def verify_epoch_search(reader, product, baseline, fixture, source_oracle, copies):
    table, metadata = reader.read_export("json", baseline)
    result, report = reader.verify_product("search", table, metadata, fixture)
    assert result["settings"]["effective"]["method"] == "epoch_folding"
    assert result["source_event_list"] == source_oracle["source_identity"]
    assert result["input_snapshot"]["source_digest"] == source_oracle["source_digest"]
    assert (
        result["settings"]["effective"]["reference_time"]
        == source_oracle["reference_time"]
    )
    report["bounded_view"] = reader.verify_summary(product, result)
    report["baseline"] = reader.file_receipt(baseline)
    report["exports"] = []
    for extension, path in copies.items():
        copied, copied_metadata = reader.read_export(extension, path)
        reader.assert_exact_export(table, metadata, copied, copied_metadata)
        report["exports"].append(
            {"format": extension, "receipt": reader.file_receipt(path)}
        )
    return report


def check_pulsar(executable, output, source_path=None):
    if os.name != "posix" and sys.platform != "win32":
        raise ValueError("Unsupported native packaged Pulsar smoke platform")
    executable = executable.resolve(strict=True)
    receipt = json.loads((executable.parent / "build-receipt.json").read_text())
    validate_frozen_architecture(receipt, executable)
    output.mkdir(parents=True, exist_ok=False)
    sources = helper_sources()
    fixture_module = load_helper(
        "pulsar_acceptance_fixture", "e2e/create_pulsar_fixture.py"
    )
    reader = load_helper("pulsar_acceptance_reader", "e2e/verify_pulsar_exports.py")
    fixture_path = output / "measured-observation.json"
    observation = output / "measured-observation.evt"
    stress_path = output / "measured-probability-stress.json"
    stress_observation = output / "measured-probability-stress.evt"
    source_options = {"source": source_path} if source_path is not None else {}
    fixture = fixture_module.create_fixture(observation, fixture_path, **source_options)
    stress_fixture = fixture_module.create_fixture(
        stress_observation, stress_path, probability_stress=True, **source_options
    )
    checks = []
    scientific_posts = []
    report = {
        "schema": "stingray-explorer.packaged-pulsar-smoke.v1",
        "status": "running",
        "backend_receipt": receipt,
        "checks": checks,
        "scientific_posts": scientific_posts,
        "host_python_role": "Authenticated HTTP orchestration, verified measured NuSTAR extraction and independent numerical export readers only",
        "harness_source_sha256": sources["scripts/check_packaged_pulsar.py"],
        "independent_reader_sha256": sources["e2e/verify_pulsar_exports.py"],
        "fixture_source_sha256": sources["e2e/create_pulsar_fixture.py"],
        "source_hashes_before": sources,
    }

    def record(check_name, **details):
        checks.append({"name": check_name, "status": "passed", **details})
        print(f"PASS {check_name}", flush=True)

    def observe_request(request):
        if request.method == "POST" and request.url.path in {
            "/api/pulsar/search",
            "/api/pulsar/fold",
            "/api/pulsar/phaseogram",
        }:
            scientific_posts.append({"path": request.url.path})

    def completed_worker(client, capture, submitted):
        completed, workers = wait_for_sampling_job(
            client, capture, executable, submitted["job_id"]
        )
        assert completed["status"] == "completed", completed.get("error")
        result = get(client, f"/api/jobs/{submitted['job_id']}/result")
        wait_for(
            lambda: live_owned_children(workers),
            lambda children: not children,
            "completed frozen Pulsar child cleanup",
            20,
        )
        return result

    project = output / "pulsar-project.srproj"
    products, requests, baselines, summaries = {}, {}, {}, {}
    try:
        with frozen_server(executable, output / "original", checks) as (
            client,
            grant,
            capture,
        ):
            client.event_hooks["request"].append(observe_request)
            configuration = get(client, "/api/pulsar/configuration")
            assert configuration
            unauthorized = httpx.get(
                str(client.base_url.join("/api/pulsar/configuration")), trust_env=False
            )
            assert unauthorized.status_code == 401
            record("frozen Pulsar routes retain authenticated-session protection")
            selected = grant(observation, "read")
            post(
                client,
                "/api/data/load",
                {
                    "file_path": selected["path"],
                    "file_grant": selected["grant"],
                    "name": "measured_observation",
                    "fmt": "ogip",
                },
            )
            rows = get(client, "/api/data/")
            row = next(item for item in rows if item["name"] == "measured_observation")
            source = {"name": row["name"], "result_id": row["dataset_id"]}
            original_exports = output / "original-exports"
            original_exports.mkdir()
            source_export = export_product(
                client, grant, original_exports, source, "source", "json", native=True
            )
            record(
                "the selected real NuSTAR FPMA FITS loads as a genuine native EventList",
                photons=fixture["photons"],
                frequency=fixture["frequency"],
                reference_time=fixture["reference_time"],
                fixture_sha256=source_hash(observation),
                source=fixture["source"],
                clock_warning=fixture["clock_warning"],
            )
            requests = requests_for(source, fixture)
            for role in ("search", "fold", "phaseogram"):
                request = requests[role]
                product = completed_worker(
                    client, capture, post(client, f"/api/pulsar/{role}", request)
                )
                products[role] = product
                if role == "search":
                    candidate = product["candidates"][0]["frequency"]
                    epoch = product["settings"]["effective"]["reference_time"]
                    for next_role in ("fold", "phaseogram"):
                        requests[next_role]["frequency"] = candidate
                        requests[next_role]["reference_time"] = epoch
                assert product["name"] == request["output_name"]
                assert product["result_id"]
                assert isinstance(product["warnings"], list)
                assert all(isinstance(message, str) for message in product["warnings"])
                assert product["limitations"]
                assert product["display"]["full_record_verified"] is True
                assert product["display"]["export_full_product_available"] is True
                assert "time" not in product["input_snapshot"]
                if role == "search":
                    assert (
                        product["display"]["original_frequency_count"]
                        == request["frequency_count"]
                    )
                    for key in (
                        "count_profiles",
                        "exposure_profiles",
                        "harmonic_cos_sums",
                        "harmonic_sin_sums",
                    ):
                        assert key not in product["arrays"]
                catalog = get(client, "/api/pulsar/results", kind=KINDS[role])
                assert product["name"] in {item["name"] for item in catalog}
                assert (
                    get(
                        client,
                        f"/api/pulsar/results/{product['name']}",
                        expected_result_id=product["result_id"],
                    )
                    == product
                )
                mismatch = client.get(
                    f"/api/pulsar/results/{product['name']}",
                    params={"expected_result_id": "replaced-result-identity"},
                )
                assert mismatch.status_code == 200
                assert mismatch.json()["success"] is False
                baselines[role] = export_product(
                    client, grant, original_exports, product, role, "json"
                )
                summaries[role] = product
                record(
                    f"actual frozen {role} worker publishes one immutable source-bound product",
                    product_name=product["name"],
                    result_id=product["result_id"],
                )
            original_oracle = reader.validate_exports(
                fixture_path,
                baselines,
                {role: {"json": path} for role, path in baselines.items()},
                source_export_path=source_export,
                summaries=summaries,
            )
            record(
                "independent phases, raw counts, GTI exposures and unbinned harmonic sums verify all frozen products",
                **original_oracle,
            )

            epoch_request = {
                **requests["search"],
                "output_name": "frozen_epoch_folding_search",
                "frequency_count": 129,
                "method": "epoch_folding",
            }
            epoch_product = completed_worker(
                client, capture, post(client, "/api/pulsar/search", epoch_request)
            )
            epoch_baseline = export_product(
                client,
                grant,
                original_exports,
                epoch_product,
                "epoch-search",
                "json",
            )
            epoch_oracle = verify_epoch_search(
                reader,
                epoch_product,
                epoch_baseline,
                fixture,
                original_oracle,
                {"json": epoch_baseline},
            )
            record(
                "actual frozen epoch-folding search independently preserves all grid-profile statistics",
                **epoch_oracle,
            )

            # The original measured source is not uniformly exposed. Retain the
            # numerical underflow acceptance with a separately declared phase
            # selection of real photons and complete observed eight-second GTIs.
            selected = grant(stress_observation, "read")
            post(
                client,
                "/api/data/load",
                {
                    "file_path": selected["path"],
                    "file_grant": selected["grant"],
                    "name": "measured_probability_stress",
                    "fmt": "ogip",
                },
            )
            stress_source = next(
                item
                for item in get(client, "/api/data/")
                if item["name"] == "measured_probability_stress"
            )
            stress_request = {
                "event_list_name": stress_source["name"],
                "expected_event_list_id": stress_source["dataset_id"],
                "output_name": "frozen_measured_probability_stress",
                "reference_time": stress_fixture["reference_time"],
                "nbin": 4,
                "frequency_min": 0.125 - 1024e-5,
                "frequency_max": 0.125 + 1024e-5,
                "frequency_count": 2049,
                "method": "z2_n",
                "nharm": 2,
                "background": True,
            }
            stress_product = completed_worker(
                client, capture, post(client, "/api/pulsar/search", stress_request)
            )
            stress_export = export_product(
                client,
                grant,
                original_exports,
                stress_product,
                "probability-stress",
                "json",
            )
            stress_table, stress_metadata = reader.read_export("json", stress_export)
            stress_record, stress_oracle = reader.verify_product(
                "search", stress_table, stress_metadata, stress_fixture
            )
            reader.verify_summary(stress_product, stress_record)
            leading = stress_record["candidates"][0]
            assert leading["frequency"] == 0.125 and leading["local_p_value"] == 0
            log_probability = stress_record["inference"]["local_log_p_values"][
                leading["index"]
            ]
            assert log_probability < -1000
            record(
                "measured phase-selection stress preserves a finite underflowed local probability without a detection claim",
                log_probability=log_probability,
                **stress_oracle,
            )

            # This is an ordinary expensive search within the advertised limits,
            # not a simulated delay or a mocked worker. Root coordinates the
            # final resource-admissible grid with the public configuration.
            cancel_request = {
                **requests["search"],
                "output_name": "cancelled_pulsar_search",
                "frequency_min": fixture["frequency"] - 0.0005,
                "frequency_max": fixture["frequency"] + 0.0005,
                "frequency_count": 3001,
            }
            submitted = post(client, "/api/pulsar/search", cancel_request)
            running, workers = wait_for_sampling_job(
                client, capture, executable, submitted["job_id"], running=True
            )
            assert running["status"] == "running", running.get("error")
            post(client, f"/api/jobs/{submitted['job_id']}/cancel", {})
            stopped = wait_for(
                lambda: get(client, f"/api/jobs/{submitted['job_id']}"),
                lambda value: value["status"] in {"cancelled", "failed", "completed"},
                "frozen Pulsar search cancellation",
                30,
            )
            assert stopped["status"] == "cancelled", stopped.get("error")
            wait_for(
                lambda: live_owned_children(workers),
                lambda value: not value,
                "cancelled frozen Pulsar child cleanup",
                20,
            )
            assert cancel_request["output_name"] not in {
                item["name"] for item in get(client, "/api/pulsar/results")
            }
            assert (
                get(
                    client,
                    f"/api/pulsar/results/{products['search']['name']}",
                    expected_result_id=products["search"]["result_id"],
                )
                == products["search"]
            )
            record(
                "cancelling an actual frozen search leaves completed products intact"
            )

            collision = client.post("/api/pulsar/fold", json=requests["fold"])
            assert collision.status_code == 200
            assert collision.json()["success"] is False
            invalid = client.post(
                "/api/pulsar/fold",
                json={
                    **requests["fold"],
                    "output_name": "invalid_pulsar",
                    "frequency": 0.0,
                },
            )
            assert invalid.status_code in {400, 422}
            assert "invalid_pulsar" not in {
                item["name"] for item in get(client, "/api/pulsar/results")
            }
            record(
                "invalid timing and name collisions cannot overwrite a completed product"
            )

            existing_jobs = {item["id"] for item in get(client, "/api/jobs/")}
            oversized = client.post(
                "/api/pulsar/search",
                json={
                    **requests["search"],
                    "output_name": "oversized_pulsar_search",
                    "frequency_count": 8192,
                },
            )
            assert oversized.status_code == 200
            assert oversized.json()["success"] is False
            assert {item["id"] for item in get(client, "/api/jobs/")} == existing_jobs
            assert "oversized_pulsar_search" not in {
                item["name"] for item in get(client, "/api/pulsar/results")
            }
            record(
                "event-frequency-harmonic admission refuses an oversized search before submitting a worker"
            )

            labels = {
                "search": "Pulsar Period Search",
                "fold": "Pulsar Phase Folding",
                "phaseogram": "Pulsar Phaseogram",
            }
            renderer = {
                labels[role]: renderer_state(
                    products[role],
                    {
                        "operation": KINDS[role],
                        **{
                            key: value
                            for key, value in requests[role].items()
                            if key != "background"
                        },
                    },
                )
                for role in products
            }
            workspace = {
                "version": 1,
                "fields": {
                    "pulsarSearchUnsentFrequency": "0.1149999999999999",
                    "pulsarFoldUnsentReferenceTime": "133623622.000000000001",
                    "pulsarPhaseogramUnsentName": "separate_next_phaseogram",
                },
                "path": "/pulsar/phaseogram",
            }
            selected = grant(project, "write")
            # Full measured product integrity validation during project I/O can
            # take several minutes on a shared qualification host.
            client.timeout = httpx.Timeout(120.0, read=600.0)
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
                "all full Pulsar products save alongside independent unsent draft fields"
            )

        project_digest = source_hash(project)
        before_reopen_posts = len(scientific_posts)
        with frozen_server(executable, output / "reopened", checks) as (
            client,
            grant,
            capture,
        ):
            client.event_hooks["request"].append(observe_request)
            client.timeout = httpx.Timeout(120.0, read=600.0)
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
                assert (
                    get(
                        client,
                        f"/api/pulsar/results/{product['name']}",
                        expected_result_id=product["result_id"],
                    )
                    == product
                )
            restored_source = next(
                item
                for item in get(client, "/api/data/")
                if item["name"] == source["name"]
            )
            assert restored_source["dataset_id"] == source["result_id"]
            record(
                "a fresh frozen server restores exact views, identities and drafts without scientific jobs"
            )
            restored_exports = output / "reopened-exports"
            restored_exports.mkdir()
            restored_source_export = export_product(
                client, grant, restored_exports, source, "source", "json", native=True
            )
            reader.assert_source_export_continuity(
                source_export,
                restored_source_export,
                products["search"]["source_event_list"],
            )
            export_paths = {}
            for role, product in products.items():
                export_paths[role] = {}
                for extension in ("ecsv", "json", "fits"):
                    path = export_product(
                        client, grant, restored_exports, product, role, extension
                    )
                    export_paths[role][extension] = path
                    if extension == "json":
                        assert path.read_bytes() == baselines[role].read_bytes()
            reopened_oracle = reader.validate_exports(
                fixture_path,
                baselines,
                export_paths,
                source_export_path=restored_source_export,
                source_baseline_path=source_export,
                summaries=summaries,
            )
            record(
                "fresh-reopened full search, folding and phaseogram arrays survive ECSV, JSON and FITS independently",
                **reopened_oracle,
            )
            assert (
                get(
                    client,
                    f"/api/pulsar/results/{epoch_product['name']}",
                    expected_result_id=epoch_product["result_id"],
                )
                == epoch_product
            )
            epoch_export_paths = {}
            for extension in ("ecsv", "json", "fits"):
                path = export_product(
                    client,
                    grant,
                    restored_exports,
                    epoch_product,
                    "epoch-search",
                    extension,
                )
                epoch_export_paths[extension] = path
                if extension == "json":
                    assert path.read_bytes() == epoch_baseline.read_bytes()
            epoch_reopened_oracle = verify_epoch_search(
                reader,
                epoch_product,
                epoch_baseline,
                fixture,
                reopened_oracle,
                epoch_export_paths,
            )
            record(
                "fresh-reopened epoch-folding search retains full statistics across all three export formats",
                **epoch_reopened_oracle,
            )
            assert (
                get(
                    client,
                    f"/api/pulsar/results/{stress_product['name']}",
                    expected_result_id=stress_product["result_id"],
                )
                == stress_product
            )
            for extension in ("ecsv", "json", "fits"):
                path = export_product(
                    client,
                    grant,
                    restored_exports,
                    stress_product,
                    "probability-stress",
                    extension,
                )
                copied, metadata = reader.read_export(extension, path)
                reader.assert_exact_export(
                    stress_table, stress_metadata, copied, metadata
                )
                if extension == "json":
                    assert path.read_bytes() == stress_export.read_bytes()
            record(
                "measured phase-selection stress remains exact across reopen and all three full export formats"
            )
            assert len(scientific_posts) == before_reopen_posts
            assert get(client, "/api/jobs/") == []
            assert source_hash(project) == project_digest
            record(
                "reopen and exports submit zero Pulsar calculations and preserve the saved project bytes"
            )
        assert helper_sources() == sources
        report.update(
            status="passed",
            remaining_owned_children=0,
            scientific_posts_after_reopen=0,
            project_sha256=project_digest,
            source_hashes_after=helper_sources(),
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
    parser.add_argument(
        "--source",
        type=Path,
        help="Use the verified original NuSTAR FPMA archive file at this path",
    )
    arguments = parser.parse_args()
    check_pulsar(arguments.executable, arguments.output.resolve(), arguments.source)


if __name__ == "__main__":
    main()
