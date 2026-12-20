"""Stable application contracts for changed public Stingray interfaces."""

import inspect
from functools import lru_cache
import sys
import warnings
import numpy as np
import stingray.utils as stingray_utils
from stingray.fourier import poisson_level
from stingray.gti import check_gtis, create_gti_mask
from stingray.io import FITSTimeseriesReader


def _numba_typing_error():
    try:
        from numba.core.errors import TypingError
    except ImportError:
        return None
    return TypingError


#: The installed ``is_sorted``, kept when the fallback replaces it.
_original_is_sorted = stingray_utils.is_sorted


def _sorted_with_float64_fallback(array):
    """``stingray.utils.is_sorted`` as Stingray 2.2.10 and later define it.

    Numba cannot compile for a long double wider than float64, and numba 0.68
    reports that as ``TypingError``. Stingray 2.2.10 catches it and checks the
    order of the float64 values. Earlier releases catch only
    ``NumbaValueError``, so constructing an ``EventList`` or ``Lightcurve``
    from long double times fails on Linux and Intel macOS. The check reads a
    float64 copy, and the stored times keep their precision. Only the public
    ``is_sorted`` of the installed release is called.
    """
    typing_error = _numba_typing_error()
    try:
        return _original_is_sorted(array)
    except Exception as error:
        if typing_error is None or not isinstance(error, typing_error):
            raise
    return _original_is_sorted(np.asanyarray(array).astype(float))


def _sort_check_rejects_long_double(check):
    typing_error = _numba_typing_error()
    if typing_error is None:
        return False
    try:
        check(np.array([0, 1], dtype=np.longdouble))
    except typing_error:
        return True
    return False


def install_extended_precision_sort_check():
    """Give releases before 2.2.10 the long double fallback of ``is_sorted``.

    Applies only when the installed ``is_sorted`` fails on a long double
    array, and rebinds every module that imported the function by name
    (``stingray.lightcurve``, ``stingray.io``, ``stingray.gti``). Modules
    imported later take the replacement from ``stingray.utils``. Returns
    whether the replacement was installed.
    """
    global _original_is_sorted
    original = stingray_utils.is_sorted
    if original is _sorted_with_float64_fallback:
        return True
    if not _sort_check_rejects_long_double(original):
        return False
    _original_is_sorted = original
    for module in list(sys.modules.values()):
        if getattr(module, "__dict__", {}).get("is_sorted") is original:
            module.is_sorted = _sorted_with_float64_fallback
    return True


def stored_gti(stingray_object, fall_back_to_public=False):
    """The GTI a Stingray object stores, without synthesising one.

    Reading the public ``gti`` property of an object with no stored GTI
    computes ``[[time[0] - dt/2, time[-1] + dt/2]]`` and caches it on the
    object, on every supported release and on Stingray main. Inspection,
    export and copies must not invent or store that interval, so they read the
    backing ``_gti`` attribute, which has no public reader. Every such read
    in the application goes through here. Objects without ``_gti`` give
    ``None``, or their public ``gti`` with ``fall_back_to_public``.
    """
    try:
        return stingray_object._gti
    except AttributeError:
        if fall_back_to_public:
            return getattr(stingray_object, "gti", None)
        return None


def copy_stored_gti(source, target):
    """Give ``target`` a deep copy of the GTI ``source`` stores, or ``None``.

    Writes the backing attribute, as :func:`stored_gti` reads it, so a copy
    with no stored GTI keeps none and its cached mask is left as it is.
    """
    import copy

    target._gti = copy.deepcopy(stored_gti(source))


def event_read_options(fmt, **options):
    if fmt in {"ogip", "hea", "fits"}:
        # New EventList.read forwards kwargs to this reader; these options are
        # not reader arguments. Retain every option the reader does accept.
        parameters = inspect.signature(FITSTimeseriesReader).parameters
        for key in ("high_precision", "skip_checks"):
            if key not in parameters:
                options.pop(key, None)
    return options


def averaged_raw_coherence(spectrum):
    """Raw coherence and its uncertainty as Stingray 2.3 computes them.

    Stingray 2.3's ``AveragedCrossspectrum.raw_coherence``:
    g^2 = max(|C|^2 - b^2, 0) / (P1 P2), with the noise bias b^2 of Ingram
    (2019, MNRAS 489, 3927) for m averages (zero above 500), and the VN97
    uncertainty sqrt(2) g^2 (1 - g^2) / sqrt(g^2 m), floored at 1/m. Where the
    bias exceeds the cross power, g^2 is 0 and the uncertainty is 1/m; the
    phase-lag errors use the same g^2 (:func:`averaged_phase_lag_errors`).

    Older releases differ: 2.2 to 2.2.3 put the number of time bins in place
    of m in the bias, and up to 2.2.10 the bias is dropped where it exceeds
    the cross power, which leaves a finite, too high g^2. The values are
    computed here from the same inputs so that every release agrees.
    """
    if np.any(np.asarray(spectrum.m) < 50):
        warnings.warn(
            "Number of segments used in averaging is significantly low; Gaussian coherence uncertainty estimates may be unreliable."
        )
    cross = np.asarray(spectrum.unnorm_power)
    first = np.asarray(spectrum.pds1.unnorm_power, dtype=float)
    second = np.asarray(spectrum.pds2.unnorm_power, dtype=float)
    first_noise = poisson_level(norm="none", n_ph=spectrum.nphots1)
    second_noise = poisson_level(norm="none", n_ph=spectrum.nphots2)
    averages = np.broadcast_to(np.asarray(spectrum.m, dtype=float), cross.shape)
    bias = np.where(
        averages > 500,
        0.0,
        (first * second - (first - first_noise) * (second - second_noise)) / averages,
    )
    numerator = np.maximum((cross * np.conj(cross)).real - bias, 0.0)
    coherence = numerator / (first * second)
    with np.errstate(invalid="ignore", divide="ignore"):
        error = (
            np.sqrt(2.0) * coherence * (1 - coherence) / np.sqrt(coherence * averages)
        )
    floor = 1.0 / averages
    # Stingray's _apply_low_lim_to_coherence_uncertainty; NaN fails the
    # comparison, so a 0/0 at g^2 = 0 is caught by the first test.
    error = np.where((coherence == 0) | (error < floor), floor, error)
    return coherence, error


