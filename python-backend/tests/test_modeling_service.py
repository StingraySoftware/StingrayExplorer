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
from scipy.stats import gamma
from stingray import AveragedPowerspectrum, Powerspectrum

from main import create_app
from services.psd_fit_math import parameter_definitions
from services.psd_groups import group_power_evaluation_encoding, verify_source
from services.data_service import DataService
from services.job_manager import JobManager
from services.lightcurve_service import LightcurveService
from services.fit_products import (
    POWER_EVALUATION_ROUNDING_WARNING, claims_psd_fit, psd_fit_projection, validate_psd_fit,
)
from services.modeling_service import (
    ModelingService, compute_psd_fit, eligible_psd, power_evaluation_encoding,
)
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


@pytest.mark.parametrize("derivation", ["original", "renormalized"])
def test_measured_fractional_powers_preserve_native_normalization_and_fit_identity(
    derivation,
):
    state = StateManager()
    load_observation(state, "ev")
    service = SpectrumService(state)
    norm = "frac" if derivation == "original" else "leahy"
    name = "parent" if derivation == "original" else "leahy"
    assert service.create_averaged_power_spectrum(
        "ev",
        dt=0.0625,
        segment_size=8,
        norm=norm,
        output_name=name,
    )["success"]
    events = reference_events()
    with warnings.catch_warnings(record=True) as captured:
        warnings.simplefilter("always")
        direct = AveragedPowerspectrum.from_events(
            events,
            dt=0.0625,
            segment_size=8,
            norm=norm,
            silent=True,
        )
        if derivation == "renormalized":
            previous_id = state.get_spectrum_data(name).result_identity["result_id"]
            response = service.renormalize_spectrum(name, "frac", "parent", previous_id)
            assert response["success"], response
            direct = direct.to_norm("frac")
    source = state.get_spectrum_data("parent")
    for key in ("freq", "power", "power_err", "unnorm_power"):
        np.testing.assert_array_equal(getattr(source, key), getattr(direct, key))
    resolution_warnings = list(
        dict.fromkeys(
            str(item.message) for item in captured if "resolution" in str(item.message)
        )
    )
    assert [
        message
        for message in source.result_identity["warnings"]
        if "resolution" in message
    ] == resolution_warnings
    assert source.m == direct.m == 12
    # Independently bin actual photons on the original common GTI, then FFT
    # the complete 8-s segments before applying the measured mean normalization.
    edges = events.gti[0, 0] + np.arange(12 * 128 + 1, dtype=np.longdouble) / 16
    counts = np.histogram(events.time, bins=edges)[0].reshape(12, 128)
    assert counts.sum() == 3311
    raw = (np.abs(np.fft.rfft(counts, axis=1)) ** 2).mean(axis=0)[1:-1]
    np.testing.assert_allclose(source.unnorm_power, raw, rtol=3e-13, atol=1e-10)
    np.testing.assert_allclose(
        source.power, raw * (2 * 0.0625 / (counts.mean() ** 2 * 128)), rtol=3e-13
    )

    noise = float(source.power[:3].mean())
    response = ModelingService(state).fit(
        body(
            state,
            parameters={
                "noise": {
                    "value": noise,
                    "lower": noise / 100,
                    "upper": noise * 100,
                    "fixed": False,
                }
            },
            starts=1,
            min_freq=float(source.freq[0]),
            max_freq=float(source.freq[2]),
        )
    )
    assert response["success"], response
    fit = state.get_analysis_result("fit")
    np.testing.assert_array_equal(fit["power"], source.power[:3])
    assert fit["power"].dtype == source.power.dtype
    np.testing.assert_allclose(fit["model_power"], noise, rtol=2e-13)
    encoding = fit.get("power_evaluation_encoding")
    assert encoding == power_evaluation_encoding(source, slice(0, 3))
    validate_psd_fit(fit)
    projection = psd_fit_projection(fit)
    validate_psd_fit(projection, projection=True)
    native = not np.array_equal(fit["power"], fit["power"].astype(np.float64))
    if native:
        assert encoding["normalization"] == "frac"
        assert encoding["normalization_proof"] == (
            "original_common_mean_factor_first"
            if derivation == "original"
            else "renormalized_array_first"
        )
        assert POWER_EVALUATION_ROUNDING_WARNING in fit["warnings"]
        with pytest.raises(ValueError):
            validate_psd_fit(projection)
        undeclared = deepcopy(fit)
        undeclared.pop("power_evaluation_encoding")
        undeclared["settings"]["effective"].pop("power_evaluation_encoding")
        undeclared["provenance"]["parameters"].pop("power_evaluation_encoding")
        undeclared["warnings"].remove(POWER_EVALUATION_ROUNDING_WARNING)
        with pytest.raises(ValueError, match="Missing PSD power evaluation encoding"):
            validate_psd_fit(undeclared)
        assert claims_psd_fit({"power_evaluation_encoding": encoding})
        mislabeled = deepcopy(fit)
        other_proof = (
            "renormalized_array_first"
            if derivation == "original"
            else "original_common_mean_factor_first"
        )
        for declaration in (
            mislabeled,
            mislabeled["settings"]["effective"],
            mislabeled["provenance"]["parameters"],
        ):
            declaration["power_evaluation_encoding"]["normalization_proof"] = (
                other_proof
            )
        with pytest.raises(ValueError, match="source lineage"):
            validate_psd_fit(mislabeled)
    else:
        assert encoding is None
        assert POWER_EVALUATION_ROUNDING_WARNING not in fit["warnings"]
    state._check_fit_bins(source, fit)
    previous = source.power[0]
    source.power[0] = np.nextafter(previous, source.power.dtype.type(np.inf))
    if native:
        assert float(source.power[0]) == float(previous)
        with pytest.raises(ValueError, match="represented exactly"):
            eligible_psd(source)
    with pytest.raises(ValueError, match="represented exactly|changed"):
        state._check_fit_bins(source, fit)
    assert fit["power"][0] == previous
    source.power[0] = previous
    state._check_fit_bins(source, fit)


