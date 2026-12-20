"""Independent numerical regressions for installed scientific adapters."""

import inspect
import warnings

import numpy as np
import pytest
from astropy.io import fits
from packaging.version import Version
import stingray
from stingray import AveragedCrossspectrum, EventList, Lightcurve
from services.scientific_compatibility import (
    averaged_raw_coherence,
    compatible_bispectrum,
    compatible_event_lightcurve,
    event_read_options,
    mask_legacy_low_count_rms,
)
from services.project_service import encode, decode
from services.io_utility_service import _table_for_object
from tests.mission_rxte import OBSERVATION, observed_window, reference_events
from tests.mission_rxte_timing import timing_events, timing_window
from tests.mission_session import grant, grant_session as grant_session


def _m82_cross():
    first, second = [observed_window(pi=band) for band in ((0, 64), (64, 256))]
    return AveragedCrossspectrum.from_events(
        first, second, dt=1 / 16, segment_size=8, norm="leahy", silent=True,
    )


def _independent_raw(spectrum):
    first, second = spectrum.pds1.unnorm_power, spectrum.pds2.unnorm_power
    c = spectrum.unnorm_power
    m = spectrum.m
    bias = (first * second - (first - spectrum.nphots1) * (second - spectrum.nphots2)) / m if m <= 500 else 0
    numerator = np.maximum(abs(c)**2 - bias, 0)
    coherence = numerator / (first * second)
    error = np.maximum(1 / m, np.sqrt(2 * coherence / m) * (1 - coherence))
    return coherence, error, bias


def test_coherence_bias_uses_averages_not_time_bin_count():
    spectrum = _m82_cross()
    assert spectrum.m == 8 and spectrum.n == 128
    with pytest.warns(UserWarning, match="Number of segments"):
        values, errors = averaged_raw_coherence(spectrum)
    expected, error, bias = _independent_raw(spectrum)
    np.testing.assert_allclose(values, expected, rtol=2e-13, atol=1e-14)
    np.testing.assert_allclose(errors, error, rtol=2e-13)
    first, second = spectrum.pds1.unnorm_power, spectrum.pds2.unnorm_power
    wrong = np.maximum(abs(spectrum.unnorm_power)**2 - bias * spectrum.m / spectrum.n, 0) / (first * second)
    assert not np.allclose(values, wrong)


def test_raw_coherence_is_zero_where_the_noise_bias_exceeds_the_cross_power():
    first, second = [timing_window(detector=detector) for detector in (2, 4)]
    spectrum = AveragedCrossspectrum.from_events(first, second, dt=1/32, segment_size=8, norm="leahy", silent=True)
    values, errors = averaged_raw_coherence(spectrum)
    expected, error, bias = _independent_raw(spectrum)
    masked = abs(spectrum.unnorm_power)**2 <= bias
    assert masked.any() and (~masked).any()
    np.testing.assert_array_equal(values[masked], 0)
    np.testing.assert_array_equal(errors[masked], 1 / spectrum.m)
    np.testing.assert_allclose(values, expected, rtol=2e-13, atol=1e-14)
    np.testing.assert_allclose(errors, error, rtol=2e-13)


def test_raw_coherence_uncertainty_is_never_below_one_over_m():
    source = timing_events()
    first, second = [source.apply_mask((source.detector_id == d) & (source.time >= 0) & (source.time < 1024)) for d in (2, 4)]
    for stream in (first, second):
        stream.gti = np.array([[0, 1024]])
    spectrum = AveragedCrossspectrum.from_events(first, second, dt=1/16, segment_size=1, norm="leahy", silent=True)
    values, errors = averaged_raw_coherence(spectrum)
    expected, error, bias = _independent_raw(spectrum)
    assert spectrum.m > 500 and bias == 0
    np.testing.assert_allclose(values, expected, rtol=2e-13, atol=1e-14)
    np.testing.assert_allclose(errors, error, rtol=2e-13)
    assert np.all(errors >= 1 / spectrum.m)
    # The measured small raw coherences also exercise the finite floor.
    assert np.any(errors == 1 / spectrum.m)
    # The same recorded stream has unit raw coherence in the >500-average
    # no-bias branch. It tests the high-coherence error floor without making
    # an independent-detector inference from a self-comparison.
    self_cross = AveragedCrossspectrum.from_events(first, first, dt=1/16, segment_size=1, norm="leahy", silent=True)
    high, high_error = averaged_raw_coherence(self_cross)
    assert self_cross.m > 500
    np.testing.assert_allclose(high, 1, rtol=2e-13)
    np.testing.assert_array_equal(high_error, 1 / self_cross.m)


