"""Check numerical null outputs separately from clock eligibility for inference."""

from copy import deepcopy

import numpy as np
import pytest
from stingray.pulse.pulsar import ef_profile_stat, pulse_phase, z_n_events

from services.pulsar_math import compute_pulsar_search
from services.pulsar_products import (
    pulsar_table,
    validate_pulsar_product,
    validate_pulsar_view,
)
from services.pulsar_service import PulsarService
from services.state_manager import StateManager
from tests.mission_rxte import local_epoch_events
from tests.mission_nustar import EPOCH, FREQUENCY, magnetar_events


def settings_for(method="epoch_folding"):
    return dict(
        frequency_min=0.5,
        frequency_max=1.5,
        frequency_count=5,
        nbin=4,
        reference_time="1",
        method=method,
        nharm=2,
        fdot=0.03125,
        calibration=dict(
            null_model="conditional_homogeneous_poisson", simulations=99, seed=186
        ),
    )


def request_for(state, settings):
    return dict(
        event_list_name="source",
        expected_event_list_id=state.get_event_identity("source"),
        output_name="calibrated",
        **settings,
    )


def observed_rows():
    raw = local_epoch_events()
    # Three PCA rows in the first GTI, one excluded row, five in the second.
    indices = np.concatenate(
        [
            np.flatnonzero((raw.time >= start) & (raw.time < stop))[:count]
            for start, stop, count in [(0, 1, 3), (1, 4, 1), (4, 7, 5)]
        ]
    )
    events = raw.apply_mask(np.isin(np.arange(len(raw.time)), indices), inplace=False)
    events.gti = np.array([[0.0, 1.0], [4.0, 7.0]])
    assert len(events.time) == 9 and events.dt == 2**-20
    np.testing.assert_array_equal(events.time, raw.time[indices])
    return events


def independent(method):
    rng = np.random.Generator(np.random.PCG64(186))
    maxima = []
    for _ in range(99):
        exposure = 4 * rng.random(8)
        x = np.where(exposure < 1, exposure, exposure + 3) - 1
        stats = []
        for f in [0.5, 0.75, 1.0, 1.25, 1.5]:
            phase = (f * x + x * x / 64) % 1
            if method == "epoch_folding":
                counts = np.histogram(phase, np.arange(5) / 4)[0]
                stats.append(sum((counts - 2) ** 2) / 2)
            else:
                stats.append(
                    sum(abs(np.exp(2j * np.pi * h * phase).sum()) ** 2 for h in (1, 2))
                    / 4
                )
        maxima.append(max(stats))
    return np.array(maxima)


def nustar_settings(method="epoch_folding", *, refine_peak=False):
    """Local model test on the first eight recorded NuSTAR GTIs."""
    settings = settings_for(method)
    settings.update(
        frequency_min=FREQUENCY - 0.0004,
        frequency_max=FREQUENCY + 0.0004,
        reference_time=EPOCH, nbin=32, fdot=1e-8, fddot=-1e-11,
    )
    if refine_peak:
        settings["refine_peak"] = True
    return settings


def independent_nustar_null(events, settings):
    """Recreate the declared conditional null from the actual GTI and count.

    The draws are part of the estimator, not simulated observational fixture
    data. Test the algorithm's numerical contract; NuSTAR's real deadtime and
    uncorrected satellite clock preclude an astrophysical significance claim.
    """
    rng = np.random.Generator(np.random.PCG64(settings["calibration"]["seed"]))
    intervals = np.asarray(events.gti - np.longdouble(EPOCH), dtype=float)
    widths = intervals[:, 1] - intervals[:, 0]
    limits = np.r_[0, np.cumsum(widths)]
    frequencies = np.linspace(
        settings["frequency_min"], settings["frequency_max"], settings["frequency_count"]
    )
    n = len(events.time)
    maxima = []
    for _ in range(settings["calibration"]["simulations"]):
        x = rng.random(n) * limits[-1]
        arrival = np.empty(n)
        for i, (start, _) in enumerate(intervals):
            keep = (x >= limits[i]) & (x < limits[i + 1])
            # Use a separate output array: transformed values must not enter
            # the selection of a later live interval.
            arrival[keep] = start + x[keep] - limits[i]
        arrival.sort()
        stats = []
        for f in frequencies:
            phase = pulse_phase(arrival, f, settings["fdot"], settings["fddot"])
            if settings["method"] == "epoch_folding":
                bins = settings["nbin"]
                profile, _ = np.histogram(phase, np.linspace(0, 1, bins + 1))
                stats.append((bins * int(profile @ profile) - n * n) / n)
            else:
                stats.append(float(z_n_events(phase, settings["nharm"])))
        maxima.append(max(stats))
    return np.asarray(maxima)


