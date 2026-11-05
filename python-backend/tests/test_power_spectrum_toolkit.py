"""Power-spectrum toolkit: normalisation, white noise and band rms."""

import json

import numpy as np
import pytest
from stingray import EventList, Lightcurve
from stingray.fourier import integrate_power_in_frequency_range, poisson_level

from services.spectrum_service import SpectrumService

from tests.test_spectrum_identity_routes import client_for, scientific_app

LENGTH = 64.0
N_EVENTS = 20000
MEAN_RATE = N_EVENTS / LENGTH


def _qpo_events(seed=7, rate=800.0, length=128.0, frequency=5.0, amplitude=0.3):
    """Poisson events with a sinusoidal rate; its fractional rms is amplitude / sqrt(2)."""
    rng = np.random.default_rng(seed)
    peak = rate * (1 + amplitude)
    candidates = np.sort(rng.uniform(0.0, length, rng.poisson(peak * length)))
    keep = rng.uniform(0.0, peak, candidates.size) < rate * (
        1 + amplitude * np.sin(2 * np.pi * frequency * candidates)
    )
    return EventList(time=candidates[keep], gti=[[0.0, length]])


def _stored(state, name):
    return state.get_spectrum_data(name)


@pytest.fixture()
def service(loaded_state):
    return SpectrumService(loaded_state)


@pytest.fixture()
def leahy_ps(service):
    created = service.create_power_spectrum("ev1", dt=0.0625, output_name="ps")
    assert created["success"], created
    return created["data"]


# Normalisation switching -----------------------------------------------------


@pytest.mark.parametrize("norm", ["frac", "abs", "none"])
def test_renormalize_matches_stingray_to_norm(service, loaded_state, leahy_ps, norm):
    original = _stored(loaded_state, "ps")
    result = service.renormalize_spectrum("ps", norm, output_name=f"ps_{norm}")
    assert result["success"], result
    json.dumps(result, allow_nan=False)
    data = result["data"]
    assert data["norm"] == norm
    np.testing.assert_allclose(data["power"], original.to_norm(norm).power, rtol=1e-12)
    assert data["operation"] == "renormalize_spectrum"
    assert data["parameters"]["from_norm"] == "leahy"
    assert data["provenance"]["parent_result"]["result_id"] == leahy_ps["result_id"]
    assert _stored(loaded_state, f"ps_{norm}").norm == norm
    # The parent spectrum is untouched.
    assert _stored(loaded_state, "ps").norm == "leahy"
    np.testing.assert_array_equal(_stored(loaded_state, "ps").power, original.power)


def test_renormalize_averaged_spectrum(service, loaded_state):
    created = service.create_averaged_power_spectrum(
        "ev1", dt=0.0625, segment_size=8.0, norm="frac", output_name="aps"
    )
    assert created["success"], created
    result = service.renormalize_spectrum("aps", "leahy", output_name="aps_leahy")
    assert result["success"], result
    assert result["data"]["n_segments"] == 8
    np.testing.assert_allclose(
        result["data"]["power"], _stored(loaded_state, "aps").to_norm("leahy").power
    )


def test_renormalize_refuses_the_same_norm_and_unknown_norms(service, leahy_ps):
    same = service.renormalize_spectrum("ps", "leahy", output_name="ps_again")
    assert not same["success"]
    assert "already" in same["message"]
    unknown = service.renormalize_spectrum("ps", "rms", output_name="ps_rms")
    assert not unknown["success"]
    assert "rms" in unknown["message"]


def test_renormalize_needs_a_unique_output_name(service, leahy_ps):
    result = service.renormalize_spectrum("ps", "frac", output_name="ps")
    assert not result["success"]
    assert "already exists" in result["message"]


def test_toolkit_refuses_a_replaced_spectrum_handle(service, leahy_ps):
    result = service.renormalize_spectrum(
        "ps", "frac", output_name="ps_frac", expected_result_id="not-the-current-id"
    )
    assert not result["success"]
    assert "no longer available" in result["message"]


# White-noise level and subtraction ------------------------------------------


