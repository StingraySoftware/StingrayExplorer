"""Real authenticated import-to-project-to-export desktop workspace contract.

The original measured RXTE/PCA M82 observation, authenticated HTTP routes,
scientific products, project archive and exact exports cross the same backend
boundaries as the desktop application.
"""

from copy import deepcopy
import hashlib
import json
from uuid import uuid4

from astropy.io import fits
from astropy.table import Table
import numpy as np
import pytest

from main import create_app
from services.state_manager import StateManager
from tests.backend_auth import TEST_BACKEND_SESSION_SECRET
from tests.extended_precision import rebuild_column
from tests.mission_rxte import OBSERVATION, reference_events
from tests.mission_session import grant, grant_session as grant_session, run_async
from tests.file_grants import sign_grant
from tests.test_spectrum_identity_routes import client_for


def _empty_app():
    app = create_app(session_secret=TEST_BACKEND_SESSION_SECRET)
    app.state.state_manager = StateManager()
    app.state.performance_monitor = None
    return app


async def _success(client, path, body):
    response = await client.post(path, json=body)
    assert response.status_code == 200, response.text
    payload = response.json()
    assert payload["success"], payload
    json.dumps(payload, allow_nan=False)
    return payload


@pytest.mark.parametrize("name", [None, "recorded_coherence"])
def test_fits_coherence_has_the_same_json_frequency_axis_as_lags(name, grant_session):
    grant_session.submit(run_async, _measured_lags_and_coherence, name).result(timeout=60)


async def _measured_lags_and_coherence(name):
    app = _empty_app()
    state = app.state.state_manager
    measured = reference_events()
    start = float(np.ceil(measured.gti[0, 0]))
    interval = [start, start + 64]
    assert interval[1] < measured.gti[0, 1]
    async with client_for(app) as client:
        await _success(client, "/api/data/load", dict(file_path=str(OBSERVATION),
                       file_grant=grant(OBSERVATION, "read"), name="observation", fmt="ogip"))
        loaded = state.get_event_data("observation")
        np.testing.assert_array_equal(loaded.time, measured.time)
        np.testing.assert_array_equal(loaded.pi, measured.pi)
        dataset_id = state.get_event_identity("observation")
        pair = {
            "event_list_1_name": "observation", "event_list_2_name": "observation",
            "expected_dataset_ids": [dataset_id, dataset_id],
            "selection_1": {"pi_range": [0, 64], "time_intervals": [interval]},
            "selection_2": {"pi_range": [64, 256], "time_intervals": [interval]},
            "dt": 0.5, "segment_size": 8,
        }
        lags = await _success(client, "/api/timing/time-lags", pair)
        response = await _success(client, "/api/timing/coherence", {**pair, "output_name": name})
    result = response["data"]
    assert result["freq"] == lags["data"]["freq"]
    freq = np.fft.rfftfreq(16, 0.5)[1:-1]
    np.testing.assert_array_equal(result["freq"], freq)
    edges = start + np.arange(129) / 2
    counts = [np.diff(np.searchsorted(measured.time[(measured.pi >= lo) & (measured.pi < hi)], edges)).reshape(8, 16)
              for lo, hi in ((0, 64), (64, 256))]
    first, second = [np.fft.rfft(row, axis=1)[:,1:-1] for row in counts]
    cross = np.mean(first.conj()*second, axis=0)
    powers = [np.mean(abs(values)**2, axis=0) for values in (first, second)]
    noise = [row.sum(axis=1).mean() for row in counts]
    p1, p2 = powers
    bias = (p1*p2-(p1-noise[0])*(p2-noise[1]))/8
    coherence = np.maximum(abs(cross)**2-bias, 0)/(p1*p2)
    np.testing.assert_allclose(result["coherence"], coherence, rtol=2e-13, atol=1e-14)
    np.testing.assert_allclose(lags["data"]["time_lags"], np.angle(cross)/(2*np.pi*freq), rtol=2e-13, atol=1e-14)
    if name:
        stored = state.copy_analysis_result(name, expected_result_id=response["stored_result"]["result_id"])
        assert stored["freq"] == result["freq"] and stored["coherence"] == result["coherence"]
    else:
        assert "stored_result" not in response


def _analysis_record(data, inputs, warnings):
    return {
        "result": deepcopy(data),
        "resultInputs": deepcopy(inputs),
        "resultIdentity": {
            "resultId": data["result_id"],
            "backendGeneration": 1,
            "backendSessionId": data["backend_session_id"],
            "completedAt": data["created_at"],
        },
        "warnings": list(warnings),
        "stale": False,
    }


