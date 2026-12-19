"""Independent authenticated fit/project/export workflow through real routes.

Scientific services, fit calculations, state publication, signed native-file
grants and file verification are not replaced. Exported values are read with
Astropy/Python and checked against the original fit, rather than its encoder.
"""

from copy import deepcopy
import hashlib
import json
from uuid import uuid4
import zipfile

from astropy.io import fits
from astropy.table import Table
import httpx
import numpy as np
import pytest
from scipy.optimize import brentq
from scipy.stats import gamma

from main import create_app
from services.project_archive import verify
from services.state_manager import StateManager
from tests.backend_auth import TEST_BACKEND_SESSION_SECRET
from tests.mission_rxte import reference_events, OBSERVATION
from tests.mission_session import (
    grant as make_grant,
    grant_session as grant_session,
    run_async,
)
from tests.test_spectrum_identity_routes import client_for


CURVE_FIELDS = {"freq", "power", "m", "model_power", "ratio", "components"}


def _new_app():
    app = create_app(session_secret=TEST_BACKEND_SESSION_SECRET)
    app.state.state_manager = StateManager()
    app.state.performance_monitor = None
    return app


def _json_plain(value):
    if isinstance(value, dict):
        return {key: _json_plain(item) for key, item in value.items()}
    if isinstance(value, (tuple, list)):
        return [_json_plain(item) for item in value]
    if isinstance(value, np.ndarray):
        return _json_plain(value.tolist())
    if isinstance(value, np.generic):
        return value.item()
    return value


def _assert_exact(original, restored):
    """Compare stored representations as well as their numerical contents."""
    if isinstance(original, np.ndarray):
        assert isinstance(restored, np.ndarray)
        assert original.dtype == restored.dtype
        assert original.shape == restored.shape
        np.testing.assert_array_equal(restored, original)
    elif isinstance(original, dict):
        assert isinstance(restored, dict)
        assert restored.keys() == original.keys()
        for key in original:
            _assert_exact(original[key], restored[key])
    elif isinstance(original, (list, tuple)):
        assert type(restored) is type(original)
        assert len(restored) == len(original)
        for left, right in zip(original, restored):
            _assert_exact(left, right)
    else:
        assert restored == original


async def _success(client, path, body):
    response = await client.post(path, json=body)
    assert response.status_code == 200, response.text
    result = response.json()
    assert result["success"], result
    json.dumps(result, allow_nan=False)
    return result


async def _refused(client, path, body):
    response = await client.post(path, json=body)
    assert response.status_code in (200, 409, 422), response.text
    if response.status_code == 200:
        assert not response.json()["success"], response.json()
    return response


async def _parent_spectrum(app, client, tmp_path):
    reference = reference_events()
    observation = tmp_path / OBSERVATION.name
    with observation.open("xb") as stream:
        stream.write(OBSERVATION.read_bytes())
    await _success(
        client,
        "/api/data/load",
        {
            "file_path": str(observation),
            "file_grant": make_grant(observation, "read"),
            "name": "m82_events",
            "fmt": "ogip",
        },
    )
    loaded = app.state.state_manager.get_event_data("m82_events")
    for key in ("time", "pi", "gti", "energy", "detector_id", "mjdref"):
        np.testing.assert_array_equal(getattr(loaded, key), getattr(reference, key))
    # Ask for a width a quarter of a clock tick short of 1/16 s.
    # Older readers without TIMEDEL must still use the same measured photons.
    dt = 0.0625 - float(loaded.dt or 0) / 4
    curve = await _success(
        client,
        "/api/lightcurve/from-event-list",
        {"event_list_name": "m82_events", "dt": dt, "output_name": "m82_lc"},
    )
    direct = reference.to_lc(dt=0.0625)
    np.testing.assert_array_equal(curve["data"]["counts"], direct.counts)
    assert direct.counts.sum() == 3415
    if loaded.dt > 0:
        assert curve["data"]["dt"] == 0.0625
        assert any("time resolution" in item for item in curve["data"]["warnings"])
    parent = await _success(
        client,
        "/api/spectrum/averaged-power-spectrum",
        {
            "lightcurve_name": "m82_lc",
            "segment_size": 8.0,
            "norm": "leahy",
            "output_name": "parent_psd",
        },
    )
    psd = app.state.state_manager.get_spectrum_data("parent_psd")
    edges = reference.gti[0, 0] + np.arange(1537) / 16
    photons = np.diff(np.searchsorted(reference.time, edges)).reshape(12, 128)
    assert photons.sum() == 3311 and psd.m == 12
    power = 2 * np.sum(abs(np.fft.rfft(photons)) ** 2, axis=0)[1:-1] / photons.sum()
    np.testing.assert_array_equal(psd.freq, np.fft.rfftfreq(128, 1 / 16)[1:-1])
    np.testing.assert_allclose(psd.power, power, atol=1e-12, rtol=0)
    np.testing.assert_allclose(psd.power_err, power / np.sqrt(12), atol=1e-12, rtol=0)
    return parent["data"]


