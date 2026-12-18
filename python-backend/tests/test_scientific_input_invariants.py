"""Physical input invariants through real services and authenticated routes.

The expected results follow from identical photons/exposure, not another call
to the upstream estimator: permutations and unobserved photons cannot change
a measurement, and missing exposure cannot become zero-count samples.
"""

import json

import numpy as np
import pytest
from stingray import EventList

from models.event_selection import EventSelection
from services.project_service import decode, encode
from services.timing_service import TimingService
from services.varenergy_service import VarEnergyService
from tests.test_spectrum_identity_routes import client_for, scientific_app
from tests.test_varenergy_service import modulated_event_list


ENERGY_OPTIONS = {"energy_min": 0.5, "energy_max": 10.0, "n_bands": 3}
FOURIER_OPTIONS = {"freq_min": 0.125, "freq_max": 2.0}
ENERGY_CASES = [
    ("rms_spectrum", {"segment_size": 8.0, **FOURIER_OPTIONS}),
    ("lag_spectrum", {"segment_size": 8.0, **FOURIER_OPTIONS}),
    ("excess_variance_spectrum", {}),
    ("variable_energy_spectrum", {"segment_size": 8.0, **FOURIER_OPTIONS}),
    ("covariance_spectrum", FOURIER_OPTIONS),
    ("avg_covariance_spectrum", {"segment_size": 8.0, **FOURIER_OPTIONS}),
]


def _assert_energy_arrays_equal(first, second):
    for key in ("energy", "spectrum", "spectrum_error"):
        if key in first:
            np.testing.assert_allclose(
                np.asarray(first[key], dtype=float),
                np.asarray(second[key], dtype=float),
                rtol=1e-12,
                atol=1e-12,
                equal_nan=True,
            )
    for key in ("counts", "rms", "lag"):
        if key in first:
            for field in ("spectrum", "error"):
                np.testing.assert_allclose(
                    np.asarray(first[key][field], dtype=float),
                    np.asarray(second[key][field], dtype=float),
                    rtol=1e-12,
                    atol=1e-12,
                    equal_nan=True,
                )


@pytest.mark.parametrize("method,options", ENERGY_CASES)
@pytest.mark.parametrize("transformation", ["permutation", "outside_gtis"])
def test_energy_estimators_depend_only_on_observed_photons(
    state_manager, method, options, transformation
):
    events = modulated_event_list(n_events=20_000)
    times, energies = events.time.copy(), events.energy.copy()
    if transformation == "permutation":
        order = np.random.default_rng(42).permutation(times.size)
        changed_times, changed_energies = times[order], energies[order]
    else:
        # Include GTI-stop photons explicitly: observing intervals are half-open.
        changed_times = np.concatenate(([-3.0, -1.0], times, [64.0, 65.0, 100.0]))
        changed_energies = np.concatenate(([1.0, 8.0], energies, [1.0, 5.0, 9.0]))
    changed = EventList(
        time=changed_times,
        energy=changed_energies,
        gti=[[0.0, 64.0]],
        skip_checks=True,
    )
    state_manager.add_event_data("original", events)
    state_manager.add_event_data("changed", changed)
    snapshots = {
        name: (source.time.copy(), source.energy.copy(), source.gti.copy())
        for name, source in (("original", events), ("changed", changed))
    }
    service = VarEnergyService(state_manager)
    call = getattr(service, method)
    original = call("original", bin_time=0.125, **ENERGY_OPTIONS, **options)
    transformed = call("changed", bin_time=0.125, **ENERGY_OPTIONS, **options)
    assert original["success"], original
    assert transformed["success"], transformed
    json.dumps(transformed, allow_nan=False)
    _assert_energy_arrays_equal(original["data"], transformed["data"])
    for name in ("original", "changed"):
        source = state_manager.get_event_data(name)
        for actual, expected in zip(
            (source.time, source.energy, source.gti), snapshots[name]
        ):
            np.testing.assert_array_equal(actual, expected)


