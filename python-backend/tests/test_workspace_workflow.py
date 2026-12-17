"""Real authenticated import-to-project-to-export desktop workspace contract.

No scientific service or native-grant verification is replaced. The synthetic
FITS observation, HTTP routes, scientific objects, project archive, and exported
files all cross the same backend boundaries as the desktop application.
"""

from copy import deepcopy
import hashlib
import json
from uuid import uuid4
import warnings

from astropy.io import fits
from astropy.table import Table
import numpy as np
import pytest
from stingray import EventList

from main import create_app
from services.state_manager import StateManager
from tests.backend_auth import TEST_BACKEND_SESSION_SECRET
from tests.extended_precision import rebuild_column
from tests.test_io_utility_service import TEST_SECRET, make_grant
from tests.test_spectrum_identity_routes import client_for


def _empty_app():
    app = create_app(session_secret=TEST_BACKEND_SESSION_SECRET)
    app.state.state_manager = StateManager()
    app.state.performance_monitor = None
    return app


def _write_observation(path):
    """A pulsed counting source on a known 0.3-second instrument clock."""
    random = np.random.default_rng(419)
    ticks = np.arange(0.15, 64, 0.3)
    counts = random.poisson(200 * (1 + 0.5 * np.sin(2 * np.pi * 0.25 * ticks)))
    times = np.repeat(ticks, counts)
    channels = random.integers(0, 1000, len(times))
    primary = fits.PrimaryHDU()
    primary.header["TELESCOP"] = "NICER"
    primary.header["INSTRUME"] = "XTI"
    events = fits.BinTableHDU.from_columns(
        [
            fits.Column(name="TIME", format="D", unit="s", array=times),
            fits.Column(name="PI", format="J", array=channels),
        ],
        name="EVENTS",
    )
    intervals = fits.BinTableHDU.from_columns(
        [
            fits.Column(name="START", format="D", unit="s", array=[0.0]),
            fits.Column(name="STOP", format="D", unit="s", array=[64.0]),
        ],
        name="GTI",
    )
    for hdu in (primary, events, intervals):
        hdu.header["TELESCOP"] = "NICER"
        hdu.header["INSTRUME"] = "XTI"
        hdu.header["MJDREFI"] = 58000
        hdu.header["MJDREFF"] = 0.0
        hdu.header["TIMESYS"] = "TT"
        hdu.header["TIMEUNIT"] = "s"
        hdu.header["TIMEDEL"] = 0.3
        hdu.header["TSTART"] = 0.0
        hdu.header["TSTOP"] = 64.0
    fits.HDUList([primary, events, intervals]).writeto(path, checksum=True)
    return times, channels


async def _success(client, path, body):
    response = await client.post(path, json=body)
    assert response.status_code == 200, response.text
    payload = response.json()
    assert payload["success"], payload
    json.dumps(payload, allow_nan=False)
    return payload