def _request(parent, output_name="constant_fit", model="constant"):
    parameters = {"noise": {"value": 2.4, "lower": 0.1, "upper": 20.0, "fixed": False}}
    if model != "constant":
        parameters.update(
            continuum_amplitude={
                "value": 0.3,
                "lower": 0.01,
                "upper": 10.0,
                "fixed": True,
            },
            continuum_index={"value": 1.0, "lower": 0.0, "upper": 4.0, "fixed": True},
        )
    if model == "power_law_lorentzian_constant":
        parameters.update(
            lorentzian_amplitude={
                "value": 0.2,
                "lower": 0.01,
                "upper": 10.0,
                "fixed": True,
            },
            lorentzian_frequency={
                "value": 3.0,
                "lower": 0.5,
                "upper": 7.0,
                "fixed": True,
            },
            lorentzian_fwhm={"value": 0.4, "lower": 0.1, "upper": 5.0, "fixed": True},
        )
    return {
        "name": parent["name"],
        "expected_result_id": parent["result_id"],
        "output_name": output_name,
        "model": model,
        "parameters": parameters,
        "min_freq": 0.5,
        "max_freq": 7.0,
        "max_iterations": 400,
        "starts": 2,
        "background": False,
    }


def _renderer_snapshot(product, request):
    return {
        "PSD Fitting": {
            "result": deepcopy(product),
            "resultInputs": deepcopy(request),
            "resultIdentity": {
                "resultId": product["result_id"],
                "backendGeneration": 1,
                "backendSessionId": product["backend_session_id"],
                "completedAt": product["created_at"],
            },
            "warnings": list(product["warnings"]),
            "stale": False,
        }
    }


def _read_export(path, format_name):
    if format_name == "ecsv":
        table = Table.read(path, format="ascii.ecsv")
        return table, table.meta
    if format_name == "fits":
        table = Table.read(path, format="fits", hdu=1)
        with fits.open(path) as hdus:
            metadata = json.loads(hdus["METADATA"].data["JSON"][0])
        return table, metadata
    payload = json.loads(path.read_text())
    table = Table(payload["columns"])
    for name, unit in payload["column_units"].items():
        if unit is not None:
            table[name].unit = unit
    return table, payload["metadata"]


def _assert_export_matches(table, metadata, stored):
    for field in CURVE_FIELDS - {"components"}:
        expected = np.broadcast_to(stored[field], np.shape(stored["freq"]))
        np.testing.assert_array_equal(table[field], expected)
    for component, values in stored["components"].items():
        np.testing.assert_array_equal(table[f"component_{component}"], values)
    assert table["freq"].unit.to_string() == "Hz"
    assert metadata["result_identity"]["result_id"] == stored["result_id"]
    assert metadata["psd_fit"] == _json_plain(
        {
            key: value
            for key, value in stored.items()
            if key not in CURVE_FIELDS or (key == "m" and np.ndim(value) == 0)
        }
    )