@pytest.mark.parametrize("method", ["epoch_folding", "z2_n"])
def test_conditional_window_maxima_and_probability(method):
    # This file has no declared TIMEDEL. The model remains conditional on
    # ideal homogeneous Poisson arrivals, a diagnostic rather than a measured
    # NuSTAR search-wide false-alarm probability.
    source = magnetar_events(initial_gtis=8)
    assert len(source.time) == 212 and source.dt == 0
    state = StateManager()
    state.add_event_data("source", source)
    settings = nustar_settings(method)
    request = request_for(state, settings)
    response = PulsarService(state).search(request)
    assert response["success"], response["message"]
    view = response["data"]
    inference = view["inference"]
    reference = independent_nustar_null(source, settings)
    trials = inference["calibration"]
    np.testing.assert_allclose(trials["maxima"], reference, rtol=0, atol=2e-10)
    frequencies = np.linspace(settings["frequency_min"], settings["frequency_max"], 5)
    arrivals = np.asarray(source.time - np.longdouble(EPOCH), dtype=float)
    expected = []
    for frequency in frequencies:
        phase = pulse_phase(arrivals, frequency, settings["fdot"], settings["fddot"])
        if method == "epoch_folding":
            profile = np.histogram(phase, np.linspace(0, 1, settings["nbin"] + 1))[0]
            expected.append(ef_profile_stat(profile))
        else:
            expected.append(z_n_events(phase, settings["nharm"]))
    np.testing.assert_allclose(view["arrays"]["statistics"], expected, rtol=0, atol=2e-10)
    observed = max(expected)
    if method == "epoch_folding":
        n = len(arrivals)
        bins = settings["nbin"]
        squares = round((observed + n) * n / bins)
        observed = (bins * squares - n * n) / n
    exceedances = np.count_nonzero(reference >= observed)
    assert trials["exceedances"] == exceedances
    assert inference["global_p_value"] == (1 + exceedances) / 100
    assert inference["independent_trials"] is None
    assert all(value is None for value in inference["local_p_values"])
    assert "excludes red noise, dead time" in inference["interpretation"]
    assert any("TIMEREF places times at the observer" in warning for warning in view["warnings"])
    record = state.get_analysis_result("calibrated")
    validate_pulsar_view(view, record)
    assert pulsar_table(record).meta["pulsar_product"]["inference"] == inference
    for original, validate in [
        (record, validate_pulsar_product),
        (view, validate_pulsar_view),
    ]:
        for field in ("global_p_value", "maxima", "seed"):
            altered = deepcopy(original)
            if field == "maxima":
                altered["inference"]["calibration"]["maxima"][0] += 0.1
            elif field == "global_p_value":
                altered["inference"][field] = 0.0
            else:
                altered["settings"]["requested"]["calibration"]["seed"] += 1
                altered["settings"]["effective"]["calibration"]["seed"] += 1
            with pytest.raises(ValueError):
                validate(altered)


