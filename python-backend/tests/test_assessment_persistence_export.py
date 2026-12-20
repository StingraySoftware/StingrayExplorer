"""Independent PSD-assessment storage, project and full-trial export checks.

The shared parents use the RXTE PCA M82 averaged Leahy PSD and seeded
MCMC in the analytical constant-noise limit of the continuum preset. Storage
oracles below calculate likelihoods, tail counts and intervals independently.
"""

from copy import deepcopy
from cProfile import Profile
from functools import lru_cache
import json
import warnings
import zipfile

from astropy import units as u
import numpy as np
import pytest
from scipy.optimize import brentq
from scipy.stats import binom, gamma, invgamma
from stingray import AveragedPowerspectrum

from services.io_utility_service import IOUtilityService
from services.modeling_service import ModelingService
from services.posterior_service import PosteriorService
from services.project_archive import verify
from services.project_service import ProjectService, decode, encode
from services.result_registry import kind_of
from services.spectrum_service import SpectrumService
from services.state_manager import StateManager
from tests.mission_rxte import load_observation, reference_events
from tests.mission_session import grant as make_grant, grant_session as grant_session
from tests.test_psd_fit_persistence_export import _read_independently, fit_power_for_scipy
from tests.test_posterior_persistence_export import reconstruct_export_metadata


def _plain(value):
    if isinstance(value, np.ndarray):
        return value.tolist()
    if isinstance(value, np.generic):
        return value.item()
    if isinstance(value, dict):
        return {name: _plain(child) for name, child in value.items()}
    if isinstance(value, (list, tuple)):
        return [_plain(child) for child in value]
    return value


def _assert_exact_tree(actual, expected):
    if isinstance(expected, np.ndarray):
        array = np.asarray(actual)
        assert array.dtype == expected.dtype
        assert array.shape == expected.shape
        if (
            expected.dtype.kind == "f"
            and expected.dtype.itemsize > 8
            and np.finfo(expected.dtype).nmant == 63
        ):
            width = expected.dtype.itemsize
            meaningful = (
                slice(0, 10) if expected.dtype.str[0] == "<" else slice(width - 10, width)
            )
            np.testing.assert_array_equal(
                np.ascontiguousarray(array).view(np.uint8).reshape(-1, width)[:, meaningful],
                np.ascontiguousarray(expected).view(np.uint8).reshape(-1, width)[:, meaningful],
            )
        else:
            assert array.tobytes() == expected.tobytes()
    elif isinstance(expected, dict):
        assert actual.keys() == expected.keys()
        for name, child in expected.items():
            _assert_exact_tree(actual[name], child)
    elif isinstance(expected, (list, tuple)):
        assert len(actual) == len(expected)
        for received, original in zip(actual, expected):
            _assert_exact_tree(received, original)
    else:
        assert actual == expected


def _configured(value, lower, upper, *, fixed=False):
    return {
        "value": float(value),
        "lower": float(lower),
        "upper": float(upper),
        "fixed": fixed,
    }


@lru_cache(maxsize=3)
def _parent_template(
    *, bins=17, dt=0.0625, search=False, norm="leahy",
    warmup_steps=200, sample_steps=2000,
):
    """Real valid parents created once; every test receives detached copies."""
    state = StateManager()
    load_observation(state, "observation")
    created = SpectrumService(state).create_averaged_power_spectrum(
        "observation", dt, 8, norm=norm, output_name="parent"
    )
    assert created["success"], created
    spectrum = state.get_spectrum_data("parent")
    assert spectrum.m == 12 and len(spectrum.freq) >= bins
    events = reference_events()
    with warnings.catch_warnings(record=True) as captured:
        warnings.simplefilter("always")
        curve = events.to_lc(dt=dt)
        direct = AveragedPowerspectrum.from_lightcurve(
            curve, segment_size=8, norm=norm, silent=True
        )
    # Earlier Stingray releases may emit no advisory for an exact detector
    # width. Preserve the actual upstream warnings and their exact lineage.
    expected_warnings = list(dict.fromkeys(str(item.message) for item in captured))
    assert (
        created["warnings"] == spectrum.result_identity["warnings"] == expected_warnings
    )
    assert spectrum.m == direct.m
    for field in ("freq", "power", "power_err", "gti"):
        np.testing.assert_array_equal(getattr(spectrum, field), getattr(direct, field))
    edges = events.gti[0, 0] + np.arange(round(96 / dt) + 1) * dt
    counts = np.diff(np.searchsorted(events.time, edges)).reshape(12, -1)
    assert counts.sum() == 3311
    expected = 2 * np.sum(abs(np.fft.rfft(counts)) ** 2, axis=0) / counts.sum()
    if norm == "frac":
        # Fractional rms squared per Hz, from the same common mean and FFTs.
        expected = expected * dt / counts.mean()
    else:
        assert norm == "leahy"
    np.testing.assert_array_equal(
        spectrum.freq, np.fft.rfftfreq(counts.shape[1], dt)[1:-1]
    )
    np.testing.assert_allclose(spectrum.power, expected[1:-1], atol=1e-12, rtol=0)
    np.testing.assert_allclose(
        spectrum.power_err, expected[1:-1] / np.sqrt(12), atol=1e-12, rtol=0
    )
    frequency = np.asarray(spectrum.freq[:bins])
    power = np.asarray(spectrum.power[:bins])
    noise = float(np.mean(power))
    continuum = {
        "noise": _configured(noise, noise / 2, noise * 2),
        "continuum_amplitude": _configured(0, 0, 0, fixed=True),
        "continuum_index": _configured(0, 0, 0, fixed=True),
    }
    common = {
        "name": "parent",
        "expected_result_id": spectrum.result_identity["result_id"],
        "min_freq": float(frequency[0]),
        "max_freq": float(frequency[-1]),
        "max_iterations": 1000,
        "starts": 1,
        "background": False,
    }
    fitted = ModelingService(state).fit(
        {
            **common,
            "output_name": "null",
            "model": "power_law_constant",
            "parameters": continuum,
        }
    )
    assert fitted["success"], fitted
    null_fit = state.get_analysis_result("null")
    centroid = float(frequency[8])
    width = float(2 * (frequency[1] - frequency[0]))
    alternative = {
        **deepcopy(continuum),
        "lorentzian_amplitude": _configured(noise / 10, 0, noise * 50),
        "lorentzian_frequency": _configured(centroid, centroid, centroid, fixed=True),
        "lorentzian_fwhm": _configured(width, width, width, fixed=True),
    }
    if search:
        alternative.update(
            lorentzian_frequency=_configured(centroid, frequency[0], frequency[-1]),
            lorentzian_fwhm=_configured(width, width / 2, frequency[-1]),
        )
    fitted = ModelingService(state).fit(
        {
            **common,
            "output_name": "alternative",
            "model": "power_law_lorentzian_constant",
            "parameters": alternative,
        }
    )
    assert fitted["success"], fitted
    alternative_fit = state.get_analysis_result("alternative")
    for fit in (null_fit, alternative_fit):
        assert (
            fit["input_snapshot"]["parent_identity"]["warnings"] == expected_warnings
        )
        assert set(expected_warnings) <= set(fit["warnings"])
    sampled = PosteriorService(state).sample(
        {
            "fit_name": "null",
            "expected_fit_id": null_fit["result_id"],
            "output_name": "posterior",
            "priors": {
                "noise": {
                    "kind": "log_uniform",
                    "lower": noise / 2,
                    "upper": noise * 2,
                }
            },
            "walkers": 8,
            "warmup_steps": warmup_steps,
            "sample_steps": sample_steps,
            "seed": 123,
            "predictive_draws": 32,
            "background": False,
        }
    )
    assert sampled["success"], sampled
    posterior = state.get_analysis_result("posterior")
    assert posterior["diagnostics"]["status"] == "adequate", posterior["diagnostics"]
    assert posterior["diagnostics"]["reliable"] is True
    return deepcopy(
        {
            "spectrum": spectrum,
            "null_fit": null_fit,
            "alternative_fit": alternative_fit,
            "null_posterior": posterior,
        }
    )


