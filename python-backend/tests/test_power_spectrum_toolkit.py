"""Power-spectrum toolkit: normalisation, white noise and band rms."""

import json
from copy import deepcopy

import numpy as np
import pytest
from stingray.fourier import integrate_power_in_frequency_range, poisson_level

from services.spectrum_service import SpectrumService
from services.spectrum_products import attach_spectrum_identity

from tests.mission_rxte import observed_window
from tests.mission_session import grant, grant_session as grant_session
from tests.test_spectrum_identity_routes import client_for, scientific_app

LENGTH = 64.0
N_EVENTS = 2198  # RXTE PCA M82, all PI, rebased [0,64) s
MEAN_RATE = N_EVENTS / LENGTH


def measured_band(steps=()):
    """Independent 4–6 Hz fractional rms and clipped variance on four 16 s windows."""
    times = observed_window().time
    counts = np.diff(np.searchsorted(times, np.arange(4097) / 64)).reshape(4, 1024)
    photons = counts.sum(axis=1).mean()
    freq = np.arange(1, 512) / 16
    powers = np.abs(np.fft.rfft(counts, axis=1)[:, 1:-1]) ** 2
    density = 32 * powers.mean(axis=0) / photons**2
    noise = 32 / photons
    widths = np.full(len(freq), 1 / 16)
    for factor, logarithmic in steps:
        if logarithmic:
            # Stingray's first logarithmic edge is half the first centre.
            edges = [freq[0] / 2]
            while edges[-1] <= freq[-1]:
                edges.append(edges[-1] + widths[0] * (1 + factor) ** (len(edges) - 1))
            membership = np.digitize(freq, edges)
            groups = [membership == i for i in np.unique(membership)]
        else:
            size = int(factor)
            groups = [slice(i, i + size) for i in range(0, len(freq) - size + 1, size)]
        widths = np.array([widths[g].sum() for g in groups])
        freq = np.array([freq[g].mean() for g in groups])
        density = np.array([density[g].mean() for g in groups])
    keep = (freq >= 4) & (freq <= 6)
    area = np.maximum(
        0, np.minimum(freq + widths / 2, 6) - np.maximum(freq - widths / 2, 4)
    )
    return np.sqrt(np.dot(density[keep] - noise, widths[keep])), np.dot(
        density - noise, area
    )


def _stored(state, name):
    return state.get_spectrum_data(name)


@pytest.fixture()
def service(m82_window):
    return SpectrumService(m82_window)


@pytest.fixture()
def leahy_ps(service):
    created = service.create_power_spectrum("ev1", dt=0.0625, output_name="ps")
    assert created["success"], created
    return created["data"]


# Normalisation switching -----------------------------------------------------


@pytest.mark.parametrize("norm", ["frac", "abs", "none"])
def test_renormalize_matches_stingray_to_norm(service, m82_window, leahy_ps, norm):
    original = _stored(m82_window, "ps")
    result = service.renormalize_spectrum("ps", norm, output_name=f"ps_{norm}")
    assert result["success"], result
    json.dumps(result, allow_nan=False)
    data = result["data"]
    assert data["norm"] == norm
    np.testing.assert_allclose(data["power"], original.to_norm(norm).power, rtol=1e-12)
    assert data["operation"] == "renormalize_spectrum"
    assert data["parameters"]["from_norm"] == "leahy"
    assert data["provenance"]["parent_result"]["result_id"] == leahy_ps["result_id"]
    assert _stored(m82_window, f"ps_{norm}").norm == norm
    # The parent spectrum is untouched.
    assert _stored(m82_window, "ps").norm == "leahy"
    np.testing.assert_array_equal(_stored(m82_window, "ps").power, original.power)


