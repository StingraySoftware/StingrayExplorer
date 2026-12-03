"""Significance and limits: confidence limits, upper limits and significant powers.

Every expected number here comes from Stingray 2.3.2 or from an independent
scipy calculation, so the same tests hold on every supported release.
"""

import json

import numpy as np
import pytest
import stingray
from packaging.version import Version
from scipy import optimize
from scipy import stats as scipy_stats
from stingray import EventList, Lightcurve
from stingray import stats as stingray_stats

from services.scientific_compatibility import (
    amplitude_from_signal_power,
    central_power_confidence_limits,
    verified_power_upper_limit,
)
from services.spectrum_service import SpectrumService
from services.statistics_service import StatisticsService

from tests.test_spectrum_identity_routes import client_for, scientific_app

RELEASE = Version(stingray.__version__)
FREQUENCY = 7.25
AMPLITUDE = 0.1


def _pulsed_events(
    seed=11, rate=400.0, length=256.0, frequency=FREQUENCY, amplitude=AMPLITUDE
):
    """Poisson events whose rate is rate * (1 + amplitude * sin(2 pi f t))."""
    rng = np.random.default_rng(seed)
    peak = rate * (1 + amplitude)
    candidates = np.sort(rng.uniform(0.0, length, rng.poisson(peak * length)))
    keep = rng.uniform(0.0, peak, candidates.size) < rate * (
        1 + amplitude * np.sin(2 * np.pi * frequency * candidates)
    )
    return EventList(time=candidates[keep], gti=[[0.0, length]])


def _signal_power_limit(summed_power, n, c):
    """The Vaughan et al. (1994) upper limit on a summed signal power, solved directly."""
    if summed_power < scipy_stats.chi2(2 * n).ppf(1 - c):
        return 0.0
    upper = 2 * scipy_stats.ncx2(2 * n, summed_power).ppf(c)
    return optimize.brentq(
        lambda signal: scipy_stats.ncx2(2 * n, signal).ppf(1 - c) - summed_power,
        0.0,
        upper,
        xtol=1e-10,
    )


def _amplitude_limit(average_power, m, counts_per_segment, c, nyq_ratio):
    """Stingray 2.3's modulation upper limit, computed without Stingray."""
    signal = _signal_power_limit(average_power * m, m, c) / m
    amplitude = np.sqrt(2 * signal / counts_per_segment) / np.sqrt(0.773)
    angle = np.pi / 2 * nyq_ratio
    return amplitude / (np.sin(angle) / angle)


def _assert_limit(limit, warning, expected):
    """The verified limit, or on 2.2.10 (whose solver often misses) a refusal."""
    if limit is None:
        assert RELEASE == Version("2.2.10"), warning
        assert "did not converge" in warning
        return
    assert warning is None
    assert limit == pytest.approx(expected, rel=1e-3)


def _success(result):
    assert result["success"], result
    json.dumps(result, allow_nan=False)
    return result["data"]


# Release conventions ---------------------------------------------------------


@pytest.mark.parametrize(
    "n, averaged, expected",
    [
        (1, False, [127, 176]),
        (8, False, [141, 190]),
        (1, True, [127, 176]),
        (8, True, [143, 160]),
    ],
)
def test_confidence_limits_are_central_intervals_on_every_release(
    n, averaged, expected
):
    # Stingray 2.3.2's own documented examples; releases before 2.3 returned
    # the one-sided [1 - c, c] quantiles and had no averaged option.
    lower, upper = central_power_confidence_limits(150, n=n, c=0.68, averaged=averaged)
    assert [lower, upper] == pytest.approx(expected, abs=1)
    if RELEASE >= Version("2.3.0"):
        native = stingray_stats.power_confidence_limits(
            150, n=n, c=0.68, summed_flag=not averaged
        )
        assert [lower, upper] == pytest.approx(list(native), rel=1e-12)


@pytest.mark.parametrize(
    "power, n, c", [(40, 1, 0.99), (10, 1, 0.95), (30, 8, 0.95), (200, 64, 0.9)]
)
def test_power_upper_limit_solves_the_vaughan_equation(power, n, c):
    limit, warning = verified_power_upper_limit(power, n=n, c=c, averaged=False)
    _assert_limit(limit, warning, _signal_power_limit(power, n, c))