def _state_with_parents(**options):
    template = deepcopy(_parent_template(**options))
    state = StateManager()
    state.add_spectrum_data("parent", template["spectrum"])
    for name, key in (
        ("null", "null_fit"),
        ("alternative", "alternative_fit"),
        ("posterior", "null_posterior"),
    ):
        state.add_analysis_result(name, template[key])
    return state


def _request(state, name="assessment"):
    return {
        "null_fit_name": "null",
        "expected_null_fit_id": state.get_analysis_result("null")["result_id"],
        "alternative_fit_name": "alternative",
        "expected_alternative_fit_id": state.get_analysis_result("alternative")[
            "result_id"
        ],
        "posterior_name": "posterior",
        "expected_posterior_id": state.get_analysis_result("posterior")["result_id"],
        "output_name": name,
        "simulations": 32,
        "seed": 1729,
        "max_iterations": 1000,
        "starts": 1,
    }


@lru_cache(maxsize=1)
def _math_template():
    from services.psd_assessment_math import assess_psd

    parents = _parent_template()
    return assess_psd(
        parents["null_fit"],
        parents["alternative_fit"],
        parents["null_posterior"],
        simulations=32,
        seed=1729,
        max_iterations=1000,
        starts=1,
    )


def _make_assessment(state, *, name="assessment", math_result=None):
    from services.assessment_products import build_psd_assessment_record

    result = _math_template() if math_result is None else math_result
    controls = {
        key: result["protocol"][key]
        for key in ("simulations", "max_iterations", "starts")
    }
    return build_psd_assessment_record(
        name=name,
        backend_session_id=state.session_id,
        null_fit=deepcopy(state.get_analysis_result("null")),
        alternative_fit=deepcopy(state.get_analysis_result("alternative")),
        null_posterior=deepcopy(state.get_analysis_result("posterior")),
        request_dict={
            **_request(state, name),
            **controls,
            "seed": result["rng"]["seed"],
        },
        math_result=deepcopy(result),
    )


def _publish(state, record, *, name=None, session=None):
    return state.publish_psd_assessment_if_parents_current(
        name or record["name"],
        record,
        "null",
        record["null_fit"]["result_id"],
        "alternative",
        record["alternative_fit"]["result_id"],
        "posterior",
        record["null_posterior"]["result_id"],
        "parent",
        record["source_spectrum"]["result_id"],
        session or state.session_id,
    )


@pytest.fixture()
def assessment_state():
    return _new_assessment_state()


def _new_assessment_state():
    state = _state_with_parents()
    record = _make_assessment(state)
    assert _publish(state, record)
    return state


def _export(state, destination, format_name, *, expected_id=None):
    record = state.get_analysis_result("assessment")
    return IOUtilityService(state).export_object(
        "analysis_result",
        "assessment",
        format_name,
        str(destination),
        make_grant(destination, "write"),
        expected_result_id=record["result_id"] if expected_id is None else expected_id,
    )


def _renderer(record):
    from services.assessment_products import psd_assessment_projection

    view = psd_assessment_projection(record)
    return {
        "PSD Assessment": {
            "result": view,
            "resultInputs": deepcopy(view["settings"]["requested"]),
            "resultIdentity": {
                "resultId": view["result_id"],
                "backendSessionId": view["backend_session_id"],
                "backendGeneration": None,
                "completedAt": view["created_at"],
            },
            "warnings": list(view["warnings"]),
            "stale": False,
        }
    }


@pytest.mark.parametrize("format_name", ["ecsv", "json", "fits"])
def test_full_trial_export_preserves_numeric_rows_and_all_metadata(
    grant_session, tmp_path, format_name
):
    grant_session.submit(
        _full_trial_export_preserves_numeric_rows_and_all_metadata,
        tmp_path,
        format_name,
    ).result()


def _full_trial_export_preserves_numeric_rows_and_all_metadata(tmp_path, format_name):
    assessment_state = _new_assessment_state()
    original = deepcopy(assessment_state.get_analysis_result("assessment"))
    destination = tmp_path / f"assessment.{format_name}"
    result = _export(assessment_state, destination, format_name)
    assert result["success"], result
    assert result["data"]["verified"]
    assert result["data"]["verification"]["semantic_round_trip"]
    table, metadata = _read_independently(destination, format_name)
    assert len(table) == 32
    parameter_groups = (
        ("null_parameters", "null_param", NULL_NAMES),
        ("alternative_parameters", "alternative_param", ALTERNATIVE_NAMES),
        ("simulated_parameters", "simulated_param", NULL_NAMES),
    )
    assert table.colnames == [
        "index",
        "posterior_draw_index",
        "success",
        *STATISTIC_COLUMNS,
        *(
            f"{prefix}_{name}"
            for _, prefix, names in parameter_groups
            for name in names
        ),
    ]
    for name in ("index", "posterior_draw_index", "success", *STATISTIC_COLUMNS):
        np.testing.assert_array_equal(table[name], original["trials"][name])
    for key, prefix, names in parameter_groups:
        for column, name in enumerate(names):
            np.testing.assert_array_equal(
                table[f"{prefix}_{name}"], original["trials"][key][:, column]
            )
    assert metadata["psd_assessment"] == {
        name: _plain(value) for name, value in original.items() if name != "trials"
    }
    assert metadata["result_identity"]["result_id"] == original["result_id"]
    for parent in (
        assessment_state.get_spectrum_data("parent").result_identity,
        *(
            assessment_state.get_analysis_result(name)
            for name in ("null", "alternative", "posterior")
        ),
    ):
        assert set(parent["warnings"]) <= set(metadata["psd_assessment"]["warnings"])
    assert any(
        "QPO" in note
        for note in assessment_state.get_analysis_result("alternative")["warnings"]
    )
    assert any(
        "conditional" in note
        for note in assessment_state.get_analysis_result("posterior")["warnings"]
    )
    assert any(
        "conditional posterior-predictive" in note
        for note in metadata["psd_assessment"]["warnings"]
    )
    assert table["success"].dtype.kind == "b"
    for name in ("index", "posterior_draw_index"):
        assert table[name].dtype.kind in "iu"
        assert table[name].dtype.itemsize == 8
    assert (table["highest_outlier_frequency"].unit or u.dimensionless_unscaled) == u.Hz
    for name in (
        "lrt",
        "highest_outlier",
        "null_log_likelihood",
        "alternative_log_likelihood",
    ):
        assert table[name].dtype.kind == "f"
        assert table[name].dtype.itemsize == 8
        assert table[name].unit in (None, u.dimensionless_unscaled)
    for name in (
        "alternative_param_lorentzian_frequency",
        "alternative_param_lorentzian_fwhm",
    ):
        assert table[name].unit == u.Hz
    _assert_exact_tree(assessment_state.get_analysis_result("assessment"), original)


@pytest.mark.parametrize("format_name", ["ecsv", "json", "fits"])
def test_project_fresh_reopen_and_export_never_rerun_assessment(
    grant_session, tmp_path, format_name
):
    grant_session.submit(
        _project_fresh_reopen_and_export_never_rerun_assessment, tmp_path, format_name
    ).result()