def _diagnostic_record(parent, kind, response, inputs):
    workspace_key = "QuickLook/AvgPowerSpectrum/index.tsx"
    completed_at = "2026-11-12T12:00:00.000Z"
    key = "__diagnostic__:" + json.dumps(
        [workspace_key, kind, parent["name"], parent["result_id"]],
        separators=(",", ":"),
    )
    return key, {
        "result": {
            "schema": "stingray-explorer.diagnostic.v1",
            "workspaceKey": workspace_key,
            "kind": kind,
            "parentName": parent["name"],
            "parentResultId": parent["result_id"],
            "data": deepcopy(response["data"]),
            "inputs": deepcopy(inputs),
            "completedAt": completed_at,
        },
        "resultInputs": deepcopy(inputs),
        "resultIdentity": {
            "resultId": str(uuid4()),
            "backendGeneration": 1,
            "backendSessionId": None,
            "completedAt": completed_at,
        },
        "warnings": list(response.get("warnings", [])),
        "stale": False,
    }


async def _create_workspace(app, client, tmp_path):
    path = OBSERVATION
    measured = reference_events()
    # The original measured FITS event clock is preserved. Request a slightly
    # off-grid bin width to exercise actual instrument tick adjustment.
    start = float(np.ceil(measured.gti[0, 0]))
    assert start + 48 < measured.gti[0, 1]
    await _success(client, "/api/data/load", {"file_path": str(path),
        "file_grant": grant(path, "read"), "name": "observation", "fmt": "ogip"})
    state = app.state.state_manager
    loaded = state.get_event_data("observation")
    np.testing.assert_array_equal(loaded.time, measured.time)
    np.testing.assert_array_equal(loaded.pi, measured.pi)
    np.testing.assert_array_equal(loaded.gti, measured.gti)
    assert loaded.dt == measured.dt == 2**-20
    selection = {"pi_range": [0, 256], "time_intervals": [[start, start + 48]]}
    curve_inputs = {"event_list_name": "observation", "selection": selection,
                    "dt": 0.5000001, "output_name": "selected_lc"}
    curve = await _success(client, "/api/lightcurve/from-event-list", curve_inputs)
    curve_data = curve["data"]
    assert curve_data["dt"] == pytest.approx(0.5)
    assert any("time resolution" in warning for warning in curve_data["warnings"])
    selected = (measured.pi >= 0) & (measured.pi < 256) & (measured.time >= start) & (measured.time < start + 48)
    counts = np.diff(np.searchsorted(measured.time[selected], start + np.arange(97) / 2))
    np.testing.assert_array_equal(state.get_lightcurve_data("selected_lc").counts, counts)
    assert counts.sum() == selected.sum()
    assert curve_data["inputs"][0]["selection"]["n_events"] == selected.sum()
    spectrum_inputs = {
        "lightcurve_name": "selected_lc",
        "segment_size": 12.0,
        "norm": "leahy",
        "output_name": "averaged",
    }
    spectrum = await _success(
        client, "/api/spectrum/averaged-power-spectrum", spectrum_inputs
    )
    spectrum_data = spectrum["data"]
    assert set(curve_data["warnings"]) <= set(spectrum_data["warnings"])
    assert spectrum_data["n_segments"] == 4
    # Independent FFT from the same measured light-curve bins.
    fft = np.fft.rfft(counts.reshape(4, 24), axis=1)[:, 1:-1]
    reference_leahy = 2*np.mean(abs(fft)**2, axis=0)/(counts.sum()/4)
    np.testing.assert_allclose(spectrum_data["power"], reference_leahy, rtol=2e-13, atol=1e-14)
    fractional = await _success(
        client,
        "/api/spectrum/renormalize",
        {
            "name": "averaged",
            "expected_result_id": spectrum_data["result_id"],
            "norm": "frac",
            "output_name": "fractional",
        },
    )
    rebinned = await _success(
        client,
        "/api/spectrum/rebin",
        {
            "name": "fractional",
            "expected_result_id": fractional["data"]["result_id"],
            "rebin_factor": 2.0,
            "output_name": "rebinned",
        },
    )
    renderer = {
        "Light Curve": _analysis_record(curve_data, curve_inputs, curve["warnings"]),
        "Averaged Power Spectrum": _analysis_record(
            spectrum_data, spectrum_inputs, spectrum["warnings"]
        ),
    }
    for kind, route, options in (
        ("white-noise", "white-noise-level", {}),
        ("band-rms", "band-rms", {"min_freq": 0.15, "max_freq": 0.4}),
        ("significance", "significant-powers", {"threshold": 0.01}),
        (
            "modulation-upper-limit",
            "modulation-upper-limit",
            {"min_freq": 0.15, "max_freq": 0.4, "confidence": 0.95},
        ),
    ):
        inputs = {
            "name": "averaged",
            "expected_result_id": spectrum_data["result_id"],
            **options,
        }
        response = await _success(client, f"/api/spectrum/{route}", inputs)
        assert response["data"]["result_id"] == spectrum_data["result_id"]
        key, record = _diagnostic_record(spectrum_data, kind, response, inputs)
        renderer[key] = record
    workspace = {
        "version": 1,
        "path": "/quicklook/avg-power-spectrum",
        "fields": {
            "QuickLook/AvgPowerSpectrum/index.tsx:eventList:1": "observation",
            "QuickLook/AvgPowerSpectrum/index.tsx:dt:2": "unfinished.",
            "QuickLook/AvgPowerSpectrum/index.tsx:chart:1:range": [0.1, 0.5],
        },
        "preferences": {"logPanelOpen": True, "rightToolbarCollapsed": False},
    }
    return renderer, workspace, rebinned["data"]


