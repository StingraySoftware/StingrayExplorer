"""Verify native Fourier coordinates and float64 PSD model evaluation on M82."""

import argparse
import os
from copy import deepcopy
from pathlib import Path

from astropy.table import Table
import numpy as np
from scipy.stats import gamma
from stingray import AveragedPowerspectrum

from services.fit_products import FOURIER_GRID_ROUNDING_WARNING, validate_psd_fit
from services.io_utility_service import IOUtilityService
from services.modeling_service import ModelingService, compute_psd_fit
from services.posterior_products import validate_psd_posterior
from services.posterior_service import PosteriorService
from services.project_service import ProjectService
from services.spectrum_service import SpectrumService
from services.state_manager import StateManager
from tests.mission_rxte import load_observation, reference_events


def original_spectrum(state, *, dt=1 / 16, segment=5):
    load_observation(state, "m82")
    result = SpectrumService(state).create_averaged_power_spectrum(
        "m82", dt, segment, norm="leahy", output_name="spectrum",
    )
    assert result["success"], result
    source = state.get_spectrum_data("spectrum")
    events = reference_events()
    # Match the app's recorded tick-aligned dt and integer segment. Older
    # Stingray releases do not automatically snap a requested dt to TIMEDEL.
    direct = AveragedPowerspectrum.from_events(
        events, dt=float(source.dt), segment_size=float(source.n * source.dt),
        norm="leahy", silent=True,
    )
    n = int(direct.n)
    dt = np.asarray(direct.dt)
    counts = np.diff(np.searchsorted(events.time, events.gti[0, 0] + np.arange(direct.m * n + 1) * dt))
    stop = (n + 1) // 2
    fft = np.fft.rfft(counts.reshape(direct.m, n), axis=1)[:, 1:stop]
    power = 2 * np.sum(abs(fft)**2, axis=0) / counts.sum()
    frequency = np.arange(1, stop, dtype=np.asarray(direct.freq).dtype) * (1 / (n * dt))
    np.testing.assert_array_equal(source.freq, direct.freq)
    np.testing.assert_array_equal(source.freq, frequency)
    for observed in (direct, source):
        np.testing.assert_allclose(observed.power, power, rtol=2e-13, atol=1e-12)
        np.testing.assert_allclose(observed.power_err, power / np.sqrt(direct.m), rtol=2e-13, atol=1e-12)
    return source, direct


def fit_request(state, name, fit_name, *, grouped=False):
    source = state.get_spectrum_data(name)
    expected = np.asarray(source.freq, dtype=np.float64)
    request = dict(
        name=name, expected_result_id=source.result_identity["result_id"],
        output_name=fit_name, model="constant", background=False,
        parameters={"noise": dict(value=2, lower=.01, upper=20, fixed=False)},
        min_freq=float(expected[0]), max_freq=float(expected[-1]),
    )
    if grouped:
        request["grouped_parent_id"] = state.get_spectrum_data("spectrum").result_identity["result_id"]
    return request