def test_raw_coherence_matches_stingray_2_3():
    if Version(stingray.__version__) < Version("2.3.0"):
        pytest.skip("Stingray before 2.3 computes raw coherence differently")
    spectrum = _m82_cross()
    with warnings.catch_warnings():
        warnings.simplefilter("ignore")
        reference, reference_error = spectrum.raw_coherence()
        values, errors = averaged_raw_coherence(spectrum)
    assert np.any(reference == 0) and np.any(reference > 0)
    np.testing.assert_allclose(values, reference, rtol=1e-12, atol=0)
    np.testing.assert_allclose(errors, reference_error, rtol=1e-12, atol=0)


@pytest.mark.parametrize("requested,expected", [(0.5, 1), (1.8, 2), (2, 2)])
def test_instrument_clock_rounding_preserves_input_and_counts(requested, expected):
    events = timing_window(((0, 1),))
    photons = events.time.copy()
    original_tick = events.dt
    with warnings.catch_warnings():
        warnings.simplefilter("ignore")
        lightcurve = compatible_event_lightcurve(events, requested * original_tick)
    assert lightcurve.dt == pytest.approx(expected * original_tick)
    assert lightcurve.counts.sum() == len(photons)
    assert events.dt == original_tick
    np.testing.assert_array_equal(events.time, photons)


def test_old_header_commentary_is_losslessly_exportable_and_project_serializable():
    events = observed_window()
    with fits.open(OBSERVATION) as hdus:
        header = hdus["XTE_SE"].header.copy()
    observed = list(header["COMMENT"])
    assert len(observed) > 1
    # The historical header representation held FITS commentary objects.
    events.header = {"COMMENT": header["COMMENT"], "MISSION": header["TELESCOP"]}
    table = _table_for_object(events, "event_list", preserve_timing_precision=True)
    assert table.meta["header"]["COMMENT"] == observed
    restored = decode(encode(events))
    assert restored.header["COMMENT"] == observed
    assert list(events.header["COMMENT"]) == observed


def test_complete_fits_header_cards_survive_project_codec():
    with fits.open(OBSERVATION) as hdus:
        header = hdus["XTE_SE"].header.copy()
    assert len(header["COMMENT"]) > 1
    restored = decode(encode(header))
    assert restored.tostring() == header.tostring()


def test_reader_options_keep_granted_rmf_and_filter_unsupported_flags(grant_session):
    grant_session.submit(_actual_reader_options).result(timeout=60)


def _actual_reader_options():
    from services.scientific_compatibility import FITSTimeseriesReader
    from services.utility_helpers import open_verified_read_grant
    from tests.test_mission_response import RESPONSE, checked_bounds

    checked_bounds()
    with open_verified_read_grant(str(RESPONSE), grant(RESPONSE, "read")) as retained:
        retained_stream = retained.stream
        options = event_read_options(
            "ogip", rmf_file=retained_stream, high_precision=True, skip_checks=False,
            additional_columns=["PI"],
        )
        parameters = inspect.signature(FITSTimeseriesReader).parameters
        expected = {"rmf_file": retained_stream, "additional_columns": ["PI"]}
        if "high_precision" in parameters:
            expected["high_precision"] = True
        if "skip_checks" in parameters:
            expected["skip_checks"] = False
        assert options == expected
        assert options["rmf_file"] is retained_stream and not retained_stream.closed
    assert event_read_options("ascii.ecsv", high_precision=True) == {"high_precision": True}


def test_legacy_rms_policy_masks_sparse_bands_without_mutating_events():
    from stingray.varenergyspectrum import RmsSpectrum

    events = observed_window()
    times = events.time.copy()
    top = np.ceil(events.energy.max())
    spectrum = RmsSpectrum(events, energy_spec=(top-1, top+1, 2, "lin"), bin_time=.25,
                           segment_size=4, freq_interval=(.25, 1), norm="frac")
    for lo, hi in spectrum.energy_intervals:
        assert np.count_nonzero((events.energy >= lo) & (events.energy < hi)) / 16 < 10
    notes = []
    mask_legacy_low_count_rms(spectrum, events, 4.0, notes)
    assert np.isnan(spectrum.spectrum).all()
    assert np.isnan(spectrum.spectrum_error).all()
    assert len(notes) == (0 if hasattr(spectrum, "min_phot_per_segment") else 2)
    np.testing.assert_array_equal(events.time, times)


