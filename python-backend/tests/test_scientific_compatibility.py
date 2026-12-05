"""Independent numerical regressions for cross-version scientific adapters."""

from types import SimpleNamespace

import numpy as np
import pytest
from astropy.io import fits
from stingray import EventList
from services.scientific_compatibility import (
    averaged_raw_coherence,
    compatible_bispectrum,
    compatible_event_lightcurve,
    event_read_options,
    mask_legacy_low_count_rms,
)
from services.project_service import encode, decode
from services.io_utility_service import _table_for_object


def test_coherence_bias_uses_averages_not_time_bin_count():
    p1, p2 = np.array([100.0, 50.0]), np.array([110.0, 60.0])
    c = np.array([80 + 5j, 30 - 2j])
    spectrum = SimpleNamespace(
        m=8,
        n=128,
        nphots1=20,
        nphots2=30,
        unnorm_power=c,
        pds1=SimpleNamespace(unnorm_power=p1),
        pds2=SimpleNamespace(unnorm_power=p2),
    )
    with pytest.warns(UserWarning, match="Number of segments"):
        values, errors = averaged_raw_coherence(spectrum)
    expected = (np.abs(c) ** 2 - (p1 * p2 - (p1 - 20) * (p2 - 30)) / 8) / (p1 * p2)
    np.testing.assert_allclose(values, expected)
    np.testing.assert_allclose(
        errors, np.sqrt(2) * expected * (1 - expected) / np.sqrt(expected * 8)
    )


def test_raw_coherence_is_zero_where_the_noise_bias_exceeds_the_cross_power():
    p1, p2 = np.array([100.0, 100.0]), np.array([100.0, 100.0])
    # Bias (100 * 100 - 80 * 80) / 60 = 60 exceeds |C|^2 = 25 in the second bin.
    c = np.array([90 + 0j, 3 + 4j])
    spectrum = SimpleNamespace(
        m=60,
        nphots1=20,
        nphots2=20,
        unnorm_power=c,
        pds1=SimpleNamespace(unnorm_power=p1),
        pds2=SimpleNamespace(unnorm_power=p2),
    )
    values, errors = averaged_raw_coherence(spectrum)
    assert values[1] == 0
    assert errors[1] == pytest.approx(1 / 60)
    expected = (8100 - 60) / 10000
    assert values[0] == pytest.approx(expected)
    assert errors[0] == pytest.approx(
        np.sqrt(2) * expected * (1 - expected) / np.sqrt(expected * 60)
    )


def test_raw_coherence_uncertainty_is_never_below_one_over_m():
    p1, p2 = np.array([100.0]), np.array([100.0])
    spectrum = SimpleNamespace(
        m=600,
        nphots1=1,
        nphots2=1,
        unnorm_power=np.array([99.99 + 0j]),
        pds1=SimpleNamespace(unnorm_power=p1),
        pds2=SimpleNamespace(unnorm_power=p2),
    )
    values, errors = averaged_raw_coherence(spectrum)
    # Above 500 averages there is no bias; g^2 is so close to 1 that the VN97
    # value falls below the 1/m floor.
    assert values[0] == pytest.approx(0.99980001)
    assert errors[0] == pytest.approx(1 / 600)


def test_raw_coherence_matches_stingray_2_3():
    from packaging.version import Version
    import stingray
    from stingray import AveragedCrossspectrum

    if Version(stingray.__version__) < Version("2.3.0"):
        pytest.skip("Stingray before 2.3 computes raw coherence differently")
    rng = np.random.default_rng(7)
    # Independent Poisson noise: the bias exceeds the cross power in about
    # two thirds of the bins.
    first = np.sort(rng.uniform(0, 512, 8000))
    second = np.sort(rng.uniform(0, 512, 6000))
    with __import__("warnings").catch_warnings():
        __import__("warnings").simplefilter("ignore")
        spectrum = AveragedCrossspectrum.from_events(
            EventList(time=first, gti=[[0, 512]]),
            EventList(time=second, gti=[[0, 512]]),
            dt=1 / 64,
            segment_size=8,
            norm="leahy",
            silent=True,
        )
        reference, reference_error = spectrum.raw_coherence()
        values, errors = averaged_raw_coherence(spectrum)
    assert np.any(reference == 0) and np.any(reference > 0)
    np.testing.assert_allclose(values, reference, rtol=1e-12, atol=0)
    np.testing.assert_allclose(errors, reference_error, rtol=1e-12, atol=0)