def check_fit(state, name, fit_name, *, grouped=False):
    source = state.get_spectrum_data(name)
    native = np.copy(source.freq)
    expected = np.asarray(native, dtype=np.float64)
    request = fit_request(state, name, fit_name, grouped=grouped)
    result = ModelingService(state).fit(request)
    assert result["success"], result
    record = state.get_analysis_result(fit_name)
    np.testing.assert_array_equal(record["freq"], expected)
    np.testing.assert_array_equal(record["power"], source.power)
    np.testing.assert_array_equal(source.freq, native)
    assert source.freq.dtype == native.dtype
    encoded = not np.array_equal(native, expected)
    if encoded:
        marker = {
            "grid": "grouped_linear_fourier_centers" if grouped else "original_uniform_fourier",
            "source_precision_bits": np.finfo(native.dtype).nmant + 1,
            "model_frequency_dtype": "float64",
        }
        assert record["frequency_grid_encoding"] == marker
        assert record["settings"]["effective"]["frequency_grid_encoding"] == marker
        assert record["provenance"]["parameters"]["frequency_grid_encoding"] == marker
        assert FOURIER_GRID_ROUNDING_WARNING in record["warnings"]
        assert record["freq"].dtype == np.dtype(np.float64)
        corrupt = deepcopy(record)
        corrupt["frequency_grid_encoding"]["source_precision_bits"] = 53
        try:
            validate_psd_fit(corrupt)
        except ValueError as error:
            assert "Fourier grid" in str(error)
        else:
            raise AssertionError("An invalid conversion record was accepted")
    else:
        assert "frequency_grid_encoding" not in record
        assert FOURIER_GRID_ROUNDING_WARNING not in record["warnings"]
    shape = np.broadcast_to(np.asarray(source.m, dtype=float), source.power.shape)
    noise = np.average(source.power, weights=shape)
    expected_variance = noise**2 / shape.sum()
    np.testing.assert_allclose(record["model_power"], noise, rtol=2e-13)
    np.testing.assert_allclose(record["uncertainty"]["covariance"], [[expected_variance]], rtol=2e-12)
    expected_likelihood = gamma.logpdf(source.power, shape, scale=noise / shape).sum()
    np.testing.assert_allclose(record["statistics"]["log_likelihood"], expected_likelihood, rtol=2e-13, atol=2e-8)
    assert validate_psd_fit(record) is record
    print(f"{fit_name}: {len(native)} Fourier centers; native {native.dtype}, model {record['freq'].dtype}, noise {noise:.12g}, m {record['m']}")
    return record


def check_posterior(state, fit, name):
    response = PosteriorService(state).sample(dict(
        fit_name=fit["name"], expected_fit_id=fit["result_id"], output_name=name,
        priors={"noise": dict(kind="log_uniform", lower=.1, upper=10)},
        walkers=4, warmup_steps=20, sample_steps=40, seed=1932, predictive_draws=32, background=False,
    ))
    assert response["success"], response
    posterior = state.get_analysis_result(name)
    assert validate_psd_posterior(posterior) is posterior
    np.testing.assert_array_equal(posterior["freq"], fit["freq"])
    shape = fit["m"] * np.asarray(fit.get("grouping", {}).get("bin_counts", 1))
    values = posterior["chain"][..., 0]
    likelihood = gamma.logpdf(fit["power"], shape, scale=values[..., None] / shape).sum(axis=-1)
    prior = -np.log(values) - np.log(np.log(100))
    np.testing.assert_allclose(posterior["log_likelihood"], likelihood, rtol=2e-13, atol=2e-11)
    np.testing.assert_allclose(posterior["log_prior"], prior, rtol=2e-13, atol=2e-11)
    if "frequency_grid_encoding" in fit:
        assert posterior["provenance"]["parent_provenance"]["parameters"]["frequency_grid_encoding"] == fit["frequency_grid_encoding"]
        assert FOURIER_GRID_ROUNDING_WARNING in posterior["warnings"]
    return posterior


def check_guard(state, name, fit_name, *, grouped=False):
    source = state.get_spectrum_data(name)
    service = ModelingService(state)
    old = source.freq.copy()
    expected = np.asarray(old, dtype=np.float64)
    payload = service._prepare(fit_request(state, name, fit_name, grouped=grouped))
    computed = compute_psd_fit(payload)
    assert computed["success"], computed
    if not np.array_equal(old, expected):
        # Alter a genuinely extended measured grid by one native ULP while
        # leaving its nearest float64 center unchanged. The exact native
        # grid verification must detect this even at the locked publication.
        for index in range(len(old)):
            changed = np.nextafter(old[index], np.asarray(np.inf, dtype=old.dtype))
            if float(changed) == expected[index]:
                source.freq[index] = changed
                break
        else:
            raise AssertionError("No extended coordinate could be perturbed")
        np.testing.assert_array_equal(source.freq.astype(np.float64), expected)
    else:
        source.freq[1] += np.asarray(source.df).ravel()[0] / 4
    try:
        service._publish(payload, computed)
    except ValueError:
        pass
    else:
        raise AssertionError("A fit was published after its source Fourier grid changed")
    assert state.get_analysis_result(fit_name) is None
    if not np.array_equal(old, expected):
        entry = next(row for row in service.list_spectra()["data"] if row["name"] == name)
        assert not entry["eligible"] and not entry.get("grouped_parent_id")
    source.freq[:] = old
    np.testing.assert_array_equal(source.freq, old)