def _project_fresh_reopen_and_export_never_rerun_assessment(tmp_path, format_name):
    assessment_state = _new_assessment_state()
    from services import psd_assessment_math

    original = deepcopy(assessment_state.get_analysis_result("assessment"))
    renderer = _renderer(original)
    project = tmp_path / "assessment.srproj"
    saved = ProjectService(assessment_state).save(
        str(project),
        make_grant(project, "write"),
        renderer,
        {
            "version": 1,
            "fields": {"assessment:simulations": "unfinished."},
            "path": "/modeling/assessment",
        },
    )
    assert saved["success"], saved

    with Profile() as profile:
        target = StateManager()
        reopened = ProjectService(target).reopen(
            str(project), make_grant(project, "read")
        )
        assert reopened["success"], reopened
        assert reopened["data"]["renderer"] == renderer
        assert (
            reopened["data"]["workspace"]["fields"]["assessment:simulations"]
            == "unfinished."
        )
        _assert_exact_tree(target.get_analysis_result("assessment"), original)
        assert (
            kind_of("analysis_results", target.get_analysis_result("assessment")).key
            == "psd_assessment"
        )
        destination = tmp_path / f"restored.{format_name}"
        exported = _export(target, destination, format_name)
        assert exported["success"], exported
    assert psd_assessment_math.assess_psd.__code__ not in {
        stat.code for stat in profile.getstats()
    }
    table, metadata = _read_independently(destination, format_name)
    assert len(table) == 32
    assert metadata["result_identity"]["result_id"] == original["result_id"]


def test_fractional_native_assessment_reopen_and_preserves_exact_export_metadata(grant_session, tmp_path):
    grant_session.submit(_fractional_native_assessment_reopen_and_preserves_exact_export_metadata, tmp_path).result()


def _fractional_native_assessment_reopen_and_preserves_exact_export_metadata(tmp_path):
    from services.psd_assessment_math import assess_psd

    # This actual fractional posterior must pass the same mixing and
    # autocorrelation criteria on every supported numerical ABI. Use a longer
    # predeclared chain rather than conditioning the test on a lucky short run.
    state = _state_with_parents(norm="frac", warmup_steps=500, sample_steps=8000)
    null_fit = state.get_analysis_result("null")
    alternative = state.get_analysis_result("alternative")
    posterior = state.get_analysis_result("posterior")
    # The fixed zero continuum and log-uniform noise prior give an analytic
    # truncated inverse-Gamma posterior. Check the actual chain independently
    # of the application sampler summaries, accounting for correlated walks
    # by averaging indicators in contiguous step batches across all walkers.
    chain = np.asarray(posterior["chain"])
    assert chain.shape == (8000, 8, 1)
    prior = posterior["priors"]["noise"]
    assert prior["kind"] == "log_uniform"
    measured = fit_power_for_scipy(null_fit)
    averages = null_fit["m"]
    marginal = invgamma(a=len(measured) * averages, scale=averages * measured.sum())
    low, high = marginal.cdf([prior["lower"], prior["upper"]])
    quantiles = marginal.ppf(low + np.array([0.1, 0.5, 0.9]) * (high - low))
    for probability, quantile in zip([0.1, 0.5, 0.9], quantiles):
        indicators = (chain[:, :, 0] <= quantile).mean(axis=1)
        batches = indicators.reshape(-1, 200).mean(axis=1)
        mcse = batches.std(ddof=1) / np.sqrt(len(batches))
        assert abs(indicators.mean() - probability) < 6 * mcse + 0.02
    math_result = assess_psd(
        null_fit, alternative, posterior, simulations=32, seed=1729,
        max_iterations=1000, starts=1,
    )
    captured = _make_assessment(state, math_result=math_result)
    assert _publish(state, captured)
    original = state.get_analysis_result("assessment")
    encoding = null_fit.get("power_evaluation_encoding")
    from services.fit_comparison import calculate as compare_fits

    comparison = compare_fits({"fits": (null_fit, alternative)})
    difference = gamma.logpdf(
        fit_power_for_scipy(alternative), alternative["m"],
        scale=np.asarray(alternative["model_power"]) / alternative["m"],
    ).sum() - gamma.logpdf(
        fit_power_for_scipy(null_fit), null_fit["m"],
        scale=np.asarray(null_fit["model_power"]) / null_fit["m"],
    ).sum()
    np.testing.assert_allclose(comparison["delta_log_likelihood"][1], difference, rtol=2e-13, atol=1e-12)
    assert comparison["fits"]["1"].get("power_evaluation_encoding") == encoding
    np.testing.assert_array_equal(posterior["power"], null_fit["power"])
    assert posterior["settings"]["effective"].get("power_evaluation_encoding") == encoding
    for product in (alternative, *original["observed"].values()):
        if isinstance(product, dict) and "power" in product:
            np.testing.assert_array_equal(product["power"], null_fit["power"])
            assert product.get("power_evaluation_encoding") == encoding
    for key in ("null_fit", "alternative_fit"):
        observed = original["observed"][key]
        expected = gamma.logpdf(
            fit_power_for_scipy(observed), observed["m"],
            scale=np.asarray(observed["model_power"]) / observed["m"],
        ).sum()
        np.testing.assert_allclose(observed["statistics"]["log_likelihood"], expected, rtol=2e-13, atol=1e-12)
    project = tmp_path / "fractional-assessment.srproj"
    renderer = _renderer(original)
    saved = ProjectService(state).save(str(project), make_grant(project, "write"), renderer)
    assert saved["success"], saved
    target = StateManager()
    reopened = ProjectService(target).reopen(str(project), make_grant(project, "read"))
    assert reopened["success"], reopened
    assert reopened["data"]["renderer"] == renderer
    _assert_exact_tree(target.get_analysis_result("assessment"), original)
    for format_name in ("ecsv", "json", "fits"):
        destination = tmp_path / f"fractional-assessment.{format_name}"
        exported = _export(target, destination, format_name)
        assert exported["success"], exported
        table, metadata = _read_independently(destination, format_name)
        assert len(table) == 32
        payload = reconstruct_export_metadata(metadata)["psd_assessment"]
        assert payload == {name: _plain(value) for name, value in original.items() if name != "trials"}
        if encoding is not None:
            paths = [entry["path"] for entry in metadata["extended_precision"]["metadata"]]
            assert ["psd_assessment", "power"] in paths
            assert ["psd_assessment", "input_snapshot", "null_fit", "power"] in paths
            assert ["psd_assessment", "observed", "alternative_fit", "power"] in paths


def test_native_posterior_digest_ignores_storage_padding_not_scientific_values(
    grant_session, tmp_path
):
    grant_session.submit(
        _native_posterior_digest_ignores_storage_padding_not_scientific_values, tmp_path
    ).result()


def _native_posterior_digest_ignores_storage_padding_not_scientific_values(tmp_path):
    from services.assessment_products import (
        POSTERIOR_DIGEST_FORMAT,
        _digest,
        _posterior_snapshot,
        validate_assessment_parent_inputs,
    )
    from services.project_archive import exact_portable_dtype

    state = _state_with_parents()
    null_fit = state.get_analysis_result("null")
    alternative = state.get_analysis_result("alternative")
    posterior = state.get_analysis_result("posterior")
    frequency = posterior["freq"]
    assert exact_portable_dtype(frequency) == np.dtype("float64")
    native_x87 = frequency.dtype.itemsize > 8 and np.finfo(frequency.dtype).nmant == 63
    if native_x87:
        # These are the genuine measured Fourier coordinates; alter only the
        # ABI's unused padding, not a byte of the numerical input.
        before = frequency.astype(np.float64)
        width = frequency.dtype.itemsize
        padding = (
            slice(10, width) if frequency.dtype.str[0] == "<" else slice(0, width - 10)
        )
        frequency.view(np.uint8).reshape(-1, width)[:, padding] = 0xA5
        np.testing.assert_array_equal(frequency, before)

    captured = _make_assessment(state)
    snapshot = captured["input_snapshot"]["null_posterior"]
    extended = frequency.dtype.itemsize > 8
    if extended:
        assert snapshot["scientific_digest_format"] == POSTERIOR_DIGEST_FORMAT
    else:
        assert "scientific_digest_format" not in snapshot
    # Exact portable copies have the same canonical hash, with no numerical
    # approximation. The original source array and fit dtype remain untouched.
    portable = {**posterior, "freq": frequency.astype(np.float64)}
    assert _digest(portable, canonical=True) == snapshot["scientific_digest"]
    assert _posterior_snapshot(
        portable, digest_format=snapshot.get("scientific_digest_format")
    ) == snapshot

    legacy = deepcopy(captured)
    legacy_snapshot = _posterior_snapshot(posterior, digest_format=None)
    legacy["input_snapshot"]["null_posterior"] = legacy_snapshot
    validate_assessment_parent_inputs(legacy, null_fit, alternative, posterior)
    if native_x87:
        altered = deepcopy(posterior)
        altered["freq"].view(np.uint8).reshape(-1, width)[:, padding] = 0
        np.testing.assert_array_equal(altered["freq"], frequency)
        assert _digest(altered) != legacy_snapshot["scientific_digest"]
        assert _digest(altered, canonical=True) == snapshot["scientific_digest"]
        validate_assessment_parent_inputs(captured, null_fit, alternative, altered)
        with pytest.raises(
            ValueError, match="available full posterior scientific snapshot"
        ):
            validate_assessment_parent_inputs(legacy, null_fit, alternative, altered)
        altered["freq"][0] = np.nextafter(frequency[0], np.longdouble(np.inf))
        assert float(altered["freq"][0]) == float(frequency[0])
        assert _digest(altered, canonical=True) != snapshot["scientific_digest"]
    elif not extended:
        assert snapshot == legacy_snapshot

    assert _publish(state, captured)
    project = tmp_path / "measured-native-assessment.srproj"
    saved = ProjectService(state).save(
        str(project), make_grant(project, "write"), _renderer(captured)
    )
    assert saved["success"], saved
    target = StateManager()
    reopened = ProjectService(target).reopen(str(project), make_grant(project, "read"))
    assert reopened["success"], reopened
    restored = target.get_analysis_result("posterior")
    _assert_exact_tree(restored, posterior)
    _assert_exact_tree(target.get_analysis_result("assessment"), captured)
    assert _posterior_snapshot(restored) == snapshot