@pytest.mark.parametrize("requested,expected", [(0.05, 0.1), (0.18, 0.2), (0.2, 0.2)])
def test_instrument_clock_rounding_preserves_input_and_counts(requested, expected):
    events = EventList(time=np.arange(0.01, 2, 0.02), gti=[[0, 2]], dt=0.1)
    photons = events.time.copy()
    with __import__("warnings").catch_warnings():
        __import__("warnings").simplefilter("ignore")
        lightcurve = compatible_event_lightcurve(events, requested)
    assert lightcurve.dt == pytest.approx(expected)
    assert lightcurve.counts.sum() == len(photons)
    assert events.dt == 0.1
    np.testing.assert_array_equal(events.time, photons)


def test_old_header_commentary_is_losslessly_exportable_and_project_serializable():
    header = fits.Header()
    header["COMMENT"] = "first comment"
    header["COMMENT"] = "second comment"
    events = EventList(time=[1.0, 2.0, 3.0], gti=[[0, 4]])
    events.header = {"COMMENT": header["COMMENT"], "MISSION": "test"}
    table = _table_for_object(events, "event_list", preserve_timing_precision=True)
    assert table.meta["header"]["COMMENT"] == ["first comment", "second comment"]
    restored = decode(encode(events))
    assert restored.header["COMMENT"] == ["first comment", "second comment"]
    assert list(events.header["COMMENT"]) == ["first comment", "second comment"]


def test_complete_fits_header_cards_survive_project_codec():
    header = fits.Header()
    header["COMMENT"] = "first"
    header["COMMENT"] = "second"
    restored = decode(encode(header))
    assert restored.tostring() == header.tostring()


def test_reader_options_keep_granted_rmf_and_filter_unsupported_flags(monkeypatch):
    from services import scientific_compatibility as module

    class Reader:
        def __init__(self, filename, additional_columns=None):
            pass

    monkeypatch.setattr(module, "FITSTimeseriesReader", Reader)
    retained_stream = object()
    options = event_read_options(
        "ogip",
        rmf_file=retained_stream,
        high_precision=True,
        skip_checks=False,
        additional_columns=["PI"],
    )
    assert options == {"rmf_file": retained_stream, "additional_columns": ["PI"]}
    assert event_read_options("ascii.ecsv", high_precision=True) == {
        "high_precision": True
    }


def test_legacy_rms_policy_masks_sparse_bands_without_mutating_events():
    times = np.arange(0.25, 16, 0.5)
    events = EventList(time=times, energy=np.full(len(times), 1.0), gti=[[0, 16]])
    spectrum = SimpleNamespace(
        energy_intervals=[(0.0, 2.0), (2.0, 4.0)],
        spectrum=np.array([0.2, 0.3]),
        spectrum_error=np.array([0.1, 0.1]),
    )
    notes = []
    mask_legacy_low_count_rms(spectrum, events, 4.0, notes)
    assert np.isnan(spectrum.spectrum).all()
    assert np.isnan(spectrum.spectrum_error).all()
    assert len(notes) == 2
    np.testing.assert_array_equal(events.time, times)


