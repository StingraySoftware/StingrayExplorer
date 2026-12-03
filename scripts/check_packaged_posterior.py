"""Exercise actual frozen posterior workers and independently read full samples.

The host Python only orchestrates HTTP, constructs a synthetic observation and
reads the exported numeric products. The application receives an empty PATH,
private working/cache directories and freshly generated test credentials.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import os
from pathlib import Path
import platform

from astropy.io import fits
from astropy.table import Table
from astropy import units as u
import httpx
import numpy as np
import psutil
from scipy.special import gammaln
from scipy.stats import invgamma

from check_packaged_backend import (
    create_fixture,
    live_owned_children,
    process_identity,
    wait_for,
)
from check_packaged_modeling import frozen_server, post


def read_export(path, extension):
    if extension == "ecsv":
        table = Table.read(path, format="ascii.ecsv")
        return table, table.meta
    if extension == "fits":
        table = Table.read(path, format="fits", hdu=1)
        with fits.open(path) as document:
            metadata = json.loads(document["METADATA"].data["JSON"][0])
        return table, metadata
    encoded = json.loads(path.read_text())
    table = Table(encoded["columns"])
    for name, unit in encoded["column_units"].items():
        if unit is not None:
            table[name].unit = unit
    return table, encoded["metadata"]


def export_posterior(client, grant, directory, posterior, extension):
    path = directory / f"posterior.{extension}"
    destination = grant(path, "write")
    exported = post(
        client,
        "/api/utilities/io/export",
        {
            "object_type": "analysis_result",
            "object_name": posterior["name"],
            "expected_result_id": posterior["result_id"],
            "format": extension,
            "destination_path": destination["path"],
            "destination_grant": destination["grant"],
        },
    )
    assert exported["verified"] is True
    return read_export(path, extension)


def wait_for_sampling_job(
    client, capture, executable, job_id, *, running=False, observed_workers=None
):
    identities = list(observed_workers or [])

    def observe():
        for child in capture():
            try:
                if "--multiprocessing-fork" in child.cmdline():
                    assert Path(child.exe()).resolve() == executable
                    identities.append(process_identity(child))
            except (psutil.NoSuchProcess, psutil.AccessDenied):
                pass
        response = client.get(f"/api/jobs/{job_id}")
        response.raise_for_status()
        return response.json()["data"]

    result = wait_for(
        observe,
        lambda value: (
            (bool(identities) and value["status"] == "running")
            or value["status"] in {"completed", "failed", "cancelled"}
            if running
            else value["status"] in {"completed", "failed", "cancelled"}
        ),
        "actual frozen posterior worker",
        300,
    )
    assert identities, "The posterior must run in an actual frozen child"
    return result, identities


def check_constant_oracle(table, metadata, fitted, request):
    """Independent physical density and truncated inverse-Gamma references."""
    posterior = metadata["psd_posterior"]
    assert posterior["schema"] == "stingray-explorer.psd-posterior.v1"
    assert posterior["parent_fit"]["result_id"] == fitted["result_id"]
    assert posterior["priors"] == request["priors"]
    assert posterior["settings"]["requested"] == {
        key: value for key, value in request.items() if key != "background"
    }
    names = posterior["parameter_order"]
    assert names == ["noise"]
    samples = np.asarray(table["param_noise"], dtype=float)
    steps, walkers = request["sample_steps"], request["walkers"]
    assert len(samples) == steps * walkers
    np.testing.assert_array_equal(table["step"], np.repeat(np.arange(steps), walkers))
    np.testing.assert_array_equal(table["walker"], np.tile(np.arange(walkers), steps))
    assert np.isfinite(samples).all()
    lower = request["priors"]["noise"]["lower"]
    upper = request["priors"]["noise"]["upper"]
    assert np.all((samples >= lower) & (samples <= upper))

    powers = np.asarray(fitted["power"], dtype=float)
    averaging = float(fitted["m"])
    count = len(powers)
    likelihood_constant = np.sum(
        averaging * np.log(averaging)
        - gammaln(averaging)
        + (averaging - 1) * np.log(powers)
    )
    expected_likelihood = (
        likelihood_constant
        - count * averaging * np.log(samples)
        - averaging * np.sum(powers) / samples
    )
    expected_prior = -np.log(samples) - np.log(np.log(upper) - np.log(lower))
    np.testing.assert_allclose(
        table["log_likelihood"], expected_likelihood, rtol=1e-12, atol=1e-9
    )
    np.testing.assert_allclose(table["log_prior"], expected_prior, rtol=1e-12)
    np.testing.assert_allclose(
        table["log_posterior"],
        expected_likelihood + expected_prior,
        rtol=1e-12,
        atol=1e-9,
    )
    # A bounded log-uniform prior gives the inverse-Gamma posterior below,
    # conditioned on [lower, upper]. The independent CDF tests sample shape,
    # so an accidentally doubled likelihood cannot pass by matching the MLE.
    distribution = invgamma(a=count * averaging, scale=averaging * np.sum(powers))
    cdf_low, cdf_high = distribution.cdf([lower, upper])
    uniform = np.sort((distribution.cdf(samples) - cdf_low) / (cdf_high - cdf_low))
    ranks = np.arange(1, len(samples) + 1) / len(samples)
    distance = float(
        max(np.max(ranks - uniform), np.max(uniform - ranks + 1 / len(samples)))
    )
    assert distance < 0.07, f"Full-chain inverse-Gamma CDF discrepancy {distance}"
    reference_interval = distribution.ppf(
        cdf_low + np.array([0.025, 0.975]) * (cdf_high - cdf_low)
    )
    empirical_interval = np.quantile(samples, [0.025, 0.975])
    interval_ratio = float(
        np.diff(empirical_interval)[0] / np.diff(reference_interval)[0]
    )
    assert 0.8 < interval_ratio < 1.2, interval_ratio
    summaries = {row["name"]: row for row in posterior["summaries"]}
    for key, quantile in (("q025", 0.025), ("q50", 0.5), ("q975", 0.975)):
        np.testing.assert_allclose(
            summaries["noise"][key], np.quantile(samples, quantile), rtol=1e-13
        )
    assert posterior["sampling"]["sampler_version"] == "3.1.6"
    assert posterior["sampling"]["thin_by"] == 1
    assert posterior["sampling"]["warmup_steps"] == request["warmup_steps"]
    assert posterior["rng"]["sampler_seed"] == request["seed"]
    assert posterior["diagnostics"]["rhat"] is None
    prediction = posterior["predictive"]
    assert prediction["draws"] == request["predictive_draws"]
    assert len(prediction["draw_indices"]) == request["predictive_draws"]
    levels = np.asarray(prediction["levels"])
    np.testing.assert_array_equal(levels, [0.025, 0.16, 0.5, 0.84, 0.975])
    mean = np.asarray(prediction["mean_model_quantiles"])
    observed = np.asarray(prediction["observed_power_quantiles"])
    assert mean.shape == observed.shape == (5, count)
    assert np.isfinite(mean).all() and np.isfinite(observed).all()
    assert np.all(np.diff(mean, axis=0) >= 0)
    assert np.all(np.diff(observed, axis=0) >= 0)
    indices = np.asarray(prediction["draw_indices"], dtype=int)
    expected_model_band = np.repeat(
        np.quantile(samples[indices], levels)[:, None], count, axis=1
    )
    np.testing.assert_allclose(mean, expected_model_band, rtol=1e-13)
    assert np.median(observed[-1] - observed[0]) > np.median(mean[-1] - mean[0])
    assert set(fitted["warnings"]) <= set(posterior["warnings"])
    return {
        "draws": len(samples),
        "bins": count,
        "m": averaging,
        "inverse_gamma_cdf_discrepancy": distance,
        "inverse_gamma_interval_width_ratio": interval_ratio,
    }


def check_compound_oracle(table, metadata, fitted, request):
    """Reconstruct every physical free/fixed component and full sample density."""
    posterior = metadata["psd_posterior"]
    assert posterior["parent_fit"]["result_id"] == fitted["result_id"]
    assert posterior["priors"] == request["priors"]
    assert posterior["settings"]["requested"] == {
        key: value for key, value in request.items() if key != "background"
    }
    assert posterior["sampling"]["warmup_steps"] == request["warmup_steps"]
    assert posterior["predictive"]["draws"] == request["predictive_draws"]
    assert posterior["parameter_order"] == ["noise", "lorentzian_amplitude"]
    assert posterior["parameters"] == fitted["parameters"]
    noise = np.asarray(table["param_noise"])
    height = np.asarray(table["param_lorentzian_amplitude"])
    steps, walkers = request["sample_steps"], request["walkers"]
    assert len(noise) == len(height) == steps * walkers
    np.testing.assert_array_equal(table["step"], np.repeat(np.arange(steps), walkers))
    np.testing.assert_array_equal(table["walker"], np.tile(np.arange(walkers), steps))
    fixed = {row["name"]: row["value"] for row in fitted["parameters"] if row["fixed"]}
    frequency, powers = map(np.asarray, (fitted["freq"], fitted["power"]))
    continuum = fixed["continuum_amplitude"] * frequency ** (-fixed["continuum_index"])
    profile = 1 / (
        1
        + 4
        * ((frequency - fixed["lorentzian_frequency"]) / fixed["lorentzian_fwhm"]) ** 2
    )
    mean = noise[:, None] + continuum + height[:, None] * profile
    averaging = float(fitted["m"])
    likelihood = np.sum(
        averaging * np.log(averaging)
        - gammaln(averaging)
        + (averaging - 1) * np.log(powers)
        - averaging * np.log(mean)
        - averaging * powers / mean,
        axis=1,
    )
    constant_prior = request["priors"]["noise"]
    amplitude_prior = request["priors"]["lorentzian_amplitude"]
    prior = (
        -np.log(constant_prior["upper"] - constant_prior["lower"])
        - np.log(height)
        - np.log(np.log(amplitude_prior["upper"]) - np.log(amplitude_prior["lower"]))
    )
    for values, support in ((noise, constant_prior), (height, amplitude_prior)):
        assert np.isfinite(values).all()
        assert np.all((values >= support["lower"]) & (values <= support["upper"]))
    np.testing.assert_allclose(
        table["log_likelihood"], likelihood, rtol=1e-11, atol=1e-8
    )
    np.testing.assert_allclose(table["log_prior"], prior, rtol=1e-12)
    np.testing.assert_allclose(
        table["log_posterior"], likelihood + prior, rtol=1e-11, atol=1e-8
    )
    indices = np.asarray(posterior["predictive"]["draw_indices"], dtype=int)
    np.testing.assert_allclose(
        posterior["predictive"]["mean_model_quantiles"],
        np.quantile(mean[indices], [0.025, 0.16, 0.5, 0.84, 0.975], axis=0),
        rtol=1e-13,
    )
    assert posterior["diagnostics"]["status"] in {"adequate", "insufficient"}
    assert posterior["diagnostics"]["reliable"] is (
        posterior["diagnostics"]["status"] == "adequate"
    )
    if not posterior["diagnostics"]["reliable"]:
        assert posterior["warnings"]
    return {
        "parameters": 2,
        "draws": len(noise),
        "bins": len(frequency),
        "diagnostic_status": posterior["diagnostics"]["status"],
    }


def check_posterior(executable, output):
    if os.name != "posix":
        raise ValueError("The frozen posterior smoke currently certifies POSIX hosts")
    executable = executable.resolve(strict=True)
    receipt = json.loads((executable.parent / "build-receipt.json").read_text())
    assert receipt["architecture"] == platform.machine()
    assert receipt["versions"]["emcee"] == "3.1.6"
    output.mkdir(parents=True, exist_ok=False)
    observation = output / "posterior-observation.evt"
    create_fixture(observation)
    project = output / "posterior-project.srproj"
    checks = []
    report = {
        "schema": "stingray-explorer.packaged-posterior-smoke.v1",
        "status": "running",
        "backend_receipt": receipt,
        "checks": checks,
        "host_python_role": "HTTP orchestration, fixture generation and independent numeric readers only",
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
            assert client.get("/api/modeling/posterior/fits").status_code == 200
            unauthenticated = httpx.get(
                str(client.base_url.join("/api/modeling/posterior/fits")),
                trust_env=False,
            )
            assert unauthenticated.status_code == 401
            record("posterior routes retain actual authenticated-session protection")
            selected = grant(observation, "read")
            post(
                client,
                "/api/data/load",
                {
                    "file_path": selected["path"],
                    "file_grant": selected["grant"],
                    "name": "posterior_observation",
                    "fmt": "ogip",
                },
            )
            spectrum = post(
                client,
                "/api/spectrum/averaged-power-spectrum",
                {
                    "event_list_name": "posterior_observation",
                    "dt": 1 / 128,
                    "segment_size": 8,
                    "norm": "leahy",
                    "output_name": "posterior_source",
                },
            )
            fitted = post(
                client,
                "/api/modeling/fit",
                {
                    "name": "posterior_source",
                    "expected_result_id": spectrum["result_id"],
                    "output_name": "posterior_noise_fit",
                    "model": "constant",
                    "parameters": {
                        "noise": {
                            "value": 2,
                            "lower": 0.01,
                            "upper": 100,
                            "fixed": False,
                        }
                    },
                    "min_freq": 20,
                    "max_freq": 21,
                    "max_iterations": 1000,
                    "starts": 1,
                    "background": False,
                },
            )
            request = {
                "fit_name": fitted["name"],
                "expected_fit_id": fitted["result_id"],
                "output_name": "frozen_noise_posterior",
                "priors": {
                    "noise": {"kind": "log_uniform", "lower": 1.0, "upper": 4.0}
                },
                "walkers": 16,
                "warmup_steps": 300,
                "sample_steps": 1600,
                "seed": 1042,
                "predictive_draws": 128,
                "background": True,
            }
            submitted = post(client, "/api/modeling/sample", request)
            completed, completed_workers = wait_for_sampling_job(
                client, capture, executable, submitted["job_id"]
            )
            assert completed["status"] == "completed", completed.get("error")
            response = client.get(f"/api/jobs/{submitted['job_id']}/result").json()
            assert response["success"], response.get("message")
            posterior = response["data"]
            assert posterior["parent_fit"]["result_id"] == fitted["result_id"]
            assert posterior["source_spectrum"]["result_id"] == spectrum["result_id"]
            assert posterior["result_id"] not in {
                fitted["result_id"],
                spectrum["result_id"],
            }
            assert posterior["schema"] == "stingray-explorer.psd-posterior-view.v1"
            assert posterior["display"]["full_chain_included"] is False
            assert posterior["display"]["export_full_chain_available"] is True
            assert (
                posterior["display"]["original_draws"]
                == request["walkers"] * request["sample_steps"]
            )
            assert len(posterior["posterior_samples"]) <= 1024
            assert "chain" not in posterior
            assert set(fitted["warnings"]) <= set(posterior["warnings"])
            record(
                "actual frozen MCMC worker returns a bounded posterior view with immutable parent identities"
            )
            original_export = output / "original-export"
            original_export.mkdir()
            original_table, original_metadata = export_posterior(
                client, grant, original_export, posterior, "json"
            )
            oracle = check_constant_oracle(
                original_table, original_metadata, fitted, request
            )
            record(
                "full frozen samples match independent physical Gamma densities and inverse-Gamma posterior",
                **oracle,
            )
            record(
                "predictive power scatter is distinct from uncertainty in the mean spectrum"
            )

            wait_for(
                lambda: live_owned_children(completed_workers),
                lambda value: not value,
                "completed frozen sampler disappearance",
                20,
            )

            compound_fit = post(
                client,
                "/api/modeling/fit",
                {
                    "name": "posterior_source",
                    "expected_result_id": spectrum["result_id"],
                    "output_name": "posterior_compound_fit",
                    "model": "power_law_lorentzian_constant",
                    "parameters": {
                        "noise": {
                            "value": 2,
                            "lower": 0.01,
                            "upper": 20,
                            "fixed": False,
                        },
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
                            "value": 500,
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
                    "min_freq": 1,
                    "max_freq": 16,
                    "max_iterations": 1000,
                    "starts": 3,
                    "background": False,
                },
            )
            compound_request = {
                **request,
                "fit_name": compound_fit["name"],
                "expected_fit_id": compound_fit["result_id"],
                "output_name": "frozen_compound_posterior",
                "priors": {
                    "noise": {"kind": "uniform", "lower": 0.01, "upper": 20.0},
                    "lorentzian_amplitude": {
                        "kind": "log_uniform",
                        "lower": 0.001,
                        "upper": 10000.0,
                    },
                },
                "walkers": 12,
                "warmup_steps": 100,
                "sample_steps": 256,
                "seed": 107,
                "predictive_draws": 32,
            }
            submitted = post(client, "/api/modeling/sample", compound_request)
            completed, compound_workers = wait_for_sampling_job(
                client, capture, executable, submitted["job_id"]
            )
            assert completed["status"] == "completed", completed.get("error")
            response = client.get(f"/api/jobs/{submitted['job_id']}/result").json()
            assert response["success"], response.get("message")
            compound_posterior = response["data"]
            compound_directory = output / "compound-original"
            compound_directory.mkdir()
            compound_table, compound_metadata = export_posterior(
                client, grant, compound_directory, compound_posterior, "json"
            )
            compound_oracle = check_compound_oracle(
                compound_table, compound_metadata, compound_fit, compound_request
            )
            record(
                "frozen multidimensional sampler preserves mixed priors, fixed components and exact predictive model equations",
                **compound_oracle,
            )
            wait_for(
                lambda: live_owned_children(compound_workers),
                lambda value: not value,
                "completed compound sampler disappearance",
                20,
            )

            cancelled_request = {
                **request,
                "output_name": "cancelled_frozen_posterior",
                "walkers": 8,
                "warmup_steps": 100,
                "sample_steps": 20_000,
                "predictive_draws": 32,
                "seed": 37,
            }
            submitted = post(client, "/api/modeling/sample", cancelled_request)
            running, identities = wait_for_sampling_job(
                client, capture, executable, submitted["job_id"], running=True
            )
            assert running["status"] == "running", running.get("error")
            post(client, f"/api/jobs/{submitted['job_id']}/cancel", {})
            stopped, _ = wait_for_sampling_job(
                client,
                capture,
                executable,
                submitted["job_id"],
                observed_workers=identities,
            )
            assert stopped["status"] == "cancelled", stopped.get("error")
            wait_for(
                lambda: live_owned_children(identities),
                lambda value: not value,
                "cancelled posterior worker cleanup",
                20,
            )
            catalog = client.get("/api/modeling/posteriors").json()
            assert catalog["success"]
            assert cancelled_request["output_name"] not in {
                item["name"] for item in catalog["data"]
            }
            record(
                "cancellation terminates the real frozen sampler and publishes no posterior"
            )

            renderer = {
                "PSD Posterior": {
                    "result": posterior,
                    "resultInputs": request,
                    "resultIdentity": {
                        "resultId": posterior["result_id"],
                        "backendGeneration": 1,
                        "backendSessionId": posterior["backend_session_id"],
                        "completedAt": posterior["created_at"],
                    },
                    "warnings": posterior["warnings"],
                    "stale": False,
                }
            }
            workspace = {
                "version": 1,
                "fields": {"packagedPosteriorUnsentSeed": "999"},
                "path": "/modeling/mcmc",
            }
            destination = grant(project, "write")
            post(
                client,
                "/api/projects/save",
                {
                    "destination_path": destination["path"],
                    "destination_grant": destination["grant"],
                    "renderer": renderer,
                    "workspace": workspace,
                },
            )
            record(
                "actual posterior product and bounded renderer snapshot save with a separate unsent draft"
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
                f"/api/modeling/posteriors/{posterior['name']}",
                params={"expected_result_id": posterior["result_id"]},
            ).json()
            assert restored["success"] and restored["data"] == posterior
            job_response = client.get("/api/jobs/")
            job_response.raise_for_status()
            jobs = job_response.json()
            assert jobs["success"] and jobs["data"] == []
            record(
                "fresh frozen server reopens the exact posterior view and draft without resampling"
            )
            for extension in ("ecsv", "json", "fits"):
                directory = output / f"reopened-{extension}"
                directory.mkdir()
                table, metadata = export_posterior(
                    client, grant, directory, posterior, extension
                )
                assert table.colnames == original_table.colnames
                for column in table.colnames:
                    np.testing.assert_array_equal(table[column], original_table[column])
                    assert u.Unit(table[column].unit or "") == u.Unit(
                        original_table[column].unit or ""
                    )
                assert metadata == original_metadata
                assert (
                    metadata["result_identity"]["result_id"] == posterior["result_id"]
                )
                check_constant_oracle(table, metadata, fitted, request)
                record(
                    f"fresh-reopened full posterior {extension.upper()} preserves every sample, density and metadata value"
                )
            directory = output / "compound-reopened"
            directory.mkdir()
            table, metadata = export_posterior(
                client, grant, directory, compound_posterior, "json"
            )
            assert table.colnames == compound_table.colnames
            for column in table.colnames:
                np.testing.assert_array_equal(table[column], compound_table[column])
                assert u.Unit(table[column].unit or "") == u.Unit(
                    compound_table[column].unit or ""
                )
            assert metadata == compound_metadata
            check_compound_oracle(table, metadata, compound_fit, compound_request)
            record(
                "fresh project reopen preserves the entire multidimensional posterior and mixed priors"
            )
            assert hashlib.sha256(project.read_bytes()).hexdigest() == project_digest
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
    check_posterior(arguments.executable, arguments.output.resolve())


if __name__ == "__main__":
    main()