def test_authenticated_import_save_reopen_and_verified_exports(tmp_path, grant_session):
    grant_session.submit(run_async, _authenticated_workspace, tmp_path).result(timeout=120)


async def _authenticated_workspace(tmp_path):
    original_app, restored_app = _empty_app(), _empty_app()
    project = tmp_path / "analysis.srproj"
    async with client_for(original_app) as client:
        renderer, workspace, product = await _create_workspace(
            original_app, client, tmp_path
        )
        before_save = (await client.get("/api/projects/status")).json()["data"]
        saved = await _success(
            client,
            "/api/projects/save",
            {
                "destination_path": str(project),
                "destination_grant": grant(project, "write"),
                "renderer": renderer,
                "workspace": workspace,
            },
        )
        assert saved["data"]["backend_session_id"] == before_save["backend_session_id"]
        assert saved["data"]["state_revision"] == before_save["state_revision"]
    saved_sha256 = hashlib.sha256(project.read_bytes()).hexdigest()
    source = original_app.state.state_manager
    restored = restored_app.state.state_manager
    assert source.session_id != restored.session_id
    async with client_for(restored_app) as client:
        opened = await _success(
            client,
            "/api/projects/open",
            {"file_path": str(project), "file_grant": grant(project, "read")},
        )
        assert opened["data"]["renderer"] == renderer
        assert opened["data"]["workspace"] == workspace
        assert opened["data"]["was_empty"] is True
        assert opened["data"]["merged"] is False
        assert opened["data"]["backend_session_id"] == restored.session_id
        before_export = (await client.get("/api/projects/status")).json()["data"]
        assert opened["data"]["state_revision"] == before_export["state_revision"]
        assert opened["data"]["counts"]["spectrum_data"] == 3
        assert restored.get_event_identity("observation") == source.get_event_identity(
            "observation"
        )
        for attribute in ("time", "pi", "gti"):
            np.testing.assert_array_equal(
                getattr(restored.get_event_data("observation"), attribute),
                getattr(source.get_event_data("observation"), attribute),
            )
        original_curve = source.get_lightcurve_data("selected_lc")
        restored_curve = restored.get_lightcurve_data("selected_lc")
        assert original_curve.result_identity == restored_curve.result_identity
        assert restored.get_lightcurve_identity("selected_lc") == (
            source.get_lightcurve_identity("selected_lc")
        )
        for attribute in ("time", "counts", "counts_err", "gti"):
            np.testing.assert_array_equal(
                getattr(restored_curve, attribute), getattr(original_curve, attribute)
            )
        for name in ("averaged", "fractional", "rebinned"):
            original_product = source.get_spectrum_data(name)
            restored_product = restored.get_spectrum_data(name)
            assert original_product.result_identity == restored_product.result_identity
            for attribute in (
                "freq",
                "power",
                "unnorm_power",
                "power_err",
                "df",
                "m",
                "k",
            ):
                np.testing.assert_array_equal(
                    getattr(restored_product, attribute),
                    getattr(original_product, attribute),
                )
        for fmt in ("ecsv", "json", "fits"):
            destination = tmp_path / f"restored-spectrum.{fmt}"
            exported = await _success(
                client,
                "/api/utilities/io/export",
                {
                    "object_type": "spectrum",
                    "object_name": "rebinned",
                    "expected_result_id": product["result_id"],
                    "format": fmt,
                    "destination_path": str(destination),
                    "destination_grant": grant(destination, "write"),
                },
            )
            assert exported["data"]["verified"]
            assert exported["data"]["verification"]["semantic_round_trip"]
            if fmt == "ecsv":
                table = Table.read(destination, format="ascii.ecsv")
                metadata = table.meta
            elif fmt == "fits":
                table = Table.read(destination, format="fits", hdu=1)
                with fits.open(destination) as hdus:
                    metadata = json.loads(hdus["METADATA"].data["JSON"][0])
            else:
                payload = json.loads(destination.read_text())
                table = Table(payload["columns"])
                metadata = payload["metadata"]
            stored = restored.get_spectrum_data("rebinned")
            np.testing.assert_array_equal(rebuild_column(table, "freq"), stored.freq)
            np.testing.assert_array_equal(rebuild_column(table, "power"), stored.power)
            assert metadata["result_identity"] == stored.result_identity
            assert metadata["result_identity"]["warnings"] == product["warnings"]
        assert (await client.get("/api/projects/status")).json()[
            "data"
        ] == before_export
    assert hashlib.sha256(project.read_bytes()).hexdigest() == saved_sha256


