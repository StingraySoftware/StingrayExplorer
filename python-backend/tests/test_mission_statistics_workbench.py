"""Scalar statistical workbench requests derived from measured RXTE and NICER data.

The significance distributions below are conditional white-noise references.
The real NICER accretion observation is red noise and the deliberately
phase-selected NuSTAR stress rows cannot establish detection significance.
"""

import json
from pathlib import Path

import numpy as np
import pytest
from scipy import stats
from scipy.special import gammaln, logsumexp, ndtri_exp
from stingray import Powerspectrum
from stingray import stats as stingray_stats
from stingray.pulse.pulsar import ef_profile_stat, pulse_phase, z_n_events

from services.state_manager import StateManager
from services.statistics_service import StatisticsService
from tests.check_nicer_psd import load_reference
from tests.mission_rxte import observed_window, SHA256

ROOT = Path(__file__).parents[2]
CAPTURE = ROOT / "src/test/missionStatisticsWorkbench.json"


def inputs():
    rxte = observed_window()
    count = len(rxte.time)
    dt = 0.25
    edges = np.arange(257) * dt
    counts = np.diff(np.searchsorted(rxte.time, edges))
    powers = 2 * abs(np.fft.rfft(counts)[1:-1]) ** 2 / count
    direct = Powerspectrum(rxte, dt=dt, norm="leahy")
    np.testing.assert_allclose(direct.power, powers, rtol=2e-13, atol=1e-12)
    peak = int(np.argmax(powers))
    observed_power = float(powers[peak])
    nyq = float(np.fft.rfftfreq(len(counts), dt)[peak + 1] * 2 * dt)
    p = float(np.exp(-observed_power / 2))
    # The previously independently qualified, deliberately phase-selected
    # NuSTAR stress product supplies the finite extreme logarithmic tail.
    nu = json.loads((ROOT / "src/test/nustarPulsarUnderflow.json").read_bytes())[
        "search"
    ]
    z = nu["candidates"][0]["statistic"] / 2
    extreme = -z + np.log1p(z)
    nicer = load_reference()
    averaged = float(np.mean(nicer["power"][:2]))
    m = nicer["calculation"]["m"]
    trial_count = len(powers)
    phases = pulse_phase(np.asarray(rxte.time, dtype=float), 1.0)
    harmonic = z_n_events(phases, 2)
    independent = (
        2 / count * sum(abs(np.exp(2j * np.pi * h * phases).sum()) ** 2 for h in (1, 2))
    )
    assert harmonic == pytest.approx(independent, rel=2e-13)
    z4 = []
    for lo, hi in ((0, 16), (32, 48)):
        part = phases[(rxte.time >= lo) & (rxte.time < hi)]
        direct_z = z_n_events(part, 4)
        expected = (
            2
            / len(part)
            * sum(abs(np.exp(2j * np.pi * h * part).sum()) ** 2 for h in range(1, 5))
        )
        assert direct_z == pytest.approx(expected, rel=2e-13)
        z4.append(direct_z)
    fold = []
    for bins in (16, 32):
        profile = np.histogram(phases, np.arange(bins + 1) / bins)[0]
        expected = np.sum((profile - profile.mean()) ** 2 / profile.mean())
        assert ef_profile_stat(profile) == pytest.approx(expected, rel=2e-13)
        fold.append(float(expected))
    # Real RXTE 0.125 s count series inside the first 32 s; select the
    # minimum dispersion from the explicitly declared 19-frequency grid.
    curve_edges = np.arange(257) * 0.125
    curve = np.diff(np.searchsorted(rxte.time, curve_edges))
    centers = (curve_edges[:-1] + curve_edges[1:]) / 2
    theta = []
    for f in np.linspace(0.91, 1.09, 19):
        phase_index = (pulse_phase(centers, f) * 8).astype(int)
        groups = [curve[phase_index == i] for i in range(8)]
        theta.append(
            sum((len(g) - 1) * np.var(g, ddof=1) for g in groups)
            / (len(curve) - 8)
            / np.var(curve, ddof=1)
        )
    pdm = float(min(theta))
    amplitude = float(2 * abs(np.exp(2j * np.pi * phases).sum()) / count)
    pf = 2 * amplitude / (1 + amplitude)
    provenance = dict(
        rxte_sha256=SHA256,
        rxte_photons=count,
        rxte_dt=dt,
        rxte_window=[0, 64],
        rxte_frequency_hz=float(nyq / (2 * dt)),
        rxte_peak_power=observed_power,
        nicer=nicer["source"],
        nicer_selection=nicer["selection"],
        nu_stress_source=nu["input_snapshot"]["metadata"],
        scope="Ideal independent-trial references; red noise and phase-selection stress are not astrophysical detections.",
    )
    common_pds = dict(n_trials=len(nicer["power"]) // 2, n_summed_spectra=m, n_rebin=2)
    common_z = dict(n_trials=7, n_summed_spectra=2, harmonics=4)
    common_fold = dict(n_trials=6, n_phase_bins=32)
    common_pdm = dict(n_trials=19, n_samples=len(curve), n_phase_bins=8)
    return provenance, {
        "gaussian_two": (
            "gaussian",
            "gaussian_significance",
            dict(probability=p, sidedness="two-sided"),
        ),
        "gaussian_log": (
            "gaussian",
            "gaussian_significance",
            dict(log_probability=float(extreme), sidedness="one-sided"),
        ),
        "trials_forward": (
            "trials",
            "convert_trials",
            dict(direction="single-to-multi", probability=p, n_trials=trial_count),
        ),
        "trials_boundary": (
            "trials",
            "convert_trials",
            dict(direction="single-to-multi", probability=0, n_trials=trial_count),
        ),
        "pds_default": (
            "pds/evaluate",
            "evaluate_pds",
            dict(power=observed_power, n_trials=1, n_rebin=1, n_summed_spectra=1),
        ),
        "pds_detect_default": (
            "pds/detection",
            "detect_pds",
            dict(
                false_alarm_probability=0.02, n_trials=1, n_rebin=1, n_summed_spectra=1
            ),
        ),
        "pds_eval": (
            "pds/evaluate",
            "evaluate_pds",
            dict(power=averaged, **common_pds),
        ),
        "pds_detect": (
            "pds/detection",
            "detect_pds",
            dict(false_alarm_probability=0.02, **common_pds),
        ),
        "z_default": (
            "z2/evaluate",
            "evaluate_z2",
            dict(z2=float(harmonic), harmonics=2, n_trials=1, n_summed_spectra=1),
        ),
        "z_detect_default": (
            "z2/detection",
            "detect_z2",
            dict(
                false_alarm_probability=0.02,
                harmonics=2,
                n_trials=1,
                n_summed_spectra=1,
            ),
        ),
        "z_eval": (
            "z2/evaluate",
            "evaluate_z2",
            dict(z2=float(np.mean(z4)), **common_z),
        ),
        "z_detect": (
            "z2/detection",
            "detect_z2",
            dict(false_alarm_probability=0.02, **common_z),
        ),
        "fold_default": (
            "fold/evaluate",
            "evaluate_fold",
            dict(statistic=fold[0], n_phase_bins=16, n_trials=1),
        ),
        "fold_detect_default": (
            "fold/detection",
            "detect_fold",
            dict(false_alarm_probability=0.03, n_phase_bins=16, n_trials=1),
        ),
        "fold_eval": (
            "fold/evaluate",
            "evaluate_fold",
            dict(statistic=fold[1], **common_fold),
        ),
        "fold_detect": (
            "fold/detection",
            "detect_fold",
            dict(false_alarm_probability=0.03, **common_fold),
        ),
        "pdm_eval": ("pdm/evaluate", "evaluate_pdm", dict(statistic=pdm, **common_pdm)),
        "pdm_detect": (
            "pdm/detection",
            "detect_pdm",
            dict(false_alarm_probability=0.02, **common_pdm),
        ),
        "pdm_default": (
            "pdm/evaluate",
            "evaluate_pdm",
            dict(statistic=pdm, n_trials=1, n_samples=len(curve), n_phase_bins=8),
        ),
        "pdm_detect_default": (
            "pdm/detection",
            "detect_pdm",
            dict(
                false_alarm_probability=0.02,
                n_trials=1,
                n_samples=len(curve),
                n_phase_bins=8,
            ),
        ),
        "confidence": (
            "limits/confidence",
            "power_confidence_limits",
            dict(power=float(np.mean(z4)), n=2, confidence=0.68, averaged=True),
        ),
        "upper": (
            "limits/upper",
            "power_upper_limits",
            dict(
                power=observed_power,
                n=1,
                confidence=0.99,
                averaged=False,
                counts=count,
                fft_corr=True,
                nyq_ratio=nyq,
            ),
        ),
        "upper_no_counts": (
            "limits/upper",
            "power_upper_limits",
            dict(
                power=observed_power,
                n=1,
                confidence=0.95,
                averaged=False,
                fft_corr=False,
                nyq_ratio=0,
            ),
        ),
        "conversion": (
            "limits/convert",
            "modulation_conversion",
            dict(quantity="pulsed_fraction", value=pf, counts=count),
        ),
    }


def actual_capture():
    source, cases = inputs()
    service = StatisticsService(StateManager())
    results = {}
    for key, (route, method, request) in cases.items():
        result = getattr(service, method)(**request)
        assert result["success"], (key, result)
        results[key] = dict(route=route, request=request, data=result["data"])
    forward = results["trials_forward"]["data"]["output_probability"]
    reverse = dict(
        direction="multi-to-single",
        probability=forward,
        n_trials=cases["trials_forward"][2]["n_trials"],
    )
    value = service.convert_trials(**reverse)
    assert value["success"]
    results["trials_reverse"] = dict(
        route="trials", request=reverse, data=value["data"]
    )
    return dict(source=source, cases=results)


def test_actual_workbench_statistics():
    capture = actual_capture()
    cases = capture["cases"]
    for key in ("gaussian_two", "gaussian_log"):
        d = cases[key]["data"]
        logp = d["effective_one_sided_log_probability"]
        expected = stingray_stats.equivalent_gaussian_Nsigma_from_logp(logp)
        assert d["sigma"] == pytest.approx(expected, rel=2e-5)
        assert d["sigma"] == pytest.approx(-ndtri_exp(logp), rel=2e-5)
    assert cases["gaussian_log"]["data"]["effective_one_sided_probability"] == 0
    assert cases["trials_reverse"]["data"]["output_probability"] == pytest.approx(
        cases["trials_forward"]["request"]["probability"], rel=2e-13
    )
    for key in (
        "pds_default",
        "pds_eval",
        "z_default",
        "z_eval",
        "fold_default",
        "fold_eval",
        "pdm_eval",
    ):
        case = cases[key]
        req, data = case["request"], case["data"]
        n = req["n_trials"]
        if data["family"] == "pds":
            m = req["n_summed_spectra"] * req["n_rebin"]
            x = req["power"] * m / 2
            logp = -x + logsumexp(np.arange(m) * np.log(x) - gammaln(np.arange(m) + 1))
        elif data["family"] == "z2_n":
            m = req["harmonics"] * req["n_summed_spectra"]
            x = req["z2"] * req["n_summed_spectra"] / 2
            logp = -x + logsumexp(np.arange(m) * np.log(x) - gammaln(np.arange(m) + 1))
        elif data["family"] == "epoch_folding":
            logp = stats.chi2.logsf(req["statistic"], req["n_phase_bins"] - 1)
        else:
            logp = stats.beta.logcdf(
                req["statistic"],
                (req["n_samples"] - req["n_phase_bins"]) / 2,
                (req["n_phase_bins"] - 1) / 2,
            )
        overall = (
            logp + np.log(n)
            if logp < -700
            else np.log(-np.expm1(n * np.log1p(-np.exp(logp))))
        )
        assert data["log_probability"] == pytest.approx(
            overall, rel=2e-12, abs=2e-12
        ), key
        assert data["probability"] == pytest.approx(
            np.exp(overall), rel=2e-12, abs=2e-15
        )
    for key in ("pds_detect", "z_detect", "fold_detect", "pdm_detect"):
        req = cases[key]["request"]
        data = cases[key]["data"]
        q = -np.expm1(np.log1p(-req["false_alarm_probability"]) / req["n_trials"])
        if key == "pds_detect":
            m = req["n_summed_spectra"] * req["n_rebin"]
            expected = stats.chi2.isf(q, 2 * m) / m
        elif key == "z_detect":
            m = req["n_summed_spectra"]
            expected = stats.chi2.isf(q, 2 * m * req["harmonics"]) / m
        elif key == "fold_detect":
            expected = stats.chi2.isf(q, req["n_phase_bins"] - 1)
        else:
            expected = stats.beta.ppf(
                q,
                (req["n_samples"] - req["n_phase_bins"]) / 2,
                (req["n_phase_bins"] - 1) / 2,
            )
        assert data["detection_level"] == pytest.approx(expected, rel=2e-12)
    req = cases["confidence"]["request"]
    d = cases["confidence"]["data"]
    n = req["n"]
    q = (1 - req["confidence"]) / 2
    np.testing.assert_allclose(
        [d["lower"], d["upper"]],
        stats.ncx2.ppf([q, 1 - q], 2 * n, n * req["power"]) / n,
        rtol=2e-12,
    )
    for key in ("upper", "upper_no_counts"):
        req = cases[key]["request"]
        d = cases[key]["data"]
        if d["power_upper_limit"] is not None:
            assert stats.ncx2.cdf(
                req["power"], 2, d["power_upper_limit"]
            ) == pytest.approx(1 - req["confidence"], rel=1e-3)
            if key == "upper":
                amplitude = np.sqrt(
                    2 * d["power_upper_limit"] / req["counts"] / 0.773
                ) / np.sinc(req["nyq_ratio"] / 2)
                assert d["amplitude_upper_limit"] == pytest.approx(amplitude, rel=2e-12)
                assert d["pulsed_fraction_upper_limit"] == pytest.approx(
                    2 * amplitude / (1 + amplitude), rel=2e-12
                )
        if key == "upper_no_counts":
            assert (
                d["amplitude_upper_limit"] is d["pulsed_fraction_upper_limit"] is None
            )
    req = cases["conversion"]["request"]
    d = cases["conversion"]["data"]
    a = req["value"] / (2 - req["value"])
    assert d["amplitude"] == pytest.approx(a, rel=2e-13)
    assert d["signal_power"] == pytest.approx(req["counts"] * a * a / 2, rel=2e-13)
    recorded = json.loads(CAPTURE.read_bytes())
    for key in cases:
        for field, value in cases[key]["request"].items():
            prior = recorded["cases"][key]["request"][field]
            assert prior == (
                pytest.approx(value, rel=2e-12, abs=2e-15)
                if isinstance(value, float)
                else value
            )