def test_power_upper_limit_matches_stingrays_example():
    limit, _ = verified_power_upper_limit(40, n=1, c=0.99, averaged=False)
    assert limit == pytest.approx(75, abs=2)


def test_averaged_upper_limit_is_the_summed_limit_per_spectrum():
    averaged, warning = verified_power_upper_limit(30 / 8, n=8, c=0.95, averaged=True)
    _assert_limit(averaged, warning, _signal_power_limit(30, 8, 0.95) / 8)


def test_power_upper_limit_below_the_noise_is_zero():
    # chi2(16).ppf(0.05) is 7.96: a summed power of 3 is low even for noise.
    limit, warning = verified_power_upper_limit(3, n=8, c=0.95, averaged=False)
    assert limit == 0.0
    assert "below" in warning


def test_power_upper_limit_refuses_an_unconverged_release_solver():
    # Stingray 2.2.10 bounds its solver to [initial / 2, 2 * initial], which
    # misses the true limit of 7.31 for this power and returns 22.0.
    limit, warning = verified_power_upper_limit(12, n=8, c=0.95, averaged=False)
    if RELEASE == Version("2.2.10"):
        assert limit is None
        assert "2.2.10" in warning
    _assert_limit(limit, warning, _signal_power_limit(12, 8, 0.95))


@pytest.mark.parametrize(
    "fft_corr, nyq_ratio", [(False, 0.0), (True, 0.0), (True, 0.4)]
)
def test_amplitude_from_signal_power_matches_stingray(fft_corr, nyq_ratio):
    limit, _ = verified_power_upper_limit(40, n=1, c=0.99, averaged=False)
    amplitude = amplitude_from_signal_power(
        limit, 30000, fft_corr=fft_corr, nyq_ratio=nyq_ratio
    )
    if RELEASE >= Version("2.3.0"):
        expected = stingray_stats.amplitude_upper_limit(
            40, 30000, 1, 0.99, fft_corr=fft_corr, nyq_ratio=nyq_ratio
        )
        assert amplitude == pytest.approx(expected, rel=1e-9)
    assert stingray_stats.pf_from_a(
        amplitude_from_signal_power(limit, 30000)
    ) == pytest.approx(0.13, abs=0.01)


# Statistical Functions -------------------------------------------------------


@pytest.fixture()
def statistics(state_manager):
    return StatisticsService(state_manager)


def test_confidence_limits_service(statistics):
    data = _success(
        statistics.power_confidence_limits(
            power=150, n=8, confidence=0.68, averaged=True
        )
    )
    assert [data["lower"], data["upper"]] == pytest.approx([143, 160], abs=1)
    assert data["interval"] == "central"
    assert data["averaged"] is True
    assert data["provenance"]["parameters"]["confidence"] == 0.68
    assert (
        "stingray.stats.power_confidence_limits"
        in data["provenance"]["public_api_calls"]
    )


def test_upper_limits_service_without_counts(statistics):
    data = _success(statistics.power_upper_limits(power=40, n=1, confidence=0.99))
    assert data["power_upper_limit"] == pytest.approx(75, abs=2)
    assert data["amplitude_upper_limit"] is None
    assert data["pulsed_fraction_upper_limit"] is None


def test_upper_limits_service_with_counts(statistics):
    data = _success(
        statistics.power_upper_limits(
            power=40, n=1, confidence=0.99, counts=30000, fft_corr=True, nyq_ratio=0.4
        )
    )
    expected = amplitude_from_signal_power(
        data["power_upper_limit"], 30000, fft_corr=True, nyq_ratio=0.4
    )
    assert data["amplitude_upper_limit"] == pytest.approx(expected)
    assert data["pulsed_fraction_upper_limit"] == pytest.approx(
        stingray_stats.pf_from_a(expected)
    )
    assert data["fft_corr"] is True
    assert data["nyq_ratio"] == 0.4