def test_detached_assessment_copy_requires_immutable_identity(assessment_state):
    original = assessment_state.get_analysis_result("assessment")
    copied = assessment_state.copy_psd_assessment("assessment", original["result_id"])
    assert copied is not original
    copied["warnings"].append("Detached change")
    assert "Detached change" not in original["warnings"]
    with pytest.raises(ValueError):
        assessment_state.copy_psd_assessment("assessment", "stale-id")


@pytest.mark.parametrize("format_name", ["ecsv", "json", "fits"])
def test_assessment_export_never_overwrites_an_existing_file(
    grant_session, tmp_path, format_name
):
    grant_session.submit(
        _assessment_export_never_overwrites_an_existing_file, tmp_path, format_name
    ).result()


def _assessment_export_never_overwrites_an_existing_file(tmp_path, format_name):
    assessment_state = _new_assessment_state()
    destination = tmp_path / f"original.{format_name}"
    assert _export(assessment_state, destination, format_name)["success"]
    original = destination.read_bytes()
    result = _export(assessment_state, destination, format_name)
    assert not result["success"], result
    assert destination.read_bytes() == original
    assert not list(tmp_path.glob(".stingray-export-*"))


def test_stale_or_missing_export_identity_does_not_publish(grant_session, tmp_path):
    grant_session.submit(
        _stale_or_missing_export_identity_does_not_publish, tmp_path
    ).result()


def _stale_or_missing_export_identity_does_not_publish(tmp_path):
    assessment_state = _new_assessment_state()
    path = tmp_path / "stale.json"
    before = assessment_state.workspace_status()
    result = _export(assessment_state, path, "json", expected_id="stale-id")
    assert not result["success"], result
    missing = IOUtilityService(assessment_state).export_object(
        "analysis_result", "assessment", "json", str(path), make_grant(path, "write")
    )
    assert not missing["success"], missing
    assert not path.exists()
    assert assessment_state.workspace_status() == before


def test_generic_registration_cannot_overwrite_assessment(assessment_state):
    original = deepcopy(assessment_state.get_analysis_result("assessment"))
    before = assessment_state.workspace_status()
    with pytest.raises(ValueError):
        assessment_state.add_analysis_result(
            "assessment", {"time": reference_events().time.copy()}
        )
    _assert_exact_tree(assessment_state.get_analysis_result("assessment"), original)
    assert assessment_state.workspace_status() == before


def test_stale_assessment_identity_cannot_export_generic_replacement(
    grant_session, tmp_path
):
    grant_session.submit(
        _stale_assessment_identity_cannot_export_generic_replacement, tmp_path
    ).result()


def _stale_assessment_identity_cannot_export_generic_replacement(tmp_path):
    assessment_state = _new_assessment_state()
    result_id = assessment_state.get_analysis_result("assessment")["result_id"]
    assert assessment_state.remove_analysis_result("assessment")
    assessment_state.add_analysis_result(
        "assessment", {"time": reference_events().time.copy()}
    )
    before = assessment_state.workspace_status()
    path = tmp_path / "wrong-kind.json"
    result = _export(assessment_state, path, "json", expected_id=result_id)
    assert not result["success"], result
    assert not path.exists()
    assert assessment_state.workspace_status() == before


@pytest.mark.parametrize(
    "changed_parent", ["null", "alternative", "posterior", "spectrum", "session"]
)
def test_publication_rechecks_all_three_parents_source_and_session(changed_parent):
    state = _state_with_parents()
    record = _make_assessment(state, name="late")
    if changed_parent in {"null", "alternative", "posterior"}:
        assert state.remove_analysis_result(changed_parent)
        state.add_analysis_result(
            changed_parent, {"time": reference_events().time.copy()}
        )
    elif changed_parent == "spectrum":
        replacement = deepcopy(state.get_spectrum_data("parent"))
        replacement.result_identity["result_id"] = "replacement-source"
        state.add_spectrum_data("parent", replacement)
    before = state.workspace_status()
    with pytest.raises(ValueError):
        _publish(
            state,
            record,
            session="different-session" if changed_parent == "session" else None,
        )
    assert state.workspace_status() == before
    assert not state.has_analysis_result("late")


@pytest.mark.parametrize(
    "change",
    [
        "missing_failure",
        "nonzero_parameter",
        "extra_success",
        "tail_mismatch",
        "negative_outlier",
        "negative_lrt",
        "invalid_draw",
        "off_grid_frequency",
    ],
)
def test_historical_view_checks_visible_evidence_without_full_product(change):
    from services.assessment_products import (
        psd_assessment_projection,
        validate_psd_assessment_view,
    )

    state = _state_with_parents(search=True)
    record = _make_assessment(state, math_result=_failed_math(1729))
    view = psd_assessment_projection(record)
    view["display"].update(
        export_full_trials_available=False, full_calibration_verified=False
    )
    assert validate_psd_assessment_view(view) is view
    trials = view["trials"]
    failed = view["failures"][0]["index"]
    good = trials["success"].index(True)
    if change == "missing_failure":
        view["failures"].pop()
    elif change == "nonzero_parameter":
        trials["null_parameters"][failed] = trials["null_parameters"][good]
    elif change == "extra_success":
        trials["success"][failed] = True
        view["failures"].pop(0)
    elif change == "tail_mismatch":
        threshold = view["observed"]["highest_outlier"]
        values = trials["highest_outlier"]
        low = next(
            i for i, v in enumerate(values) if trials["success"][i] and v < threshold
        )
        values[low] = max(values)
        assert values[low] >= threshold
    elif change == "negative_outlier":
        trials["highest_outlier"][good] *= -1
    elif change == "negative_lrt":
        peak = int(np.argmax(trials["lrt"]))
        assert trials["lrt"][peak] > 0
        trials["lrt"][peak] *= -1
    elif change == "invalid_draw":
        trials["posterior_draw_index"][good] = -1
    else:
        trials["highest_outlier_frequency"][good] += (
            view["freq"][1] - view["freq"][0]
        ) / 2
    with pytest.raises(ValueError):
        validate_psd_assessment_view(view)