@pytest.mark.parametrize("norm", ["leahy", "frac", "abs", "none"])
def test_white_noise_level_is_stingray_poisson_level(service, norm):
    created = service.create_power_spectrum(
        "ev1", dt=0.0625, norm=norm, output_name=f"ps_{norm}"
    )
    assert created["success"], created
    result = service.white_noise_level(f"ps_{norm}")
    assert result["success"], result
    data = result["data"]
    assert data["mean_rate"] == pytest.approx(MEAN_RATE, rel=1e-12)
    assert data["n_photons"] == pytest.approx(N_EVENTS)
    expected = poisson_level(norm, meanrate=MEAN_RATE, n_ph=N_EVENTS)
    assert data["level"] == pytest.approx(expected, rel=1e-12)
    assert data["norm"] == norm
    assert data["assumption"]


def test_white_noise_level_describes_white_noise_powers(service):
    """On pure Poisson data the mean Leahy power is the level, 2."""
    created = service.create_averaged_power_spectrum(
        "ev1", dt=0.0625, segment_size=8.0, output_name="aps"
    )
    assert created["success"], created
    level = service.white_noise_level("aps")["data"]["level"]
    assert level == 2.0
    assert np.mean(created["data"]["power"]) == pytest.approx(level, rel=0.05)


def test_white_noise_level_needs_poisson_errors(service, state_manager):
    time = np.arange(0, 64, 0.0625) + 0.03125
    counts = np.random.default_rng(3).poisson(20.0, time.size).astype(float)
    lightcurve = Lightcurve(
        time, counts, err=np.full(time.size, 4.0), dt=0.0625, err_dist="gauss",
        skip_checks=True,
    )
    state_manager.add_lightcurve_data("lc", lightcurve)
    created = service.create_power_spectrum(lightcurve_name="lc", output_name="ps_lc")
    assert created["success"], created
    result = service.white_noise_level("ps_lc")
    assert not result["success"]
    assert "Poisson" in result["message"]
    subtracted = service.subtract_white_noise("ps_lc", output_name="ps_lc_sub")
    assert not subtracted["success"]
    # A level the user measured elsewhere is still accepted.
    custom = service.subtract_white_noise("ps_lc", output_name="ps_lc_sub", level=1.5)
    assert custom["success"], custom


def test_subtract_white_noise_derives_a_new_spectrum(service, loaded_state, leahy_ps):
    result = service.subtract_white_noise("ps", output_name="ps_sub")
    assert result["success"], result
    json.dumps(result, allow_nan=False)
    data = result["data"]
    np.testing.assert_allclose(data["power"], np.asarray(leahy_ps["power"]) - 2.0)
    assert data["operation"] == "subtract_white_noise"
    assert data["parameters"]["white_noise_level"] == 2.0
    assert data["parameters"]["level_source"] == "poisson"
    assert data["white_noise_subtracted"] is True
    assert min(data["power"]) < 0
    np.testing.assert_allclose(_stored(loaded_state, "ps").power, leahy_ps["power"])


def test_subtracted_spectrum_renormalises_without_its_noise(service, loaded_state, leahy_ps):
    """The unnormalised powers lose the noise too, so to_norm keeps it removed."""
    assert service.subtract_white_noise("ps", output_name="ps_sub")["success"]
    renormalised = service.renormalize_spectrum("ps_sub", "frac", output_name="ps_sub_frac")
    assert renormalised["success"], renormalised
    frac = _stored(loaded_state, "ps").to_norm("frac").power
    expected = frac - poisson_level("frac", meanrate=MEAN_RATE)
    np.testing.assert_allclose(renormalised["data"]["power"], expected, rtol=1e-9, atol=1e-12)
    assert renormalised["data"]["white_noise_subtracted"] is True


def test_white_noise_subtraction_is_not_repeated(service, leahy_ps):
    assert service.subtract_white_noise("ps", output_name="ps_sub")["success"]
    rebinned = service.rebin_spectrum("ps_sub", rebin_factor=4.0, output_name="ps_sub_r")
    assert rebinned["success"], rebinned
    for name in ("ps_sub", "ps_sub_r"):
        again = service.subtract_white_noise(name, output_name=f"{name}_again")
        assert not again["success"]
        assert "already" in again["message"]


def test_subtract_a_custom_level(service, leahy_ps):
    result = service.subtract_white_noise("ps", output_name="ps_custom", level=1.9)
    assert result["success"], result
    np.testing.assert_allclose(result["data"]["power"], np.asarray(leahy_ps["power"]) - 1.9)
    assert result["data"]["parameters"]["level_source"] == "custom"