@pytest.mark.parametrize("scale", [1.0, 1e150, 1e-150])
def test_lightcurve_rebin_propagates_standard_errors_without_mutating_source(scale):
    from stingray import Lightcurve
    from services.scientific_compatibility import rebin_lightcurve_with_standard_errors

    source = Lightcurve(
        np.arange(0.5, 4),
        [2.0, 3.0, 5.0, 7.0],
        err=np.full(4, 2.0 * scale),
        err_dist="gauss",
        dt=1.0,
        gti=[[0, 4]],
    )
    original = source.counts_err.copy()
    result, _ = rebin_lightcurve_with_standard_errors(source, 2.0)
    np.testing.assert_allclose(result.counts, [5.0, 12.0])
    np.testing.assert_allclose(result.counts_err / scale, np.sqrt([8.0, 8.0]))
    np.testing.assert_array_equal(source.counts_err, original)
    assert result.err_dist == "gauss"


@pytest.mark.parametrize("background", [0.0, 20.0])
def test_cached_deadtime_series_matches_upstream_without_reducing_model_order(
    background,
):
    from services.scientific_compatibility import cached_zhang_deadtime_model
    from stingray.deadtime.model import non_paralyzable_dead_time_model

    freqs = np.linspace(0.5, 10.0, 12)
    with __import__("warnings").catch_warnings():
        __import__("warnings").simplefilter("ignore")
        expected = non_paralyzable_dead_time_model(
            freqs, 0.0025, 100.0, bin_time=0.001, limit_k=10, background_rate=background
        )
    actual = cached_zhang_deadtime_model(freqs, 0.0025, 100.0, 0.001, 10, background)
    np.testing.assert_allclose(actual, expected, rtol=1e-12, atol=1e-12)


def test_bispectrum_adapter_matches_flattened_upstream_computation(monkeypatch):
    import stingray
    from stingray import Lightcurve
    from stingray.bispectrum import Bispectrum

    rng = np.random.default_rng(7)
    lightcurve = Lightcurve(np.arange(256) * 0.25, rng.poisson(20, 256), dt=0.25)
    options = dict(maxlag=10, scale="unbiased", window="hamming")
    reference = compatible_bispectrum(lightcurve, **options)
    # Force the legacy rebinding path on whichever release is installed.
    monkeypatch.setattr(stingray, "__version__", "2.2")
    legacy = compatible_bispectrum(lightcurve, **options)
    assert type(legacy) is Bispectrum
    assert not {"_get_window", "_cumulant3", "_normalize_cumulant3"} & set(vars(legacy))
    np.testing.assert_allclose(legacy.cum3, reference.cum3)
    np.testing.assert_allclose(legacy.bispec_mag, reference.bispec_mag)
    np.testing.assert_allclose(legacy.bispec_phase, reference.bispec_phase)


_INTERFACE_NOTICE = (
    "The stingray bispectrum interface has changed. The default estimator is now "
    "the direct Fourier-decomposition method (Maccarone 2013)"
)


class _EstimatorChoiceBispectrum:
    """Constructor shape of Stingray releases that include upstream #982."""

    calls = []

    def __init__(
        self,
        data=None,
        dt=None,
        gti=None,
        method="fourier",
        maxlag=None,
        window=None,
        scale="biased",
    ):
        import warnings

        warnings.warn(_INTERFACE_NOTICE, UserWarning)
        warnings.warn("Light curve has few counts per bin", UserWarning)
        type(self).calls.append(
            dict(data=data, method=method, maxlag=maxlag, window=window, scale=scale)
        )
        self.method = method


class _CumulantOnlyBispectrum:
    """Constructor shape of Stingray 2.2.3 to 2.3.2 (no estimator choice)."""

    calls = []

    def __init__(self, lc, maxlag=None, window=None, scale="biased"):
        type(self).calls.append(dict(lc=lc, maxlag=maxlag, window=window, scale=scale))


