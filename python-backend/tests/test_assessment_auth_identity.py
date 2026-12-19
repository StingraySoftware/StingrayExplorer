"""Authenticated PSD-assessment admission and immutable-parent regressions.

The tests exercise actual routes and registered scientific products. They do
not replace the likelihood, optimizer, sampler, admission or publication code.
"""

from copy import deepcopy
from uuid import uuid4

import httpx
import numpy as np
import pytest

from services.modeling_service import ModelingService
from services.posterior_service import PosteriorService
from services.spectrum_service import SpectrumService
from services.state_manager import StateManager
from tests.mission_rxte import load_observation
from tests.test_modeling_workflow import _assert_exact, _new_app, _refused
from tests.test_spectrum_identity_routes import client_for


def _request(**changes):
    return {
        "null_fit_name": "null_fit",
        "expected_null_fit_id": "null-fit-identity",
        "alternative_fit_name": "alternative_fit",
        "expected_alternative_fit_id": "alternative-fit-identity",
        "posterior_name": "null_posterior",
        "expected_posterior_id": "posterior-identity",
        "output_name": "assessment",
        "simulations": 32,
        "seed": 200,
        "max_iterations": 500,
        "starts": 3,
        "background": False,
        **changes,
    }


@pytest.mark.asyncio
async def test_every_assessment_endpoint_requires_session_authentication():
    app = _new_app()
    before = app.state.state_manager.workspace_status()
    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=app), base_url="http://test"
    ) as client:
        for path in (
            "/api/modeling/assessment/inputs",
            "/api/modeling/assessments",
            "/api/modeling/assessments/example?expected_result_id=example-id",
        ):
            assert (await client.get(path)).status_code == 401
        assert (await client.post("/api/modeling/assess", json={})).status_code == 401
    assert app.state.state_manager.workspace_status() == before


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "changes",
    [
        {"seed": True},
        {"seed": -1},
        {"seed": 2**32},
        {"seed": 3.0},
        {"seed": "3"},
        {"simulations": True},
        {"simulations": 31},
        {"simulations": 2049},
        {"simulations": 32.0},
        {"simulations": "32"},
        {"max_iterations": 19},
        {"max_iterations": 3001},
        {"max_iterations": True},
        {"max_iterations": 20.0},
        {"starts": 0},
        {"starts": 6},
        {"starts": True},
        {"starts": 3.0},
        {"background": "false"},
        {"null_fit_name": ""},
        {"expected_null_fit_id": ""},
        {"alternative_fit_name": ""},
        {"expected_alternative_fit_id": ""},
        {"posterior_name": ""},
        {"expected_posterior_id": ""},
        {"output_name": "../assessment"},
        {"unexpected": "not accepted"},
    ],
)
async def test_invalid_controls_cannot_enter_scientific_admission(changes):
    app = _new_app()
    before = app.state.state_manager.workspace_status()
    async with client_for(app) as client:
        response = await client.post("/api/modeling/assess", json=_request(**changes))
        assert response.status_code == 422, response.text
    assert app.state.state_manager.workspace_status() == before


@pytest.mark.asyncio
async def test_empty_assessment_catalogs_are_read_only_and_lookup_requires_identity():
    app = _new_app()
    before = app.state.state_manager.workspace_status()
    async with client_for(app) as client:
        inputs = await client.get("/api/modeling/assessment/inputs")
        assert inputs.status_code == 200
        assert inputs.json()["success"], inputs.json()
        assert inputs.json()["data"] == {"fits": [], "posteriors": []}
        stored = await client.get("/api/modeling/assessments")
        assert stored.status_code == 200
        assert stored.json()["success"] and stored.json()["data"] == []
        missing_identity = await client.get("/api/modeling/assessments/example")
        assert missing_identity.status_code == 422
        stale = await client.get(
            "/api/modeling/assessments/example?expected_result_id=absent-id"
        )
        assert stale.status_code == 200
        assert not stale.json()["success"]
    assert app.state.state_manager.workspace_status() == before


