"""Authenticated posterior admission and immutable-source refusal regressions.

These tests use the real routes, registered fit records and the RXTE PCA M82
observation. They do not replace the sampler, state publication or services.
"""

from copy import deepcopy
from uuid import uuid4

import httpx
import numpy as np
import pytest

from tests.mission_rxte import reference_events
from tests.mission_session import (
    grant as make_grant,
    grant_session as grant_session,
    run_async,
)
from tests.test_modeling_workflow import (
    _assert_exact,
    _new_app,
    _parent_spectrum,
    _refused,
    _request as _fit_request,
    _success,
)
from tests.test_spectrum_identity_routes import client_for


def _request(fitted, **changes):
    return {
        "fit_name": fitted["name"],
        "expected_fit_id": fitted["result_id"],
        "output_name": "posterior",
        "priors": {"noise": {"kind": "log_uniform", "lower": 0.5, "upper": 5.0}},
        "walkers": 12,
        "warmup_steps": 40,
        "sample_steps": 40,
        "seed": 43,
        "predictive_draws": 32,
        "background": False,
        **changes,
    }


async def _fit(app, client, tmp_path, *, all_fixed=False, bounded_noise=False):
    parent = await _parent_spectrum(app, client, tmp_path)
    body = _fit_request(parent)
    if all_fixed:
        body["parameters"]["noise"] = {
            "value": 2.0,
            "lower": 2.0,
            "upper": 2.0,
            "fixed": True,
        }
    elif bounded_noise:
        body["parameters"]["noise"] = {
            "value": 0.8,
            "lower": 0.1,
            "upper": 1.0,
            "fixed": False,
        }
    fitted = (await _success(client, "/api/modeling/fit", body))["data"]
    return parent, fitted


@pytest.mark.asyncio
async def test_every_posterior_endpoint_rejects_unauthenticated_requests():
    app = _new_app()
    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=app), base_url="http://test"
    ) as client:
        for path in (
            "/api/modeling/posterior/fits",
            "/api/modeling/posteriors",
            "/api/modeling/posteriors/example?expected_result_id=example-id",
        ):
            assert (await client.get(path)).status_code == 401
        assert (await client.post("/api/modeling/sample", json={})).status_code == 401
    assert not app.state.state_manager.list_analysis_result_names()


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "changes",
    [
        {"seed": True},
        {"seed": -1},
        {"seed": 2**32},
        {"walkers": 3},
        {"walkers": 5},
        {"walkers": 130},
        {"walkers": 4.0},
        {"warmup_steps": 19},
        {"sample_steps": 19},
        {"sample_steps": 20_001},
        {"predictive_draws": 31},
        {"predictive_draws": 513},
        {"background": "false"},
        {"priors": {}},
        {"priors": {"noise": {"kind": "expression", "lower": 0.5, "upper": 5}}},
        {"priors": {"noise": {"kind": "log_uniform", "lower": 0, "upper": 5}}},
        {"priors": {"noise": {"kind": "uniform", "lower": 2, "upper": 2}}},
        {"priors": {"noise": {"kind": "uniform", "lower": -1, "upper": 5}}},
        {"priors": {"noise": {"kind": "uniform", "lower": "0.5", "upper": 5}}},
        {"priors": {"noise": {"kind": "uniform", "lower": 0.5, "upper": "inf"}}},
        {
            "priors": {
                "noise": {"kind": "uniform", "lower": 0.5, "upper": 5, "evaluate": "1"}
            }
        },
        {"unexpected": "not accepted"},
    ],
)
async def test_malformed_sampling_controls_cannot_enter_scientific_service(changes):
    app = _new_app()
    before = app.state.state_manager.workspace_status()
    async with client_for(app) as client:
        response = await client.post(
            "/api/modeling/sample",
            json=_request({"name": "no-such-fit", "result_id": "old-fit"}, **changes),
        )
        assert response.status_code == 422, response.text
    assert app.state.state_manager.workspace_status() == before


def test_valid_fit_catalog_and_admission_refusals_preserve_both_ancestors(
    grant_session, tmp_path
):
    grant_session.submit(
        run_async,
        _valid_fit_catalog_and_admission_refusals_preserve_both_ancestors,
        tmp_path,
    ).result()