@pytest.mark.parametrize("norm", ["frac", "abs"])
@pytest.mark.parametrize("averaged", [False, True])
def test_measured_stored_poisson_lightcurve_native_powers_can_be_fitted(norm, averaged):
    state = StateManager()
    load_observation(state, "ev")
    created = LightcurveService(state).create_lightcurve_from_event_list(
        "ev", 0.0625, "curve"
    )
    assert created["success"], created
    curve = state.get_lightcurve_data("curve")
    observed = reference_events()
    edges = (
        observed.gti[0, 0] + np.arange(len(curve.counts) + 1, dtype=np.longdouble) / 16
    )
    counts = np.histogram(observed.time, bins=edges)[0]
    np.testing.assert_array_equal(curve.counts, counts)
    np.testing.assert_array_equal(curve.time, edges[:-1] + np.longdouble(0.03125))
    service = SpectrumService(state)
    if averaged:
        created = service.create_averaged_power_spectrum(
            lightcurve_name="curve",
            segment_size=8,
            norm=norm,
            output_name="parent",
        )
        direct = AveragedPowerspectrum.from_lightcurve(
            curve, segment_size=8, norm=norm, silent=True
        )
        n, m = 128, 12
    else:
        created = service.create_power_spectrum(
            lightcurve_name="curve",
            norm=norm,
            output_name="parent",
        )
        direct = Powerspectrum(curve, norm=norm)
        n, m = len(counts), 1
    assert created["success"], created
    parent = state.get_spectrum_data("parent")
    assert parent.m == direct.m == m
    for key in ("freq", "power", "power_err", "unnorm_power"):
        np.testing.assert_array_equal(getattr(parent, key), getattr(direct, key))
    binned = counts[: n * m].reshape(m, n)
    raw = (np.abs(np.fft.rfft(binned, axis=1)) ** 2).mean(axis=0)[1:-1]
    np.testing.assert_allclose(parent.unnorm_power, raw, rtol=3e-13, atol=1e-10)
    factor = 2 * 0.0625 / (binned.mean() ** 2 * n) if norm == "frac" else 2 / n / 0.0625
    np.testing.assert_allclose(parent.power, raw * factor, rtol=3e-13, atol=1e-12)
    _, model_frequency, _, _ = eligible_psd(parent)
    noise = float(parent.power[:3].mean())
    response = ModelingService(state).fit(
        body(
            state,
            parameters={
                "noise": {
                    "value": noise,
                    "lower": noise / 100,
                    "upper": noise * 100,
                    "fixed": False,
                }
            },
            starts=1,
            min_freq=float(model_frequency[0]),
            max_freq=float(model_frequency[2]),
        )
    )
    assert response["success"], response
    fit = state.get_analysis_result("fit")
    np.testing.assert_array_equal(fit["power"], parent.power[:3])
    assert fit["power"].dtype == parent.power.dtype
    np.testing.assert_allclose(fit["model_power"], noise, rtol=2e-13)
    assert fit.get("power_evaluation_encoding") == power_evaluation_encoding(
        parent, slice(0, 3)
    )
    validate_psd_fit(fit)
    state._check_fit_bins(parent, fit)
    source = parent.result_identity["inputs"][0]
    assert source["kind"] == "lightcurve" and source["name"] == "curve"
    assert source["result_id"] == curve.result_identity["result_id"]
    assert source["lineage"]["operation"] == "lightcurve_from_event_list"
    if not np.array_equal(parent.power, parent.power.astype(np.float64)):
        original = source["lineage"]["operation"]
        source["lineage"]["operation"] = "rebin_lightcurve"
        with pytest.raises(ValueError, match="represented exactly"):
            eligible_psd(parent)
        source["lineage"]["operation"] = original
        state._check_fit_bins(parent, fit)