def test_upper_limits_service_reports_a_limit_below_the_noise(statistics):
    data = _success(
        statistics.power_upper_limits(power=3, n=8, confidence=0.95, counts=1000)
    )
    assert data["power_upper_limit"] == 0.0
    assert data["amplitude_upper_limit"] == 0.0
    assert any("below" in warning for warning in data["warnings"])


@pytest.mark.parametrize(
    "arguments, message",
    [
        ({"power": -1.0}, "power"),
        ({"power": 10.0, "confidence": 1.0}, "confidence"),
        ({"power": 10.0, "n": 0}, "n"),
        ({"power": 10.0, "counts": 0}, "counts"),
        ({"power": 10.0, "counts": 100, "nyq_ratio": 1.5}, "nyq_ratio"),
    ],
)
def test_upper_limits_service_validates(statistics, arguments, message):
    result = statistics.power_upper_limits(**arguments)
    assert not result["success"]
    assert message in result["message"]


@pytest.mark.parametrize(
    "quantity, value",
    [("amplitude", 0.1), ("pulsed_fraction", 2 * 0.1 / 1.1), ("signal_power", 150.0)],
)
def test_modulation_conversion_round_trips(statistics, quantity, value):
    data = _success(
        statistics.modulation_conversion(quantity=quantity, value=value, counts=30000)
    )
    assert data["amplitude"] == pytest.approx(0.1, rel=1e-9)
    assert data["pulsed_fraction"] == pytest.approx(stingray_stats.pf_from_a(0.1))
    assert data["signal_power"] == pytest.approx(stingray_stats.ssig_from_a(0.1, 30000))


def test_modulation_conversion_without_counts_has_no_signal_power(statistics):
    data = _success(statistics.modulation_conversion(quantity="amplitude", value=0.5))
    assert data["pulsed_fraction"] == pytest.approx(stingray_stats.pf_from_a(0.5))
    assert data["signal_power"] is None


@pytest.mark.parametrize(
    "arguments, message",
    [
        ({"quantity": "amplitude", "value": 1.5}, "at most 1"),
        ({"quantity": "pulsed_fraction", "value": -0.1}, "at least 0"),
        ({"quantity": "signal_power", "value": 10.0}, "counts"),
        ({"quantity": "flux", "value": 0.1}, "quantity"),
    ],
)
def test_modulation_conversion_validates(statistics, arguments, message):
    result = statistics.modulation_conversion(**arguments)
    assert not result["success"]
    assert message in result["message"]


# Stored power spectra --------------------------------------------------------


@pytest.fixture()
def pulsed(state_manager):
    state_manager.add_event_data("pulsed", _pulsed_events())
    service = SpectrumService(state_manager)
    single = service.create_power_spectrum("pulsed", dt=1 / 64, output_name="pulsed_ps")
    averaged = service.create_averaged_power_spectrum(
        "pulsed", dt=1 / 64, segment_size=16.0, norm="frac", output_name="pulsed_aps"
    )
    assert single["success"] and averaged["success"], (single, averaged)
    return service


def test_significant_powers_find_the_pulsation(pulsed, state_manager):
    data = _success(
        pulsed.significant_powers("pulsed_ps", threshold=0.01, trial_correction=True)
    )
    spectrum = state_manager.get_spectrum_data("pulsed_ps")
    p_values, indices = spectrum.classical_significances(
        threshold=0.01, trial_correction=True
    )
    assert data["n_significant"] == len(indices)
    best = data["rows"][0]
    assert best["frequency"] == pytest.approx(FREQUENCY, abs=float(spectrum.df))
    assert best["index"] == int(indices[np.argmin(p_values)])
    assert best["sigma"] > 5
    assert data["n_trials"] == spectrum.power.size
    assert data["p_value_scope"] == "post-trial"
    # Every reported p-value is Stingray's.
    by_index = dict(zip(indices.astype(int), p_values))
    for row in data["rows"]:
        assert row["p_value"] == pytest.approx(
            by_index[row["index"]], rel=1e-9, abs=1e-300
        )
    assert data["detection_level"] == pytest.approx(
        stingray_stats.pds_detection_level(epsilon=0.01, ntrial=spectrum.power.size)
    )


