"""RXTE PCA M82 single Leahy powers and candidate overlays on matched GTIs."""

import numpy as np
import pytest
from scipy.stats import norm
from stingray import Powerspectrum, stats

from models.event_selection import EventSelection
from services.spectrum_service import SpectrumService
from services.state_manager import StateManager
from tests.mission_rxte import load_observation, reference_events
from tests.rxte_power_cases import single_request


@pytest.mark.parametrize("filtered", [False, True])
def test_m82_single_trial_and_corrected_peaks(filtered):
    state = StateManager()
    load_observation(state)
    service = SpectrumService(state)
    name = "m82_band" if filtered else "m82_ps"
    request = single_request(state.get_event_identity("m82"), name)
    events = reference_events()
    times = events.time
    if filtered:
        request["selection"] = EventSelection(energy_range=[2, 10])
        times = times[(events.energy >= 2) & (events.energy < 10)]
        events = events.filter_energy_range([2, 10])
        np.testing.assert_array_equal(events.time, times)
    response = service.create_power_spectrum(**request)
    assert response["success"], response["message"]
    saved = response["data"]
    product = state.get_spectrum_data(name)
    assert saved["dt"] == 1 / 16 and saved["parameters"]["requested_dt"] == request["dt"]
    assert saved["metadata"]["units"] == dict(freq="Hz", power="")
    assert saved["n_freq"] == 791
    independent = np.diff(np.searchsorted(times - events.gti[0, 0], np.arange(1585) / 16))
    direct = Powerspectrum(events.to_lc(1 / 16), norm="leahy")
    np.testing.assert_array_equal(saved["freq"], direct.freq)
    np.testing.assert_array_equal(saved["power"], direct.power)
    np.testing.assert_array_equal(product.power_err, direct.power_err)
    freq = np.fft.rfftfreq(1584, 1 / 16)[1:-1]
    power = 2 * abs(np.fft.rfft(independent)[1:-1]) ** 2 / independent.sum()
    np.testing.assert_allclose(saved["freq"], freq, rtol=2e-15)
    np.testing.assert_allclose(saved["power"], power, rtol=2e-12, atol=1e-13)
    np.testing.assert_allclose(product.power_err, power, rtol=2e-12, atol=1e-13)
    assert independent.sum() == (826 if filtered else 3415)
    if not filtered:
        assert np.argmax(power) == 43
    for correct in (True, False):
        response = service.significant_powers(
            name, threshold=.01, trial_correction=correct, expected_result_id=saved["result_id"]
        )
        assert response["success"], response["message"]
        data = response["data"]
        trials = len(power) if correct else 1
        assert data["n_trials"] == trials
        # A two-degree-of-freedom Leahy power has exponential survival.
        survival = np.exp(-power / 2)
        probabilities = -np.expm1(trials * np.log1p(-survival))
        level = -2 * np.log(-np.expm1(np.log1p(-.01) / trials))
        assert data["detection_level"] == pytest.approx(level, rel=2e-12)
        indices = np.flatnonzero(probabilities < .01)
        indices = indices[np.argsort(-power[indices])]
        p, index = direct.classical_significances(threshold=.01, trial_correction=correct)
        np.testing.assert_array_equal(np.sort(indices), np.sort(index))
        assert data["n_significant"] == len(indices)
        if not filtered:
            assert len(indices) == (0 if correct else 7)
        for row, i in zip(data["rows"], indices, strict=True):
            assert row["index"] == i and row["frequency"] == direct.freq[i]
            assert row["power"] == row["leahy_power"] == direct.power[i]
            assert row["p_value"] == p[index == i][0]
            direct_log = stats.pds_logprobability(direct.power[i], ntrial=trials)
            assert row["log_p_value"] == direct_log
            assert row["sigma"] == stats.equivalent_gaussian_Nsigma_from_logp(direct_log)
            # Stingray raises (1 - survival) to the trial count. Half a unit
            # of roundoff there can grow by up to n in the final probability.
            prob = probabilities[i]
            rounding = trials * np.spacing(1.0) / 2
            assert row["p_value"] == pytest.approx(prob, rel=2e-12, abs=rounding)
            log_error = max(2e-12, rounding / prob)
            assert row["log_p_value"] == pytest.approx(np.log(prob), abs=log_error)
            sigma = norm.isf(prob)
            assert row["sigma"] == pytest.approx(sigma, abs=log_error * prob / norm.pdf(sigma))