@pytest.mark.parametrize("method", ["epoch_folding", "z2_n"])
def test_rxte_conditional_kernel(method):
    events = observed_rows()
    settings = settings_for(method)
    state = StateManager()
    state.add_event_data("source", events)
    service = PulsarService(state)
    refused = service.search(request_for(state, settings))
    assert not refused["success"] and "quantized" in refused["message"]
    assert state.get_analysis_result("calibrated") is None

    # Exercise numerical output only. No continuous-clock probability may
    # be published for these intentionally selected, quantized photons.
    result = compute_pulsar_search(events.time, events.gti, settings)
    statistics = result["arrays"]["statistics"]
    times = np.delete(events.time, 3) - 1
    expected = []
    for f in [0.5, 0.75, 1.0, 1.25, 1.5]:
        phase = pulse_phase(times, f, 0.03125)
        if method == "epoch_folding":
            profile = np.histogram(phase, np.arange(5) / 4)[0]
            expected.append(ef_profile_stat(profile))
        else:
            # Only the already reduced phase enters the compiled kernel.
            expected.append(z_n_events(phase.astype(np.float64), 2))
    np.testing.assert_allclose(statistics, expected, rtol=0, atol=1e-12)
    inference = result["inference"]
    reference = independent(method)
    trials = inference["calibration"]
    np.testing.assert_allclose(trials["maxima"], reference, rtol=0, atol=1e-12)
    observed = max(expected)
    if method == "epoch_folding":
        observed = round(2 * observed) / 2  # eight events across four bins
    exceedances = np.count_nonzero(reference >= observed)
    assert trials["exceedances"] == exceedances
    assert inference["global_p_value"] == (1 + exceedances) / 100
    assert inference["independent_trials"] is None
    assert all(value is None for value in inference["local_p_values"])


@pytest.mark.parametrize(
    ("changes", "message"),
    [
        ({}, "quantized"),
        ({"simulations": 1}, "simulations"),
        ({"null_model": "red_noise"}, "null_model"),
        ({"seed": True}, "seed"),
    ],
)
def test_refuse_unsupported_null_models(changes, message):
    state = StateManager()
    state.add_event_data("source", observed_rows())
    request = request_for(state, settings_for())
    request["calibration"].update(changes)
    response = PulsarService(state).search(request)
    assert not response["success"] and message in response["message"].lower()
    assert state.get_analysis_result("calibrated") is None


def test_calibration_budget_and_cancellation():
    from services.psd_fit_math import FitCancelled

    events = observed_rows()
    settings = settings_for()
    with pytest.raises(ValueError, match="calibration"):
        compute_pulsar_search(
            events.time, events.gti, {**settings, "frequency_count": 8192}
        )
    progress = []
    with pytest.raises(FitCancelled):
        compute_pulsar_search(
            events.time,
            events.gti,
            settings,
            cancel_check=lambda: len(progress) > 10,
            progress_callback=lambda x, _: progress.append(x),
        )
    assert 0 < max(progress) < 1


def test_no_exceedances_has_finite_resolution_and_preserves_input():
    # Barycentering moves arrivals off the original PCA tick grid. Use the
    # leading edges of measured quarter-second bins for a known clock alias.
    raw = local_epoch_events()
    events = raw.apply_mask((raw.time >= 0) & (raw.time < 4), inplace=False)
    events.gti = np.array([[0.0, 4.0]])
    original = events.time.copy()
    assert len(original) == 129 and events.dt == 2**-20
    ticks = np.floor(original * 4) / 4
    assert np.all((ticks <= original) & (original < ticks + 0.25))
    before = ticks.copy()
    settings = settings_for()
    settings.update(frequency_min=3.5, frequency_max=4.5, fdot=0)
    state = StateManager()
    state.add_event_data("source", events)
    response = PulsarService(state).search(request_for(state, settings))
    assert not response["success"] and "quantized" in response["message"]
    assert state.get_analysis_result("calibrated") is None
    result = compute_pulsar_search(ticks, events.gti, settings)
    inference = result["inference"]
    assert inference["calibration"]["observed_maximum"] == 3 * len(original)
    assert inference["calibration"]["exceedances"] == 0
    assert inference["global_p_value"] == inference["calibration"]["resolution"] == 0.01
    np.testing.assert_array_equal(events.time, original)
    np.testing.assert_array_equal(ticks, before)