@pytest.mark.parametrize(
    "model", ["constant", "power_law_constant", "power_law_lorentzian_constant"]
)
def test_authenticated_fit_save_fresh_reopen_and_verified_exports(
    grant_session, tmp_path, model
):
    grant_session.submit(
        run_async,
        _authenticated_fit_save_fresh_reopen_and_verified_exports,
        tmp_path,
        model,
    ).result()


async def _authenticated_fit_save_fresh_reopen_and_verified_exports(tmp_path, model):
    app, reopened_app = _new_app(), _new_app()
    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=app), base_url="http://test"
    ) as unauthenticated:
        assert (await unauthenticated.get("/api/modeling/spectra")).status_code == 401

    async with client_for(app) as client:
        parent = await _parent_spectrum(app, client, tmp_path)
        original_psd = app.state.state_manager.get_spectrum_data(parent["name"])
        parent_identity = deepcopy(original_psd.result_identity)
        original_arrays = {
            name: np.asarray(getattr(original_psd, name)).copy()
            for name in ("freq", "power", "m", "unnorm_power", "power_err")
        }
        catalog = (await client.get("/api/modeling/spectra")).json()
        assert catalog["success"], catalog
        source = next(
            item for item in catalog["data"] if item["name"] == parent["name"]
        )
        assert source["eligible"] and source["result_id"] == parent["result_id"]
        request = _request(parent, model=model)
        response = await _success(client, "/api/modeling/fit", request)
        product = response["data"]
        assert product["schema"] == "stingray-explorer.psd-fit.v1"
        assert product["result_id"] != parent["result_id"]
        assert product["parent"]["result_id"] == parent["result_id"]
        assert product["parent"]["name"] == parent["name"]
        mask = (original_arrays["freq"] >= request["min_freq"]) & (
            original_arrays["freq"] <= request["max_freq"]
        )
        expected_frequency = original_arrays["freq"][mask]
        expected_power = original_arrays["power"][mask]
        averages = np.broadcast_to(original_arrays["m"], expected_power.shape)
        expected_components = {}
        if model != "constant":
            expected_components["continuum"] = 0.3 / expected_frequency
        if model == "power_law_lorentzian_constant":
            expected_components["lorentzian"] = 0.2 / (
                1 + 4 * ((expected_frequency - 3.0) / 0.4) ** 2
            )
        fixed_shape = sum(
            expected_components.values(), start=np.zeros(expected_frequency.shape)
        )

        def independent_score(noise):
            predicted = noise + fixed_shape
            return np.sum(averages * (predicted - expected_power) / predicted**2)

        expected_noise = brentq(independent_score, 0.1, 20.0, xtol=1e-13)
        expected_mean = expected_noise + fixed_shape
        expected_components["noise"] = np.full(expected_frequency.shape, expected_noise)
        parameters = {item["name"]: item for item in product["parameters"]}
        assert parameters["noise"]["value"] == pytest.approx(expected_noise, rel=1e-6)
        for name, submitted in request["parameters"].items():
            fitted = parameters[name]
            assert fitted["initial_value"] == submitted["value"]
            assert fitted["lower"] == submitted["lower"]
            assert fitted["upper"] == submitted["upper"]
            assert fitted["fixed"] == submitted["fixed"]
            if submitted["fixed"]:
                assert fitted["value"] == submitted["value"]
        assert product["components"].keys() == expected_components.keys()
        for name, values in expected_components.items():
            np.testing.assert_allclose(product["components"][name], values, rtol=1e-6)
        np.testing.assert_array_equal(product["freq"], original_arrays["freq"][mask])
        np.testing.assert_array_equal(product["power"], expected_power)
        np.testing.assert_allclose(product["model_power"], expected_mean, rtol=1e-6)
        assert product["convergence"]["success"]
        assert product["uncertainty"]["status"] == "available"
        expected_curvature = np.sum(
            averages * (2 * expected_power / expected_mean - 1) / expected_mean**2
        )
        assert parameters["noise"]["standard_error"] == pytest.approx(
            1 / np.sqrt(expected_curvature), rel=1e-4
        )
        expected_log_likelihood = gamma.logpdf(
            expected_power,
            a=averages,
            scale=np.asarray(product["model_power"]) / averages,
        ).sum()
        assert product["statistics"]["log_likelihood"] == pytest.approx(
            expected_log_likelihood, abs=1e-7
        )
        assert set(parent["warnings"]) <= set(product["warnings"])
        assert product["settings"]["requested"]["parameters"] == request["parameters"]
        assert original_psd.result_identity == parent_identity
        for name, values in original_arrays.items():
            np.testing.assert_array_equal(getattr(original_psd, name), values)

        stored = deepcopy(app.state.state_manager.get_analysis_result("constant_fit"))
        renderer = _renderer_snapshot(product, request)
        workspace = {
            "version": 1,
            "path": "/modeling/mle-fitting",
            "fields": {
                "Modeling:noise:draft": "unfinished.",
                "Modeling:model": model,
            },
            "preferences": {"logPanelOpen": True, "rightToolbarCollapsed": False},
        }
        project = tmp_path / "fitted-observation.srproj"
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
        assert saved["data"]["state_revision"] == before_save["state_revision"]
    original_digest = hashlib.sha256(project.read_bytes()).hexdigest()

    async with client_for(reopened_app) as client:
        opened = await _success(
            client,
            "/api/projects/open",
            {"file_path": str(project), "file_grant": make_grant(project, "read")},
        )
        assert opened["data"]["was_empty"] is True
        assert opened["data"]["renderer"] == renderer
        assert opened["data"]["workspace"] == workspace
        assert (
            app.state.state_manager.session_id
            != reopened_app.state.state_manager.session_id
        )
        reopened = reopened_app.state.state_manager.get_analysis_result("constant_fit")
        _assert_exact(stored, reopened)
        restored_parent = reopened_app.state.state_manager.get_spectrum_data(
            "parent_psd"
        )
        assert restored_parent.result_identity == parent_identity
        for name, values in original_arrays.items():
            np.testing.assert_array_equal(getattr(restored_parent, name), values)
        catalog = (await client.get("/api/utilities/io/exportable-objects")).json()
        entry = next(
            item
            for item in catalog["data"]["objects"]
            if item["name"] == "constant_fit"
        )
        assert entry["kind"] == "psd_fit" and entry["exportable"]
        assert entry["result_id"] == product["result_id"]
        before_export = (await client.get("/api/projects/status")).json()["data"]
        for format_name in ("ecsv", "json", "fits"):
            output = tmp_path / f"restored-fit.{format_name}"
            exported = await _success(
                client,
                "/api/utilities/io/export",
                {
                    "object_type": entry["object_type"],
                    "object_name": "constant_fit",
                    "expected_result_id": product["result_id"],
                    "format": format_name,
                    "destination_path": str(output),
                    "destination_grant": make_grant(output, "write"),
                },
            )
            assert exported["data"]["verified"]
            assert exported["data"]["verification"]["semantic_round_trip"]
            table, metadata = _read_export(output, format_name)
            _assert_export_matches(table, metadata, reopened)
        assert (await client.get("/api/projects/status")).json()[
            "data"
        ] == before_export
    assert hashlib.sha256(project.read_bytes()).hexdigest() == original_digest