def test_significant_powers_on_white_noise_find_nothing(pulsed, state_manager):
    state_manager.add_event_data(
        "noise",
        EventList(
            np.sort(np.random.default_rng(5).uniform(0, 256, 100000)), gti=[[0, 256]]
        ),
    )
    assert pulsed.create_power_spectrum("noise", dt=1 / 64, output_name="noise_ps")[
        "success"
    ]
    data = _success(
        pulsed.significant_powers("noise_ps", threshold=0.01, trial_correction=True)
    )
    assert data["n_significant"] == 0
    assert data["rows"] == []


def test_significant_powers_without_trial_correction_are_single_trial(pulsed):
    corrected = _success(pulsed.significant_powers("pulsed_ps", threshold=0.5))
    single = _success(
        pulsed.significant_powers("pulsed_ps", threshold=0.5, trial_correction=False)
    )
    assert single["p_value_scope"] == "single-trial"
    assert single["n_trials"] == 1
    assert single["n_significant"] > corrected["n_significant"]


def test_significant_powers_convert_other_normalisations_to_leahy(
    pulsed, state_manager
):
    data = _success(pulsed.significant_powers("pulsed_aps", threshold=0.01))
    assert data["norm"] == "frac"
    assert data["converted_to_leahy"] is True
    spectrum = state_manager.get_spectrum_data("pulsed_aps")
    leahy = spectrum.to_norm("leahy")
    best = data["rows"][0]
    assert best["power"] == pytest.approx(spectrum.power[best["index"]])
    assert best["leahy_power"] == pytest.approx(leahy.power[best["index"]])
    assert data["m"] == 16
    # The detection level is also given in the spectrum's own normalisation.
    assert data["detection_level_in_norm"] == pytest.approx(
        data["detection_level"]
        * spectrum.power[best["index"]]
        / leahy.power[best["index"]]
    )


def test_significant_powers_list_is_capped_but_counted(pulsed):
    data = _success(
        pulsed.significant_powers(
            "pulsed_ps", threshold=1.0, trial_correction=False, max_rows=5
        )
    )
    assert len(data["rows"]) == 5
    assert data["n_significant"] > 5
    p_values = [row["p_value"] for row in data["rows"]]
    assert p_values == sorted(p_values)


def test_significant_powers_keep_log_probability_after_underflow(state_manager):
    state_manager.add_event_data("strong", _pulsed_events(amplitude=0.6, rate=2000.0))
    service = SpectrumService(state_manager)
    assert service.create_power_spectrum("strong", dt=1 / 64, output_name="strong_ps")[
        "success"
    ]
    best = _success(service.significant_powers("strong_ps", threshold=0.01))["rows"][0]
    assert best["p_value"] == 0.0
    assert best["log_p_value"] < -745
    assert best["sigma"] > 38


def test_significant_powers_validate_the_spectrum(pulsed, state_manager):
    assert not pulsed.significant_powers("pulsed_ps", threshold=0.0)["success"]
    assert not pulsed.significant_powers("pulsed_ps", threshold=1.5)["success"]
    sub = pulsed.subtract_white_noise("pulsed_ps", output_name="pulsed_nsub")
    assert sub["success"], sub
    refused = pulsed.significant_powers("pulsed_nsub", threshold=0.01)
    assert not refused["success"]
    assert "subtracted" in refused["message"]


def _gaussian_spectrum(service, state_manager):
    time = np.arange(0, 64, 0.0625) + 0.03125
    counts = np.random.default_rng(3).poisson(20.0, time.size).astype(float)
    lightcurve = Lightcurve(
        time,
        counts,
        err=np.full(time.size, 4.0),
        dt=0.0625,
        err_dist="gauss",
        skip_checks=True,
    )
    state_manager.add_lightcurve_data("lc", lightcurve)
    assert service.create_power_spectrum(lightcurve_name="lc", output_name="ps_lc")[
        "success"
    ]
    return "ps_lc"