async def _valid_fit_catalog_and_admission_refusals_preserve_both_ancestors(tmp_path):
    app = _new_app()
    async with client_for(app) as client:
        parent, fitted = await _fit(app, client, tmp_path, bounded_noise=True)
        state = app.state.state_manager
        stored_fit = deepcopy(state.get_analysis_result(fitted["name"]))
        original = state.copy_spectrum_for_analysis(parent["name"])
        before = (await client.get("/api/projects/status")).json()["data"]
        catalog = (await client.get("/api/modeling/posterior/fits")).json()
        assert catalog["success"], catalog
        entry = next(item for item in catalog["data"] if item["name"] == fitted["name"])
        assert entry["eligible"] and entry["reason"] is None
        assert entry["result_id"] == fitted["result_id"]
        assert entry["parent"]["result_id"] == parent["result_id"]
        assert entry["parameters"] == fitted["parameters"]
        assert entry["n_bins"] == len(fitted["freq"])
        assert entry["m"] == fitted["m"]
        assert entry["frequency_range"] == [fitted["freq"][0], fitted["freq"][-1]]
        assert set(fitted["warnings"]) <= set(entry["warnings"])
        # A deliberately bounded optimum guarantees a scientific warning even
        # on releases without instrument-time-resolution metadata support.
        assert fitted["parameters"][0]["at_bound"]
        assert fitted["warnings"]
        invalid = [
            {"expected_fit_id": str(uuid4())},
            {"fit_name": "different-fit"},
            {"output_name": fitted["name"]},
            {"priors": {"other": {"kind": "uniform", "lower": 0.5, "upper": 5.0}}},
            {
                "priors": {
                    "noise": {"kind": "uniform", "lower": 0.5, "upper": 5.0},
                    "other": {"kind": "uniform", "lower": 0.5, "upper": 5.0},
                }
            },
            {"priors": {"noise": {"kind": "uniform", "lower": 5.0, "upper": 6.0}}},
            {"sample_steps": 20_000, "walkers": 128},
            {"sample_steps": 1600, "warmup_steps": 20, "walkers": 128},
        ]
        for changes in invalid:
            await _refused(client, "/api/modeling/sample", _request(fitted, **changes))
        excluding_prior = {"noise": {"kind": "uniform", "lower": 5.0, "upper": 6.0}}
        known = await _refused(
            client,
            "/api/modeling/sample",
            _request(fitted, priors=excluding_prior),
        )
        assert set(fitted["warnings"]) <= set(known.json().get("warnings", []))
        stale = await _refused(
            client,
            "/api/modeling/sample",
            _request(fitted, expected_fit_id=str(uuid4()), priors=excluding_prior),
        )
        assert not stale.json().get("warnings")
        assert (await client.get("/api/projects/status")).json()["data"] == before
        _assert_exact(stored_fit, state.get_analysis_result(fitted["name"]))
        current = state.get_spectrum_data(parent["name"])
        assert current.result_identity == original.result_identity
        for field in ("freq", "power", "power_err", "m"):
            np.testing.assert_array_equal(
                getattr(current, field), getattr(original, field)
            )
        assert state.list_analysis_result_names() == [fitted["name"]]


def test_all_fixed_fit_is_visible_with_reason_but_cannot_start_sampling(
    grant_session, tmp_path
):
    grant_session.submit(
        run_async,
        _all_fixed_fit_is_visible_with_reason_but_cannot_start_sampling,
        tmp_path,
    ).result()


async def _all_fixed_fit_is_visible_with_reason_but_cannot_start_sampling(tmp_path):
    app = _new_app()
    async with client_for(app) as client:
        _, fitted = await _fit(app, client, tmp_path, all_fixed=True)
        before = app.state.state_manager.workspace_status()
        catalog = (await client.get("/api/modeling/posterior/fits")).json()
        assert catalog["success"], catalog
        entry = next(item for item in catalog["data"] if item["name"] == fitted["name"])
        assert not entry["eligible"]
        assert "fixed" in entry["reason"].lower()
        response = await _refused(client, "/api/modeling/sample", _request(fitted))
        assert "free parameter" in response.json()["message"].lower()
        assert app.state.state_manager.workspace_status() == before


@pytest.mark.parametrize(
    "change",
    [
        "missing_source",
        "changed_source",
        "changed_values",
        "missing_fit",
        "generic_fit",
    ],
)
def test_fit_identity_never_authorizes_a_different_or_missing_ancestor(
    grant_session, tmp_path, change
):
    grant_session.submit(
        run_async,
        _fit_identity_never_authorizes_a_different_or_missing_ancestor,
        tmp_path,
        change,
    ).result()


async def _fit_identity_never_authorizes_a_different_or_missing_ancestor(
    tmp_path, change
):
    app = _new_app()
    async with client_for(app) as client:
        parent, fitted = await _fit(app, client, tmp_path)
        state = app.state.state_manager
        if change == "missing_source":
            assert state.remove_spectrum_data(parent["name"])
        elif change in {"changed_source", "changed_values"}:
            replacement = state.copy_spectrum_for_analysis(parent["name"])
            if change == "changed_source":
                replacement.result_identity["result_id"] = str(uuid4())
            else:
                # Identity alone cannot authorize arrays that disagree with
                # the exact immutable input snapshot in the saved fit.
                replacement.power[4] *= 1.1
            assert state.remove_spectrum_data(parent["name"])
            state.add_spectrum_data(parent["name"], replacement)
            if change == "changed_values":
                assert (
                    state.get_spectrum_data(parent["name"]).result_identity["result_id"]
                    == parent["result_id"]
                )
        else:
            assert state.remove_analysis_result(fitted["name"])
            if change == "generic_fit":
                state.add_analysis_result(
                    fitted["name"], {"pi": reference_events().pi.tolist()}
                )
        before = state.workspace_status()
        refused = await _refused(client, "/api/modeling/sample", _request(fitted))
        if change == "changed_values":
            assert "inputs disagree" in refused.json()["message"].lower()
        assert state.workspace_status() == before
        assert not state.has_analysis_result("posterior")
        catalog = (await client.get("/api/modeling/posterior/fits")).json()
        assert catalog["success"], catalog
        entries = [item for item in catalog["data"] if item["name"] == fitted["name"]]
        if change in {"missing_source", "changed_source", "changed_values"}:
            assert len(entries) == 1 and not entries[0]["eligible"]
            assert entries[0]["reason"]
        else:
            assert not entries