def check_core(*, wide=False):
    state = StateManager()
    if wide:
        original_spectrum(state, dt=1 / 512, segment=80)
        return state, {"fit": check_fit(state, "spectrum", "fit")}, {}
    parent, direct = original_spectrum(state)
    fits = {"fit": check_fit(state, "spectrum", "fit")}
    posteriors = {"posterior": check_posterior(state, fits["fit"], "posterior")}
    check_guard(state, "spectrum", "stale-fit")
    if np.finfo(np.longdouble).nmant > np.finfo(np.float64).nmant:
        measured = parent.power.copy()
        parent.power = measured.astype(np.longdouble)
        parent.power[0] = np.nextafter(parent.power[0], np.longdouble(np.inf))
        np.testing.assert_array_equal(parent.power.astype(np.float64), measured)
        entry = next(row for row in ModelingService(state).list_spectra()["data"] if row["name"] == "spectrum")
        assert not entry["eligible"] and "PSD powers cannot be represented exactly" in entry["reason"]
        parent.power = measured
    spectra = SpectrumService(state)
    for name, factor, log in (("linear", 2, False), ("log", .2, True)):
        result = spectra.rebin_spectrum("spectrum", factor, log, name)
        assert result["success"], result
        grouped = state.get_spectrum_data(name)
        reference = direct.rebin_log(factor) if log else direct.rebin(f=factor)
        for key in ("freq", "power", "m"):
            np.testing.assert_array_equal(getattr(grouped, key), getattr(reference, key))
        sizes = np.broadcast_to(grouped.m / parent.m, grouped.freq.shape).astype(int)
        starts = np.cumsum(sizes) - sizes
        independent = np.array([parent.power[start:start + size].mean() for start, size in zip(starts, sizes)])
        np.testing.assert_allclose(grouped.power, independent, rtol=2e-13, atol=1e-12)
        # Propagate the measured source uncertainties independently. The 2.2
        # linear-rebin standard errors use a different upstream expression;
        # the application has an independently verified quadrature repair.
        independent_error = np.array([
            np.sqrt(np.sum(parent.power_err[start:start + size] ** 2)) / size
            for start, size in zip(starts, sizes)
        ])
        np.testing.assert_allclose(grouped.power_err, independent_error, rtol=2e-13, atol=1e-12)
        if grouped.result_identity["parameters"].get("linear_error_propagation") != "weighted_quadrature":
            np.testing.assert_allclose(reference.power_err, independent_error, rtol=2e-13, atol=1e-12)
        fit_name = f"fit-{name}"
        fits[fit_name] = check_fit(state, name, fit_name, grouped=True)
        posterior_name = f"posterior-{name}"
        posteriors[posterior_name] = check_posterior(state, fits[fit_name], posterior_name)
        check_guard(state, name, f"stale-{name}", grouped=True)
    return state, fits, posteriors


def check_posix_mode(path):
    # Windows st_mode cannot express a DACL. The real Windows publication
    # tests separately verify the native private descriptor and file handles.
    if os.name == "posix":
        assert path.stat().st_mode & 0o777 == 0o600