def test_significance_and_limits_need_poisson_counts(pulsed, state_manager):
    name = _gaussian_spectrum(pulsed, state_manager)
    for result in (
        pulsed.significant_powers(name, threshold=0.01),
        pulsed.modulation_upper_limit(name),
    ):
        assert not result["success"]
        assert "Poisson" in result["message"]


def test_modulation_upper_limit_of_a_single_spectrum(pulsed, state_manager):
    data = _success(
        pulsed.modulation_upper_limit("pulsed_ps", min_freq=1.0, max_freq=4.0)
    )
    spectrum = state_manager.get_spectrum_data("pulsed_ps")
    mask = (spectrum.freq >= 1.0) & (spectrum.freq <= 4.0)
    peak = np.argmax(np.where(mask, spectrum.power, -np.inf))
    assert data["peak_frequency"] == pytest.approx(spectrum.freq[peak])
    assert data["peak_leahy_power"] == pytest.approx(spectrum.power[peak])
    nyq_ratio = spectrum.freq[peak] / spectrum.freq.max()
    assert data["nyq_ratio"] == pytest.approx(nyq_ratio)
    expected = _amplitude_limit(
        spectrum.power[peak], 1, spectrum.nphots, 0.95, nyq_ratio
    )
    assert data["amplitude_upper_limit"] == pytest.approx(expected, rel=1e-3)
    assert data["pulsed_fraction_upper_limit"] == pytest.approx(
        stingray_stats.pf_from_a(data["amplitude_upper_limit"])
    )
    if RELEASE >= Version("2.3.0"):
        native = spectrum.modulation_upper_limit(fmin=1.0, fmax=4.0, c=0.95)
        assert data["amplitude_upper_limit"] == pytest.approx(native, rel=1e-9)


def test_modulation_upper_limit_of_an_averaged_spectrum(pulsed, state_manager):
    # Releases before 2.2.10 multiplied an averaged power by m but divided by
    # the per-segment counts, inflating the limit by sqrt(m).
    data = _success(
        pulsed.modulation_upper_limit(
            "pulsed_aps", min_freq=6.0, max_freq=9.0, confidence=0.9
        )
    )
    spectrum = state_manager.get_spectrum_data("pulsed_aps").to_norm("leahy")
    peak = int(np.argmin(np.abs(spectrum.freq - data["peak_frequency"])))
    expected = _amplitude_limit(
        spectrum.power[peak], 16, spectrum.nphots, 0.9, data["nyq_ratio"]
    )
    assert data["m"] == 16
    assert data["n_photons_per_segment"] == pytest.approx(spectrum.nphots)
    assert data["amplitude_upper_limit"] == pytest.approx(expected, rel=1e-3)
    # The injected signal sits inside its own upper limit.
    assert AMPLITUDE < data["amplitude_upper_limit"]


@pytest.mark.parametrize("source_name", ["pulsed_ps", "pulsed_aps"])
@pytest.mark.parametrize(
    "factor, logarithmic", [(4, False), (16, False), (64, False), (0.1, True)]
)
def test_modulation_limits_refuse_frequency_averaging_of_an_injected_signal(
    pulsed, state_manager, source_name, factor, logarithmic
):
    """Frequency averaging must not turn a 10% signal into an apparent <10% limit."""
    original = state_manager.get_spectrum_data(source_name)
    original_power = original.power.copy()
    original_identity = json.dumps(original.result_identity, sort_keys=True)
    supported = _success(
        pulsed.modulation_upper_limit(source_name, min_freq=6, max_freq=9)
    )
    # Independent injection truth, not parity with an upstream upper-limit call.
    assert supported["amplitude_upper_limit"] > AMPLITUDE
    rebinned = pulsed.rebin_spectrum(
        source_name, factor, log=logarithmic, output_name="frequency_averaged"
    )
    assert rebinned["success"], rebinned
    derived = state_manager.get_spectrum_data("frequency_averaged")
    derived_power = derived.power.copy()
    derived_identity = json.dumps(derived.result_identity, sort_keys=True)
    result = pulsed.modulation_upper_limit("frequency_averaged", min_freq=6, max_freq=9)
    assert not result["success"], result
    assert "frequency-rebinned" in result["message"]
    assert "original" in result["message"]
    np.testing.assert_array_equal(original.power, original_power)
    np.testing.assert_array_equal(derived.power, derived_power)
    assert json.dumps(original.result_identity, sort_keys=True) == original_identity
    assert json.dumps(derived.result_identity, sort_keys=True) == derived_identity