@pytest.mark.asyncio
async def test_rms_route_is_invariant_under_joint_photon_permutation():
    app = scientific_app()
    events = modulated_event_list(n_events=20_000)
    order = np.random.default_rng(42).permutation(len(events.time))
    state = app.state.state_manager
    state.add_event_data("ordered", events)
    state.add_event_data(
        "shuffled",
        EventList(
            time=events.time[order],
            energy=events.energy[order],
            gti=events.gti.copy(),
            skip_checks=True,
        ),
    )
    payload = {
        "bin_time": 0.125,
        "segment_size": 8.0,
        **FOURIER_OPTIONS,
        **ENERGY_OPTIONS,
    }
    async with client_for(app) as client:
        responses = [
            await client.post(
                "/api/varenergy/rms-spectrum",
                json={"event_list_name": name, **payload},
            )
            for name in ("ordered", "shuffled")
        ]
    for response in responses:
        assert response.status_code == 200, response.text
        assert response.json()["success"], response.text
    _assert_energy_arrays_equal(
        responses[0].json()["data"], responses[1].json()["data"]
    )


def _bispectrum_events(gti):
    # Vary bin counts to avoid a degenerate constant-count cumulant.
    times = np.concatenate(
        [np.repeat(0.125 + 0.25 * index, 1 + index % 5) for index in range(64)]
    )
    return EventList(time=times, gti=gti)


@pytest.mark.parametrize("gap", [1e-9, 4.0])
def test_bispectrum_refuses_every_positive_exposure_gap(state_manager, gap):
    events = _bispectrum_events([[0.0, 8.0], [8.0 + gap, 16.0]])
    state_manager.add_event_data("gapped", events)
    original_times, original_gtis = events.time.copy(), events.gti.copy()
    response = TimingService(state_manager).create_bispectrum(
        "gapped", dt=0.5, maxlag=4, output_name="must_not_exist"
    )
    assert not response["success"], response
    assert (
        "continuous good-time interval" in f"{response['message']} {response['error']}"
    )
    assert "GTI utility" in f"{response['message']} {response['error']}"
    assert not state_manager.has_analysis_result("must_not_exist")
    np.testing.assert_array_equal(events.time, original_times)
    np.testing.assert_array_equal(events.gti, original_gtis)


def test_bispectrum_exactly_adjacent_gtis_are_continuous(state_manager):
    state_manager.add_event_data("single", _bispectrum_events([[0.0, 16.0]]))
    state_manager.add_event_data(
        "adjacent", _bispectrum_events([[0.0, 8.0], [8.0, 16.0]])
    )
    service = TimingService(state_manager)
    first = service.create_bispectrum("single", dt=0.5, maxlag=4)
    second = service.create_bispectrum("adjacent", dt=0.5, maxlag=4)
    assert first["success"], first
    assert second["success"], second
    for key in ("freq", "lags", "bispec_mag", "bispec_phase"):
        np.testing.assert_allclose(first["data"][key], second["data"][key], atol=1e-12)