def test_fit_workflow_refusals_preserve_parent_results_and_existing_files(
    grant_session, tmp_path
):
    grant_session.submit(
        run_async,
        _fit_workflow_refusals_preserve_parent_results_and_existing_files,
        tmp_path,
    ).result()


async def _fit_workflow_refusals_preserve_parent_results_and_existing_files(tmp_path):
    app = _new_app()
    async with client_for(app) as client:
        parent = await _parent_spectrum(app, client, tmp_path)
        product = (await _success(client, "/api/modeling/fit", _request(parent)))[
            "data"
        ]
        state = app.state.state_manager
        parent_before = deepcopy(state.get_spectrum_data("parent_psd").result_identity)
        power_before = state.get_spectrum_data("parent_psd").power.copy()
        fit_before = deepcopy(state.get_analysis_result("constant_fit"))
        before = (await client.get("/api/projects/status")).json()["data"]
        await _refused(
            client,
            "/api/modeling/fit",
            {
                **_request(parent, "stale_parent_fit"),
                "expected_result_id": str(uuid4()),
            },
        )
        await _refused(client, "/api/modeling/fit", _request(parent))
        for expected_id in (str(uuid4()), None):
            destination = tmp_path / f"refused-{expected_id}.ecsv"
            await _refused(
                client,
                "/api/utilities/io/export",
                {
                    "object_type": "analysis_result",
                    "object_name": "constant_fit",
                    "expected_result_id": expected_id,
                    "format": "ecsv",
                    "destination_path": str(destination),
                    "destination_grant": make_grant(destination, "write"),
                },
            )
            assert not destination.exists()
        destination = tmp_path / "existing.ecsv"
        export_request = {
            "object_type": "analysis_result",
            "object_name": "constant_fit",
            "expected_result_id": product["result_id"],
            "format": "ecsv",
            "destination_path": str(destination),
            "destination_grant": make_grant(destination, "write"),
        }
        await _success(client, "/api/utilities/io/export", export_request)
        original_bytes = destination.read_bytes()
        await _refused(client, "/api/utilities/io/export", export_request)
        assert destination.read_bytes() == original_bytes
        assert state.get_spectrum_data("parent_psd").result_identity == parent_before
        np.testing.assert_array_equal(
            state.get_spectrum_data("parent_psd").power, power_before
        )
        _assert_exact(fit_before, state.get_analysis_result("constant_fit"))
        assert not state.has_analysis_result("stale_parent_fit")
        assert (await client.get("/api/projects/status")).json()["data"] == before
    assert not list(tmp_path.glob(".stingray-export-*"))