def test_bispectrum_adapter_requests_the_cumulant_estimator_by_name(monkeypatch):
    """Releases with upstream #982 default to the Fourier estimator and ignore
    maxlag, window and scale; the app's bispectrum is the cumulant estimator."""
    from stingray import bispectrum
    from services.analysis_helpers import collect_warnings

    _EstimatorChoiceBispectrum.calls = []
    monkeypatch.setattr(bispectrum, "Bispectrum", _EstimatorChoiceBispectrum)
    sink = []
    with collect_warnings(sink):
        result = compatible_bispectrum(
            "lc", maxlag=10, scale="unbiased", window="hamming"
        )
    assert result.method == "cumulant"
    assert _EstimatorChoiceBispectrum.calls == [
        dict(
            data="lc", method="cumulant", maxlag=10, window="hamming", scale="unbiased"
        )
    ]
    # The once-per-session notice describes a default the app never uses; real
    # scientific advisories raised during construction still reach the user.
    assert not [message for message in sink if "interface has changed" in message]
    assert any("few counts per bin" in message for message in sink)


def test_bispectrum_adapter_keeps_the_cumulant_only_call_on_older_releases(
    monkeypatch,
):
    from stingray import bispectrum

    import stingray

    _CumulantOnlyBispectrum.calls = []
    monkeypatch.setattr(bispectrum, "Bispectrum", _CumulantOnlyBispectrum)
    # 2.2-2.2.2 take the separate toeplitz path; this stub models 2.2.3-2.3.2.
    monkeypatch.setattr(stingray, "__version__", "2.2.10")
    compatible_bispectrum("lc", maxlag=10, scale="unbiased", window="hamming")
    assert _CumulantOnlyBispectrum.calls == [
        dict(lc="lc", maxlag=10, window="hamming", scale="unbiased")
    ]


def _legacy_sort_check(array):
    """Stingray 2.2.9's is_sorted under numba 0.68 on a wide long double."""
    from numba.core.errors import TypingError

    array = np.asanyarray(array)
    if array.dtype == np.longdouble:
        raise TypingError("Unsupported array dtype: float128")
    return bool(np.all(np.diff(array) >= 0))


def test_sort_check_replacement_reaches_modules_that_imported_it(monkeypatch):
    import sys
    import types

    import stingray.utils
    from services import scientific_compatibility as compatibility

    holder = types.ModuleType("legacy_sort_check_holder")
    holder.is_sorted = _legacy_sort_check
    monkeypatch.setitem(sys.modules, holder.__name__, holder)
    monkeypatch.setattr(stingray.utils, "is_sorted", _legacy_sort_check)

    assert compatibility.install_extended_precision_sort_check() is True
    assert stingray.utils.is_sorted is compatibility._sorted_with_float64_fallback
    assert holder.is_sorted is compatibility._sorted_with_float64_fallback
    # A second installation finds the replacement already in place.
    assert compatibility.install_extended_precision_sort_check() is True


def test_sort_check_is_left_alone_where_long_double_already_works(monkeypatch):
    import stingray.utils
    from services import scientific_compatibility as compatibility

    def working(array):
        return bool(np.all(np.diff(np.asarray(array, dtype=float)) >= 0))

    monkeypatch.setattr(stingray.utils, "is_sorted", working)
    assert compatibility.install_extended_precision_sort_check() is False
    assert stingray.utils.is_sorted is working


@pytest.mark.parametrize("dtype", [np.longdouble, np.float64, np.int64])
def test_replacement_sort_check_orders_values(dtype):
    from services.scientific_compatibility import _sorted_with_float64_fallback

    assert _sorted_with_float64_fallback(np.array([], dtype=dtype))
    assert _sorted_with_float64_fallback(np.array([3], dtype=dtype))
    assert _sorted_with_float64_fallback(np.array([1, 2, 2, 5], dtype=dtype))
    assert not _sorted_with_float64_fallback(np.array([1, 5, 2], dtype=dtype))


def test_event_list_keeps_long_double_times_on_every_release():
    base = np.longdouble(5.0e8)
    offsets = np.array([0, 1, 2], dtype=np.longdouble) * np.longdouble(1e-9)
    events = EventList(time=base + offsets, gti=[[base - 1, base + 1]])
    assert events.time.dtype == np.longdouble
    np.testing.assert_array_equal(np.diff(events.time), np.diff(base + offsets))