#: The phase-lag uncertainty every supported release reports through the app.
AVERAGED_LAG_ERROR_METHOD = (
    "Bendat & Piersol (2011) sqrt((1 - g^2) / (2 g^2 m)), with g^2 the raw "
    "coherence after removing its m-average noise bias, set to 0 (undefined "
    "uncertainty) where the bias exceeds the cross power, as in Stingray 2.3 "
    "(stingray.fourier.error_on_averaged_cross_spectrum)"
)


def averaged_lag_error_method():
    """How averaged phase-lag uncertainties are computed on every release.

    Time-lag errors are the same values divided by 2 pi f. Releases before
    2.3.0 compute them differently inside Stingray;
    :func:`averaged_phase_lag_errors` replaces those values, so the method is
    the same everywhere.
    """
    return AVERAGED_LAG_ERROR_METHOD


def averaged_phase_lag_errors(spectrum):
    """Phase-lag uncertainties as Stingray 2.3 computes them, or ``None``.

    Stingray 2.3 takes them from ``error_on_averaged_cross_spectrum``:
    sigma = sqrt((1 - g^2) / (2 g^2 m)) (Bendat & Piersol 2011), with
    g^2 = max(|C|^2 - b^2, 0) / (P1 P2) and b^2 the noise bias of Ingram
    (2019, MNRAS 489, 3927) for m averages (zero above 500). Where the bias
    exceeds the cross power, g^2 is 0 and the uncertainty is undefined.

    Older releases differ. 2.2 to 2.2.3 use their own ``coherence()``, whose
    bias term takes the number of time bins per segment in place of m.
    2.2.4 to 2.2.10 use the right m but, where the bias exceeds the cross
    power, drop the bias instead of setting g^2 to 0, which gives a finite
    and too small uncertainty. Both are replaced by the 2.3 values here, from
    the same inputs Stingray uses; 2.3.0 and newer return ``None`` and their
    own ``phase_lag`` is used unchanged.
    """
    from packaging.version import Version

    if _release() >= Version("2.3.0"):
        return None
    if getattr(spectrum, "channels_overlap", False):
        # The overlapping-band formula (Ingram 2019 eq. 19) is the same on
        # every release; the application never builds such spectra here.
        return None
    return _stingray_2_3_phase_error(
        np.asarray(spectrum.unnorm_power),
        np.asarray(spectrum.pds1.unnorm_power, dtype=float),
        np.asarray(spectrum.pds2.unnorm_power, dtype=float),
        poisson_level(norm="none", n_ph=spectrum.nphots1),
        poisson_level(norm="none", n_ph=spectrum.nphots2),
        spectrum.m,
    )


def _stingray_2_3_phase_error(cross, first, second, first_noise, second_noise, m):
    """Bendat & Piersol phase error with g^2 clipped at 0, as in Stingray 2.3.

    The ``common_ref=False`` branch of 2.3's ``error_on_averaged_cross_spectrum``:
    g^2 = max(|C|^2 - b^2, 0) / (P1 P2) with the noise bias b^2 of Ingram
    (2019) for m averages (zero above 500), and sqrt((1 - g^2) / (2 g^2 m)),
    which is infinite where g^2 is 0.
    """
    cross = np.asarray(cross)
    averages = np.broadcast_to(np.asarray(m, dtype=float), cross.shape)
    bias = np.where(
        averages > 500,
        0.0,
        (first * second - (first - first_noise) * (second - second_noise)) / averages,
    )
    numerator = np.maximum((cross * np.conj(cross)).real - bias, 0.0)
    coherence = numerator / (first * second)
    with np.errstate(divide="ignore", invalid="ignore"):
        return np.sqrt((1 - coherence) / (2 * coherence * averages))


def _error_on_averaged_cross_spectrum_2_3(
    cross_power,
    seg_power,
    ref_power,
    n_ave,
    seg_power_noise,
    ref_power_noise,
    common_ref=False,
):
    """The installed ``error_on_averaged_cross_spectrum`` with 2.3 phase errors.

    Up to 2.2.10 the function body is the same as in 2.3 except for its
    ``raw_coherence`` call, which keeps |C|^2 where the noise bias exceeds it
    instead of setting g^2 to 0. Only that phase error is replaced; the
    ``common_ref`` branch and the other errors come from the installed release.
    """
    from stingray.fourier import error_on_averaged_cross_spectrum

    real_error, imaginary_error, phase_error, amplitude_error = (
        error_on_averaged_cross_spectrum(
            cross_power,
            seg_power,
            ref_power,
            n_ave,
            seg_power_noise,
            ref_power_noise,
            common_ref=common_ref,
        )
    )
    if not common_ref:
        phase_error = _stingray_2_3_phase_error(
            cross_power,
            np.asarray(seg_power, dtype=float),
            np.asarray(ref_power, dtype=float),
            seg_power_noise,
            ref_power_noise,
            n_ave,
        )
        if np.ndim(phase_error) == 0:
            phase_error = float(phase_error)
    return real_error, imaginary_error, phase_error, amplitude_error


