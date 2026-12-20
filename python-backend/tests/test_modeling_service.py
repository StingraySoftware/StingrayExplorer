"""Independent input, route, and publication regressions for PSD fitting."""

import asyncio
from copy import deepcopy
from decimal import Decimal
from functools import lru_cache
import json
import time
from uuid import uuid4
import warnings

import httpx
import numpy as np
import pytest
from stingray import AveragedPowerspectrum

from main import create_app
from services.psd_fit_math import parameter_definitions
from services.data_service import DataService
from services.job_manager import JobManager
from services.modeling_service import ModelingService, compute_psd_fit, eligible_psd
from services.spectrum_service import SpectrumService
from services.state_manager import StateManager
from tests.backend_auth import TEST_BACKEND_AUTH_HEADERS, TEST_BACKEND_SESSION_SECRET
from tests.mission_rxte import load_observation, reference_events


@pytest.fixture
def state():
    state = StateManager()
    load_observation(state, "ev")
    response = SpectrumService(state).create_averaged_power_spectrum(
        "ev", dt=0.125, segment_size=8, norm="leahy", output_name="parent"
    )
    assert response["success"], response
    return state


def body(state, **changes):
    request = {
        "name": "parent",
        "expected_result_id": state.get_spectrum_data("parent").result_identity[
            "result_id"
        ],
        "output_name": "fit",
        "model": "constant",
        "parameters": {
            "noise": {"value": 2.0, "lower": 0.01, "upper": 100.0, "fixed": False}
        },
        "min_freq": 0.25,
        "max_freq": 3.0,
        "background": False,
    }
    return {**request, **changes}


def app_for(state):
    app = create_app(session_secret=TEST_BACKEND_SESSION_SECRET)
    app.state.state_manager = state
    app.state.performance_monitor = None
    return app


def client_for(app, *, authenticated=True):
    return httpx.AsyncClient(
        transport=httpx.ASGITransport(app=app),
        base_url="http://test",
        headers=TEST_BACKEND_AUTH_HEADERS if authenticated else {},
    )


@lru_cache(maxsize=4)
def _direct_m82_spectrum(dt, segment_size):
    with warnings.catch_warnings(record=True) as captured:
        warnings.simplefilter("always")
        direct = AveragedPowerspectrum.from_events(
            reference_events(), dt=dt, segment_size=segment_size, norm="leahy", silent=True
        )
    return direct, list(dict.fromkeys(
        str(item.message) for item in captured if "resolution" in str(item.message)
    ))


def assert_m82_spectrum_reference(spectrum, *, dt, segment_size=8.0):
    # Older Stingray releases did not emit the time-resolution warning for
    # an already aligned dt. Compare the actual upstream diagnostic on the
    # same measured photons and verify the arrays and uncertainties as well.
    direct, expected_warnings = _direct_m82_spectrum(dt, segment_size)
    actual_warnings = [
        msg for msg in spectrum.result_identity["warnings"] if "resolution" in msg
    ]
    assert actual_warnings == expected_warnings
    assert spectrum.m == direct.m == 12
    for field in ("freq", "power", "power_err"):
        np.testing.assert_array_equal(getattr(spectrum, field), getattr(direct, field))


def test_mean_mle_uses_requested_original_bins_and_preserves_parent(state):
    original = state.get_spectrum_data("parent")
    power = original.power.copy()
    identity = deepcopy(original.result_identity)
    assert_m82_spectrum_reference(original, dt=0.125)
    events = reference_events()
    edges = events.gti[0, 0] + np.arange(12 * 64 + 1) / 8
    counts = np.diff(np.searchsorted(events.time, edges)).reshape(12, 64)
    phases = 2j * np.pi * np.outer(np.arange(64) / 8, original.freq)
    amplitudes = counts @ np.exp(phases)
    leahy = 2 * np.sum(abs(amplitudes)**2, axis=0) / counts.sum()
    np.testing.assert_allclose(power, leahy, rtol=0, atol=1e-12)
    np.testing.assert_allclose(original.power_err, leahy / np.sqrt(12), rtol=0, atol=1e-12)
    response = ModelingService(state).fit(body(state))
    assert response["success"], response
    fit = response["data"]
    mask = (original.freq >= 0.25) & (original.freq <= 3.0)
    np.testing.assert_array_equal(fit["freq"], original.freq[mask])
    np.testing.assert_array_equal(fit["power"], power[mask])
    np.testing.assert_allclose(fit["model_power"], np.mean(power[mask]), rtol=2e-7)
    assert fit["parameters"][0]["value"] == pytest.approx(
        np.mean(power[mask]), rel=2e-7
    )
    assert fit["result_id"] != identity["result_id"]
    assert fit["parent"]["result_id"] == identity["result_id"]
    assert set(identity["warnings"]).issubset(fit["warnings"])
    assert fit["parameters"][0]["standard_error"] == pytest.approx(
        leahy[mask].mean() / np.sqrt(12 * mask.sum()), rel=2e-7
    )
    assert fit["settings"]["requested"]["min_freq"] == 0.25
    assert fit["settings"]["effective"]["min_freq"] == float(original.freq[mask][0])
    np.testing.assert_array_equal(original.power, power)
    assert original.result_identity["result_id"] == identity["result_id"]
    json.dumps(response, allow_nan=False)