@pytest.mark.parametrize("level", [np.nan, np.inf, -1.0])
def test_subtract_refuses_an_invalid_custom_level(service, leahy_ps, level):
    result = service.subtract_white_noise("ps", output_name="ps_bad", level=level)
    assert not result["success"]


# Fractional rms in a band -----------------------------------------------------


@pytest.fixture()
def qpo_service(state_manager):
    state_manager.add_event_data("qpo", _qpo_events())
    service = SpectrumService(state_manager)
    created = service.create_averaged_power_spectrum(
        "qpo", dt=1 / 64, segment_size=16.0, norm="frac", output_name="qpo_aps"
    )
    assert created["success"], created
    return service


def test_band_rms_matches_compute_rms_and_the_injected_signal(qpo_service, state_manager):
    result = qpo_service.band_rms("qpo_aps", 4.0, 6.0)
    assert result["success"], result
    json.dumps(result, allow_nan=False)
    data = result["data"]
    spectrum = _stored(state_manager, "qpo_aps")
    rms, rms_err = spectrum.compute_rms(4.0, 6.0)
    assert data["rms"] == pytest.approx(rms, rel=1e-12)
    assert data["rms_err"] == pytest.approx(rms_err, rel=1e-12)
    assert data["rms"] == pytest.approx(0.3 / np.sqrt(2), abs=3 * rms_err + 0.01)
    assert data["noise"] == "poisson"
    level = poisson_level("frac", meanrate=spectrum.nphots / (spectrum.n * spectrum.dt))
    integrated, integrated_err = integrate_power_in_frequency_range(
        spectrum.freq, spectrum.power, [4.0, 6.0], power_err=spectrum.power_err,
        df=spectrum.df, m=spectrum.m, poisson_power=level,
    )
    assert data["integrated_power"] == pytest.approx(integrated, rel=1e-12)
    assert data["integrated_power_err"] == pytest.approx(integrated_err, rel=1e-12)
    assert data["white_noise_level"] == pytest.approx(level, rel=1e-12)
    assert data["n_bins"] == int(np.count_nonzero((spectrum.freq >= 4) & (spectrum.freq <= 6)))


def test_band_rms_is_independent_of_normalisation(qpo_service):
    assert qpo_service.renormalize_spectrum("qpo_aps", "leahy", output_name="qpo_leahy")["success"]
    frac = qpo_service.band_rms("qpo_aps", 4.0, 6.0)["data"]
    leahy = qpo_service.band_rms("qpo_leahy", 4.0, 6.0)["data"]
    assert leahy["rms"] == pytest.approx(frac["rms"], rel=1e-9)


def test_band_rms_on_a_subtracted_spectrum(qpo_service, state_manager):
    assert qpo_service.subtract_white_noise("qpo_aps", output_name="qpo_sub")["success"]
    refused = qpo_service.band_rms("qpo_sub", 4.0, 6.0)
    assert not refused["success"]
    assert "already" in refused["message"]
    result = qpo_service.band_rms("qpo_sub", 4.0, 6.0, noise="none")
    assert result["success"], result
    original = qpo_service.band_rms("qpo_aps", 4.0, 6.0)["data"]
    assert result["data"]["rms"] == pytest.approx(original["rms"], rel=1e-9)
    assert result["data"]["white_noise_level"] == 0.0


def test_band_rms_with_a_custom_noise_level(qpo_service, state_manager):
    spectrum = _stored(state_manager, "qpo_aps")
    result = qpo_service.band_rms("qpo_aps", 4.0, 6.0, noise="custom", noise_level=0.004)
    assert result["success"], result
    rms, rms_err = spectrum.compute_rms(4.0, 6.0, poisson_noise_level=0.004)
    assert result["data"]["rms"] == pytest.approx(rms, rel=1e-12)
    assert result["data"]["noise"] == "custom"


def test_band_rms_on_a_log_rebinned_spectrum(qpo_service, state_manager):
    assert qpo_service.rebin_spectrum(
        "qpo_aps", rebin_factor=0.05, log=True, output_name="qpo_log"
    )["success"]
    result = qpo_service.band_rms("qpo_log", 4.0, 6.0)
    assert result["success"], result
    rms, _ = _stored(state_manager, "qpo_log").compute_rms(4.0, 6.0)
    assert result["data"]["rms"] == pytest.approx(rms, rel=1e-12)