@pytest.mark.parametrize("scale", [1.0, 1e150, 1e-150])
def test_lightcurve_rebin_propagates_standard_errors_without_mutating_source(scale):
    from services.scientific_compatibility import rebin_lightcurve_with_standard_errors

    events = observed_window(((0, 4),))
    edges = np.arange(5, dtype=float)
    measured = np.diff(np.searchsorted(events.time, edges))
    errors = np.sqrt(measured)
    source = Lightcurve(edges[:-1] + .5, measured, err=errors * scale,
                        err_dist="gauss", dt=1, gti=[[0, 4]], mjdref=events.mjdref)
    original = source.counts_err.copy()
    result, _ = rebin_lightcurve_with_standard_errors(source, 2.0)
    np.testing.assert_allclose(result.counts, measured.reshape(2, 2).sum(axis=1))
    np.testing.assert_allclose(result.counts_err / scale, np.linalg.norm(errors.reshape(2, 2), axis=1))
    np.testing.assert_array_equal(source.counts_err, original)
    assert result.err_dist == "gauss"


@pytest.mark.parametrize("include_background", [False, True])
def test_cached_deadtime_series_matches_upstream_without_reducing_model_order(include_background):
    from services.scientific_compatibility import cached_zhang_deadtime_model
    from stingray.deadtime.model import non_paralyzable_dead_time_model

    # Real RXTE count-rate and Fourier-grid inputs, with an explicit trial
    # background level equal to the rate of the other measured PI band.
    signal, other = [observed_window(pi=band) for band in ((0,64),(64,256))]
    rate = len(signal.time) / 64
    background = len(other.time)/64 if include_background else 0
    frequencies = np.fft.rfftfreq(64, 1/32)[1:13]
    with warnings.catch_warnings():
        warnings.simplefilter("ignore")
        expected = non_paralyzable_dead_time_model(frequencies, 0.0025, rate, bin_time=0.001, limit_k=10, background_rate=background)
    actual = cached_zhang_deadtime_model(frequencies, 0.0025, rate, 0.001, 10, background)
    np.testing.assert_allclose(actual, expected, rtol=1e-12, atol=1e-12)


def test_deadtime_coefficients_come_from_the_public_function():
    from services.scientific_compatibility import _zhang_coefficient
    from stingray.deadtime import model

    coefficient = _zhang_coefficient()
    if Version(stingray.__version__) == Version("2.3.0") and not stingray.utils.HAS_NUMBA:
        assert coefficient.py_func is model._safe_B_single_k
    else:
        assert coefficient is model.B


def test_sort_check_invalid_measured_time_representation_propagates():
    from services import scientific_compatibility as compatibility

    measured = observed_window().time[:3].astype(object)
    measured[1] = "invalid-mission-time"
    with pytest.raises((ValueError, TypeError)):
        compatibility._sorted_with_float64_fallback(measured)


def _real_bispectrum_input():
    events = observed_window()
    edges = np.arange(257) / 4
    counts = np.diff(np.searchsorted(events.time, edges))
    return events, Lightcurve(edges[:-1]+.125, counts, dt=.25, gti=[[0,64]], mjdref=events.mjdref)


def test_bispectrum_adapter_matches_flattened_upstream_computation():
    from stingray.bispectrum import Bispectrum
    from tests.test_rxte_bispectrum_grid import independent
    from services.scientific_compatibility import _bispectrum_offers_estimator_choice

    events, lightcurve = _real_bispectrum_input()
    options = dict(maxlag=10, scale="unbiased", window="uniform")
    actual = compatible_bispectrum(lightcurve, **options)
    assert type(actual) is Bispectrum
    assert not {"_get_window", "_cumulant3", "_normalize_cumulant3"} & set(vars(actual))
    counts, cumulant, spectrum = independent(events, .25, 10)
    np.testing.assert_array_equal(lightcurve.counts, counts)
    np.testing.assert_allclose(actual.cum3, cumulant, rtol=1e-12, atol=1e-12)
    np.testing.assert_allclose(actual.bispec, spectrum, rtol=1e-12, atol=1e-10)
    if Version(stingray.__version__) >= Version("2.2.3"):
        if _bispectrum_offers_estimator_choice(Bispectrum):
            options["method"] = "cumulant"
        direct = Bispectrum(lightcurve, **options)
        np.testing.assert_allclose(actual.bispec_mag, direct.bispec_mag)
        np.testing.assert_allclose(actual.bispec_phase, direct.bispec_phase)