def test_fixed_equal_bounds_and_zero_continuum_are_valid_route_settings(state):
    response = ModelingService(state).fit(
        body(
            state,
            model="power_law_constant",
            parameters={
                "noise": {"value": 2, "lower": 2, "upper": 2, "fixed": True},
                "continuum_amplitude": {
                    "value": 0,
                    "lower": 0,
                    "upper": 0,
                    "fixed": True,
                },
                "continuum_index": {"value": 1, "lower": 1, "upper": 1, "fixed": True},
            },
        )
    )
    assert response["success"], response
    assert response["data"]["uncertainty"]["status"] == "fixed"
    np.testing.assert_array_equal(response["data"]["model_power"], 2)


def default_parameters(model):
    return {
        p["name"]: dict(value=p["default"], lower=p["lower"], upper=p["upper"], fixed=False)
        for p in parameter_definitions(model)
    }


@pytest.mark.parametrize(
    "change,reason",
    [
        (lambda ps: setattr(ps, "m", np.broadcast_to(ps.m, ps.freq.shape)), "scalar"),
        (lambda ps: setattr(ps, "m", 1.5), "averaging"),
        (lambda ps: setattr(ps, "m", str(ps.m)), "real numbers"),
        (lambda ps: setattr(ps, "k", 2), "averaging"),
        (lambda ps: setattr(ps, "df", ps.df * 2), "uniform"),
        (lambda ps: setattr(ps, "err_dist", "gauss"), "Poisson"),
        (lambda ps: setattr(ps, "norm", "unknown"), "normalization"),
        (lambda ps: setattr(ps, "power", ps.power.astype(complex)), "numeric"),
        (lambda ps: setattr(ps, "power", ps.power - ps.power.min()), "positive"),
        (lambda ps: setattr(ps, "power", np.ma.masked_equal(ps.power, ps.power.max()).filled(np.nan)), "finite"),
        (lambda ps: setattr(ps, "white_noise_subtracted", True), "noise subtraction"),
        (lambda ps: setattr(ps, "deadtime_corrected", True), "deadtime"),
        (
            lambda ps: setattr(ps, "power", ps.power > ps.power.mean()),
            "numeric",
        ),
        (lambda ps: setattr(ps, "power", np.ma.array(ps.power, mask=False)), "masked"),
    ],
)
def test_unsupported_inputs_have_consistent_catalog_and_compute_refusal(
    state, change, reason
):
    parent = state.get_spectrum_data("parent")
    change(parent)
    entry = ModelingService(state).list_spectra()["data"][0]
    assert not entry["eligible"]
    assert reason in entry["reason"]
    response = ModelingService(state).fit(body(state))
    assert not response["success"], response
    assert state.get_analysis_result("fit") is None


@pytest.mark.parametrize(
    "ancestor", ["rebin_spectrum", "subtract_white_noise", "deadtime_correct"]
)
def test_renormalization_cannot_hide_unsupported_ancestry(state, ancestor):
    service = SpectrumService(state)
    if ancestor == "rebin_spectrum":
        result = service.rebin_spectrum("parent", 2., output_name="derived")
    else:
        result = service.subtract_white_noise("parent", output_name="derived")
    assert result["success"], result["message"]
    converted = service.renormalize_spectrum("derived", "frac", output_name="fractional")
    assert converted["success"], converted["message"]
    provenance = state.get_spectrum_data("fractional").result_identity["provenance"]
    assert provenance["operation"] == "renormalize_spectrum"
    if ancestor == "deadtime_correct":
        # A legacy correction tag in an otherwise valid derived lineage.
        # Dead-time products today are analysis results, not PSD parents.
        provenance["parent_provenance"]["operation"] = ancestor
    assert provenance["parent_provenance"]["operation"] == ancestor
    with pytest.raises(ValueError, match="corrections|noise subtraction"):
        eligible_psd(state.get_spectrum_data("fractional"))