def test_checksum_valid_malformed_fit_project_is_rejected_atomically(
    grant_session, tmp_path
):
    grant_session.submit(
        run_async,
        _checksum_valid_malformed_fit_project_is_rejected_atomically,
        tmp_path,
    ).result()


async def _checksum_valid_malformed_fit_project_is_rejected_atomically(tmp_path):
    source = _new_app()
    async with client_for(source) as client:
        parent = await _parent_spectrum(source, client, tmp_path)
        product = (await _success(client, "/api/modeling/fit", _request(parent)))[
            "data"
        ]
        valid = tmp_path / "valid-fit.srproj"
        await _success(
            client,
            "/api/projects/save",
            {
                "destination_path": str(valid),
                "destination_grant": make_grant(valid, "write"),
                "renderer": _renderer_snapshot(product, _request(parent)),
            },
        )
    damaged = tmp_path / "malformed-fit.srproj"
    with zipfile.ZipFile(valid) as archive, zipfile.ZipFile(damaged, "w") as output:
        for name in archive.namelist():
            body = archive.read(name)
            if name == "manifest.json":
                payload = json.loads(body)
                stored_fit = payload["state"]["$dict"]["analysis_results"]["$dict"][
                    "constant_fit"
                ]["$dict"]
                stored_fit["parent"]["$dict"]["result_id"] = ""
                body = json.dumps(payload, allow_nan=False).encode()
            output.writestr(name, body)
    # Arrays and every recorded checksum remain valid. The fit's malformed
    # identity must reject the archive before any other product is imported.
    with zipfile.ZipFile(damaged) as archive:
        verify(archive)
    target = _new_app()
    target.state.state_manager.add_analysis_result(
        "existing", {"pi": reference_events().pi.tolist()}
    )
    before = target.state.state_manager.workspace_status()
    async with client_for(target) as client:
        await _refused(
            client,
            "/api/projects/open",
            {"file_path": str(damaged), "file_grant": make_grant(damaged, "read")},
        )
    assert target.state.state_manager.workspace_status() == before
    assert target.state.state_manager.get_analysis_result("existing") == {
        "pi": reference_events().pi.tolist()
    }
    assert not target.state.state_manager.has_spectrum_data("parent_psd")
    assert not target.state.state_manager.has_analysis_result("constant_fit")