@pytest.mark.parametrize(
    "band, message",
    [
        ((6.0, 4.0), "lower"),
        ((5.0, 5.0), "lower"),
        ((40.0, 50.0), "frequency range"),
        ((5.001, 5.002), "no frequency bins"),
    ],
)
def test_band_rms_validates_the_band(qpo_service, band, message):
    result = qpo_service.band_rms("qpo_aps", *band)
    assert not result["success"]
    assert message in result["message"]


def test_band_rms_below_the_noise_is_undefined(service, leahy_ps):
    """Stingray returns 0 +/- 0 with a warning; that is no measurement of zero."""
    result = service.band_rms("ps", 1.0, 4.0, noise="custom", noise_level=10.0)
    assert result["success"], result
    assert result["data"]["rms"] is None
    assert result["data"]["rms_err"] is None
    assert result["data"]["integrated_power"] < 0
    assert any("does not exceed" in warning for warning in result["warnings"])


def test_band_rms_custom_noise_needs_a_level(qpo_service):
    result = qpo_service.band_rms("qpo_aps", 4.0, 6.0, noise="custom")
    assert not result["success"]
    assert "level" in result["message"]


# Power spectra only -----------------------------------------------------------


def test_toolkit_refuses_cross_and_dynamical_spectra(service):
    assert service.create_cross_spectrum("ev1", "ev2", dt=0.0625, output_name="cs")["success"]
    assert service.create_dynamical_power_spectrum(
        "ev1", dt=0.0625, segment_size=8.0, output_name="dps"
    )["success"]
    for name in ("cs", "dps"):
        for result in (
            service.renormalize_spectrum(name, "frac", output_name=f"{name}_frac"),
            service.white_noise_level(name),
            service.subtract_white_noise(name, output_name=f"{name}_sub"),
            service.band_rms(name, 1.0, 2.0),
        ):
            assert not result["success"]
            assert "power spectrum" in result["message"]


# Routes -----------------------------------------------------------------------


@pytest.mark.asyncio
async def test_toolkit_routes_round_trip():
    app = scientific_app()
    app.state.state_manager.add_event_data("ev1", _qpo_events())
    async with client_for(app) as client:
        created = await client.post(
            "/api/spectrum/averaged-power-spectrum",
            json={"event_list_name": "ev1", "dt": 1 / 64, "segment_size": 16.0,
                  "norm": "frac", "output_name": "aps"},
        )
        result_id = created.json()["data"]["result_id"]
        level = await client.post(
            "/api/spectrum/white-noise-level",
            json={"name": "aps", "expected_result_id": result_id},
        )
        assert level.json()["success"], level.json()
        renormalised = await client.post(
            "/api/spectrum/renormalize",
            json={"name": "aps", "norm": "leahy", "output_name": "aps_leahy",
                  "expected_result_id": result_id},
        )
        assert renormalised.json()["data"]["norm"] == "leahy"
        subtracted = await client.post(
            "/api/spectrum/subtract-white-noise",
            json={"name": "aps", "output_name": "aps_sub", "expected_result_id": result_id},
        )
        assert subtracted.json()["data"]["white_noise_subtracted"] is True
        rms = await client.post(
            "/api/spectrum/band-rms",
            json={"name": "aps", "min_freq": 4.0, "max_freq": 6.0,
                  "expected_result_id": result_id},
        )
        assert rms.json()["data"]["rms"] == pytest.approx(0.3 / np.sqrt(2), abs=0.03)


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "path, body",
    [
        ("/api/spectrum/renormalize", {"name": "aps", "norm": "rms", "output_name": "x"}),
        ("/api/spectrum/band-rms", {"name": "aps", "min_freq": -1.0, "max_freq": 2.0}),
        ("/api/spectrum/band-rms", {"name": "aps", "min_freq": 1.0, "max_freq": 2.0,
                                    "noise": "fitted"}),
        ("/api/spectrum/subtract-white-noise", {"name": "aps", "output_name": "x",
                                                "level": -2.0}),
    ],
)
async def test_toolkit_routes_validate_requests(path, body):
    async with client_for(scientific_app()) as client:
        response = await client.post(path, json=body)
    assert response.status_code == 422, response.text