def test_unknown_original_creation_and_wrong_classes_are_not_inferred(state):
    service = SpectrumService(state)
    assert service.renormalize_spectrum("parent", "frac", output_name="fractional")["success"]
    converted = state.get_spectrum_data("fractional")
    del converted.result_identity["provenance"]["parent_provenance"]
    with pytest.raises(ValueError, match="creation record"):
        eligible_psd(converted)
    assert service.create_dynamical_power_spectrum("ev", 0.125, 8, output_name="dynamic")["success"]
    with pytest.raises(ValueError, match="single or averaged"):
        eligible_psd(state.get_spectrum_data("dynamic"))
    assert service.create_power_spectrum("ev", 0.125, output_name="single")["success"]
    single = state.get_spectrum_data("single")
    single.m = state.get_spectrum_data("parent").m
    with pytest.raises(ValueError, match="factor one"):
        eligible_psd(single)


def test_precision_loss_is_explicit_and_original_source_unchanged(state):
    if np.finfo(np.longdouble).nmant <= np.finfo(np.float64).nmant:
        pytest.skip("Platform longdouble has no extra precision")
    parent = state.get_spectrum_data("parent")
    parent.power = parent.power.astype(np.longdouble)
    # Move one measured power by the smallest native step, invisible in float64.
    parent.power[0] = np.nextafter(parent.power[0], np.longdouble(np.inf))
    snapshot = parent.power.copy()
    entry = ModelingService(state).list_spectra()["data"][0]
    assert not entry["eligible"]
    assert "represented exactly" in entry["reason"]
    assert not ModelingService(state).fit(body(state))["success"]
    np.testing.assert_array_equal(parent.power, snapshot)


def test_integer_powers_beyond_float64_exactness_are_refused_on_every_platform(state):
    parent = state.get_spectrum_data("parent")
    # Fixed-point storage of the measured decimal powers at 17 places.
    scaled = [int(Decimal(str(value)) * 10**17) for value in parent.power]
    assert any(int(float(value)) != value for value in scaled)
    parent.power = np.array(scaled, dtype=np.int64)
    with pytest.raises(ValueError, match="represented exactly"):
        eligible_psd(parent)


@pytest.mark.parametrize("race", ["parent", "session", "output"])
def test_atomic_publication_refuses_stale_parent_session_and_output_races(state, race):
    service = ModelingService(state)
    payload = service._prepare(body(state))
    original_power = state.get_spectrum_data("parent").power.copy()
    previous = None
    if race == "parent":
        assert state.remove_spectrum_data("parent")
        assert SpectrumService(state).create_averaged_power_spectrum(
            "ev", dt=0.125, segment_size=8, norm="leahy", output_name="parent"
        )["success"]
        assert body(state)["expected_result_id"] != payload["request"]["expected_result_id"]
    elif race == "session":
        state.session_id = StateManager().session_id
    else:
        assert service.fit(body(state, max_freq=2.5))["success"]
        previous = state.get_analysis_result("fit")
        assert previous is not None
    # The detached snapshot must remain usable even after a parent name changes.
    np.testing.assert_array_equal(payload["power"], original_power[1:24])
    outcome = compute_psd_fit(payload)
    with pytest.raises(ValueError, match="changed|output name"):
        service._publish(payload, outcome)
    assert state.get_analysis_result("fit") is previous


def test_nonconvergence_and_invalid_projection_never_publish(state):
    service = ModelingService(state)
    previous = service.fit(body(state, output_name="previous"))["data"]
    model = "components_bend_2"
    response = service.fit(body(
        state, model=model, parameters=default_parameters(model), starts=1, max_iterations=20,
    ))
    assert not response["success"]
    assert "did not converge" in response["message"]
    assert response["convergence"]["iterations"] == 20
    assert response["convergence"]["message"] in response["message"]
    assert state.get_analysis_result("fit") is None
    assert (
        state.copy_psd_fit("previous", previous["result_id"])["result_id"]
        == previous["result_id"]
    )
    payload = service._prepare(body(state))
    outcome = compute_psd_fit(payload)
    outcome["record"]["model_power"][0] = np.nan
    with pytest.raises(ValueError):
        service._publish(payload, outcome)
    assert state.get_analysis_result("fit") is None


