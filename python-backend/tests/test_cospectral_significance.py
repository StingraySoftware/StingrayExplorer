"""Independent distribution, guard and cancellation checks."""

import hashlib
import json
from pathlib import Path

import mpmath
import numpy as np
import pytest
from pydantic import ValidationError
from scipy.integrate import quad
from scipy.stats import gamma, laplace

from services.cospectral_significance import (
    CospectralRequest,
    CospectralService,
    log_survival,
)
from models.event_selection import EventSelection
from services.cross_products import check_channels
from services.curve_pairs import CurvePairRequest, CurvePairService
from services.lightcurve_service import LightcurveService
from services.spectrum_service import SpectrumService
from tests.mission_rxte import reference_events
from services.state_manager import StateManager
from tests.test_cross_products import source
from tests.test_curve_pairs import app as app
from tests.test_process_jobs import _client, _wait


def numeric_tail(value, m):
    distribution = gamma(m)
    return quad(
        lambda y: distribution.pdf(y) * distribution.sf(y + m * value),
        0,
        m + 20 * np.sqrt(m) + 32,
        points=[m],
        epsabs=1e-16,
        epsrel=1e-11,
    )[0]


def measured_bands():
    events = reference_events()
    edges = events.gti[0, 0] + np.arange(99 * 128 + 1) / 128
    return [
        np.diff(np.searchsorted(events.time[mask], edges))
        for mask in (events.pi < 32, events.pi >= 32)
    ]


@pytest.mark.parametrize("m", [1, 2, 7, 51, 128])
def test_probability_matches_gamma_integral(m):
    # Half-second intervals with photons in both PI bands. Evaluate
    # actual cospectral ordinates plus the exact symmetry point.
    a, b = [c.reshape(-1, 64) for c in measured_bands()]
    keep = a.any(axis=1) & b.any(axis=1)
    x, y = [c[keep][:m] for c in (a, b)]
    assert len(x) == m
    first, second = [np.fft.rfft(c, axis=1)[:, 1:-1] for c in (x, y)]
    counts = np.sqrt(x.sum(axis=1).mean() * y.sum(axis=1).mean())
    powers = 2 * np.mean(first.conj() * second, axis=0).real / counts
    assert min(powers) < 0 < max(powers)
    values = np.r_[np.sort(powers)[[0, 6, 12, 18, 24, -1]], 0]
    np.testing.assert_allclose(
        np.exp(log_survival(values, m)),
        [numeric_tail(x, m) for x in values],
        rtol=2e-12,
    )
    if m == 1:
        np.testing.assert_allclose(log_survival(values, m), laplace.logsf(values))