def test_workflow_refusals_leave_saved_files_and_workspace_unchanged(tmp_path, grant_session):
    grant_session.submit(run_async, _workspace_refusals, tmp_path).result(timeout=120)


async def _workspace_refusals(tmp_path):
    import os
    import secrets
    import time
    from services.utility_helpers import FILE_GRANT_SECRET_ENV

    # Disposable test child only. The independently signed expired token uses
    # a new test-only launch authority, never the running application's secret.
    secret = secrets.token_hex(32)
    os.environ[FILE_GRANT_SECRET_ENV] = secret
    app = _empty_app()
    project = tmp_path / "existing.srproj"
    async with client_for(app) as client:
        renderer, workspace, product = await _create_workspace(app, client, tmp_path)
        request = {
            "destination_path": str(project),
            "destination_grant": grant(project, "write"),
            "renderer": renderer,
            "workspace": workspace,
        }
        await _success(client, "/api/projects/save", request)
        before_failures = (await client.get("/api/projects/status")).json()["data"]
        saved_bytes = project.read_bytes()
        original_identity = deepcopy(
            app.state.state_manager.get_spectrum_data("rebinned").result_identity
        )
        original_power = app.state.state_manager.get_spectrum_data(
            "rebinned"
        ).power.copy()
        refused = await client.post("/api/projects/save", json=request)
        assert refused.status_code == 200
        assert not refused.json()["success"]
        assert project.read_bytes() == saved_bytes
        # Reopening into conflicting names must not partially merge either
        # scientific state or the renderer snapshot.
        conflict = await client.post(
            "/api/projects/open",
            json={"file_path": str(project), "file_grant": grant(project, "read")},
        )
        assert conflict.status_code == 200
        assert not conflict.json()["success"]
        destination = tmp_path / "stale-export.ecsv"
        stale = await client.post(
            "/api/utilities/io/export",
            json={
                "object_type": "spectrum",
                "object_name": "rebinned",
                "expected_result_id": app.state.state_manager.get_spectrum_data("averaged").result_identity["result_id"],
                "format": "ecsv",
                "destination_path": str(destination),
                "destination_grant": grant(destination, "write"),
            },
        )
        assert stale.status_code == 200
        assert not stale.json()["success"]
        assert not destination.exists()
        assert product["result_id"] == original_identity["result_id"]
        stored = app.state.state_manager.get_spectrum_data("rebinned")
        assert stored.result_identity == original_identity
        np.testing.assert_array_equal(stored.power, original_power)
        expired = tmp_path / "expired.srproj"
        failed = await client.post(
            "/api/projects/save",
            json={
                **request,
                "destination_path": str(expired),
                "destination_grant": sign_grant(secret, expired, "write", expires=int(time.time()) - 1),
            },
        )
        assert failed.status_code == 200
        assert not failed.json()["success"]
        assert not expired.exists()
        assert (await client.get("/api/projects/status")).json()[
            "data"
        ] == before_failures
    damaged = tmp_path / "damaged.srproj"
    damaged.write_bytes(saved_bytes[:-25])
    target_app = _empty_app()
    async with client_for(target_app) as client:
        failed = await client.post(
            "/api/projects/open",
            json={"file_path": str(damaged), "file_grant": grant(damaged, "read")},
        )
        assert failed.status_code == 200
        assert not failed.json()["success"]
    target = target_app.state.state_manager
    assert not target.has_event_data("observation")
    assert not target.has_lightcurve_data("selected_lc")
    assert not target.has_spectrum_data("rebinned")
    assert project.read_bytes() == saved_bytes
    assert not list(tmp_path.glob(".stingray-export-*"))