def test_modulation_limit_refusal_survives_renormalisation(pulsed):
    assert pulsed.rebin_spectrum("pulsed_ps", 4, output_name="coarse")["success"]
    assert pulsed.renormalize_spectrum("coarse", "frac", output_name="coarse_frac")[
        "success"
    ]
    refused = pulsed.modulation_upper_limit("coarse_frac", min_freq=6, max_freq=9)
    assert not refused["success"]
    assert "frequency-rebinned" in refused["message"]
    # Changing normalisation without changing frequency bins remains supported,
    # including an averaged spectrum with m > 1.
    assert pulsed.renormalize_spectrum("pulsed_aps", "leahy", output_name="aps_leahy")[
        "success"
    ]
    original = _success(
        pulsed.modulation_upper_limit("pulsed_aps", min_freq=6, max_freq=9)
    )
    converted = _success(
        pulsed.modulation_upper_limit("aps_leahy", min_freq=6, max_freq=9)
    )
    assert converted["amplitude_upper_limit"] == pytest.approx(
        original["amplitude_upper_limit"]
    )


def test_modulation_limit_refuses_legacy_linear_rebin_without_recorded_operation(
    pulsed, state_manager
):
    assert pulsed.rebin_spectrum("pulsed_ps", 4, output_name="legacy")["success"]
    spectrum = state_manager.get_spectrum_data("legacy")
    # Older records may lack derivation ancestry. Linear rebinning is still
    # identifiable from df versus the original Fourier spacing 1/(n*dt).
    spectrum.result_identity["provenance"] = {}
    spectrum.result_identity["operation"] = "unrecorded_spectrum"
    result = pulsed.modulation_upper_limit("legacy", min_freq=6, max_freq=9)
    assert not result["success"]
    assert "frequency-rebinned" in result["message"]


def test_modulation_limit_refuses_legacy_log_rebin_with_missing_k(
    pulsed, state_manager
):
    assert pulsed.rebin_spectrum("pulsed_ps", 0.1, log=True, output_name="legacy")[
        "success"
    ]
    spectrum = state_manager.get_spectrum_data("legacy")
    # Compatibility migration supplies k=1 when an old archive omitted it;
    # the saved provenance must still prevent treating these bins as original.
    spectrum.k = 1
    result = pulsed.modulation_upper_limit("legacy", min_freq=6, max_freq=9)
    assert not result["success"]
    assert "frequency-rebinned" in result["message"]


def test_modulation_limit_guard_survives_project_round_trip(
    pulsed, state_manager, tmp_path, monkeypatch
):
    from services.project_service import ProjectService
    from services.state_manager import StateManager
    from tests.test_io_utility_service import TEST_SECRET, make_grant

    monkeypatch.setenv("STINGRAY_FILE_GRANT_SECRET", TEST_SECRET)
    assert pulsed.rebin_spectrum("pulsed_ps", 0.1, log=True, output_name="coarse")[
        "success"
    ]
    path = tmp_path / "frequency-bins.srproj"
    saved = ProjectService(state_manager).save(str(path), make_grant(path, "write"), {})
    assert saved["success"], saved
    restored = StateManager()
    opened = ProjectService(restored).reopen(str(path), make_grant(path, "read"))
    assert opened["success"], opened
    restored_service = SpectrumService(restored)
    for name in ("pulsed_ps", "pulsed_aps", "coarse"):
        before = state_manager.get_spectrum_data(name)
        after = restored.get_spectrum_data(name)
        np.testing.assert_array_equal(after.power, before.power)
        assert after.result_identity == before.result_identity
    assert restored_service.modulation_upper_limit(
        "pulsed_aps", min_freq=6, max_freq=9
    )["success"]
    refused = restored_service.modulation_upper_limit("coarse", min_freq=6, max_freq=9)
    assert not refused["success"]
    assert "frequency-rebinned" in refused["message"]