@pytest.mark.parametrize(
    "change",
    [
        "future_schema",
        "missing_identity",
        "colliding_identity",
        "nonfinite_metadata",
        "executable_metadata",
        "timezone_missing",
        "wrong_operation",
    ],
)
def test_malformed_assessment_claim_cannot_fall_back_to_a_generic_table(
    assessment_state, change
):
    from services.assessment_products import validate_psd_assessment

    record = deepcopy(assessment_state.get_analysis_result("assessment"))
    if change == "future_schema":
        record["schema"] = "stingray-explorer.psd-assessment.v999"
    elif change == "missing_identity":
        record["result_id"] = None
    elif change == "colliding_identity":
        record["result_id"] = record["null_fit"]["result_id"]
    elif change == "nonfinite_metadata":
        record["extra"] = {"hidden": float("nan")}
    elif change == "executable_metadata":
        record["extra"] = {"hidden": reference_events}
    elif change == "timezone_missing":
        record["created_at"] = "2026-11-15T12:00:00"
    else:
        record["provenance"]["operation"] = "unrelated_analysis"
    before = assessment_state.workspace_status()
    with pytest.raises((ValueError, TypeError)):
        validate_psd_assessment(record)
    with pytest.raises((ValueError, TypeError)):
        assessment_state.add_analysis_result("invalid", record)
    assert assessment_state.workspace_status() == before
    assert not assessment_state.has_analysis_result("invalid")


def test_bounded_display_view_cannot_be_registered_as_full_product(assessment_state):
    from services.assessment_products import psd_assessment_projection

    record = assessment_state.get_analysis_result("assessment")
    view = psd_assessment_projection(record)
    before = assessment_state.workspace_status()
    with pytest.raises((ValueError, TypeError)):
        assessment_state.add_analysis_result("view-only", view)
    assert assessment_state.workspace_status() == before
    assert not assessment_state.has_analysis_result("view-only")


def _rewrite_renderer(original, destination, renderer):
    with (
        zipfile.ZipFile(original) as source,
        zipfile.ZipFile(destination, "w") as output,
    ):
        for name in source.namelist():
            data = source.read(name)
            if name == "manifest.json":
                manifest = json.loads(data)
                manifest["renderer"] = encode(renderer)
                data = json.dumps(manifest, allow_nan=False).encode()
            output.writestr(name, data)
    with zipfile.ZipFile(destination) as archive:
        verify(archive)


@pytest.mark.parametrize(
    "change", ["wrapper_id", "wrapper_session", "future_view", "warnings"]
)
def test_checksum_valid_renderer_corruption_rejects_project_atomically(
    grant_session, tmp_path, change
):
    grant_session.submit(
        _checksum_valid_renderer_corruption_rejects_project_atomically, tmp_path, change
    ).result()


def _checksum_valid_renderer_corruption_rejects_project_atomically(tmp_path, change):
    assessment_state = _new_assessment_state()
    renderer = _renderer(assessment_state.get_analysis_result("assessment"))
    original = tmp_path / "original.srproj"
    saved = ProjectService(assessment_state).save(
        str(original), make_grant(original, "write"), renderer
    )
    assert saved["success"], saved
    wrapper = renderer["PSD Assessment"]
    if change == "wrapper_id":
        wrapper["resultIdentity"]["resultId"] = "different-result"
    elif change == "wrapper_session":
        wrapper["resultIdentity"]["backendSessionId"] = "different-session"
    elif change == "future_view":
        wrapper["result"]["schema"] = "stingray-explorer.psd-assessment-view.v999"
    else:
        wrapper["result"]["warnings"].append("Unrecorded warning")
    corrupt = tmp_path / "corrupt.srproj"
    _rewrite_renderer(original, corrupt, renderer)
    target = StateManager()
    target.add_analysis_result("existing", {"time": reference_events().time.copy()})
    before = target.workspace_status()
    reopened = ProjectService(target).reopen(str(corrupt), make_grant(corrupt, "read"))
    assert not reopened["success"], reopened
    assert target.workspace_status() == before
    assert target.list_analysis_result_names() == ["existing"]
    assert not target.list_spectrum_names()


def test_historical_display_without_full_trials_is_explicitly_unverified(
    grant_session, tmp_path
):
    grant_session.submit(
        _historical_display_without_full_trials_is_explicitly_unverified, tmp_path
    ).result()


def _historical_display_without_full_trials_is_explicitly_unverified(tmp_path):
    assessment_state = _new_assessment_state()
    renderer = _renderer(assessment_state.get_analysis_result("assessment"))
    view = renderer["PSD Assessment"]["result"]
    assert view["display"]["full_calibration_verified"] is True
    assert view["display"]["export_full_trials_available"] is True
    assert assessment_state.remove_analysis_result("assessment")
    path = tmp_path / "historical.srproj"
    saved = ProjectService(assessment_state).save(
        str(path), make_grant(path, "write"), renderer
    )
    assert saved["success"], saved
    restored = StateManager()
    opened = ProjectService(restored).reopen(str(path), make_grant(path, "read"))
    assert opened["success"], opened
    view = opened["data"]["renderer"]["PSD Assessment"]["result"]
    assert view["display"]["full_calibration_verified"] is False
    assert view["display"]["export_full_trials_available"] is False
    assert restored.get_analysis_result("assessment") is None
    destination = tmp_path / "historical-export.json"
    exported = IOUtilityService(restored).export_object(
        "analysis_result",
        "assessment",
        "json",
        str(destination),
        make_grant(destination, "write"),
        expected_result_id=view["result_id"],
    )
    assert not exported["success"], exported
    assert not destination.exists()


NULL_NAMES = ("noise", "continuum_amplitude", "continuum_index")
ALTERNATIVE_NAMES = (
    *NULL_NAMES,
    "lorentzian_amplitude",
    "lorentzian_frequency",
    "lorentzian_fwhm",
)
STATISTIC_COLUMNS = (
    "null_log_likelihood",
    "alternative_log_likelihood",
    "lrt",
    "highest_outlier",
    "highest_outlier_frequency",
)


def _independent_model(frequency, parameters):
    values = dict(parameters)
    mean = np.full(len(frequency), values["noise"], dtype=float)
    if values["continuum_amplitude"] != 0:
        mean += values["continuum_amplitude"] * frequency ** (
            -values["continuum_index"]
        )
    if "lorentzian_amplitude" in values:
        mean += values["lorentzian_amplitude"] / (
            1
            + 4
            * ((frequency - values["lorentzian_frequency"]) / values["lorentzian_fwhm"])
            ** 2
        )
    return mean


def _assert_independent_tail(summary, observed, values, success):
    """Invert binomial tails, independently of the production beta quantiles."""
    count = len(values)
    successes = int(np.count_nonzero(success))
    failures = count - successes
    exceeded = int(np.count_nonzero(success & (values >= observed)))
    maximum = exceeded + failures
    alpha = 0.025
    low = (
        0.0
        if exceeded == 0
        else brentq(
            lambda p: binom.sf(exceeded - 1, count, p) - alpha, 0.0, 1.0, xtol=5e-15
        )
    )
    high = (
        1.0
        if maximum == count
        else brentq(
            lambda p: binom.cdf(maximum, count, p) - alpha, 0.0, 1.0, xtol=5e-15
        )
    )
    assert summary["observed"] == observed
    assert summary["exceedances"] == exceeded
    assert summary["successful_trials"] == successes
    assert summary["failed_trials"] == failures
    assert summary["total_trials"] == count
    assert summary["estimate"] == (None if failures else exceeded / count)
    assert summary["resolution"] == 1 / count
    assert summary["confidence"] == 0.95
    assert summary["zero_exceedances"] is (exceeded == 0)
    assert summary["status"] == ("incomplete" if failures else "complete")
    np.testing.assert_allclose(summary["interval"], [low, high], rtol=1e-11, atol=2e-13)