def _legacy_lag_method(cls):
    """Require the actual upstream method and its expected error helper."""
    import types

    function = getattr(cls, "_spectrum_function", None)
    if not (
        isinstance(function, types.FunctionType)
        and "error_on_averaged_cross_spectrum" in function.__code__.co_names
        and "error_on_averaged_cross_spectrum" in function.__globals__
    ):
        raise RuntimeError(
            f"Stingray {_release()}: LagSpectrum._spectrum_function no longer "
            "takes error_on_averaged_cross_spectrum from its module, so the "
            "Stingray 2.3 lag errors cannot be applied"
        )
    return function


def compatible_lag_spectrum(*args, **kwargs):
    """Stingray's LagSpectrum with the lag errors of 2.3 on every release.

    ``LagSpectrum._spectrum_function`` is the same on every supported release;
    only the ``error_on_averaged_cross_spectrum`` it calls differs before
    2.3.0 (see :func:`_error_on_averaged_cross_spectrum_2_3`). Before 2.3.0
    the unchanged upstream method is rebound to a namespace where that name
    resolves to the 2.3 behaviour, for this one construction, as
    :func:`compatible_bispectrum` does. No installed module or class is
    modified and the result is a plain LagSpectrum instance.
    """
    import types
    from packaging.version import Version
    from stingray import varenergyspectrum as module

    if _release() >= Version("2.3.0"):
        return module.LagSpectrum(*args, **kwargs)
    # Private API, reached only on the frozen releases 2.2 to 2.2.10.
    function = _legacy_lag_method(module.LagSpectrum)
    namespace = dict(
        function.__globals__,
        error_on_averaged_cross_spectrum=_error_on_averaged_cross_spectrum_2_3,
    )
    rebound = types.FunctionType(
        function.__code__,
        namespace,
        function.__name__,
        function.__defaults__,
        function.__closure__,
    )
    result = module.LagSpectrum.__new__(module.LagSpectrum)
    result._spectrum_function = types.MethodType(rebound, result)
    try:
        result.__init__(*args, **kwargs)
    finally:
        result.__dict__.pop("_spectrum_function", None)
    return result


#: Why intrinsic coherence is unavailable before Stingray 2.3.0.
INTRINSIC_COHERENCE_UNAVAILABLE = (
    "Intrinsic coherence needs Stingray 2.3.0 or newer. Older releases only "
    "offer estimate_intrinsic_coherence, which has no uncertainty and does not "
    "mark powers too close to the Poisson level as undefined."
)


def averaged_intrinsic_coherence(spectrum, adjust_bias=False):
    """Stingray's intrinsic coherence and VN97 uncertainty, or ``None``.

    The definition is Vaughan & Nowak (1997, ApJ 474, L43) as implemented by
    ``stingray.fourier.intrinsic_coherence`` (2.3.0 and newer)::

        gamma^2 = (|<C>|^2 - b^2) / ((<P1> - N1) (<P2> - N2))

    with the Poisson levels N1, N2 of the unnormalised powers (the mean photon
    counts per segment), the noise bias b^2 of Ingram (2019, MNRAS 489, 3927;
    zero for more than 500 averages), the uncertainty of VN97 eq. 8 (valid for
    high powers and high coherence), NaN where either power is within
    3 sigma of its Poisson level, and 0 (with a NaN uncertainty) where the
    bias exceeds the cross power. ``adjust_bias`` iterates the bias term on
    the coherence itself (Ingram 2019, sec. 5), which is what the deprecated
    ``estimate_intrinsic_coherence`` does.

    Stingray 2.3.1 and newer evaluate the AveragedCrossspectrum method. In
    2.3.0, whose Numba import regression leaves the kernels wrapped in
    ``numpy.vectorize``, the method's array call takes each output dtype from
    the first frequency bin: an integer 0 there (a bias-adjusted bin whose
    bias exceeds the cross power) would truncate every coherence. The same
    module function is therefore evaluated one frequency at a time, with the
    inputs the method would pass. Releases before 2.3.0 return ``None``: the
    application reports intrinsic coherence as unavailable there rather than
    substitute a different estimator.
    """
    from packaging.version import Version

    release = _release()
    if release < Version("2.3.0"):
        return None
    if release >= Version("2.3.1"):
        coherence, uncertainty = spectrum.intrinsic_coherence(adjust_bias=adjust_bias)
        return (
            np.asarray(coherence, dtype=float),
            np.asarray(uncertainty, dtype=float),
        )

    from stingray.fourier import intrinsic_coherence

    cross = np.asarray(spectrum.unnorm_power)
    first = np.asarray(spectrum.pds1.unnorm_power, dtype=float)
    second = np.asarray(spectrum.pds2.unnorm_power, dtype=float)
    first_noise = float(poisson_level(norm="none", n_ph=spectrum.nphots1))
    second_noise = float(poisson_level(norm="none", n_ph=spectrum.nphots2))
    averages = np.broadcast_to(np.asarray(spectrum.m), cross.shape)
    coherence = np.empty(cross.shape, dtype=float)
    uncertainty = np.empty(cross.shape, dtype=float)
    for index in range(cross.size):
        coherence[index], uncertainty[index] = intrinsic_coherence(
            complex(cross[index]),
            float(first[index]),
            float(second[index]),
            first_noise,
            second_noise,
            int(averages[index]),
            return_uncertainty=True,
            adjust_bias=adjust_bias,
        )
    return coherence, uncertainty