@pytest.mark.asyncio
async def test_authenticated_routes_require_identity_and_reject_malformed_parameters(
    state,
):
    app = app_for(state)
    async with client_for(app, authenticated=False) as client:
        assert (await client.get("/api/modeling/models")).status_code == 401
    async with client_for(app) as client:
        presets = (await client.get("/api/modeling/models")).json()["data"]
        assert [preset["key"] for preset in presets] == [
            "constant",
            "power_law_constant",
            "power_law_lorentzian_constant",
        ]
        request = body(state)
        for changes in (
            {"expected_result_id": ""},
            {"parameters": {"noise": {"value": 2, "lower": 3, "upper": 5}}},
            {
                "parameters": {
                    "noise": {"value": 2, "lower": 0.1, "upper": 5, "fixed": "false"}
                }
            },
            {"parameters": {"other": {"value": 2, "lower": 0.1, "upper": 5}}},
            {"min_freq": 4, "max_freq": 2},
            {"starts": 0},
            {"output_name": "../invalid"},
        ):
            result = await client.post("/api/modeling/fit", json={**request, **changes})
            assert result.status_code == 422, result.text
        stale = (
            await client.post(
                "/api/modeling/fit",
                json={**request, "expected_result_id": str(uuid4())},
            )
        ).json()
        assert not stale["success"]
        fitted = (await client.post("/api/modeling/fit", json=request)).json()
        assert fitted["success"], fitted
        fit_id = fitted["data"]["result_id"]
        assert (await client.get("/api/modeling/fits/fit")).status_code == 422
        good = (
            await client.get(
                "/api/modeling/fits/fit", params={"expected_result_id": fit_id}
            )
        ).json()
        wrong = (
            await client.get(
                "/api/modeling/fits/fit", params={"expected_result_id": str(uuid4())}
            )
        ).json()
        assert good["success"] and not wrong["success"]
        assert (await client.get("/api/modeling/fits")).json()["data"][0][
            "result_id"
        ] == fit_id


async def wait_for_job(client, job_id, timeout=90):
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        job = (await client.get(f"/api/jobs/{job_id}")).json()["data"]
        if job["status"] in {"completed", "failed", "cancelled"}:
            return job
        await asyncio.sleep(0.05)
    raise AssertionError("PSD fit worker did not complete")


@pytest.mark.asyncio
async def test_real_spawned_fit_worker_matches_direct_and_cancel_never_publishes(state):
    app = app_for(state)
    manager = JobManager(state, DataService(state), max_workers=1)
    app.state.job_manager = manager
    try:
        async with client_for(app) as client:
            direct = (await client.post("/api/modeling/fit", json=body(state))).json()
            assert direct["success"], direct
            response = (
                await client.post(
                    "/api/modeling/fit",
                    json=body(state, output_name="worker", background=True),
                )
            ).json()
            assert response["success"], response
            job = await wait_for_job(client, response["data"]["job_id"])
            assert job["status"] == "completed", job
            fitted = (await client.get(f"/api/jobs/{job['id']}/result")).json()
            assert fitted["success"], fitted
            np.testing.assert_array_equal(
                fitted["data"]["model_power"], direct["data"]["model_power"]
            )
            assert fitted["data"]["parent"] == direct["data"]["parent"]
            assert fitted["data"]["result_id"] != direct["data"]["result_id"]
            response = (
                await client.post(
                    "/api/modeling/fit",
                    json=body(state, output_name="cancelled", background=True),
                )
            ).json()
            job_id = response["data"]["job_id"]
            cancellation = (await client.post(f"/api/jobs/{job_id}/cancel")).json()
            assert cancellation["success"], cancellation
            assert (await wait_for_job(client, job_id))["status"] == "cancelled"
            assert state.get_analysis_result("cancelled") is None
    finally:
        manager.shutdown()
    deadline = time.monotonic() + 20
    while manager.memory_status()["reserved_bytes"] and time.monotonic() < deadline:
        await asyncio.sleep(0.05)
    assert manager.memory_status()["reserved_bytes"] == 0


@pytest.mark.parametrize("change", ["request", "worker_power", "parent_power"])
def test_fit_rejects_mismatched_worker_or_changed_parent_bins(state, change):
    service = ModelingService(state)
    payload = service._prepare(body(state))
    worker = deepcopy(payload)
    if change == "request":
        worker["request"]["parameters"]["noise"]["upper"] = 20
    elif change == "worker_power":
        worker["power"] = worker["power"][::-1].copy()
    outcome = compute_psd_fit(worker)
    if change == "parent_power":
        state.get_spectrum_data("parent").power = state.get_spectrum_data("parent").power[::-1]
    with pytest.raises(ValueError, match="changed|captured"):
        service._publish(payload, outcome)
    assert state.get_analysis_result("fit") is None


@pytest.mark.parametrize(
    "bad",
    [
        "lorentzian_2_fwhm",
        "lorentzian_3_frequency",
        "bend_frequency",
        "steepening",
        "unknown",
        "extra",
        "missing",
    ],
)
def test_component_request_requires_complete_physical_bounds(state, bad):
    from models.modeling import PsdFitRequest


    model = "components_bend_3"
    request = body(state, model=model, parameters=default_parameters(model))
    PsdFitRequest.model_validate(request)
    if bad == "unknown":
        request["model"] = "components_bend_5"
    elif bad == "missing":
        del request["parameters"]["lorentzian_2_amplitude"]
    elif bad == "extra":
        request["parameters"]["function"] = request["parameters"]["noise"]
    else:
        request["parameters"][bad]["lower"] = (
            0 if bad.endswith("fwhm") or bad.startswith("bend") else -1
        )
    with pytest.raises(ValueError):
        PsdFitRequest.model_validate(request)