def test_saved_trial_vectors_replay_full_physical_gamma_likelihoods_independently(
    assessment_state,
):
    record = assessment_state.get_analysis_result("assessment")
    posterior = assessment_state.get_analysis_result("posterior")
    trials = record["trials"]
    assert bool(np.all(trials["success"]))
    selection_sequence, power_sequence = np.random.SeedSequence(
        record["rng"]["seed"]
    ).spawn(2)
    selector = np.random.Generator(np.random.PCG64(selection_sequence))
    generator = np.random.Generator(np.random.PCG64(power_sequence))
    flat = np.asarray(posterior["chain"]).reshape(-1, 1)
    indices = selector.integers(0, len(flat), size=32, dtype=np.int64)
    np.testing.assert_array_equal(trials["posterior_draw_index"], indices)
    frequency = np.asarray(record["freq"])
    averages = record["m"]
    for index in range(32):
        expected_parameters = [flat[indices[index], 0], 0.0, 0.0]
        np.testing.assert_array_equal(
            trials["simulated_parameters"][index], expected_parameters
        )
        simulated_mean = _independent_model(
            frequency, zip(NULL_NAMES, expected_parameters)
        )
        powers = generator.gamma(
            averages, simulated_mean / averages, size=frequency.shape
        )
        null_mean = _independent_model(
            frequency, zip(NULL_NAMES, trials["null_parameters"][index])
        )
        alternative_mean = _independent_model(
            frequency, zip(ALTERNATIVE_NAMES, trials["alternative_parameters"][index])
        )
        null_likelihood = float(
            np.sum(gamma.logpdf(powers, averages, scale=null_mean / averages))
        )
        alternative_likelihood = float(
            np.sum(gamma.logpdf(powers, averages, scale=alternative_mean / averages))
        )
        np.testing.assert_allclose(
            trials["null_log_likelihood"][index], null_likelihood, rtol=1e-11, atol=1e-9
        )
        np.testing.assert_allclose(
            trials["alternative_log_likelihood"][index],
            alternative_likelihood,
            rtol=1e-11,
            atol=1e-9,
        )
        np.testing.assert_allclose(
            trials["lrt"][index],
            max(0.0, 2 * (alternative_likelihood - null_likelihood)),
            rtol=1e-8,
            atol=1e-8,
        )
        normalized = 2 * averages * powers / null_mean
        peak = int(np.argmax(normalized))
        np.testing.assert_allclose(
            trials["highest_outlier"][index], normalized[peak], rtol=1e-12
        )
        assert trials["highest_outlier_frequency"][index] == frequency[peak]
    assert record["rng"]["selection_final_state"] == selector.bit_generator.state
    assert record["rng"]["power_final_state"] == generator.bit_generator.state
    for key in ("lrt", "highest_outlier"):
        _assert_independent_tail(
            record["tail"][key], record["observed"][key], trials[key], trials["success"]
        )


def _refresh_tails(value):
    # Constructor for modified test fixtures only. Assertions use the independent
    # binomial inversion above, never this production helper as their oracle.
    from services.psd_assessment_math import summarize_tail

    value["tail"] = {
        key: summarize_tail(
            value["observed"][key], value["trials"][key], value["trials"]["success"]
        )
        for key in ("lrt", "highest_outlier")
    }


@lru_cache(maxsize=2)
def _failed_math(seed):
    from services.psd_assessment_math import assess_psd

    # A full centroid/width search with the actual minimum iteration
    # allowance leaves some alternative fits unconverged on RXTE.
    parents = _parent_template(search=True)
    return assess_psd(
        parents["null_fit"],
        parents["alternative_fit"],
        parents["null_posterior"],
        simulations=32,
        seed=seed,
        max_iterations=20,
        starts=2,
    )


@pytest.mark.parametrize(("seed", "count"), [(123, 1), (1729, 3)])
def test_failed_refits_keep_original_denominator_and_conservative_tail_bounds(
    seed, count
):
    from services.assessment_products import validate_psd_assessment

    state = _state_with_parents(search=True)
    record = _make_assessment(state, math_result=_failed_math(seed))
    assert len(record["failures"]) == count
    for failure in record["failures"]:
        item = record["fit_diagnostics"][failure["index"]]
        assert item["null"]["success"] and not item["alternative"]["success"]
        assert failure["stage"] == "alternative_fit"
        assert failure["message"] == item["alternative"]["message"]
    assert record["status"] == "incomplete"
    assert validate_psd_assessment(record) is record
    for key in ("lrt", "highest_outlier"):
        summary = record["tail"][key]
        assert summary["estimate"] is None
        assert summary["total_trials"] == 32
        assert summary["failed_trials"] == count
        _assert_independent_tail(
            summary,
            record["observed"][key],
            record["trials"][key],
            record["trials"]["success"],
        )


def test_only_failed_refits_span_the_entire_probability_range():
    from services.psd_assessment_math import summarize_tail

    # Exercise the all-unknown limit on genuine optimizer failures alone.
    result = _failed_math(1729)
    trials = result["trials"]
    failed = ~trials["success"]
    assert np.count_nonzero(failed) > 0
    for key in ("lrt", "highest_outlier"):
        observed = result["observed"][key]
        values, mask = trials[key][failed], trials["success"][failed]
        summary = summarize_tail(observed, values, mask)
        _assert_independent_tail(summary, observed, values, mask)
        assert list(summary["interval"]) == [0, 1]


@pytest.mark.parametrize("format_name", ["ecsv", "json", "fits"])
def test_failed_trial_export_preserves_mask_parameters_and_zero_placeholder_convention(
    grant_session, tmp_path, format_name
):
    grant_session.submit(
        _failed_trial_export_preserves_mask_parameters_and_zero_placeholder_convention,
        tmp_path,
        format_name,
    ).result()


def _failed_trial_export_preserves_mask_parameters_and_zero_placeholder_convention(
    tmp_path, format_name
):

    state = _state_with_parents(search=True)
    record = _make_assessment(state, math_result=_failed_math(1729))
    failed = ~record["trials"]["success"]
    assert failed.sum() == 3
    assert _publish(state, record)
    project = tmp_path / "incomplete.srproj"
    saved = ProjectService(state).save(
        str(project), make_grant(project, "write"), _renderer(record)
    )
    assert saved["success"], saved
    state = StateManager()
    opened = ProjectService(state).reopen(str(project), make_grant(project, "read"))
    assert opened["success"], opened
    _assert_exact_tree(state.get_analysis_result("assessment"), record)
    path = tmp_path / f"failed-refits.{format_name}"
    response = _export(state, path, format_name)
    assert response["success"], response
    table, metadata = _read_independently(path, format_name)
    np.testing.assert_array_equal(table["success"], record["trials"]["success"])
    for key in STATISTIC_COLUMNS:
        np.testing.assert_array_equal(table[key], record["trials"][key])
        assert np.all(np.asarray(table[key])[failed] == 0)
    for key, prefix, names in (
        ("null_parameters", "null_param", NULL_NAMES),
        ("alternative_parameters", "alternative_param", ALTERNATIVE_NAMES),
        ("simulated_parameters", "simulated_param", NULL_NAMES),
    ):
        for column, name in enumerate(names):
            np.testing.assert_array_equal(
                table[f"{prefix}_{name}"], record["trials"][key][:, column]
            )
    assert metadata["psd_assessment"]["status"] == "incomplete"
    assert metadata["psd_assessment"]["failures"] == record["failures"]
    assert metadata["psd_assessment"]["tail"]["lrt"]["estimate"] is None