def check_roundtrip(directory):
    from services.utility_helpers import issue_file_grant

    def grant(path, access):
        return issue_file_grant(str(path), access=access).grant

    state, fits, posteriors = check_core()
    project = directory / "native-frequency-grid.srproj"
    saved = ProjectService(state).save(str(project), grant(project, "write"), {})
    assert saved["success"], saved
    restored = StateManager()
    reopened = ProjectService(restored).reopen(str(project), grant(project, "read"))
    assert reopened["success"], reopened
    for name in ("spectrum", "linear", "log"):
        before, after = state.get_spectrum_data(name), restored.get_spectrum_data(name)
        assert before.freq.dtype == after.freq.dtype
        np.testing.assert_array_equal(before.freq, after.freq)
        np.testing.assert_array_equal(before.power, after.power)
    catalog = PosteriorService(restored).list_fits()["data"]
    assert all(row["eligible"] for row in catalog)
    for name, before in fits.items():
        after = restored.get_analysis_result(name)
        assert before.get("frequency_grid_encoding") == after.get("frequency_grid_encoding")
        np.testing.assert_array_equal(before["freq"], after["freq"])
        path = directory / (name + ".ecsv")
        exported = IOUtilityService(restored).export_object(
            "analysis_result", name, "ecsv", str(path), grant(path, "write"), expected_result_id=after["result_id"],
        )
        assert exported["success"], exported
        table = Table.read(path, format="ascii.ecsv")
        np.testing.assert_array_equal(table["freq"], after["freq"])
        np.testing.assert_array_equal(table["power"], after["power"])
        assert table.meta["psd_fit"].get("frequency_grid_encoding") == after.get("frequency_grid_encoding")
        assert table.meta["result_identity"]["result_id"] == before["result_id"]
        check_posix_mode(path)
    for name, before in posteriors.items():
        after = restored.get_analysis_result(name)
        validate_psd_posterior(after)
        for key in ("chain", "log_likelihood", "log_prior", "log_posterior", "freq", "power"):
            np.testing.assert_array_equal(before[key], after[key])
    check_posix_mode(project)
    print("Verified native source grid, canonical evaluations, fit/chain provenance, real project reopen and three ECSV fit exports.")


def check_simulation_input():
    from services.psd_simulation import PsdSimulationRequest, capture

    state = StateManager()
    source, _ = original_spectrum(state)
    fit = check_fit(state, "spectrum", "fit")
    for mode in ("measured", "fit"):
        parameters = dict(
            name="spectrum", expected_result_id=source.result_identity["result_id"],
            mode=mode, seed=1932, rms=.2,
        )
        if mode == "fit":
            parameters.update(fit_name=fit["name"], expected_fit_id=fit["result_id"])
        captured = capture(state, PsdSimulationRequest(**parameters))
        np.testing.assert_array_equal(captured["frequency"], fit["freq"])
        np.testing.assert_array_equal(captured["observed_power"], source.power)
        expected = source.power if mode == "measured" else fit["model_power"]
        np.testing.assert_allclose(captured["shape"][:-1], expected / np.max(expected), rtol=2e-13)
        assert captured["shape"][-1] == 0
        assert captured["lineage"].get("frequency_grid_encoding") == fit.get("frequency_grid_encoding")


def check_odd_grid():
    state = StateManager()
    source, _ = original_spectrum(state, dt=.06, segment=3.8)
    assert source.n == 63
    check_fit(state, "spectrum", "fit")