@pytest.mark.parametrize("m", [1, 4])
def test_measured_cospectral_tail_retains_log_probability_with_underflow_checks(m):
    # The original NICER tutorial's 256 s selection, independently binned
    # into disjoint PI bands on a 1 s grid. These are numerical probes of
    # the Poisson formula; this variable source does not establish that null.
    capture = json.loads(
        (Path(__file__).parent / "fixtures/nicer_1200120106_cospectral_counts.json").read_text()
    )
    assert capture["schema"] == "stingray-explorer.measured-cospectral-counts.v1"
    assert capture["source"]["obs_id"] == "1200120106"
    assert capture["pi_bands_half_open"] == [[100, 300], [300, 1000]]
    assert capture["dt"] == 1
    counts = np.asarray(capture["counts"], dtype=np.int64)
    assert counts.shape == (2, 256)
    np.testing.assert_array_equal(counts.sum(axis=1), capture["count_totals"])
    assert counts.sum() == capture["selection"]["n_photons"]
    digests = [hashlib.sha256(row.astype("<i8").tobytes()).hexdigest() for row in counts]
    assert digests == capture["counts_sha256_little_endian_int64"]
    a, b = counts.reshape(2, m, -1)
    x, y = [np.fft.rfft(channel, axis=1)[:, 1:-1] for channel in (a, b)]
    powers = 2 * np.mean(x.conj() * y, axis=0).real / np.sqrt(
        a.sum(axis=1).mean() * b.sum(axis=1).mean()
    )
    indices = np.unique([np.argmin(powers), np.argmax(powers), len(powers) // 2])
    selected = powers[indices]

    # Independent arbitrary-precision Gamma integration. Factor exp(level)
    # out of the survival integral to condition the calculation for tiny tails.
    expected = []
    with mpmath.workdps(55):
        gamma = mpmath.gamma(m)
        for power in selected:
            level = m * mpmath.mpf(abs(float(power)))
            scaled = mpmath.quad(
                lambda y: mpmath.gammainc(m, level + y, mpmath.inf)
                * mpmath.exp(level - y) * y ** (m - 1) / gamma**2,
                [0, mpmath.inf],
            )
            log_positive = mpmath.log(scaled) - level
            log_probability = (
                mpmath.log1p(-mpmath.exp(log_positive)) if power < 0 else log_positive
            )
            expected.append(float(log_probability))
    with np.errstate(under="raise"):
        policy = np.geterr()
        actual = log_survival(selected, m)
        assert np.geterr() == policy
    np.testing.assert_allclose(actual, expected, rtol=3e-13, atol=2e-12)
    assert np.isfinite(actual).all() and actual.min() < -1000


def test_survival_extremes_and_limits():
    # Analytic tail threshold beyond linear probability underflow.
    np.testing.assert_allclose(log_survival([1000], 1), [-1000 - np.log(2)])
    assert log_survival([1000], 128)[0] < -100_000
    a, b = measured_bands()
    powers = 2 * (np.fft.rfft(a).conj() * np.fft.rfft(b)).real[1:-1] / np.sqrt(a.sum() * b.sum())
    with pytest.raises(ValueError, match="20 million"):
        log_survival(powers, 8192)
    state = StateManager()
    args, _ = source(state)
    with pytest.raises(ValidationError):
        CospectralRequest(
            **args, independent_noise=False
        )


@pytest.mark.parametrize("averaged", [True, False])
def test_uses_real_leahy_cospectrum_on_all_bins(averaged):
    state = StateManager()
    args, powers = source(state, averaged, norm="frac")
    service = CospectralService(state)
    request = CospectralRequest(
        **args, alpha=0.05, independent_noise=True, output_name="significance"
    )
    result = service.run(request)
    assert result["success"], result
    data = result["data"]
    expected = powers["leahy"].real
    np.testing.assert_allclose(data["cospectrum"], expected)
    p = (
        np.array([numeric_tail(x, 7) for x in expected])
        if averaged
        else laplace.sf(expected)
    )
    np.testing.assert_allclose(data["log10_p_local"], np.log10(p), atol=1e-12)
    np.testing.assert_allclose(
        data["log10_p_bonferroni"], np.log10(np.minimum(1, len(p) * p)), atol=1e-12
    )
    np.testing.assert_array_equal(data["significant"], len(p) * p <= 0.05)
    assert data["n_trials"] == len(expected)
    assert not service.run(request)["success"]


def test_rxte_event_frequency_axis_serializes_without_changing_parent():
    from tests.mission_rxte import observed_window

    state = StateManager()
    transforms = []
    counts = []
    for name, band in (("soft", (0, 64)), ("hard", (64, 256))):
        events = observed_window(pi=band)
        state.add_event_data(name, events)
        samples = np.histogram(events.time, np.arange(513) / 8)[0].reshape(8, 64)
        counts.append(len(events.time))
        transforms.append(np.fft.rfft(samples, axis=1)[:, 1:-1])
    pair = SpectrumService(state).create_averaged_cross_spectrum(
        "soft", "hard", 0.125, 8.0, output_name="pair"
    )
    assert pair["success"], pair
    spectrum = state.get_spectrum_data("pair")
    original = spectrum.freq.copy()
    result = CospectralService(state).run(CospectralRequest(
        name="pair", expected_result_id=spectrum.result_identity["result_id"],
        independent_noise=True, output_name="trial",
    ))
    assert result["success"], result
    data = json.loads(json.dumps(result["data"], allow_nan=False))
    record = json.loads(json.dumps(state.get_analysis_result("trial"), allow_nan=False))
    assert record["freq"] == data["freq"]
    np.testing.assert_array_equal(data["freq"], np.arange(1, 32) / 8)
    np.testing.assert_array_equal(spectrum.freq, original)
    assert spectrum.freq.dtype.type is original.dtype.type
    x, y = transforms
    expected = 2 * np.sum(x.conj() * y, axis=0).real / np.sqrt(counts[0] * counts[1])
    np.testing.assert_allclose(data["cospectrum"], expected, rtol=2e-12, atol=2e-14)
    p = [numeric_tail(value, 8) for value in expected]
    np.testing.assert_allclose(data["log10_p_local"], np.log10(p), rtol=2e-12, atol=2e-14)


@pytest.mark.parametrize("via_curves", [False, True])
def test_disjoint_input_guard(via_curves):
    events = reference_events()
    assert np.any(events.pi == 31)
    state = StateManager()
    state.add_event_data("m82", events)
    for lower in (32, 31):
        selections = [EventSelection(pi_range=band) for band in ([0, 32], [lower, 256])]
        output = f"pair{lower}"
        if via_curves:
            names = [f"soft{lower}", f"hard{lower}"]
            for name, selection in zip(names, selections, strict=True):
                result = LightcurveService(state).create_lightcurve_from_event_list(
                    "m82", 0.125, name, selection=selection,
                )
                assert result["success"], result["message"]
            result = CurvePairService(state).run(CurvePairRequest(
                operation="cross_spectrum", output_name=output,
                lightcurve_names=names,
                expected_lightcurve_ids=[state.get_lightcurve_identity(n) for n in names],
            ))
        else:
            result = SpectrumService(state).create_cross_spectrum(
                "m82", "m82", 0.125, output_name=output,
                selection_1=selections[0], selection_2=selections[1],
            )
        assert result["success"], result["message"]
        parent = state.get_spectrum_data(output).result_identity
        if lower == 32:
            check_channels(parent)
        else:
            with pytest.raises(ValueError, match="shared photons"):
                check_channels(parent)
            rejected = CospectralService(state).run(CospectralRequest(
                name=output, expected_result_id=parent["result_id"],
                independent_noise=True, output_name="unsafe",
            ))
            assert not rejected["success"] and "shared photons" in rejected["message"]
            assert state.get_analysis_result("unsafe") is None


def test_rebinned_and_stale_refused():
    from services.spectrum_service import SpectrumService

    state = StateManager()
    args, _ = source(state)
    grouped = SpectrumService(state).rebin_spectrum("pair", 2, output_name="grouped")
    assert grouped["success"]
    for name in ("pair", "grouped"):
        result = CospectralService(state).run(
            CospectralRequest(
                name=name,
                expected_result_id=grouped["data"]["result_id"],
                independent_noise=True,
            )
        )
        assert not result["success"]


@pytest.mark.asyncio
@pytest.mark.parametrize("action", ["complete", "cancel", "delete"])
async def test_cospectral_job(app, action):
    state = app.state.state_manager
    args, expected = source(state)
    request = CospectralRequest(
        **args, independent_noise=True, output_name="peaks", background=True
    )
    async with await _client(app) as client:
        if action == "delete":
            with state._lock:
                response = CospectralService(state).run(request, app.state.job_manager)
                state.remove_spectrum_data("pair")
        else:
            response = (
                await client.post(
                    "/api/spectrum/cospectral-significance", json=request.model_dump()
                )
            ).json()
        assert response["success"], response
        job_id = response["data"]["job_id"]
        if action == "cancel":
            assert (await client.post(f"/api/jobs/{job_id}/cancel")).json()["success"]
        job = await _wait(client, job_id)
        if action == "complete":
            assert job["status"] == "completed", job
            data = (await client.get(f"/api/jobs/{job_id}/result")).json()["data"]
            np.testing.assert_allclose(data["cospectrum"], expected["leahy"].real)
        else:
            assert job["status"] == ("failed" if action == "delete" else "cancelled")
            assert state.get_analysis_result("peaks") is None