def create_canonical_inputs():
    """Generate one genuine adequate null posterior and two actual MLE fits."""
    state = StateManager()
    load_observation(state, "events")
    created = SpectrumService(state).create_averaged_power_spectrum(
        "events", dt=0.125, segment_size=8, norm="leahy", output_name="spectrum"
    )
    assert created["success"], created
    source = state.get_spectrum_data("spectrum")
    assert any("resolution" in msg for msg in source.result_identity["warnings"])
    common = {
        "noise": {"value": 2.0, "lower": 0.01, "upper": 100.0, "fixed": False},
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
    request = {
        "name": "spectrum",
        "expected_result_id": source.result_identity["result_id"],
        "output_name": "null_fit",
        "model": "power_law_constant",
        "parameters": common,
        "min_freq": 0.25,
        "max_freq": 3.0,
        "max_iterations": 1000,
        "starts": 3,
        "background": False,
    }
    fitted = ModelingService(state).fit(request)
    assert fitted["success"], fitted
    alternative = ModelingService(state).fit(
        {
            **request,
            "output_name": "alternative_fit",
            "model": "power_law_lorentzian_constant",
            "parameters": {
                **common,
                "lorentzian_amplitude": {
                    "value": 0.5,
                    "lower": 0.0,
                    "upper": 10.0,
                    "fixed": False,
                },
                "lorentzian_frequency": {
                    "value": 1.5,
                    "lower": 0.5,
                    "upper": 2.75,
                    "fixed": False,
                },
                "lorentzian_fwhm": {
                    "value": 0.5,
                    "lower": 0.25,
                    "upper": 2.0,
                    "fixed": False,
                },
            },
        }
    )
    assert alternative["success"], alternative
    sampled = PosteriorService(state).sample(
        {
            "fit_name": "null_fit",
            "expected_fit_id": fitted["data"]["result_id"],
            "output_name": "null_posterior",
            "priors": {"noise": {"kind": "log_uniform", "lower": 0.1, "upper": 10.0}},
            "walkers": 8,
            "warmup_steps": 200,
            "sample_steps": 2000,
            "seed": 123,
            "predictive_draws": 32,
            "background": False,
        }
    )
    assert sampled["success"], sampled
    assert sampled["data"]["diagnostics"]["status"] == "adequate", sampled["data"][
        "diagnostics"
    ]
    return {
        "source": state.copy_spectrum_for_analysis("spectrum"),
        "records": {
            name: deepcopy(state.get_analysis_result(name))
            for name in ("null_fit", "alternative_fit", "null_posterior")
        },
    }


@pytest.fixture(scope="module")
def canonical_inputs():
    return create_canonical_inputs()


def _app_with_inputs(canonical_inputs):
    app = _new_app()
    state = app.state.state_manager
    state.add_spectrum_data("spectrum", deepcopy(canonical_inputs["source"]))
    for name, record in canonical_inputs["records"].items():
        state.add_analysis_result(name, deepcopy(record))
    return app


def _stored_request(state, **changes):
    return _request(
        **{
            "expected_null_fit_id": state.get_analysis_result("null_fit")["result_id"],
            "expected_alternative_fit_id": state.get_analysis_result("alternative_fit")[
                "result_id"
            ],
            "expected_posterior_id": state.get_analysis_result("null_posterior")[
                "result_id"
            ],
            **changes,
        }
    )


def _assert_preflight_refused(state, request):
    from services.assessment_service import AssessmentService

    with pytest.raises(ValueError):
        AssessmentService(state)._prepare(request)


@pytest.mark.asyncio
async def test_catalog_preserves_scientific_inputs_and_reports_matching_posterior(
    canonical_inputs,
):
    app = _app_with_inputs(canonical_inputs)
    state = app.state.state_manager
    before = state.workspace_status()
    originals = {
        name: deepcopy(state.get_analysis_result(name))
        for name in ("null_fit", "alternative_fit", "null_posterior")
    }
    async with client_for(app) as client:
        response = await client.get("/api/modeling/assessment/inputs")
        assert response.status_code == 200
        catalog = response.json()
        assert catalog["success"], catalog
        entries = {row["name"]: row for row in catalog["data"]["fits"]}
        assert set(entries) == {"null_fit", "alternative_fit"}
        for name, entry in entries.items():
            assert entry["eligible"] and entry["reason"] is None
            assert entry["result_id"] == originals[name]["result_id"]
            assert entry["parent"] == originals[name]["parent"]
            assert entry["parameters"] == originals[name]["parameters"]
            assert entry["n_bins"] == len(originals[name]["freq"])
            assert any("resolution" in msg for msg in entry["warnings"])
        posterior = catalog["data"]["posteriors"]
        assert len(posterior) == 1
        assert posterior[0]["eligible"] and posterior[0]["reason"] is None
        assert (
            posterior[0]["parent_fit"]["result_id"]
            == originals["null_fit"]["result_id"]
        )
        assert posterior[0]["diagnostics"]["status"] == "adequate"
    assert state.workspace_status() == before
    for name, original in originals.items():
        _assert_exact(original, state.get_analysis_result(name))


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "change",
    [
        "null_id",
        "alternative_id",
        "posterior_id",
        "missing_null",
        "missing_alternative",
        "missing_posterior",
        "missing_source",
        "source_values",
        "source_identity",
        "occupied_output",
    ],
)
async def test_parent_or_output_disagreement_refuses_before_assessment_and_keeps_state(
    canonical_inputs, change
):
    app = _app_with_inputs(canonical_inputs)
    state = app.state.state_manager
    request = _stored_request(state)
    if change.endswith("_id"):
        request[
            {
                "null_id": "expected_null_fit_id",
                "alternative_id": "expected_alternative_fit_id",
                "posterior_id": "expected_posterior_id",
            }[change]
        ] = str(uuid4())
    elif change.startswith("missing_"):
        name = change.removeprefix("missing_")
        if name == "source":
            assert state.remove_spectrum_data("spectrum")
        else:
            assert state.remove_analysis_result(
                {
                    "null": "null_fit",
                    "alternative": "alternative_fit",
                    "posterior": "null_posterior",
                }[name]
            )
    elif change.startswith("source_"):
        source = state.get_spectrum_data("spectrum")
        if change == "source_values":
            source.power[[3, 4]] = source.power[[4, 3]]
        else:
            source.result_identity["result_id"] = str(uuid4())
    else:
        state.add_analysis_result("assessment", {"power": state.get_spectrum_data("spectrum").power.copy()})
    before = state.workspace_status()
    originals = {name: deepcopy(record) for name, record in state.get_analysis_result()}
    _assert_preflight_refused(state, request)
    async with client_for(app) as client:
        await _refused(client, "/api/modeling/assess", request)
    assert state.workspace_status() == before
    for name, original in originals.items():
        _assert_exact(original, state.get_analysis_result(name))
    assert not state.has_analysis_result("assessment") or change == "occupied_output"