def test_modulation_upper_limit_validates_the_band(pulsed):
    for arguments in (
        {"min_freq": 5.0, "max_freq": 4.0},
        {"min_freq": 40.0, "max_freq": 50.0},
    ):
        result = pulsed.modulation_upper_limit("pulsed_ps", **arguments)
        assert not result["success"]
    assert not pulsed.modulation_upper_limit("pulsed_ps", confidence=1.0)["success"]


def test_modulation_upper_limit_refuses_noise_subtracted_spectra(pulsed):
    assert pulsed.subtract_white_noise("pulsed_ps", output_name="pulsed_nsub")[
        "success"
    ]
    result = pulsed.modulation_upper_limit("pulsed_nsub")
    assert not result["success"]
    assert "subtracted" in result["message"]


# Routes -----------------------------------------------------------------------


@pytest.mark.asyncio
async def test_significance_and_limit_routes_round_trip():
    app = scientific_app()
    app.state.state_manager.add_event_data("pulsed", _pulsed_events())
    async with client_for(app) as client:
        created = await client.post(
            "/api/spectrum/power-spectrum",
            json={"event_list_name": "pulsed", "dt": 1 / 64, "output_name": "ps"},
        )
        result_id = created.json()["data"]["result_id"]
        significant = await client.post(
            "/api/spectrum/significant-powers",
            json={
                "name": "ps",
                "threshold": 0.01,
                "trial_correction": True,
                "expected_result_id": result_id,
            },
        )
        body = significant.json()
        assert body["success"], body
        assert body["data"]["rows"][0]["frequency"] == pytest.approx(
            FREQUENCY, abs=0.01
        )
        limit = await client.post(
            "/api/spectrum/modulation-upper-limit",
            json={
                "name": "ps",
                "min_freq": 1.0,
                "max_freq": 4.0,
                "confidence": 0.95,
                "expected_result_id": result_id,
            },
        )
        assert limit.json()["data"]["amplitude_upper_limit"] > 0
        confidence = await client.post(
            "/api/utilities/statistics/limits/confidence",
            json={"power": 150.0, "n": 8, "confidence": 0.68, "averaged": True},
        )
        assert confidence.json()["data"]["upper"] == pytest.approx(160, abs=1)
        upper = await client.post(
            "/api/utilities/statistics/limits/upper",
            json={"power": 40.0, "n": 1, "confidence": 0.99, "counts": 30000},
        )
        assert upper.json()["data"]["pulsed_fraction_upper_limit"] == pytest.approx(
            0.13, abs=0.01
        )
        converted = await client.post(
            "/api/utilities/statistics/limits/convert",
            json={"quantity": "amplitude", "value": 0.1, "counts": 30000},
        )
        assert converted.json()["data"]["signal_power"] == pytest.approx(150.0)


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "path, body",
    [
        ("/api/spectrum/significant-powers", {"name": "ps", "threshold": 0.0}),
        (
            "/api/spectrum/significant-powers",
            {"name": "ps", "threshold": 0.01, "max_rows": 0},
        ),
        ("/api/spectrum/modulation-upper-limit", {"name": "ps", "confidence": 1.0}),
        ("/api/spectrum/modulation-upper-limit", {"name": "ps", "min_freq": -1.0}),
        ("/api/utilities/statistics/limits/confidence", {"power": -1.0}),
        ("/api/utilities/statistics/limits/upper", {"power": 1.0, "nyq_ratio": 2.0}),
        ("/api/utilities/statistics/limits/upper", {"power": 1.0, "counts": 0}),
        (
            "/api/utilities/statistics/limits/convert",
            {"quantity": "flux", "value": 0.1},
        ),
    ],
)
async def test_significance_and_limit_routes_validate_requests(path, body):
    async with client_for(scientific_app()) as client:
        response = await client.post(path, json=body)
    assert response.status_code == 422, response.text