@pytest.mark.parametrize(
    "change",
    [
        "coherent_lrt",
        "coherent_density_shift",
        "coherent_outliers",
        "generating_parameters",
        "posterior_indices",
        "fit_parameters",
        "success_mask_dtype",
        "tail_count",
        "tail_interval",
        "observed_statistic",
        "coherent_seed_relabel",
        "coherent_lorentzian_erasure",
        "rng_final_state",
        "rng_algorithm",
        "statistic_definition",
        "search_strategy",
        "erased_limitations",
        "erased_warnings",
        "requested_parent_id",
        "requested_output_name",
    ],
)
def test_self_consistent_forged_trial_claims_fail_replayed_equations(
    assessment_state, change
):
    from services.assessment_products import validate_psd_assessment

    record = deepcopy(assessment_state.get_analysis_result("assessment"))
    if change == "coherent_lrt":
        record["trials"]["lrt"] += 10.0
        _refresh_tails(record)
    elif change == "coherent_density_shift":
        record["trials"]["null_log_likelihood"] += 5.0
        record["trials"]["alternative_log_likelihood"] += 5.0
    elif change == "coherent_outliers":
        record["trials"]["highest_outlier"] *= 2.0
        _refresh_tails(record)
    elif change == "generating_parameters":
        record["trials"]["simulated_parameters"][:, 0] *= 1.001
    elif change == "posterior_indices":
        record["trials"]["posterior_draw_index"] = np.roll(
            record["trials"]["posterior_draw_index"], 1
        )
    elif change == "fit_parameters":
        record["trials"]["null_parameters"][:, 0] *= 1.001
    elif change == "success_mask_dtype":
        record["trials"]["success"] = record["trials"]["success"].astype(float)
    elif change == "tail_count":
        record["tail"]["lrt"]["exceedances"] += 1
    elif change == "tail_interval":
        record["tail"]["lrt"]["interval"] = [0.0, 1.0]
    elif change == "observed_statistic":
        record["observed"]["highest_outlier"] *= 1.01
        _refresh_tails(record)
    elif change == "coherent_seed_relabel":
        record["rng"]["seed"] += 1
        record["settings"]["requested"]["seed"] += 1
        record["settings"]["effective"]["seed"] += 1
    elif change == "coherent_lorentzian_erasure":
        assert np.any(record["trials"]["alternative_parameters"][:, 3] > 0)
        # Each fake vector still lies in the nested alternative's parameter
        # domain and produces exactly the rewritten Gamma density. Only an
        # independent fit-quality check can reject the false convergence claim.
        record["trials"]["alternative_parameters"][:, :3] = record["trials"][
            "null_parameters"
        ]
        record["trials"]["alternative_parameters"][:, 3] = 0
        record["trials"]["alternative_log_likelihood"] = record["trials"][
            "null_log_likelihood"
        ].copy()
        record["trials"]["lrt"].fill(0)
        _refresh_tails(record)
    elif change == "rng_algorithm":
        record["rng"]["algorithm"] = "Different unrecorded random generator"
    elif change == "statistic_definition":
        record["protocol"]["statistic_definitions"]["lrt"] = (
            "An uncalibrated chi-square QPO probability"
        )
    elif change == "search_strategy":
        record["protocol"]["search_strategy"] = (
            "Search observed data only, skip replicate refits"
        )
    elif change == "erased_limitations":
        record["limitations"] = ["Unqualified physical detection confidence"]
        record["protocol"]["limitations"] = list(record["limitations"])
    elif change == "erased_warnings":
        record["warnings"] = []
    elif change == "requested_parent_id":
        record["settings"]["requested"]["expected_null_fit_id"] = "unrelated-fit"
    elif change == "requested_output_name":
        record["settings"]["requested"]["output_name"] = "unrelated-result"
    else:
        record["rng"]["power_final_state"]["state"]["state"] += 1
    if change in {"statistic_definition", "search_strategy", "erased_limitations"}:
        # Keep duplicated controls mutually consistent so a simple mismatch
        # between saved copies cannot stand in for the v1 semantic guard.
        record["settings"]["effective"]["protocol"] = deepcopy(record["protocol"])
    with pytest.raises((ValueError, TypeError)):
        validate_psd_assessment(record)


@pytest.mark.parametrize(
    "change",
    [
        "nonzero_placeholder",
        "excluded_failure",
        "missing_failure",
        "complete_label",
        "wrong_stage",
        "unknown_stage",
        "contradictory_success",
        "wrong_diagnostic_message",
        "noninteger_failure_index",
    ],
)
def test_incomplete_trial_claims_cannot_hide_or_relabel_failed_refits(change):
    from services.assessment_products import validate_psd_assessment

    state = _state_with_parents(search=True)
    record = _make_assessment(state, math_result=_failed_math(123))
    (failure,) = record["failures"]
    index = failure["index"]
    if change == "wrong_stage":
        failure["stage"] = "null_fit"
    elif change == "unknown_stage":
        failure["stage"] = "unknown"
    elif change == "contradictory_success":
        record["fit_diagnostics"][index]["alternative"]["success"] = True
    elif change == "wrong_diagnostic_message":
        failure["message"] = record["fit_diagnostics"][index]["null"]["message"]
    elif change == "noninteger_failure_index":
        failure["index"] = float(index)
    elif change == "nonzero_placeholder":
        record["trials"]["lrt"][index] = 1.0
    elif change == "excluded_failure":
        record["tail"]["lrt"]["total_trials"] = 31
        record["tail"]["lrt"]["failed_trials"] = 0
        record["tail"]["lrt"]["estimate"] = record["tail"]["lrt"]["exceedances"] / 31
    elif change == "missing_failure":
        record["failures"] = []
    else:
        record["status"] = "complete"
    with pytest.raises((ValueError, TypeError)):
        validate_psd_assessment(record)


def test_coherent_nonoptimal_refits_cannot_erase_a_positive_calibration_tail():
    """A feasible null point is not proof that the alternative was optimized."""
    from services.assessment_products import validate_psd_assessment
    from services.psd_assessment_math import assess_psd

    state = _state_with_parents()
    null_fit = state.get_analysis_result("null")
    frequency = np.asarray(null_fit["freq"])
    powers = np.asarray(null_fit["power"])
    noise = null_fit["parameters"][0]["value"]
    width = float(2 * (frequency[1] - frequency[0]))
    # Independent first-derivative calculation chooses a weak, positive local
    # template. It makes the observed LRT positive while leaving many genuine
    # simulated alternative improvements in its tail.
    candidates = []
    for centroid in frequency:
        weights = 1 / (1 + 4 * ((frequency - centroid) / width) ** 2)
        improvement_direction = float(np.sum((powers / noise - 1) * weights))
        if improvement_direction > 1e-12:
            candidates.append((improvement_direction, float(centroid)))
    assert candidates
    _, centroid = min(candidates)
    alternative = deepcopy(state.get_analysis_result("alternative"))
    assert state.remove_analysis_result("alternative")
    configured = {
        row["name"]: {key: row[key] for key in ("value", "lower", "upper", "fixed")}
        for row in alternative["parameters"]
    }
    configured["lorentzian_frequency"] = _configured(
        centroid, centroid, centroid, fixed=True
    )
    configured["lorentzian_amplitude"]["value"] = noise / 10
    fitted = ModelingService(state).fit(
        {
            "name": "parent",
            "expected_result_id": null_fit["parent"]["result_id"],
            "output_name": "alternative",
            "model": "power_law_lorentzian_constant",
            "parameters": configured,
            "min_freq": float(frequency[0]),
            "max_freq": float(frequency[-1]),
            "max_iterations": 1000,
            "starts": 1,
            "background": False,
        }
    )
    assert fitted["success"], fitted
    result = assess_psd(
        null_fit,
        state.get_analysis_result("alternative"),
        state.get_analysis_result("posterior"),
        simulations=32,
        seed=1729,
        max_iterations=1000,
        starts=1,
    )
    record = _make_assessment(state, math_result=result)
    assert record["observed"]["lrt"] > 0
    assert 0 < record["tail"]["lrt"]["exceedances"] < 32
    forged = deepcopy(record)
    forged["trials"]["alternative_parameters"][:, :3] = forged["trials"][
        "null_parameters"
    ]
    forged["trials"]["alternative_parameters"][:, 3] = 0
    forged["trials"]["alternative_log_likelihood"] = forged["trials"][
        "null_log_likelihood"
    ].copy()
    forged["trials"]["lrt"].fill(0)
    _refresh_tails(forged)
    assert forged["tail"]["lrt"]["exceedances"] == 0
    with pytest.raises((ValueError, TypeError)):
        validate_psd_assessment(forged)