@pytest.mark.asyncio
async def test_refusal_preserves_known_warnings_without_leaking_replaced_identity(
    canonical_inputs,
):
    app = _app_with_inputs(canonical_inputs)
    state = app.state.state_manager
    request = _stored_request(state)
    inherited = next(msg for msg in state.get_spectrum_data("spectrum").result_identity["warnings"]
                     if "resolution" in msg)
    alternative_warning = next(msg for msg in state.get_analysis_result("alternative_fit")["warnings"]
                               if "QPO" in msg)
    assert state.remove_spectrum_data("spectrum")
    before = state.workspace_status()
    async with client_for(app) as client:
        known = await _refused(client, "/api/modeling/assess", request)
        assert inherited in known.json().get(
            "warnings", []
        )
        assert alternative_warning in known.json().get("warnings", [])
        stale = await _refused(
            client,
            "/api/modeling/assess",
            {**request, "expected_alternative_fit_id": str(uuid4())},
        )
        assert alternative_warning not in stale.json().get("warnings", [])
        assert inherited in stale.json().get(
            "warnings", []
        )
        all_stale = await _refused(
            client,
            "/api/modeling/assess",
            {
                **request,
                "expected_null_fit_id": str(uuid4()),
                "expected_alternative_fit_id": str(uuid4()),
                "expected_posterior_id": str(uuid4()),
            },
        )
        assert not all_stale.json().get("warnings")
    assert state.workspace_status() == before


@pytest.mark.asyncio
async def test_genuine_short_posterior_is_catalogued_but_cannot_calibrate(
    canonical_inputs,
):
    app = _app_with_inputs(canonical_inputs)
    state = app.state.state_manager
    sampled = PosteriorService(state).sample(
        {
            "fit_name": "null_fit",
            "expected_fit_id": state.get_analysis_result("null_fit")["result_id"],
            "output_name": "short_posterior",
            "priors": {"noise": {"kind": "log_uniform", "lower": 0.1, "upper": 10.0}},
            "walkers": 8,
            "warmup_steps": 20,
            "sample_steps": 20,
            "seed": 123,
            "predictive_draws": 32,
            "background": False,
        }
    )
    assert sampled["success"], sampled
    assert sampled["data"]["diagnostics"]["status"] == "insufficient"
    assert not sampled["data"]["diagnostics"]["reliable"]
    before = state.workspace_status()
    request = _stored_request(
        state,
        posterior_name="short_posterior",
        expected_posterior_id=sampled["data"]["result_id"],
    )
    _assert_preflight_refused(state, request)
    async with client_for(app) as client:
        response = await _refused(
            client,
            "/api/modeling/assess",
            request,
        )
        assert "diagnostic" in response.json()["message"].lower()
        catalog = (await client.get("/api/modeling/assessment/inputs")).json()
        entry = next(
            row
            for row in catalog["data"]["posteriors"]
            if row["name"] == "short_posterior"
        )
        assert not entry["eligible"] and entry["reason"]
    assert state.workspace_status() == before
    assert not state.has_analysis_result("assessment")