def test_bispectrum_adapter_requests_the_cumulant_estimator_by_name():
    from stingray.bispectrum import Bispectrum
    from services.analysis_helpers import collect_warnings
    from services.scientific_compatibility import _bispectrum_offers_estimator_choice

    if not _bispectrum_offers_estimator_choice(Bispectrum):
        pytest.skip("Installed public release still offers only the cumulant constructor")
    _, lightcurve = _real_bispectrum_input()
    sink = []
    with collect_warnings(sink):
        result = compatible_bispectrum(lightcurve, maxlag=10, scale="unbiased", window="hamming")
    direct = Bispectrum(lightcurve, method="cumulant", maxlag=10, scale="unbiased", window="hamming")
    np.testing.assert_allclose(result.bispec, direct.bispec)
    assert not [message for message in sink if "interface has changed" in message]


def test_bispectrum_adapter_keeps_the_cumulant_only_call_on_older_releases():
    from stingray.bispectrum import Bispectrum
    from services.scientific_compatibility import _bispectrum_offers_estimator_choice

    if _bispectrum_offers_estimator_choice(Bispectrum) or Version(stingray.__version__) < Version("2.2.3"):
        pytest.skip("Run on the actual cumulant-only public interface in Stingray 2.2.3–2.3.2")
    _, lightcurve = _real_bispectrum_input()
    options = dict(maxlag=10, scale="unbiased", window="hamming")
    result = compatible_bispectrum(lightcurve, **options)
    direct = Bispectrum(lightcurve, **options)
    np.testing.assert_allclose(result.cum3, direct.cum3)
    np.testing.assert_allclose(result.bispec, direct.bispec)


def test_sort_check_replacement_reaches_modules_that_imported_it():
    import sys
    import stingray.utils
    from services import scientific_compatibility as compatibility

    original = stingray.utils.is_sorted
    aliases = [module for module in list(sys.modules.values())
               if getattr(module, "__dict__", {}).get("is_sorted") is original]
    installed = compatibility.install_extended_precision_sort_check()
    if not installed:
        pytest.skip("Actual installed sort check supports this machine's long double")
    assert stingray.utils.is_sorted is compatibility._sorted_with_float64_fallback
    assert all(module.is_sorted is compatibility._sorted_with_float64_fallback for module in aliases)
    times = observed_window().time.astype(np.longdouble)
    assert compatibility._sorted_with_float64_fallback(times)
    assert not compatibility._sorted_with_float64_fallback(times[::-1])
    assert compatibility.install_extended_precision_sort_check() is True


def test_sort_check_is_left_alone_where_long_double_already_works():
    import stingray.utils
    from services import scientific_compatibility as compatibility

    installed_check = stingray.utils.is_sorted
    if installed_check is compatibility._sorted_with_float64_fallback:
        pytest.skip("Actual installed sort check already uses the necessary fallback")
    times = observed_window().time.astype(np.longdouble)
    if compatibility._sort_check_rejects_long_double(installed_check):
        pytest.skip("Actual installed sort check requires the fallback")
    assert installed_check(times)
    assert not compatibility.install_extended_precision_sort_check()
    assert stingray.utils.is_sorted is installed_check


@pytest.mark.parametrize("dtype", [np.longdouble, np.float64, np.int64])
def test_replacement_sort_check_orders_values(dtype):
    from services.scientific_compatibility import _sorted_with_float64_fallback

    # Convert actual arrivals to exact native tick indices for the integer path.
    measured = observed_window()
    times = (measured.time / measured.dt).astype(dtype)
    assert _sorted_with_float64_fallback(times[:0])
    assert _sorted_with_float64_fallback(times[:1])
    assert _sorted_with_float64_fallback(times)
    assert not _sorted_with_float64_fallback(times[::-1])


def test_event_list_keeps_long_double_times_on_every_release():
    measured = reference_events()
    positive = np.flatnonzero(np.diff(measured.time) > 0)
    index = positive[np.argmin(np.diff(measured.time)[positive])]
    # Shift the common epoch by an integral number of seconds to stress
    # extended precision with the original nearest measured photon pair.
    times = measured.time[index:index+2].astype(np.longdouble)
    shifted = times + np.longdouble(1e11)
    events = EventList(time=shifted, gti=[[shifted[0]-1, shifted[-1]+1]])
    assert events.time.dtype == np.longdouble
    np.testing.assert_array_equal(np.diff(events.time), np.diff(shifted))
    if np.finfo(np.longdouble).eps < np.finfo(np.float64).eps:
        assert shifted[1] > shifted[0]