def check_comparison():
    from services.fit_comparison import CompareRequest, CompareService

    state = StateManager()
    source, _ = original_spectrum(state)
    common = fit_request(state, "spectrum", "continuum")
    continuum = dict(
        noise=dict(value=2, lower=.1, upper=10, fixed=False),
        continuum_amplitude=dict(value=0, lower=0, upper=0, fixed=True),
        continuum_index=dict(value=1, lower=1, upper=1, fixed=True),
    )
    service = ModelingService(state)
    null = service.fit(dict(common, model="power_law_constant", parameters=continuum))
    assert null["success"], null
    alternative = service.fit(dict(
        common, output_name="local-excess", model="power_law_lorentzian_constant",
        parameters={**continuum,
            "lorentzian_amplitude": dict(value=.5, lower=0, upper=20, fixed=False),
            "lorentzian_frequency": dict(value=2, lower=2, upper=2, fixed=True),
            "lorentzian_fwhm": dict(value=.6, lower=.6, upper=.6, fixed=True),
        },
    ))
    assert alternative["success"], alternative
    a, b = [state.get_analysis_result(name) for name in ("continuum", "local-excess")]
    comparison = CompareService(state).run(CompareRequest(
        fit_names=[a["name"], b["name"]], expected_fit_ids=[a["result_id"], b["result_id"]],
    ))
    assert comparison["success"], comparison
    densities = [gamma.logpdf(fit["power"], fit["m"], scale=fit["model_power"] / fit["m"]).sum() for fit in (a, b)]
    np.testing.assert_allclose(comparison["data"]["delta_log_likelihood"], [0, densities[1] - densities[0]], rtol=2e-12, atol=1e-10)
    print(f"Descriptive comparison: normalized Gamma log-likelihood gain {densities[1] - densities[0]:.12g}")
    return state, source, a, b


def check_assessment():
    from services.assessment_products import validate_assessment_source_input, validate_psd_assessment
    from services.assessment_service import AssessmentService

    state, source, a, b = check_comparison()
    posterior = PosteriorService(state).sample(dict(
        fit_name="continuum", expected_fit_id=a["result_id"], output_name="continuum-posterior",
        priors={"noise": dict(kind="log_uniform", lower=.1, upper=10)},
        walkers=8, warmup_steps=1000, sample_steps=12000, seed=43, predictive_draws=32, background=False,
    ))
    assert posterior["success"], posterior
    chain = state.get_analysis_result("continuum-posterior")
    assert chain["diagnostics"]["status"] == "adequate", chain["diagnostics"]
    assessed = AssessmentService(state).assess(dict(
        null_fit_name=a["name"], expected_null_fit_id=a["result_id"],
        alternative_fit_name=b["name"], expected_alternative_fit_id=b["result_id"],
        posterior_name=chain["name"], expected_posterior_id=chain["result_id"],
        output_name="candidate-assessment", simulations=32, seed=1932,
        max_iterations=500, starts=3, background=False,
    ))
    assert assessed["success"], assessed
    record = state.get_analysis_result("candidate-assessment")
    validate_psd_assessment(record)
    validate_assessment_source_input(record, source)
    observed = record["observed"]
    means = [observed[name]["model_power"] for name in ("null_fit", "alternative_fit")]
    log_likelihoods = [gamma.logpdf(record["power"], record["m"], scale=mean / record["m"]).sum() for mean in means]
    np.testing.assert_allclose(observed["lrt"], max(0, 2 * (log_likelihoods[1] - log_likelihoods[0])), rtol=2e-12, atol=1e-10)
    assert len(record["trials"]["success"]) == 32
    if "frequency_grid_encoding" in a:
        assert record["input_snapshot"]["null_fit"]["frequency_grid_encoding"] == a["frequency_grid_encoding"]
        original = source.freq.copy()
        source.freq[1] = np.nextafter(source.freq[1], np.asarray(np.inf, dtype=source.freq.dtype))
        try:
            validate_assessment_source_input(record, source)
        except ValueError:
            pass
        else:
            raise AssertionError("The assessment accepted changed native Fourier coordinates")
        source.freq[:] = original
    print(f"Conditional local template assessment: {record['status']}, {sum(record['trials']['success'])}/32 successful refits, LRT {observed['lrt']:.12g}")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("directory", type=Path)
    args = parser.parse_args()
    # Fresh test-only signing capability in this disposable process, using
    # the same production file-grant API employed by the native desktop.
    import os
    import secrets
    from services.utility_helpers import FILE_GRANT_SECRET_ENV

    os.environ[FILE_GRANT_SECRET_ENV] = secrets.token_hex(32)
    args.directory.mkdir()
    check_roundtrip(args.directory)
    check_core(wide=True)
    check_odd_grid()
    check_simulation_input()
    check_assessment()