@pytest.mark.asyncio
async def test_historical_view_without_canonical_chain_cannot_authorize_calibration(
    canonical_inputs,
):
    from services.posterior_products import psd_posterior_projection

    app = _app_with_inputs(canonical_inputs)
    state = app.state.state_manager
    request = _stored_request(state)
    full = state.get_analysis_result("null_posterior")
    view = psd_posterior_projection(full)
    # Deliberately inject a historical display-only record. Such a preview is
    # not a canonical numerical posterior, even when its saved badge says
    # adequate and its immutable ID is identical to the former full product.
    state._analysis_results["null_posterior"] = view
    before = state.workspace_status()
    _assert_preflight_refused(state, request)
    async with client_for(app) as client:
        await _refused(client, "/api/modeling/assess", request)
    assert state.workspace_status() == before
    assert not state.has_analysis_result("assessment")


@pytest.mark.asyncio
async def test_adequate_badge_cannot_authorize_a_changed_canonical_chain(
    canonical_inputs,
):
    app = _app_with_inputs(canonical_inputs)
    state = app.state.state_manager
    request = _stored_request(state)
    posterior = state.get_analysis_result("null_posterior")
    assert posterior["diagnostics"]["status"] == "adequate"
    assert posterior["diagnostics"]["reliable"]
    # The ID and metadata are deliberately unchanged. Admission must validate
    # the complete numerical product instead of trusting the recorded badge.
    posterior["chain"][0, 0, 0] = posterior["chain"][-1, -1, 0]
    before = state.workspace_status()
    _assert_preflight_refused(state, request)
    async with client_for(app) as client:
        await _refused(client, "/api/modeling/assess", request)
    assert state.workspace_status() == before
    assert not state.has_analysis_result("assessment")


@pytest.mark.asyncio
@pytest.mark.parametrize("difference", ["source_identity", "frequency_bins"])
async def test_real_alternative_fit_on_different_inputs_cannot_be_compared(
    canonical_inputs, difference
):
    app = _app_with_inputs(canonical_inputs)
    state = app.state.state_manager
    original_alternative = state.get_analysis_result("alternative_fit")
    fit_request = deepcopy(original_alternative["settings"]["requested"])
    fit_request.update(output_name="different_alternative", background=False)
    if difference == "source_identity":
        load_observation(state, "same_events")
        repeated = SpectrumService(state).create_averaged_power_spectrum(
            "same_events", .125, 8, norm="leahy", output_name="different_source"
        )
        assert repeated["success"], repeated["message"]
        other_source = state.get_spectrum_data("different_source")
        fit_request.update(
            name="different_source",
            expected_result_id=other_source.result_identity["result_id"],
        )
    else:
        fit_request["min_freq"] = 0.375
    fitted = ModelingService(state).fit(fit_request)
    assert fitted["success"], fitted
    before = state.workspace_status()
    request = _stored_request(
        state,
        alternative_fit_name="different_alternative",
        expected_alternative_fit_id=fitted["data"]["result_id"],
    )
    _assert_preflight_refused(state, request)
    async with client_for(app) as client:
        await _refused(client, "/api/modeling/assess", request)
    assert state.workspace_status() == before
    assert not state.has_analysis_result("assessment")


@pytest.mark.asyncio
async def test_entire_saved_prior_support_must_fit_without_chain_truncation(
    canonical_inputs,
):
    app = _app_with_inputs(canonical_inputs)
    state = app.state.state_manager
    sampled = PosteriorService(state).sample(
        {
            "fit_name": "null_fit",
            "expected_fit_id": state.get_analysis_result("null_fit")["result_id"],
            "output_name": "wider_prior_posterior",
            "priors": {"noise": {"kind": "log_uniform", "lower": 0.1, "upper": 1000.0}},
            "walkers": 8,
            "warmup_steps": 200,
            "sample_steps": 2000,
            "seed": 123,
            "predictive_draws": 32,
            "background": False,
        }
    )
    assert sampled["success"], sampled
    assert sampled["data"]["diagnostics"]["status"] == "adequate"
    posterior = deepcopy(state.get_analysis_result("wider_prior_posterior"))
    # Actual draws being inside the fit box does not authorize trimming an
    # explicitly broader generative prior to that box for calibration.
    assert np.max(posterior["chain"]) < 100.0
    request = _stored_request(
        state,
        posterior_name="wider_prior_posterior",
        expected_posterior_id=posterior["result_id"],
    )
    before = state.workspace_status()
    _assert_preflight_refused(state, request)
    async with client_for(app) as client:
        refused = await _refused(client, "/api/modeling/assess", request)
        assert "prior support" in refused.json()["message"].lower()
    assert state.workspace_status() == before
    _assert_exact(posterior, state.get_analysis_result("wider_prior_posterior"))
    assert not state.has_analysis_result("assessment")