def mask_legacy_low_count_rms(spectrum, events, segment_size, warning_list):
    """Backport the 10-photon/segment safety policy absent from older releases."""
    if hasattr(spectrum, "min_phot_per_segment"):
        return
    from stingray.gti import generate_indices_of_segment_boundaries_unbinned

    times = np.asarray(events.time)
    energies = np.asarray(events.energy)
    counts = np.zeros(len(spectrum.energy_intervals), dtype=int)
    segments = 0
    for _, _, first, last in generate_indices_of_segment_boundaries_unbinned(
        times, events.gti, segment_size
    ):
        segments += 1
        values = energies[first:last]
        for index, (low, high) in enumerate(spectrum.energy_intervals):
            counts[index] += np.count_nonzero((values >= low) & (values < high))
    if not segments:
        return
    for index, count in enumerate(counts):
        if count / segments < 10:
            spectrum.spectrum[index] = np.nan
            spectrum.spectrum_error[index] = np.nan
            warning_list.append(
                f"Low count rate in subject band {index + 1}: fewer than 10 ct/segment. RMS estimate is unavailable under the application low-count policy."
            )


def compatible_event_dt(events, dt, *, warn=True):
    """Apply the same instrument-clock rounding on every supported release."""
    resolution = getattr(events, "dt", 0) or 0
    actual = dt
    if np.ndim(resolution) == 0 and np.isfinite(resolution) and resolution > 0:
        actual = float(resolution * max(np.rint(dt / resolution), 1))
        # A small per-bin change can move a boundary by many detector
        # ticks over an observation. Older EventList.to_lc versions do
        # not report this adjustment. Ignore only arithmetic roundoff.
        if warn and not np.isclose(actual, dt, rtol=4 * np.finfo(float).eps, atol=0):
            warnings.warn(
                f"The input event list has a time resolution of {resolution}. Using a multiple as dt ({actual}).",
                UserWarning,
            )
    return actual


def binned_gti_mask(time, intervals, dt, *, epsilon=0.001):
    """Apply Stingray's scalar-dt mask to sorted bin centres without skipping runs."""
    intervals = np.asarray(intervals)
    if len(intervals) > 1:
        # The compiled mask advances at most one interval per sample.
        # Exclude GTIs with no eligible centre from this call only. Keep
        # the caller's full GTI table for exposure and provenance.
        check_gtis(intervals)
        first = np.searchsorted(time, intervals[:, 0] - epsilon * dt + dt / 2)
        past = np.searchsorted(time, intervals[:, 1] + epsilon * dt - dt / 2, side="right")
        intervals = intervals[first < past]
    if not len(intervals):
        return np.zeros(len(time), dtype=bool)
    return create_gti_mask(time, intervals, dt=dt, epsilon=epsilon)


def compatible_event_lightcurve(events, dt, *, budget=None):
    """Check the full elapsed grid before binning at the instrument width."""
    from .analysis_helpers import event_gtis
    from .job_memory import JobMemoryBudget, MIB

    if not np.isfinite(dt) or dt <= 0:
        raise ValueError("dt must be a finite positive number of seconds")
    width = compatible_event_dt(events, dt)
    if not np.isfinite(width) or width <= 0:
        raise ValueError("Cannot represent the requested detector bin width")
    # EventList.to_lc builds the uninterrupted grid before the caller can
    # select complete bins, omit gaps or decimate the display. On RXTE the
    # curve path peaked at 65 bytes/bin and the single FFT at 89 bytes/bin
    # for 262144 bins. Include mask/index arrays and FFT workspace margin.
    intervals = event_gtis(events)
    if budget is None:
        budget = JobMemoryBudget(1).worker_budget_bytes
    with np.errstate(over="ignore"):
        bins = np.ceil((intervals[-1, 1] - intervals[0, 0]) / width)
    if not np.isfinite(bins) or bins > budget // 128:
        raise ValueError(
            f"The light curve including gaps exceeds the working memory budget "
            f"({budget // MIB:,} MiB). Increase dt or select a shorter event time range."
        )
    return events.to_lc(dt=width)


def fft_segment_note(duration, requested, dt):
    """Describe the effective integer-sample FFT window, ignoring numerical roundoff."""
    if np.isclose(duration, requested, rtol=1e-12, atol=0):
        return None
    samples = round(duration / dt)
    return f"FFT segments use {samples} bins ({duration} s), requested {requested} s."