def test_bispectrum_uses_only_complete_half_open_observed_bins(state_manager):
    baseline = _bispectrum_events([[4.0, 12.0]])
    inside = baseline.time[(baseline.time >= 4.0) & (baseline.time < 12.0)]
    state_manager.add_event_data("baseline", EventList(time=inside, gti=[[4.0, 12.0]]))
    # Some photons are outside the GTI and some are inside an incomplete tail.
    # None can influence the complete observed samples used by the estimator.
    extra = np.array([-100.0, 3.99, 12.0, 12.1, 12.2, 50.0])
    times = np.concatenate((inside, extra))[::-1]
    changed = EventList(time=times, gti=[[4.0, 12.2]], skip_checks=True)
    state_manager.add_event_data("extra", changed)
    original_times, original_gtis = changed.time.copy(), changed.gti.copy()
    service = TimingService(state_manager)
    first = service.create_bispectrum("baseline", dt=0.5, maxlag=4)
    second = service.create_bispectrum("extra", dt=0.5, maxlag=4, output_name="binned")
    assert first["success"], first
    assert second["success"], second
    for key in ("freq", "lags", "bispec_mag", "bispec_phase"):
        np.testing.assert_allclose(first["data"][key], second["data"][key], atol=1e-12)
    lightcurve = state_manager.get_analysis_result("binned").lc
    expected_counts = np.histogram(inside, bins=np.arange(4.0, 12.5, 0.5))[0]
    np.testing.assert_array_equal(lightcurve.counts, expected_counts)
    # Independent third moments over the common support of each lag pair.
    # The uniform Stingray window retains |k + l| strictly below maxlag.
    centered = expected_counts - expected_counts.mean()
    lags = np.arange(-4, 5)
    cumulant = np.empty((len(lags), len(lags)))
    for i, k in enumerate(lags):
        for j, lag in enumerate(lags):
            valid = np.arange(-min(0, k, lag), len(centered) - max(0, k, lag))
            cumulant[i, j] = np.mean(centered[valid] * centered[valid + k] * centered[valid + lag])
    stored = state_manager.get_analysis_result("binned")
    assert stored.provenance["input_source"]["dataset_id"] == state_manager.get_event_identity("extra")
    np.testing.assert_allclose(stored.cum3, cumulant, rtol=1e-12, atol=1e-12)
    windowed = cumulant * (np.abs(np.add.outer(lags, lags)) < 4)
    expected = np.fft.fftshift(np.fft.fft2(np.fft.ifftshift(windowed)))
    actual = second["data"]["bispec_mag"] * np.exp(1j * np.asarray(second["data"]["bispec_phase"]))
    np.testing.assert_allclose(actual, expected, rtol=1e-12, atol=1e-12)
    np.testing.assert_array_equal(lightcurve.gti, [[4.0, 12.0]])
    assert lightcurve.n == 16
    np.testing.assert_array_equal(changed.time, original_times)
    np.testing.assert_array_equal(changed.gti, original_gtis)


def test_bispectrum_can_select_one_continuous_interval(state_manager):
    state_manager.add_event_data(
        "gapped", _bispectrum_events([[0.0, 4.0], [8.0, 16.0]])
    )
    result = TimingService(state_manager).create_bispectrum(
        "gapped",
        dt=0.5,
        maxlag=3,
        selection=EventSelection(time_intervals=[(0.0, 4.0)]),
    )
    assert result["success"], result
    assert result["data"]["selection"]["effective_gti"] == [["0.0", "4.0"]]


def test_bispectrum_warning_and_actual_binning_survive_scientific_codec(state_manager):
    events = _bispectrum_events([[0.0, 16.0]])
    events.dt = 0.3
    state_manager.add_event_data("instrument", events)
    response = TimingService(state_manager).create_bispectrum(
        "instrument", dt=0.5, maxlag=4, output_name="warned"
    )
    assert response["success"], response
    assert response["data"]["dt"] == pytest.approx(0.6)
    assert response["data"]["requested_dt"] == 0.5
    assert any("time resolution" in warning for warning in response["warnings"])
    assert response["data"]["warnings"] == response["warnings"]
    stored = state_manager.get_analysis_result("warned")
    reopened = decode(encode(stored))
    assert reopened.warnings == stored.warnings == response["warnings"]
    assert reopened.provenance == stored.provenance == response["data"]["provenance"]
    assert reopened.provenance["parameters"]["dt"] == pytest.approx(0.6)


@pytest.mark.asyncio
async def test_bispectrum_route_refuses_gaps_without_publishing_result():
    app = scientific_app()
    state = app.state.state_manager
    state.add_event_data("gapped", _bispectrum_events([[0.0, 4.0], [8.0, 16.0]]))
    async with client_for(app) as client:
        response = await client.post(
            "/api/timing/bispectrum",
            json={
                "event_list_name": "gapped",
                "dt": 0.5,
                "maxlag": 4,
                "output_name": "not_published",
            },
        )
    assert response.status_code == 200, response.text
    payload = response.json()
    assert not payload["success"], payload
    assert "continuous good-time interval" in f"{payload['message']} {payload['error']}"
    assert not state.has_analysis_result("not_published")