@pytest.mark.asyncio
@pytest.mark.parametrize("name", [None, "recorded_coherence"])
async def test_fits_coherence_has_the_same_json_frequency_axis_as_lags(tmp_path, name):
    source = tmp_path / "coherence.evt"
    _write_observation(source)
    app = _empty_app()
    state = app.state.state_manager
    with warnings.catch_warnings(record=True):
        events = EventList.read(str(source), fmt="ogip")
    state.add_event_data("observation", events)
    dataset_id = state.get_event_identity("observation")
    pair = {
        "event_list_1_name": "observation",
        "event_list_2_name": "observation",
        "expected_dataset_ids": [dataset_id, dataset_id],
        "selection_1": {"pi_range": [200, 400]},
        "selection_2": {"pi_range": [400, 600]},
        "dt": 0.6,
        "segment_size": 9.6,
    }
    async with client_for(app) as client:
        lags = await _success(client, "/api/timing/time-lags", pair)
        response = await _success(
            client, "/api/timing/coherence", {**pair, "output_name": name}
        )
    result = response["data"]
    assert result["freq"] == lags["data"]["freq"]
    np.testing.assert_allclose(result["freq"], np.fft.rfftfreq(16, 0.6)[1:-1])
    assert len(result["coherence"]) == len(result["freq"])
    if name:
        stored = state.copy_analysis_result(
            name, expected_result_id=response["stored_result"]["result_id"]
        )
        assert stored["freq"] == result["freq"]
        assert stored["coherence"] == result["coherence"]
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
    path = tmp_path / "observation.evt"
    times, channels = _write_observation(path)
    # Older Stingray readers do not expose FITS TIMEDEL on EventList. Probe
    # that installed reader's capability, then require the application to
    # preserve exactly the timing metadata it actually supplied. The current
    # reader exercises instrument rounding and real retained warnings.
    with warnings.catch_warnings():
        warnings.simplefilter("ignore")
        reader_resolution = float(EventList.read(str(path), fmt="ogip").dt)
    await _success(
        client,
        "/api/data/load",
        {
            "file_path": str(path),
            "file_grant": make_grant(path, "read"),
            "name": "observation",
            "fmt": "ogip",
        },
    )
    state = app.state.state_manager
    loaded = state.get_event_data("observation")
    np.testing.assert_array_equal(loaded.time, times)
    np.testing.assert_array_equal(loaded.pi, channels)
    assert loaded.dt == reader_resolution
    assert reader_resolution == 0 or reader_resolution == pytest.approx(0.3)
    selection = {"pi_range": [100, 900], "time_intervals": [[0, 48]]}
    curve_inputs = {
        "event_list_name": "observation",
        "selection": selection,
        "dt": 0.5,
        "output_name": "selected_lc",
    }
    curve = await _success(client, "/api/lightcurve/from-event-list", curve_inputs)
    curve_data = curve["data"]
    expected_dt = 0.6 if reader_resolution > 0 else 0.5
    assert curve_data["dt"] == pytest.approx(expected_dt)
    if reader_resolution > 0:
        assert any("time resolution" in warning for warning in curve_data["warnings"])
    selected = (channels >= 100) & (channels < 900) & (times >= 0) & (times < 48)
    # An independent count oracle verifies that the import and selection both
    # reached the actual binning calculation, rather than merely its metadata.
    assert np.sum(state.get_lightcurve_data("selected_lc").counts) == selected.sum()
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


@pytest.mark.asyncio
async def test_authenticated_import_save_reopen_and_verified_exports(
    tmp_path, monkeypatch
):
    monkeypatch.setenv("STINGRAY_FILE_GRANT_SECRET", TEST_SECRET)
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
                "destination_grant": make_grant(project, "write"),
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
            {"file_path": str(project), "file_grant": make_grant(project, "read")},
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
                    "destination_grant": make_grant(destination, "write"),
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


@pytest.mark.asyncio
async def test_workflow_refusals_leave_saved_files_and_workspace_unchanged(
    tmp_path, monkeypatch
):
    monkeypatch.setenv("STINGRAY_FILE_GRANT_SECRET", TEST_SECRET)
    app = _empty_app()
    project = tmp_path / "existing.srproj"
    async with client_for(app) as client:
        renderer, workspace, product = await _create_workspace(app, client, tmp_path)
        request = {
            "destination_path": str(project),
            "destination_grant": make_grant(project, "write"),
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
            json={"file_path": str(project), "file_grant": make_grant(project, "read")},
        )
        assert conflict.status_code == 200
        assert not conflict.json()["success"]
        destination = tmp_path / "stale-export.ecsv"
        stale = await client.post(
            "/api/utilities/io/export",
            json={
                "object_type": "spectrum",
                "object_name": "rebinned",
                "expected_result_id": str(uuid4()),
                "format": "ecsv",
                "destination_path": str(destination),
                "destination_grant": make_grant(destination, "write"),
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
                "destination_grant": make_grant(expired, "write", expires_delta=-1),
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
            json={"file_path": str(damaged), "file_grant": make_grant(damaged, "read")},
        )
        assert failed.status_code == 200
        assert not failed.json()["success"]
    target = target_app.state.state_manager
    assert not target.has_event_data("observation")
    assert not target.has_lightcurve_data("selected_lc")
    assert not target.has_spectrum_data("rebinned")
    assert project.read_bytes() == saved_bytes
    assert not list(tmp_path.glob(".stingray-export-*"))