def align_dynamical_windows(spectrum, curve, requested):
    """Match the binned FFT columns to their actual sample windows.

    Stingray can label columns using the requested duration, even when the
    FFT uses a different integer bin count. It also skips empty binned
    segments in the powers while retaining their timestamps.
    """
    from stingray.gti import bin_intervals_from_gtis

    dt = float(curve.dt)
    samples = round(1 / (dt * float(spectrum.df)))
    duration = samples * dt
    if samples < 3 or not np.isclose(duration * spectrum.df, 1, atol=0, rtol=1e-10):
        raise ValueError("Cannot determine the dynamical FFT duration")
    starts, stops = bin_intervals_from_gtis(curve.gti, duration, curve.time, dt=dt)
    starts, stops = np.asarray(starts), np.asarray(stops)
    if not starts.size or np.any(stops - starts != samples):
        raise ValueError("Cannot identify complete dynamical FFT windows")
    if len(starts) != spectrum.dyn_ps.shape[1]:
        # Only event-derived, nonnegative count bins reach this path. Check
        # the count against the actual FFT result before assigning any time.
        keep = np.fromiter(
            (np.any(curve.counts[i:j]) for i, j in zip(starts, stops)),
            dtype=bool, count=len(starts),
        )
        if keep.sum() != spectrum.dyn_ps.shape[1]:
            raise ValueError("Dynamical power columns do not match nonempty windows")
        warnings.warn(f"Excluded {int((~keep).sum())} empty FFT windows. Their times remain gaps.")
        starts = starts[keep]
    note = fft_segment_note(duration, requested, dt)
    if note:
        warnings.warn(note)
    spectrum.time = np.asarray(curve.time)[starts] + (samples - 1) * dt / 2
    spectrum.sample_time = dt
    spectrum.segment_size = spectrum.dt = duration


def rebin_lightcurve_with_standard_errors(lightcurve, factor):
    """Rebin detached inputs with standard errors on both sides of upstream #953."""
    import copy
    from .misc_service import LINEAR_REBIN_NEEDS_VARIANCE_INPUT

    working = copy.copy(lightcurve)
    errors = np.asarray(lightcurve.counts_err, dtype=float)
    if not float(factor).is_integer() and lightcurve.counts.dtype.kind in "iu":
        # Stingray's rebin_data allocates its accumulator with the input
        # dtype. Splitting an odd count would truncate both contributions.
        working.counts = lightcurve.counts.astype(np.longdouble)
    finite = np.abs(errors[np.isfinite(errors)])
    scale = float(np.max(finite)) if finite.size else 1.0
    if scale == 0:
        scale = 1.0
    normalized = errors / scale
    working.counts_err = (
        normalized**2 if LINEAR_REBIN_NEEDS_VARIANCE_INPUT else normalized
    )
    result = working.rebin(f=factor)
    result.counts_err = np.asarray(result.counts_err) * scale
    result.err_dist = lightcurve.err_dist
    return result, LINEAR_REBIN_NEEDS_VARIANCE_INPUT


def _flattened_toeplitz(column, row=None):
    from scipy.linalg import toeplitz

    return toeplitz(np.ravel(column), None if row is None else np.ravel(row))


#: Start of the once-per-session notice that releases with upstream #982 emit
#: the first time any bispectrum is built. It describes the new Fourier
#: default, which the app never uses, so it is not shown to users.
_BISPECTRUM_INTERFACE_NOTICE = r"The stingray bispectrum interface has changed"


def _bispectrum_offers_estimator_choice(cls):
    import inspect

    try:
        return "method" in inspect.signature(cls.__init__).parameters
    except (TypeError, ValueError):
        return False


def _legacy_bispectrum_methods(cls, release):
    """Require the three installed cumulant methods before rebinding them."""
    import types

    names = ("_get_window", "_cumulant3", "_normalize_cumulant3")
    functions = [getattr(cls, name, None) for name in names]
    if not all(isinstance(function, types.FunctionType) for function in functions):
        raise RuntimeError(
            f"Stingray {release}: the Bispectrum methods that the "
            "toeplitz workaround rebinds are missing"
        )
    return names, functions


def compatible_bispectrum(lightcurve, **options):
    """Build the third-order-cumulant Bispectrum on every supported release.

    Releases that include upstream #982 make the direct Fourier estimator
    (Maccarone 2013) the default and ignore ``maxlag``, ``window`` and
    ``scale`` unless ``method="cumulant"`` is requested, so the cumulant
    estimator is named explicitly wherever the constructor offers the choice.

    Stingray 2.2-2.2.2 hand column vectors to scipy.linalg.toeplitz, which
    SciPy 1.17+ treats as a batch instead of flattening (fixed upstream in
    2.2.3). Rebind the unchanged upstream methods to a flattening toeplitz for
    this one construction. No installed module or class is modified and the
    result is a plain Bispectrum instance.
    """
    import types
    import warnings
    import stingray
    from packaging.version import Version
    from stingray import bispectrum as module

    if _bispectrum_offers_estimator_choice(module.Bispectrum):
        with warnings.catch_warnings():
            warnings.filterwarnings(
                "ignore", message=_BISPECTRUM_INTERFACE_NOTICE, category=UserWarning
            )
            return module.Bispectrum(lightcurve, method="cumulant", **options)
    if Version(stingray.__version__) >= Version("2.2.3"):
        return module.Bispectrum(lightcurve, **options)
    # Private API, reached only on the frozen releases 2.2 to 2.2.2.
    names, functions = _legacy_bispectrum_methods(module.Bispectrum, stingray.__version__)
    namespace = dict(vars(module), toeplitz=_flattened_toeplitz)
    result = module.Bispectrum.__new__(module.Bispectrum)
    for name, function in zip(names, functions):
        rebound = types.FunctionType(
            function.__code__,
            namespace,
            function.__name__,
            function.__defaults__,
            function.__closure__,
        )
        setattr(result, name, types.MethodType(rebound, result))
    try:
        result.__init__(lightcurve, **options)
    finally:
        for name in names:
            result.__dict__.pop(name, None)
    return result