def test_metadata_budget_is_checked_before_table_allocation(assessment_state):
    from services import assessment_products

    record = deepcopy(assessment_state.get_analysis_result("assessment"))
    curve = reference_events().to_lc(dt=1 / 16384)
    assert curve.counts.sum() == 3415
    record["extra"] = {"counts": curve.counts}
    with Profile() as profile:
        with pytest.raises(ValueError, match="32 MiB export limit"):
            assessment_products.assessment_table(record)
    assert assessment_products.Table.__init__.__code__ not in {
        item.code for item in profile.getstats()
    }


def test_bounded_projection_keeps_full_trial_counts_and_never_replaces_export(
    grant_session, tmp_path
):
    grant_session.submit(
        _bounded_projection_keeps_full_trial_counts_and_never_replaces_export, tmp_path
    ).result()


def _bounded_projection_keeps_full_trial_counts_and_never_replaces_export(tmp_path):

    from services import assessment_products
    from services.psd_assessment_math import assess_psd

    bins, trials = 513, 513
    assessment_state = _state_with_parents(bins=bins, dt=1 / 256)
    result = assess_psd(
        assessment_state.get_analysis_result("null"),
        assessment_state.get_analysis_result("alternative"),
        assessment_state.get_analysis_result("posterior"),
        simulations=trials,
        seed=1729,
        max_iterations=100,
        starts=1,
    )
    original = _make_assessment(assessment_state, math_result=result)
    assert _publish(assessment_state, deepcopy(original))
    view = assessment_products.psd_assessment_projection(original)
    assert len(view["freq"]) == assessment_products.DISPLAY_FREQUENCIES < bins
    assert len(view["trials"]["index"]) == assessment_products.DISPLAY_TRIALS < trials
    assert view["display"]["original_bins"] == bins
    assert view["display"]["original_trials"] == trials
    np.testing.assert_array_equal(
        view["freq"], original["freq"][view["display"]["frequency_indices"]]
    )
    np.testing.assert_array_equal(
        view["trials"]["index"],
        original["trials"]["index"][view["display"]["trial_indices"]],
    )
    for name in ("null_fit", "alternative_fit"):
        np.testing.assert_array_equal(
            view["observed"][name]["model_power"],
            original["observed"][name]["model_power"][
                view["display"]["frequency_indices"]
            ],
        )
    assert view["tail"] == original["tail"]
    assert view["tail"]["lrt"]["total_trials"] == trials
    assert set(view["rng"]) == {"seed", "bit_generator", "algorithm"}
    assert "input_snapshot" not in view
    destination = tmp_path / "full-after-preview.json"
    response = _export(assessment_state, destination, "json")
    assert response["success"], response
    table, metadata = _read_independently(destination, "json")
    assert len(table) == trials
    assert len(metadata["psd_assessment"]["freq"]) == bins
    np.testing.assert_array_equal(
        table["posterior_draw_index"], original["trials"]["posterior_draw_index"]
    )
    _assert_exact_tree(assessment_state.get_analysis_result("assessment"), original)


def test_same_id_changed_source_powers_cannot_be_saved_with_assessment(
    grant_session, tmp_path
):
    grant_session.submit(
        _same_id_changed_source_powers_cannot_be_saved_with_assessment, tmp_path
    ).result()


def _same_id_changed_source_powers_cannot_be_saved_with_assessment(tmp_path):
    assessment_state = _new_assessment_state()
    record = assessment_state.get_analysis_result("assessment")
    source = assessment_state.get_spectrum_data("parent")
    source_id = source.result_identity["result_id"]
    source.power[0] *= 1.001
    assert source.result_identity["result_id"] == source_id
    path = tmp_path / "changed-source.srproj"
    result = ProjectService(assessment_state).save(
        str(path), make_grant(path, "write"), _renderer(record)
    )
    assert not result["success"], result
    assert not path.exists()


def test_checksum_valid_same_id_source_power_mutation_rejects_reopen_atomically(
    grant_session, tmp_path
):
    grant_session.submit(
        _checksum_valid_same_id_source_power_mutation_rejects_reopen_atomically,
        tmp_path,
    ).result()


def _checksum_valid_same_id_source_power_mutation_rejects_reopen_atomically(tmp_path):
    assessment_state = _new_assessment_state()
    from services.project_archive import ArrayReader

    original = tmp_path / "original-source.srproj"
    saved = ProjectService(assessment_state).save(
        str(original),
        make_grant(original, "write"),
        _renderer(assessment_state.get_analysis_result("assessment")),
    )
    assert saved["success"], saved
    corrupt = tmp_path / "changed-source.srproj"
    positive_control = tmp_path / "unchanged-inline-state.srproj"
    with zipfile.ZipFile(original) as source:
        payload = verify(source)
        decoded = decode(payload["state"], arrays=ArrayReader(source, payload))
        control_payload = deepcopy(payload)
        control_payload["state"] = encode(decoded)
        spectrum = decoded["spectrum_data"]["parent"]
        identity = deepcopy(spectrum.result_identity)
        spectrum.power[0] *= 1.001
        assert spectrum.result_identity == identity
        # Inline numerical arrays are a supported declarative project encoding.
        # Existing array entries and their hashes remain intact; this change
        # therefore passes archive integrity and exercises scientific binding.
        payload["state"] = encode(decoded)
        for destination, manifest in (
            (positive_control, control_payload),
            (corrupt, payload),
        ):
            with zipfile.ZipFile(destination, "w") as output:
                for name in source.namelist():
                    data = (
                        json.dumps(manifest, allow_nan=False).encode()
                        if name == "manifest.json"
                        else source.read(name)
                    )
                    output.writestr(name, data)
    for destination in (positive_control, corrupt):
        with zipfile.ZipFile(destination) as archive:
            verify(archive)
    control_target = StateManager()
    reopened_control = ProjectService(control_target).reopen(
        str(positive_control), make_grant(positive_control, "read")
    )
    assert reopened_control["success"], reopened_control
    assert control_target.get_analysis_result("assessment") is not None
    target = StateManager()
    target.add_analysis_result("existing", {"time": reference_events().time.copy()})
    before = target.workspace_status()
    response = ProjectService(target).reopen(str(corrupt), make_grant(corrupt, "read"))
    assert not response["success"], response
    assert "source" in (response.get("message", "") + response.get("error", "")).lower()
    assert target.workspace_status() == before
    assert target.list_analysis_result_names() == ["existing"]


def test_same_id_coherent_posterior_replacement_rejects_captured_assessment():
    from services.posterior_products import validate_psd_posterior

    state = _state_with_parents()
    captured = _make_assessment(state, name="late")
    original = deepcopy(state.get_analysis_result("posterior"))
    request = deepcopy(original["settings"]["requested"])
    request.update(
        output_name="replacement_posterior",
        seed=124,
        sample_steps=4000,
        background=False,
    )
    sampled = PosteriorService(state).sample(request)
    assert sampled["success"], sampled
    replacement = deepcopy(state.get_analysis_result("replacement_posterior"))
    assert replacement["diagnostics"]["status"] == "adequate"
    for key in ("name", "result_id", "backend_session_id", "created_at"):
        replacement[key] = original[key]
    replacement["settings"]["requested"]["output_name"] = original["name"]
    assert validate_psd_posterior(replacement) is replacement
    assert replacement["rng"]["sampler_seed"] != original["rng"]["sampler_seed"]
    # A mutable object under an unchanged ID is not the scientific input that
    # was captured. Normal public registration already forbids overwriting it;
    # this adversarial mutation specifically tests the publication fence.
    stored = state.get_analysis_result("posterior")
    stored.clear()
    stored.update(replacement)
    before = state.workspace_status()
    with pytest.raises(ValueError):
        _publish(state, captured)
    assert state.workspace_status() == before
    assert not state.has_analysis_result("late")