@pytest.fixture
def fresh_zhang_coefficient():
    from services.scientific_compatibility import _zhang_coefficient

    _zhang_coefficient.cache_clear()
    yield _zhang_coefficient
    _zhang_coefficient.cache_clear()


def test_deadtime_kernels_are_compiled_only_on_2_3_0_without_numba(fresh_zhang_coefficient):
    from stingray.deadtime import model

    actual = fresh_zhang_coefficient()
    if Version(stingray.__version__) == Version("2.3.0") and not stingray.utils.HAS_NUMBA:
        assert actual is not model.B
        assert actual.py_func.__code__ is model._safe_B_single_k.__code__
        assert actual.py_func.__globals__ is not vars(model)
        assert actual.py_func.__globals__["e_m_x_x_over_factorial"] is not model.e_m_x_x_over_factorial
        # Use the actual 24-second M82 observation window and the coarsened
        # clock settings of the genuine instrument-bin-width regression.
        # B0 exercises the Stirling term without the long complete model.
        coarse = observed_window(((0, 24),))
        assert len(coarse.time) == 836
        rate = len(coarse.time) / 24
        tau = 1 / model.r_in(0.0001, rate)
        assert actual(0, rate, 0.0001, 0.6, tau, limit_k=20) == model.B(
            0, rate, 0.0001, 0.6, tau, limit_k=20
        )
    else:
        assert actual is model.B
    events = observed_window()
    rate = len(events.time) / 64
    for k in (0, 1, 4):
        assert actual(k, rate, 0.0025, 0.001, 0.01, limit_k=10) == pytest.approx(
            float(model.B(k, rate, 0.0025, 0.001, 0.01, limit_k=10)), rel=1e-12
        )


def test_lag_rebind_refuses_a_method_that_no_longer_reads_the_error_function():
    from stingray.varenergyspectrum import CountSpectrum, LagSpectrum
    from services import scientific_compatibility as compatibility

    # The actual CountSpectrum estimator uses a different calculation, so its
    # private function is a genuine incompatible input for this guard.
    with pytest.raises(RuntimeError, match="no longer takes"):
        compatibility._legacy_lag_method(CountSpectrum)
    if Version(stingray.__version__) < Version("2.3.0"):
        assert compatibility._legacy_lag_method(LagSpectrum) is LagSpectrum._spectrum_function
        source = observed_window()
        product = compatibility.compatible_lag_spectrum(source, energy_spec=(.5, 10, 5, "lin"),
              bin_time=.125, segment_size=8, freq_interval=(.125, 1), ref_band=(2, 4))
        assert type(product) is LagSpectrum
        assert "_spectrum_function" not in vars(product)


def test_bispectrum_rebind_refuses_missing_methods():
    from stingray.bispectrum import Bispectrum
    from services import scientific_compatibility as compatibility

    with pytest.raises(RuntimeError, match="toeplitz workaround"):
        compatibility._legacy_bispectrum_methods(Lightcurve, stingray.__version__)
    if Version(stingray.__version__) < Version("2.2.3"):
        names, methods = compatibility._legacy_bispectrum_methods(Bispectrum, stingray.__version__)
        assert methods == [getattr(Bispectrum, name) for name in names]


def test_stored_gti_never_synthesises_an_interval():
    from services.scientific_compatibility import copy_stored_gti, stored_gti

    source = observed_window()
    events = source.apply_mask(np.arange(len(source.time)))
    events._gti = None  # intentionally remove the observed GTI metadata
    assert stored_gti(events) is None
    assert events._gti is None, "reading must not cache a synthesised GTI"
    # Astropy's real measured GTI table lacks Stingray's private backing field.
    from astropy.table import Table

    explicit = Table({"gti": source.gti})
    explicit.gti = source.gti.copy()
    assert stored_gti(explicit) is None
    np.testing.assert_array_equal(stored_gti(explicit, fall_back_to_public=True), source.gti)
    target = source.apply_mask(np.arange(len(source.time)))
    copy_stored_gti(source, target)
    np.testing.assert_array_equal(target._gti, source.gti)
    assert target._gti is not source._gti
    copy_stored_gti(events, target)
    assert target._gti is None