@lru_cache(maxsize=1)
def _zhang_coefficient():
    """The Zhang B_k coefficient function: public ``model.B`` where possible.

    ``model.B(k, ...)`` gives the same values as the kernel it wraps, and runs
    compiled whenever Stingray's Numba import worked. Only Stingray 2.3.0 with
    a broken Numba import uses private kernels. Rebind the upstream code in
    a local namespace and retain Python's floating exponent arithmetic in
    the probability term, without enabling the broken Fourier decorator
    or modifying the installed module.
    """
    import stingray
    from packaging.version import Version
    from stingray.deadtime import model
    from stingray.utils import HAS_NUMBA

    if HAS_NUMBA or Version(stingray.__version__) != Version("2.3.0"):
        return model.B
    try:
        from dis import get_instructions
        from types import CodeType, FunctionType

        from numba import njit
        from numba.extending import register_jitable

        # Exact upstream 2.3.0 probability body. Compile, without executing
        # module source, using this interpreter before comparing code shape.
        # The import also preserves Python's module-call bytecode convention.
        probability_source = """import numpy as np
def e_m_x_x_over_factorial(x, m):
    x = float(x)
    if x == 0.0 and m == 0:
        return 1.0
    if m < 50 or (x > 1 and m * max(np.log10(x), 1) < 50):
        return np.exp(-x) * x**m * __INVERSE_FACTORIALS[m]
    return 1.0 / np.sqrt(TWOPI * m) * np.power(x * np.exp(1 - x / m) / m, m) / _stirling_factor(m)
"""

        def probability_code(source):
            return next(
                item for item in compile(
                    source, "<Stingray 2.3.0 Zhang probability>", "exec",
                    dont_inherit=True,
                ).co_consts if isinstance(item, CodeType)
            )

        namespace = dict(vars(model))
        installed_probability = namespace["e_m_x_x_over_factorial"]
        kernels = (
            "_stirling_factor", "_Gn", "_h", "A0", "A_single_k", "_B_raw",
            "_safe_B_single_k",
        )
        if not isinstance(installed_probability, FunctionType) or not all(
            isinstance(namespace[name], FunctionType) for name in kernels
        ):
            return model.B
        expected = probability_code(probability_source)
        installed = installed_probability.__code__
        # Compare actual function semantics, independent of source formatting,
        # docstrings and source availability in a sourceless installation.
        code_fields = (
            "co_names", "co_varnames", "co_argcount", "co_posonlyargcount",
            "co_kwonlyargcount", "co_freevars", "co_cellvars", "co_exceptiontable",
        )
        if any(
            getattr(installed, field) != getattr(expected, field)
            for field in code_fields
        ):
            return model.B
        # Python 3.14 also encodes docstring presence in the function flags
        # and shifts constant indices. Compare executed instructions with
        # resolved operands instead of raw byte offsets or unused metadata.
        docstring_flag = getattr(inspect, "CO_HAS_DOCSTRING", 0)
        if (installed.co_flags & ~docstring_flag) != (expected.co_flags & ~docstring_flag):
            return model.B

        def operations(code):
            return tuple(
                (instruction.opname, instruction.argrepr)
                for instruction in get_instructions(code)
            )

        if operations(installed) != operations(expected):
            return model.B
        inverse_factorials = np.array(namespace["__INVERSE_FACTORIALS"], copy=True)
        stirling_parameters = np.array(namespace["STERLING_PARAMETERS"], copy=True)
        if inverse_factorials.shape != (100,) or stirling_parameters.shape != (4,):
            return model.B
        namespace["__INVERSE_FACTORIALS"] = inverse_factorials
        namespace["STERLING_PARAMETERS"] = stirling_parameters
        namespace["TWOPI"] = float(namespace["TWOPI"])
    except (ImportError, AttributeError, KeyError, OSError, TypeError, ValueError, StopIteration):
        return model.B

    def rebind(name):
        upstream = namespace[name]
        local = FunctionType(
            upstream.__code__, namespace, name, upstream.__defaults__, upstream.__closure__
        )
        namespace[name] = register_jitable(local)

    rebind("_stirling_factor")
    # Python's upstream x**m uses floating power. Numba's integer exponent
    # instead rounds a multiplication sequence, changing the near-zero B_k
    # cancellation residuals. Retain the exact guarded upstream operation
    # order and only specify floating exponents in its two probability paths.
    floating_source = probability_source.replace("x**m", "x**float(m)").replace(
        "/ m, m)", "/ m, float(m))"
    )
    probability = FunctionType(
        probability_code(floating_source), namespace, installed_probability.__name__,
        installed_probability.__defaults__, installed_probability.__closure__,
    )
    namespace["e_m_x_x_over_factorial"] = register_jitable(probability)
    for name in kernels[1:]:
        rebind(name)
    return njit(namespace["_safe_B_single_k"])