def test_likelihood_work_limit_is_checked_before_any_sampling(grant_session, tmp_path):
    grant_session.submit(
        run_async, _likelihood_work_limit_is_checked_before_any_sampling, tmp_path
    ).result()


async def _likelihood_work_limit_is_checked_before_any_sampling(tmp_path):
    app = _new_app()
    async with client_for(app) as client:
        await _parent_spectrum(app, client, tmp_path)
        dense = (
            await _success(
                client,
                "/api/spectrum/power-spectrum",
                {
                    "event_list_name": "m82_events",
                    "dt": 1 / 128,
                    "norm": "leahy",
                    "output_name": "dense_psd",
                },
            )
        )["data"]
        body = _fit_request(dense, output_name="dense_fit")
        body.update(min_freq=1 / 128, max_freq=63.99)
        fitted = (await _success(client, "/api/modeling/fit", body))["data"]
        assert len(fitted["freq"]) > 5_000
        state = app.state.state_manager
        before = state.workspace_status()
        response = await _refused(
            client,
            "/api/modeling/sample",
            _request(fitted, walkers=100, warmup_steps=20, sample_steps=1980),
        )
        assert "work limit" in response.json()["message"].lower()
        assert state.workspace_status() == before
        assert not state.has_analysis_result("posterior")


def test_reopened_fit_remains_a_valid_identity_bound_sampling_source(
    grant_session, tmp_path
):
    grant_session.submit(
        run_async,
        _reopened_fit_remains_a_valid_identity_bound_sampling_source,
        tmp_path,
    ).result()


async def _reopened_fit_remains_a_valid_identity_bound_sampling_source(tmp_path):
    app, reopened_app = _new_app(), _new_app()
    async with client_for(app) as client:
        parent, fitted = await _fit(app, client, tmp_path)
        project = tmp_path / "fit-before-posterior.srproj"
        await _success(
            client,
            "/api/projects/save",
            {
                "destination_path": str(project),
                "destination_grant": make_grant(project, "write"),
            },
        )
    async with client_for(reopened_app) as client:
        await _success(
            client,
            "/api/projects/open",
            {"file_path": str(project), "file_grant": make_grant(project, "read")},
        )
        state = reopened_app.state.state_manager
        assert state.session_id != app.state.state_manager.session_id
        restored_fit = deepcopy(state.get_analysis_result(fitted["name"]))
        restored_source = state.copy_spectrum_for_analysis(parent["name"])
        assert restored_fit["backend_session_id"] != state.session_id
        assert restored_source.result_identity["backend_session_id"] != state.session_id
        catalog = (await client.get("/api/modeling/posterior/fits")).json()
        entry = next(item for item in catalog["data"] if item["name"] == fitted["name"])
        assert entry["eligible"]
        result = (
            await _success(
                client,
                "/api/modeling/sample",
                _request(fitted, sample_steps=20),
            )
        )["data"]
        assert result["backend_session_id"] == state.session_id
        assert result["result_id"] not in {fitted["result_id"], parent["result_id"]}
        assert result["diagnostics"]["status"] == "insufficient"
        assert result["diagnostics"]["reliable"] is False
        assert any("provisional" in message for message in result["warnings"])
        before_reads = state.workspace_status()
        catalog = (await client.get("/api/modeling/posteriors")).json()
        assert catalog["success"], catalog
        entry = next(item for item in catalog["data"] if item["name"] == result["name"])
        assert entry["result_id"] == result["result_id"]
        stored = (
            await client.get(
                f"/api/modeling/posteriors/{result['name']}",
                params={"expected_result_id": result["result_id"]},
            )
        ).json()
        assert stored["success"] and stored["data"]["result_id"] == result["result_id"]
        stale = await client.get(
            f"/api/modeling/posteriors/{result['name']}",
            params={"expected_result_id": str(uuid4())},
        )
        assert stale.status_code == 200 and not stale.json()["success"]
        assert (
            await client.get(f"/api/modeling/posteriors/{result['name']}")
        ).status_code == 422
        assert state.workspace_status() == before_reads
        _assert_exact(restored_fit, state.get_analysis_result(fitted["name"]))
        assert (
            state.get_spectrum_data(parent["name"]).result_identity
            == restored_source.result_identity
        )
        np.testing.assert_array_equal(
            state.get_spectrum_data(parent["name"]).power, restored_source.power
        )