@pytest.mark.parametrize("log", [False, True])
def test_measured_fractional_grouped_gamma_fit_preserves_verified_native_powers(log):
    state = StateManager()
    load_observation(state, "ev")
    service = SpectrumService(state)
    created = service.create_averaged_power_spectrum(
        "ev",
        dt=0.0625,
        segment_size=8,
        norm="frac",
        output_name="parent",
    )
    assert created["success"], created
    factor = 0.13 if log else 2
    grouped = service.rebin_spectrum("parent", factor, log, "groups")
    assert grouped["success"], grouped
    original = state.get_spectrum_data("parent")
    source = state.get_spectrum_data("groups")
    _, frequency, power, temporal, counts, _, original_id, proof = verify_source(
        state,
        source,
        with_power_encoding=True,
    )
    starts = np.cumsum(counts) - counts
    if log:
        reference = (
            np.bincount(
                np.repeat(np.arange(len(counts)), counts),
                weights=original.power[: sum(counts)].astype(float),
            )
            / counts
        )
    else:
        reference = np.add.reduceat(original.power[: sum(counts)], starts) / counts
    np.testing.assert_allclose(power, reference, rtol=2e-12, atol=0)
    effective = temporal * counts[:4]
    observed = power[:4].astype(np.float64)
    noise = np.average(observed, weights=effective)
    response = ModelingService(state).fit(
        body(
            state,
            name="groups",
            expected_result_id=source.result_identity["result_id"],
            grouped_parent_id=original_id,
            parameters={
                "noise": {
                    "value": noise,
                    "lower": noise / 100,
                    "upper": noise * 100,
                    "fixed": False,
                }
            },
            starts=1,
            min_freq=float(frequency[0]),
            max_freq=float(frequency[3]),
        )
    )
    assert response["success"], response
    fit = state.get_analysis_result("fit")
    np.testing.assert_array_equal(fit["power"], source.power[:4])
    assert fit["power"].dtype == source.power.dtype
    np.testing.assert_array_equal(fit["grouping"]["bin_counts"], counts[:4])
    np.testing.assert_allclose(fit["model_power"], noise, rtol=2e-13)
    likelihood = gamma.logpdf(observed, effective, scale=noise / effective).sum()
    assert fit["statistics"]["log_likelihood"] == pytest.approx(likelihood, abs=1e-10)
    encoding = fit.get("power_evaluation_encoding")
    assert encoding == group_power_evaluation_encoding(source, proof, slice(0, 4))
    if encoding:
        assert encoding["normalization_proof"] == "grouped_linear_native_exact"
        assert not log
        with pytest.raises(ValueError):
            validate_psd_fit(psd_fit_projection(fit))
    validate_psd_fit(fit)
    validate_psd_fit(psd_fit_projection(fit), projection=True)
    state._check_fit_bins(source, fit)
    state._check_fit_bins(source, fit, source_lookup={"parent": original}.get)
    if encoding:
        previous = source.power[0]
        source.power[0] = np.nextafter(previous, source.power.dtype.type(np.inf))
        assert float(source.power[0]) == float(previous)
        with pytest.raises(ValueError, match="Native"):
            state._check_fit_bins(source, fit)
        source.power[0] = previous
        state._check_fit_bins(source, fit)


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