def cached_zhang_deadtime_model(
    freqs, dead_time, rate, bin_time, limit_k, background_rate=0.0
):
    """Exact Zhang series with frequency-independent B coefficients cached.

    The unaccelerated 2.3.0 loop recalculates the same expensive B_k at every
    frequency. Keep its physics, summation order, grid and interpolation while
    computing each coefficient once. No installed module is modified.
    """
    from stingray.deadtime import model
    from scipy.interpolate import interp1d

    if rate + background_rate >= 1 / dead_time:
        raise ValueError("Detected rate and dead time describe an unphysical model")
    n = int(max(float(np.max(freqs)), 10)) * 2
    detected = rate + background_rate
    tau = 1 / model.r_in(dead_time, detected)
    coefficient_function = _zhang_coefficient()
    constant = coefficient_function(0, detected, dead_time, bin_time, tau)
    power = np.zeros(n // 2)
    frequencies = np.arange(n // 2, dtype=float)
    for k in range(1, min(n, limit_k)):
        coefficient = coefficient_function(
            k, detected, dead_time, bin_time, tau, limit_k=limit_k
        )
        power += (n - k) / n * coefficient * np.cos(2 * np.pi * frequencies * k / n)
    power += constant
    if background_rate > 0:
        power = (power - 2) * rate / detected + 2
    grid = frequencies / (bin_time * n)
    return interp1d(grid, power, bounds_error=False, fill_value="extrapolate")(freqs)


def correct_pds_deadtime(pds, **options):
    """Use the model's binary64 bin width without altering the measured FFT."""
    import copy
    import stingray
    from packaging.version import Version

    bin_time = float(pds.dt)
    if Version(stingray.__version__) != Version("2.3.0") or stingray.utils.HAS_NUMBA:
        if np.asarray(pds.dt).dtype.itemsize <= np.dtype(float).itemsize:
            return pds.deadtime_correct(**options)
        # The event-clock-compatible FFT can retain a native longdouble dt.
        # Numba cannot type that scalar on extended-precision platforms.
        # Supply only the model's effective binary64 bin width, as used for
        # the displayed Zhang model, preserving the original FFT arrays and
        # the public method's correction of powers and their uncertainties.
        model_input = copy.copy(pds)
        model_input.dt = bin_time
        corrected = model_input.deadtime_correct(**options)
        corrected.dt = pds.dt
        return corrected
    factor = 2 / cached_zhang_deadtime_model(pds.freq, bin_time=bin_time, **options)
    result = copy.deepcopy(pds)
    result.power *= factor
    for attribute in ("unnorm_power", "power_err", "unnorm_power_err"):
        value = getattr(result, attribute, None)
        if value is not None:
            setattr(result, attribute, value * factor)
    return result


def _release():
    import stingray
    from packaging.version import Version

    return Version(stingray.__version__)


def central_power_confidence_limits(preal, n=1, c=0.95, averaged=False):
    """The central c-level interval on a measured power (Stingray 2.3 convention).

    Before 2.3.0, power_confidence_limits returned the one-sided [1 - c, c]
    quantiles and had no averaged option. Both are argument conventions: the
    central interval is the old call at (1 + c) / 2, and an average of n
    powers is the summed result for n * preal divided by n.
    """
    from packaging.version import Version
    from stingray import stats

    if _release() >= Version("2.3.0"):
        limits = stats.power_confidence_limits(
            preal, n=n, c=c, summed_flag=not averaged
        )
    elif averaged:
        limits = stats.power_confidence_limits(preal * n, n=n, c=(1 + c) / 2) / n
    else:
        limits = stats.power_confidence_limits(preal, n=n, c=(1 + c) / 2)
    return float(limits[0]), float(limits[1])


def verified_power_upper_limit(pmeas, n=1, c=0.95, averaged=False):
    """Stingray's upper limit on a signal power, checked against its definition.

    Returns ``(limit, warning)``. The limit is the signal power whose (1 - c)
    quantile equals the measured power (Vaughan et al. 1994), in the same
    convention (summed or averaged over n) as ``pmeas``. Releases differ in
    how they read ``pmeas``: 2.2.9 took an average, other releases before
    2.2.10 a sum, and 2.2.10+ take ``summed_flag``. Below the noise there is no
    solution, and 2.3.0+ define the limit as 0; that rule is applied on every
    release. Any other result that does not solve the equation (the bounded
    solver in 2.2.10 misses low powers) is refused rather than shown.
    """
    from inspect import signature
    from packaging.version import Version
    from scipy import stats as scipy_stats
    from stingray import stats

    summed = float(pmeas) * n if averaged else float(pmeas)
    if summed < scipy_stats.chi2(2 * n).ppf(1 - c):
        return 0.0, (
            "The measured power is below the noise-only threshold for this "
            "confidence, so the upper limit on the signal power is 0. A power "
            "this low is unusual even for pure noise."
        )
    release = _release()
    with warnings.catch_warnings():
        warnings.simplefilter("ignore")
        if "summed_flag" in signature(stats.power_upper_limit).parameters:
            limit = stats.power_upper_limit(summed, n, c, summed_flag=True)
        elif Version("2.2.9") <= release < Version("2.2.10"):
            limit = stats.power_upper_limit(summed / n, n, c) * n
        else:
            limit = stats.power_upper_limit(summed, n, c)
        limit = float(limit)
        quantile = (
            float(scipy_stats.ncx2(2 * n, limit).ppf(1 - c)) if limit > 0 else np.nan
        )
    if not np.isfinite(quantile) or abs(quantile - summed) > 1e-3 * max(summed, 1.0):
        return None, (
            f"Stingray {release}'s upper-limit solver did not converge for this "
            "power, so no limit is reported. Stingray 2.3.0 or newer solves it "
            "reliably."
        )
    return (limit / n if averaged else limit), None


def amplitude_from_signal_power(signal_power, counts, fft_corr=False, nyq_ratio=0.0):
    """The sinusoid amplitude for a signal power, as amplitude_upper_limit computes it.

    a_from_ssig, with Vaughan et al.'s corrections for the average response
    inside an FFT bin (fft_corr) and the sinc fall-off towards Nyquist.
    """
    from stingray import stats

    amplitude = float(stats.a_from_ssig(signal_power, counts))
    if fft_corr:
        amplitude /= np.sqrt(0.773)
    if nyq_ratio > 0:
        angle = np.pi / 2 * nyq_ratio
        amplitude /= np.sin(angle) / angle
    return amplitude


def modulation_upper_limits(
    pmeas, counts, n, c, averaged, fft_corr, nyq_ratio, signal_power
):
    """Amplitude and pulsed-fraction upper limits for a verified signal-power limit.

    On 2.3.0+ these are amplitude_upper_limit and pf_upper_limit themselves;
    older releases call their own power_upper_limit inside them, with the
    conventions verified_power_upper_limit corrects, so the same quantities are
    built from the verified limit.
    """
    from packaging.version import Version
    from stingray import stats

    if _release() >= Version("2.3.0"):
        options = dict(
            n=n, c=c, fft_corr=fft_corr, nyq_ratio=nyq_ratio, summed_flag=not averaged
        )
        with warnings.catch_warnings():
            warnings.simplefilter("ignore")
            amplitude = float(stats.amplitude_upper_limit(pmeas, counts, **options))
            pulsed_fraction = float(stats.pf_upper_limit(pmeas, counts, **options))
        return amplitude, pulsed_fraction
    amplitude = amplitude_from_signal_power(
        signal_power, counts, fft_corr=fft_corr, nyq_ratio=nyq_ratio
    )
    return amplitude, float(stats.pf_from_a(amplitude))


def compatible_modulation_upper_limit(leahy_spectrum, fmin, fmax, c=0.95):
    """Powerspectrum.modulation_upper_limit with the 2.3 conventions on every release.

    Releases before 2.2.10 multiplied an averaged power by m but divided by
    the per-segment photon count, inflating the limit by sqrt(m). Frequency
    rebinning dilutes narrow signals and is deliberately unsupported; m may
    describe temporal averaging only. On 2.3.0+ the method is called directly.
    """
    from packaging.version import Version
    from .spectrum_binning import require_unrebinned_frequencies

    require_unrebinned_frequencies(leahy_spectrum)
    freq = np.asarray(leahy_spectrum.freq, dtype=float)
    power = np.asarray(leahy_spectrum.power, dtype=float)
    mask = freq > 0
    if fmin is not None:
        mask &= freq >= fmin
    if fmax is not None:
        mask &= freq <= fmax
    if not mask.any():
        raise ValueError("There are no frequency bins in this band; widen it")
    index = int(np.flatnonzero(mask)[np.argmax(power[mask])])
    m = np.asarray(leahy_spectrum.m)
    m_peak = int(m if m.size == 1 else m[index])
    nyq_ratio = float(freq[index] / freq.max())
    signal, warning = verified_power_upper_limit(
        power[index], n=m_peak, c=c, averaged=True
    )
    amplitude = None
    if signal is not None:
        if _release() >= Version("2.3.0") and m.size == 1:
            with warnings.catch_warnings():
                warnings.simplefilter("ignore")
                amplitude = float(
                    leahy_spectrum.modulation_upper_limit(fmin=fmin, fmax=fmax, c=c)
                )
        else:
            amplitude = amplitude_from_signal_power(
                signal, leahy_spectrum.nphots, fft_corr=True, nyq_ratio=nyq_ratio
            )
    return {
        "index": index,
        "frequency": float(freq[index]),
        "leahy_power": float(power[index]),
        "m": m_peak,
        "nyq_ratio": nyq_ratio,
        "signal_power_upper_limit": signal,
        "amplitude_upper_limit": amplitude,
        "warning": warning,
    }


def time_segmented_events(events):
    """A detached EventList that Stingray segments by time on every release.

    ``EventList.get_color_evolution`` and ``get_intensity_evolution`` (every
    supported release, unchanged since 2.2.0) cut the photons with
    ``StingrayTimeseries.analyze_segments``. That method has a branch for
    evenly sampled light curves which treats each sample as a bin of width
    ``dt``: ``bin_intervals_from_gtis`` then counts segments in samples and
    sets their edges to ``time[start] - dt / 2`` and ``time[stop - 1] +
    1.5 dt``. For photon arrival times this is wrong; the segments are then
    neither ``segment_size`` long nor aligned with the good-time intervals,
    and ``get_intensity_evolution`` divides the counts by those edges.

    * 2.2.0-2.2.10 take that branch for any ``dt > 0``, which mission event
      lists normally have (the instrument frame time).
    * 2.3.0 and later take it when the median photon separation is within 1%
      of ``dt``, which happens for bright sources observed with a fine clock.

    Both checks read ``dt``; a value of 0 sends every release through
    ``time_intervals_from_gtis``, the branch documented for event lists, with
    segments of exactly ``segment_size`` inside each GTI (or whole GTIs when
    ``segment_size`` is None). The copy is shallow: no photon is changed and
    the caller's EventList keeps its ``dt``. Segment edges and photon counts
    do not depend on ``dt`` in that branch.
    """
    import copy

    working = copy.copy(events)
    working.dt = 0
    return working