def test_renormalize_averaged_spectrum(service, m82_window):
    created = service.create_averaged_power_spectrum(
        "ev1", dt=0.0625, segment_size=8.0, norm="frac", output_name="aps"
    )
    assert created["success"], created
    result = service.renormalize_spectrum("aps", "leahy", output_name="aps_leahy")
    assert result["success"], result
    assert result["data"]["n_segments"] == 8
    np.testing.assert_allclose(
        result["data"]["power"], _stored(m82_window, "aps").to_norm("leahy").power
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


@pytest.mark.parametrize("operation", ["rebin", "renormalize", "subtract_noise"])
def test_derived_spectra_preserve_real_binning_warnings(state_manager, operation):
    events = observed_window(((0, 2),))
    state_manager.add_event_data("clock", events)
    service = SpectrumService(state_manager)
    source = service.create_power_spectrum("clock", dt=0.001, output_name="source")
    assert source["success"], source
    original_warnings = source["data"]["warnings"].copy()
    assert any("time resolution" in message for message in original_warnings)
    parent_identity = deepcopy(_stored(state_manager, "source").result_identity)
    if operation == "rebin":
        derived = service.rebin_spectrum("source", 2, output_name="derived")
    elif operation == "renormalize":
        derived = service.renormalize_spectrum("source", "frac", output_name="derived")
    else:
        derived = service.subtract_white_noise("source", output_name="derived")
    assert derived["success"], derived
    assert set(original_warnings) <= set(derived["warnings"])
    assert set(original_warnings) <= set(derived["data"]["warnings"])
    stored = _stored(state_manager, "derived")
    assert set(original_warnings) <= set(stored.result_identity["warnings"])
    assert _stored(state_manager, "source").result_identity == parent_identity
    derived["data"]["warnings"].append("changed response")
    derived["warnings"].append("changed envelope")
    assert "changed response" not in stored.result_identity["warnings"]
    assert "changed envelope" not in stored.result_identity["warnings"]


@pytest.mark.parametrize("averaged", [False, True])
def test_lightcurve_binning_warnings_survive_creation_of_a_spectrum(
    state_manager, averaged
):
    from services.lightcurve_service import LightcurveService

    events = observed_window(((0, 2),))
    state_manager.add_event_data("clock", events)
    lightcurve = LightcurveService(state_manager).create_lightcurve_from_event_list(
        "clock", dt=0.001, output_name="clock_lc"
    )
    assert lightcurve["success"], lightcurve
    original_warnings = lightcurve["data"]["warnings"].copy()
    assert any("time resolution" in message for message in original_warnings)
    source = state_manager.get_lightcurve_data("clock_lc")
    original_identity = deepcopy(source.result_identity)
    service = SpectrumService(state_manager)
    if averaged:
        response = service.create_averaged_power_spectrum(
            lightcurve_name="clock_lc",
            segment_size=512 * 1049 * 2**-20,
            output_name="ps",
        )
    else:
        response = service.create_power_spectrum(
            lightcurve_name="clock_lc", output_name="ps"
        )
    assert response["success"], response
    assert set(original_warnings) <= set(response["warnings"])
    assert set(original_warnings) <= set(response["data"]["warnings"])
    assert response["data"]["inputs"][0]["lineage"]["warnings"] == original_warnings
    expected_source = {"kind": "lightcurve", "names": ["clock_lc"]}
    assert response["data"]["provenance"]["input_source"] == expected_source
    assert response["data"]["inputs"][0]["result_id"] == original_identity["result_id"]
    rebinned = service.rebin_spectrum("ps", 2, output_name="coarse")
    assert rebinned["success"], rebinned
    from services.spectrum_products import spectrum_export_table

    table = spectrum_export_table(_stored(state_manager, "coarse"))
    provenance = table.meta["result_identity"]["provenance"]
    assert provenance["input_source"] == expected_source
    assert provenance["parent_provenance"]["input_source"] == expected_source
    assert set(original_warnings) <= set(
        _stored(state_manager, "ps").result_identity["warnings"]
    )
    response["data"]["inputs"][0]["lineage"]["warnings"].append("changed response")
    assert source.result_identity == original_identity


def test_toolkit_refuses_a_replaced_spectrum_handle(service, leahy_ps):
    original = leahy_ps["result_id"]
    service.state.remove_spectrum_data("ps")
    assert service.create_power_spectrum("ev1", dt=0.125, output_name="ps")["success"]
    result = service.renormalize_spectrum(
        "ps", "frac", output_name="ps_frac", expected_result_id=original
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
    """Compare measured powers to a separate FFT and the Poisson expectation."""
    created = service.create_averaged_power_spectrum(
        "ev1", dt=0.0625, segment_size=8.0, output_name="aps"
    )
    assert created["success"], created
    level = service.white_noise_level("aps")["data"]["level"]
    edges = np.arange(1025) / 16
    counts = np.diff(np.searchsorted(observed_window().time, edges)).reshape(8, 128)
    assert counts.sum() == N_EVENTS
    fft = np.fft.rfft(counts, axis=1)[:, 1:-1]
    measured = 2 * (np.abs(fft) ** 2).mean(axis=0) / counts.sum(axis=1).mean()
    np.testing.assert_allclose(
        created["data"]["power"], measured, rtol=1e-12, atol=1e-13
    )
    assert level == 2.0
    assert np.mean(created["data"]["power"]) == pytest.approx(level, rel=0.05)


def test_white_noise_level_needs_poisson_errors(service, state_manager):
    from services.curve_transforms import CurveTransformRequest, CurveTransformService

    # Disjoint PI selections exercise the two-curve variance propagation.
    # This control band is not an estimate of the astronomical background.
    for name, band in (("soft", (0, 64)), ("hard", (64, 256))):
        state_manager.add_lightcurve_data(
            name, observed_window(pi=band).to_lc(dt=1 / 16)
        )
    transform = CurveTransformService(state_manager).run(
        CurveTransformRequest(
            name="soft",
            expected_result_id=state_manager.get_lightcurve_identity("soft"),
            second_name="hard",
            second_result_id=state_manager.get_lightcurve_identity("hard"),
            method="subtract_background",
            background_scale=0.25,
            output_name="lc",
        )
    )
    assert transform["success"], transform["message"]
    assert state_manager.get_lightcurve_data("lc").err_dist == "gauss"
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


def test_subtract_white_noise_derives_a_new_spectrum(service, m82_window, leahy_ps):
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
    np.testing.assert_allclose(_stored(m82_window, "ps").power, leahy_ps["power"])


def test_subtracted_spectrum_renormalises_without_its_noise(
    service, m82_window, leahy_ps
):
    """The unnormalised powers lose the noise too, so to_norm keeps it removed."""
    assert service.subtract_white_noise("ps", output_name="ps_sub")["success"]
    renormalised = service.renormalize_spectrum(
        "ps_sub", "frac", output_name="ps_sub_frac"
    )
    assert renormalised["success"], renormalised
    frac = _stored(m82_window, "ps").to_norm("frac").power
    expected = frac - poisson_level("frac", meanrate=MEAN_RATE)
    np.testing.assert_allclose(
        renormalised["data"]["power"], expected, rtol=1e-9, atol=1e-12
    )
    assert renormalised["data"]["white_noise_subtracted"] is True


def test_white_noise_subtraction_is_not_repeated(service, leahy_ps):
    assert service.subtract_white_noise("ps", output_name="ps_sub")["success"]
    rebinned = service.rebin_spectrum(
        "ps_sub", rebin_factor=4.0, output_name="ps_sub_r"
    )
    assert rebinned["success"], rebinned
    for name in ("ps_sub", "ps_sub_r"):
        again = service.subtract_white_noise(name, output_name=f"{name}_again")
        assert not again["success"]
        assert "already" in again["message"]


def test_subtract_a_custom_level(service, leahy_ps):
    result = service.subtract_white_noise("ps", output_name="ps_custom", level=1.9)
    assert result["success"], result
    np.testing.assert_allclose(
        result["data"]["power"], np.asarray(leahy_ps["power"]) - 1.9
    )
    assert result["data"]["parameters"]["level_source"] == "custom"


@pytest.mark.parametrize("level", [np.nan, np.inf, -1.0])
def test_subtract_refuses_an_invalid_custom_level(service, leahy_ps, level):
    result = service.subtract_white_noise("ps", output_name="ps_bad", level=level)
    assert not result["success"]


# Fractional rms in a band -----------------------------------------------------


@pytest.fixture()
def band_service(state_manager):
    return _create_averaged(state_manager)


def _create_averaged(state_manager):
    state_manager.add_event_data("m82", observed_window())
    service = SpectrumService(state_manager)
    created = service.create_averaged_power_spectrum(
        "m82", dt=1 / 64, segment_size=16.0, norm="frac", output_name="m82_aps"
    )
    assert created["success"], created
    return service


def test_band_rms_matches_compute_rms_and_measured_fourier_power(
    band_service, state_manager
):
    result = band_service.band_rms("m82_aps", 4.0, 6.0)
    assert result["success"], result
    json.dumps(result, allow_nan=False)
    data = result["data"]
    spectrum = _stored(state_manager, "m82_aps")
    rms, rms_err = spectrum.compute_rms(4.0, 6.0)
    assert data["rms"] == pytest.approx(rms, rel=1e-12)
    assert data["rms_err"] == pytest.approx(rms_err, rel=1e-12)
    assert data["rms"] == pytest.approx(measured_band()[0], rel=1e-12)
    assert data["noise"] == "poisson"
    level = poisson_level("frac", meanrate=spectrum.nphots / (spectrum.n * spectrum.dt))
    integrated, integrated_err = integrate_power_in_frequency_range(
        spectrum.freq,
        spectrum.power,
        [4.0, 6.0],
        power_err=spectrum.power_err,
        df=spectrum.df,
        m=spectrum.m,
        poisson_power=level,
    )
    assert data["integrated_power"] == pytest.approx(integrated, rel=1e-12)
    assert data["integrated_power_err"] == pytest.approx(integrated_err, rel=1e-12)
    assert data["white_noise_level"] == pytest.approx(level, rel=1e-12)
    assert data["n_bins"] == int(
        np.count_nonzero((spectrum.freq >= 4) & (spectrum.freq <= 6))
    )


def test_band_rms_is_independent_of_normalisation(band_service):
    assert band_service.renormalize_spectrum(
        "m82_aps", "leahy", output_name="m82_leahy"
    )["success"]
    frac = band_service.band_rms("m82_aps", 4.0, 6.0)["data"]
    leahy = band_service.band_rms("m82_leahy", 4.0, 6.0)["data"]
    assert leahy["rms"] == pytest.approx(frac["rms"], rel=1e-9)


def test_band_rms_on_a_subtracted_spectrum(band_service, state_manager):
    assert band_service.subtract_white_noise("m82_aps", output_name="m82_sub")[
        "success"
    ]
    refused = band_service.band_rms("m82_sub", 4.0, 6.0)
    assert not refused["success"]
    assert "already" in refused["message"]
    result = band_service.band_rms("m82_sub", 4.0, 6.0, noise="none")
    assert result["success"], result
    original = band_service.band_rms("m82_aps", 4.0, 6.0)["data"]
    assert result["data"]["rms"] == pytest.approx(original["rms"], rel=1e-9)
    assert result["data"]["white_noise_level"] == 0.0


def test_band_rms_with_a_custom_noise_level(band_service, state_manager):
    spectrum = _stored(state_manager, "m82_aps")
    result = band_service.band_rms(
        "m82_aps", 4.0, 6.0, noise="custom", noise_level=0.004
    )
    assert result["success"], result
    rms, rms_err = spectrum.compute_rms(4.0, 6.0, poisson_noise_level=0.004)
    assert result["data"]["rms"] == pytest.approx(rms, rel=1e-12)
    assert result["data"]["noise"] == "custom"


def test_band_rms_on_a_log_rebinned_spectrum(band_service, state_manager):
    assert band_service.rebin_spectrum(
        "m82_aps", rebin_factor=0.05, log=True, output_name="m82_log"
    )["success"]
    result = band_service.band_rms("m82_log", 4.0, 6.0)
    assert result["success"], result
    rms, _ = _stored(state_manager, "m82_log").compute_rms(4.0, 6.0)
    assert result["data"]["rms"] == pytest.approx(rms, rel=1e-12)


@pytest.mark.parametrize(
    "steps",
    [
        [(4.0, False)],
        [(2.0, False), (2.0, False)],
        [(0.05, True)],
        [(4.0, False), (0.05, True)],
    ],
)
def test_rebinned_band_integrals_use_observed_bin_areas(
    band_service, state_manager, steps
):
    """Integrate measured power using geometric overlap."""
    name = "m82_aps"
    parent = _stored(state_manager, name)
    parent_power = parent.power.copy()
    parent_identity = json.dumps(parent.result_identity, sort_keys=True)
    for index, (factor, logarithmic) in enumerate(steps):
        output = f"rebin_{index}"
        response = band_service.rebin_spectrum(
            name, factor, log=logarithmic, output_name=output
        )
        assert response["success"], response
        name = output
    spectrum = _stored(state_manager, name)
    result = band_service.band_rms(name, 4.0, 6.0)
    assert result["success"], result
    data = result["data"]
    # Each binned density contributes only the part of its rectangle within
    # the chosen band. This oracle also checks partial boundary bins.
    widths = spectrum.df * np.asarray(spectrum.k)
    overlaps = np.maximum(
        0.0,
        np.minimum(spectrum.freq + widths / 2, 6.0)
        - np.maximum(spectrum.freq - widths / 2, 4.0),
    )
    noise = 2.0 * spectrum.n * spectrum.dt / spectrum.nphots
    expected_area = np.sum((spectrum.power - noise) * overlaps)
    expected_error = np.sqrt(np.sum((spectrum.power_err * overlaps) ** 2))
    assert data["integrated_power"] == pytest.approx(expected_area, rel=1e-12)
    assert data["integrated_power_err"] == pytest.approx(expected_error, rel=1e-12)
    # Rebuild each frequency group from raw arrivals independently.
    assert data["integrated_power"] == pytest.approx(measured_band(steps)[1], rel=1e-12)
    np.testing.assert_array_equal(parent.power, parent_power)
    assert json.dumps(parent.result_identity, sort_keys=True) == parent_identity


def test_band_integral_clips_both_edges_inside_one_log_bin(band_service, state_manager):
    assert band_service.rebin_spectrum("m82_aps", 0.1, log=True, output_name="m82_log")[
        "success"
    ]
    spectrum = _stored(state_manager, "m82_log")
    index = int(np.argmin(np.abs(spectrum.freq - 5.0)))
    width = float(spectrum.df * spectrum.k[index])
    low = float(spectrum.freq[index] - 0.2 * width)
    high = float(spectrum.freq[index] + 0.3 * width)
    result = band_service.band_rms("m82_log", low, high)
    assert result["success"], result
    data = result["data"]
    noise = 2.0 * spectrum.n * spectrum.dt / spectrum.nphots
    assert data["n_bins"] == 1
    assert data["integrated_power"] == pytest.approx(
        (spectrum.power[index] - noise) * (high - low), rel=1e-12
    )
    assert data["integrated_power_err"] == pytest.approx(
        spectrum.power_err[index] * (high - low), rel=1e-12
    )
    assert data["rms_bin_policy"] == "whole_bins_with_centers_in_band"
    assert data["integration_bin_policy"] == "clip_bins_to_band_edges"
    # RMS retains Stingray's whole, center-selected bin convention. The
    # clipped integral above includes half of this bin, so these deliberately
    # answer different boundary questions without relabeling either estimate.
    expected_rms, _ = spectrum.compute_rms(low, high)
    assert data["rms"] == pytest.approx(expected_rms, rel=1e-12)
    assert data["rms"] ** 2 == pytest.approx(
        (spectrum.power[index] - noise) * width, rel=1e-12
    )


def test_log_integral_recovers_optional_errors_before_masking_the_band(
    band_service, state_manager
):
    assert band_service.rebin_spectrum(
        "m82_aps", 0.05, log=True, output_name="m82_log"
    )["success"]
    spectrum = _stored(state_manager, "m82_log")
    spectrum.power_err = None
    identity = deepcopy(spectrum.result_identity)
    result = band_service.band_rms("m82_log", 4, 6)
    assert result["success"], result
    widths = spectrum.df * np.asarray(spectrum.k)
    overlaps = np.maximum(
        0,
        np.minimum(spectrum.freq + widths / 2, 6)
        - np.maximum(spectrum.freq - widths / 2, 4),
    )
    # Chi-squared periodogram variance gives sigma(P_i)=|P_i|/sqrt(m_i),
    # independently of the upstream integrator and its band-mask handling.
    errors = np.abs(spectrum.power) / np.sqrt(spectrum.m)
    expected_error = np.sqrt(np.sum((errors * overlaps) ** 2))
    assert result["data"]["integrated_power_err"] == pytest.approx(
        expected_error, rel=1e-12
    )
    assert spectrum.power_err is None
    assert spectrum.result_identity == identity


def test_log_band_coverage_uses_the_outer_bin_edges(band_service, state_manager):
    assert band_service.rebin_spectrum("m82_aps", 0.1, log=True, output_name="m82_log")[
        "success"
    ]
    spectrum = _stored(state_manager, "m82_log")
    width = float(spectrum.df * spectrum.k[-1])
    low = float(spectrum.freq[-1] - 0.2 * width)
    high = float(spectrum.freq[-1] + 0.4 * width)
    result = band_service.band_rms("m82_log", low, high, noise="none")
    assert result["success"], result
    assert result["data"]["integrated_power"] == pytest.approx(
        spectrum.power[-1] * (high - low), rel=1e-12
    )


@pytest.mark.parametrize("factor, logarithmic", [(4.0, False), (0.1, True)])
def test_further_rebinning_a_log_spectrum_is_refused_without_mutation(
    band_service, state_manager, factor, logarithmic
):
    assert band_service.rebin_spectrum("m82_aps", 0.1, log=True, output_name="m82_log")[
        "success"
    ]
    # Renormalisation preserves the frequency-bin history and must not bypass
    # the protection against unsafe upstream recombination of variable bins.
    assert band_service.renormalize_spectrum(
        "m82_log", "leahy", output_name="m82_log_leahy"
    )["success"]
    original = _stored(state_manager, "m82_log_leahy")
    attributes = {
        name: deepcopy(getattr(original, name))
        for name in ("freq", "power", "m", "k", "df", "result_identity")
    }
    refused = band_service.rebin_spectrum(
        "m82_log_leahy", factor, log=logarithmic, output_name="unsupported"
    )
    assert not refused["success"], refused
    assert "original" in refused["message"]
    assert "logarithmically" in refused["message"]
    assert not state_manager.has_spectrum_data("unsupported")
    for name, values in attributes.items():
        if name == "result_identity":
            assert original.result_identity == values
        else:
            np.testing.assert_array_equal(getattr(original, name), values)


def test_legacy_post_log_rebin_is_preserved_but_not_used_for_diagnostics(
    grant_session, tmp_path
):
    grant_session.submit(_legacy_round_trip, tmp_path).result()


def _legacy_round_trip(tmp_path):
    from services.project_service import ProjectService
    from services.state_manager import StateManager

    state_manager = StateManager()
    band_service = _create_averaged(state_manager)
    assert band_service.rebin_spectrum("m82_aps", 0.1, log=True, output_name="m82_log")[
        "success"
    ]
    source = _stored(state_manager, "m82_log")
    # Reproduce a historical upstream operation: a second logarithmic rebin
    # can silently overwrite k while retaining an aligned frequency array.
    legacy = source.rebin_log(0.1)
    attach_spectrum_identity(
        legacy,
        operation="rebin_spectrum",
        backend_session_id=state_manager.session_id,
        inputs=source.result_identity["inputs"],
        parameters={"rebin_factor": 0.1, "log": True},
        warnings=[],
        parent=(source.result_identity, "m82_log"),
    )
    state_manager.add_spectrum_data("legacy", legacy)
    identity = deepcopy(legacy.result_identity)
    power = legacy.power.copy()
    path = tmp_path / "legacy-log-rebin.srproj"
    saved = ProjectService(state_manager).save(str(path), grant(path, "write"), {})
    assert saved["success"], saved
    restored = StateManager()
    opened = ProjectService(restored).reopen(str(path), grant(path, "read"))
    assert opened["success"], opened
    restored_product = restored.get_spectrum_data("legacy")
    restored_service = SpectrumService(restored)
    for response in (
        restored_service.band_rms("legacy", 4, 6),
        restored_service.modulation_upper_limit("legacy", min_freq=4, max_freq=6),
    ):
        assert not response["success"], response
        assert "frequency-bin widths are not reliable" in response["message"]
        assert "original" in response["message"]
    np.testing.assert_array_equal(restored_product.power, power)
    assert restored_product.result_identity == identity


@pytest.mark.parametrize(
    "band, message",
    [
        ((6.0, 4.0), "lower"),
        ((5.0, 5.0), "lower"),
        ((40.0, 50.0), "frequency range"),
        ((5.001, 5.002), "no frequency bins"),
    ],
)
def test_band_rms_validates_the_band(band_service, band, message):
    result = band_service.band_rms("m82_aps", *band)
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


def test_band_rms_custom_noise_needs_a_level(band_service):
    result = band_service.band_rms("m82_aps", 4.0, 6.0, noise="custom")
    assert not result["success"]
    assert "level" in result["message"]


# Power spectra only -----------------------------------------------------------


def test_toolkit_refuses_cross_and_dynamical_spectra(m82_pair):
    service = SpectrumService(m82_pair)
    assert service.create_cross_spectrum("ev1", "ev2", dt=0.0625, output_name="cs")[
        "success"
    ]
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
    app.state.state_manager.add_event_data("ev1", observed_window())
    async with client_for(app) as client:
        created = await client.post(
            "/api/spectrum/averaged-power-spectrum",
            json={
                "event_list_name": "ev1",
                "dt": 1 / 64,
                "segment_size": 16.0,
                "norm": "frac",
                "output_name": "aps",
            },
        )
        result_id = created.json()["data"]["result_id"]
        level = await client.post(
            "/api/spectrum/white-noise-level",
            json={"name": "aps", "expected_result_id": result_id},
        )
        assert level.json()["success"], level.json()
        renormalised = await client.post(
            "/api/spectrum/renormalize",
            json={
                "name": "aps",
                "norm": "leahy",
                "output_name": "aps_leahy",
                "expected_result_id": result_id,
            },
        )
        assert renormalised.json()["data"]["norm"] == "leahy"
        subtracted = await client.post(
            "/api/spectrum/subtract-white-noise",
            json={
                "name": "aps",
                "output_name": "aps_sub",
                "expected_result_id": result_id,
            },
        )
        assert subtracted.json()["data"]["white_noise_subtracted"] is True
        rms = await client.post(
            "/api/spectrum/band-rms",
            json={
                "name": "aps",
                "min_freq": 4.0,
                "max_freq": 6.0,
                "expected_result_id": result_id,
            },
        )
        assert rms.json()["data"]["rms"] == pytest.approx(measured_band()[0], rel=1e-12)


@pytest.mark.asyncio
async def test_log_rebin_routes_use_bin_areas_and_refuse_a_modulation_limit():
    """Exercise request parsing, stored identity, and real scientific services."""
    app = scientific_app()
    app.state.state_manager.add_event_data("events", observed_window())
    async with client_for(app) as client:
        created = await client.post(
            "/api/spectrum/averaged-power-spectrum",
            json={
                "event_list_name": "events",
                "dt": 1 / 64,
                "segment_size": 16,
                "norm": "frac",
                "output_name": "aps",
            },
        )
        assert created.json()["success"], created.json()
        rebinned = await client.post(
            "/api/spectrum/rebin",
            json={
                "name": "aps",
                "rebin_factor": 0.1,
                "log": True,
                "output_name": "log",
                "expected_result_id": created.json()["data"]["result_id"],
            },
        )
        assert rebinned.json()["success"], rebinned.json()
        result_id = rebinned.json()["data"]["result_id"]
        integrated = await client.post(
            "/api/spectrum/band-rms",
            json={
                "name": "log",
                "min_freq": 4,
                "max_freq": 6,
                "expected_result_id": result_id,
            },
        )
        assert integrated.json()["success"], integrated.json()
        assert integrated.json()["data"]["integrated_power"] == pytest.approx(
            measured_band([(0.1, True)])[1], rel=1e-12
        )
        refused = await client.post(
            "/api/spectrum/modulation-upper-limit",
            json={
                "name": "log",
                "min_freq": 4,
                "max_freq": 6,
                "expected_result_id": result_id,
            },
        )
        assert refused.status_code == 200
        assert not refused.json()["success"]
        assert "frequency-rebinned" in refused.json()["message"]


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "path, body",
    [
        (
            "/api/spectrum/renormalize",
            {"name": "aps", "norm": "rms", "output_name": "x"},
        ),
        ("/api/spectrum/band-rms", {"name": "aps", "min_freq": -1.0, "max_freq": 2.0}),
        (
            "/api/spectrum/band-rms",
            {"name": "aps", "min_freq": 1.0, "max_freq": 2.0, "noise": "fitted"},
        ),
        (
            "/api/spectrum/subtract-white-noise",
            {"name": "aps", "output_name": "x", "level": -2.0},
        ),
    ],
)
async def test_toolkit_routes_validate_requests(path, body):
    async with client_for(scientific_app()) as client:
        response = await client.post(path, json=body)
    assert response.status_code == 422, response.text


@pytest.mark.parametrize("averaged", [False, True])
def test_lightcurve_handoff_requires_original_result(service, state_manager, averaged):
    first, second = [
        observed_window(pi=band).to_lc(dt=1 / 16) for band in ((0, 64), (64, 256))
    ]
    state_manager.add_lightcurve_data("lc", first)
    _, original = state_manager.copy_lightcurve_data_with_identity("lc")
    run = (
        service.create_averaged_power_spectrum
        if averaged
        else service.create_power_spectrum
    )
    params = {"lightcurve_name": "lc", **({"segment_size": 8.0} if averaged else {})}
    assert run(**params, expected_lightcurve_id=original)["success"]
    state_manager.remove_lightcurve_data("lc")
    state_manager.add_lightcurve_data("lc", second)
    stale = run(**params, expected_lightcurve_id=original)
    assert not stale["success"] and "no longer available" in stale["message"]
    assert run(**params)["success"]
