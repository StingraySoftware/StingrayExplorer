"""Bounded, phase-coherent photon timing on an explicit observing window.

The adapter uses native Stingray raw folding, EF statistics and unbinned Z2,
but owns the GTI selection, exact-boundary convention and absolute exposure.
Native search helpers reset the phase origin and omit a terminal photon, and
native exposure-corrected folding infers a window from photons. Neither is the
observing-window contract used here.
"""

from collections.abc import Mapping
from bisect import bisect_right
from decimal import Decimal, InvalidOperation, localcontext
from fractions import Fraction
from numbers import Real

import numpy as np
from scipy.special import erfcx, gammaln, logsumexp
from scipy.stats import chi2
from stingray.pulse.pulsar import (
    ef_profile_stat,
    fold_events,
    pulse_phase,
    z_n_events,
)

from . import pulsar_spin, pulsar_calibration, pulsar_refinement, pulsar_arrivals
from .analysis_helpers import collect_warnings
from .pulsar_clock import masked_pulsar_column
from .psd_fit_math import FitCancelled

PULSAR_LIMITS = {
    "max_events": 1_000_000,
    "max_gtis": 1024,
    "max_frequencies": 8192,
    "min_phase_bins": 4,
    "max_phase_bins": 256,
    "max_time_bins": 512,
    "max_harmonics": 16,
    "max_search_work": 100_000_000,
    "max_exposure_work": 50_000_000,
    "min_frequency": 1e-12,
    "max_frequency": 1e6,
}
PULSAR_ALGORITHM = "constant_frequency_explicit_gti_photon_timing_v1"
PULSAR_LIMITATIONS = [
    "Constant frequency in the input time coordinate; no barycentric, orbital or clock correction is performed.",
    "Native numeric times and frequency retain their finite binary values; an explicit reference epoch is an exact decimal number of seconds relative to the input MJD reference.",
    "GTIs are half-open [start, stop). Events outside them are excluded explicitly; the last photon inside a GTI is retained.",
    "Rates use absolute phase exposure in seconds. Square-root count errors are descriptive Poisson standard-error estimates, not finite-count confidence intervals.",
    "Local probabilities are asymptotic homogeneous-Poisson uniform-phase references, withheld for unsupported windows or sparse counts. They do not account for red noise, dead time or a searched frequency range.",
    "Search candidates are sampled grid maxima, not fitted frequencies, frequency uncertainties or calibrated detections.",
]
_KINDS = {
    "fold": "fold",
    "folding": "fold",
    "pulsar_fold": "fold",
    "pulsar_folding": "fold",
    "phaseogram": "phaseogram",
    "pulsar_phaseogram": "phaseogram",
    "search": "search",
    "pulsar_search": "search",
}


def _number(value, label):
    if isinstance(value, (bool, np.bool_)) or not isinstance(value, Real):
        raise ValueError(f"{label} must be a finite real number")
    value = float(value)
    if not np.isfinite(value):
        raise ValueError(f"{label} must be a finite real number")
    return value


def _integer(value, label, low, high):
    if (
        isinstance(value, (bool, np.bool_))
        or not isinstance(value, (int, np.integer))
        or not low <= value <= high
    ):
        raise ValueError(f"{label} must be an integer between {low} and {high}")
    return int(value)


def _frequency(value):
    value = _number(value, "Frequency")
    if not PULSAR_LIMITS["min_frequency"] <= value <= PULSAR_LIMITS["max_frequency"]:
        raise ValueError("Frequency must lie between 1e-12 and 1e6 Hz")
    return value


def _epoch(value):
    if not isinstance(value, str) or not value or len(value) > 200:
        raise ValueError("Reference time must be a bounded decimal string in seconds")
    try:
        decimal = Decimal(value)
        if (
            not decimal.is_finite()
            or not -128 <= decimal.as_tuple().exponent <= 30
            or abs(decimal) > Decimal("1e30")
            or not np.isfinite(float(decimal))
        ):
            raise ValueError
    except (InvalidOperation, ValueError, OverflowError):
        raise ValueError(
            "Reference time must be a finite decimal string in seconds"
        ) from None
    # Decimal's context must not round the declared epoch during canonicalization.
    return str(decimal)


def validate_pulsar_settings(kind, settings, n_events=None, n_gtis=None):
    """Validate scalar controls and conservative allocation/work budgets."""
    if kind not in _KINDS or not isinstance(settings, Mapping):
        raise ValueError("Unsupported Pulsar operation or settings")
    kind = _KINDS[kind]
    allowed = {"reference_time", "nbin", "fdot", "fddot"}
    allowed |= (
        {
            "frequency_min",
            "frequency_max",
            "frequency_count",
            "method",
            "nharm",
            "calibration",
            "refine_peak",
        }
        if kind == "search"
        else {"frequency"}
    )
    if kind == "phaseogram":
        allowed.update({"nt", "measure_arrivals"})
    if set(settings) - allowed:
        raise ValueError("Pulsar settings contain unsupported controls")
    result = {
        "reference_time": None
        if settings.get("reference_time") is None
        else _epoch(settings["reference_time"]),
        "nbin": _integer(settings.get("nbin", 16), "Phase bins", 4, 256),
    }
    for key in ("fdot", "fddot"):
        value = _number(settings.get(key, 0), key)
        if value:
            result[key] = value
    if kind == "search":
        low = _frequency(settings.get("frequency_min"))
        high = _frequency(settings.get("frequency_max"))
        if high <= low:
            raise ValueError("Maximum frequency must be greater than minimum frequency")
        count = _integer(
            settings.get("frequency_count", 256), "Frequency count", 2, 8192
        )
        frequencies = np.linspace(low, high, count)
        if not np.all(np.diff(frequencies) > 0):
            raise ValueError("The frequency grid must remain strictly increasing")
        method = settings.get("method", "epoch_folding")
        if method not in {"epoch_folding", "z2_n", "h_test"}:
            raise ValueError("Search method must be epoch_folding, z2_n or h_test")
        nharm = _integer(settings.get("nharm", 2), "Harmonics", 1, 16)
        if not isinstance(settings.get("refine_peak", False), bool):
            raise ValueError("Peak refinement requires a boolean setting")
        if settings.get("refine_peak"):
            if method != "z2_n":
                raise ValueError(
                    "Peak refinement requires the unbinned Z squared n statistic"
                )
            if (
                n_events is not None
                and n_events * nharm * 70 > PULSAR_LIMITS["max_search_work"]
            ):
                raise ValueError(
                    "Reduce harmonics or events to stay within the refinement budget"
                )
            result["refine_peak"] = True
        if "calibration" in settings:
            from models.pulsar import SearchCalibration

            config = SearchCalibration.model_validate(settings["calibration"])
            work = config.simulations * count
            if work > 100_000 or (
                n_events is not None
                and work * n_events * (nharm if method != "epoch_folding" else 1)
                > PULSAR_LIMITS["max_search_work"]
            ):
                raise ValueError(
                    "Reduce simulations, grid or event count to stay within the calibration work budget"
                )
            result["calibration"] = config.model_dump()
        result.update(
            frequency_min=low,
            frequency_max=high,
            frequency_count=count,
            method=method,
            nharm=nharm,
        )
    else:
        result["frequency"] = _frequency(settings.get("frequency"))
        count, method, nharm = 1, "epoch_folding", 1
    if kind == "phaseogram":
        if not isinstance(settings.get("measure_arrivals", False), bool):
            raise ValueError("Measuring arrival times requires a boolean setting")
        if settings.get("measure_arrivals"):
            result["measure_arrivals"] = True
        result["nt"] = _integer(settings.get("nt", 32), "Time bins", 1, 512)
    if n_events is not None:
        n_events = _integer(n_events, "Input events", 0, PULSAR_LIMITS["max_events"])
        if (
            n_events * count * (nharm if method != "epoch_folding" else 1)
            > PULSAR_LIMITS["max_search_work"]
        ):
            raise ValueError(
                "The Pulsar event-frequency-harmonic work budget is exceeded"
            )
    if n_gtis is not None:
        n_gtis = _integer(n_gtis, "GTI count", 1, PULSAR_LIMITS["max_gtis"])
        time_multiplier = result.get("nt", 1)
        if (
            count * n_gtis * result["nbin"] * time_multiplier
            > PULSAR_LIMITS["max_exposure_work"]
        ):
            raise ValueError("The Pulsar GTI phase-exposure work budget is exceeded")
    return result


def _rational(value):
    if isinstance(value, Fraction):
        return value
    if isinstance(value, (int, np.integer)):
        return Fraction(int(value))
    return Fraction(*value.as_integer_ratio())


def _offsets(values, reference):
    """Subtract a split decimal epoch before multiplying by frequency."""
    high = float(Decimal(reference))
    low = float(Fraction(Decimal(reference)) - Fraction.from_float(high))
    values = np.asarray(values, dtype=np.longdouble)
    difference = values - high
    virtual = values - difference
    error = (values - (difference + virtual)) + (virtual - high)
    offsets = difference + (error - low)
    if not np.isfinite(offsets).all():
        raise ValueError("Relative times are not finitely representable")
    return np.asarray(offsets, dtype=float)


def _native_decimal(value):
    ratio = _rational(value)
    # Finite native binary values have a power-of-two denominator. A bounded
    # local context preserves every native bit instead of narrowing float128.
    precision = len(str(abs(ratio.numerator))) + ratio.denominator.bit_length() + 4
    with localcontext() as context:
        context.prec = precision
        return str(Decimal(ratio.numerator) / Decimal(ratio.denominator))


def prepare_pulsar_data(times, gti, reference_time=None):
    """Detach, validate and explicitly select a half-open observing window."""
    if masked_pulsar_column(times) or masked_pulsar_column(gti):
        raise ValueError("Pulsar input times and GTIs cannot contain masks")
    if times is None:
        times = np.array([], dtype=float)
    raw = np.asarray(times)
    if raw.ndim != 1 or raw.dtype.kind not in "fiu" or not np.isfinite(raw).all():
        raise ValueError("Event times must be a finite one-dimensional numeric array")
    if len(raw) > PULSAR_LIMITS["max_events"]:
        raise ValueError("The Pulsar input event budget is exceeded")
    if gti is None:
        raise ValueError(
            "Explicit GTIs are required; exposure is not inferred from photons"
        )
    intervals = np.asarray(gti)
    if (
        intervals.ndim != 2
        or intervals.shape[1:] != (2,)
        or intervals.dtype.kind not in "fiu"
        or not 1 <= len(intervals) <= PULSAR_LIMITS["max_gtis"]
        or not np.isfinite(intervals).all()
        or np.any(intervals[:, 1] <= intervals[:, 0])
        or np.any(intervals[1:, 0] < intervals[:-1, 1])
    ):
        raise ValueError(
            "GTIs must be finite ordered nonoverlapping positive intervals"
        )
    if raw.dtype.kind in "iu" and np.any(np.abs(raw.astype(np.longdouble)) > 2**53):
        raise ValueError("Integer event times exceed the exact float64 timing range")
    if intervals.dtype.kind in "iu" and np.any(
        np.abs(intervals.astype(np.longdouble)) > 2**53
    ):
        raise ValueError("Integer GTIs exceed the exact float64 timing range")
    merged = [intervals[0].copy()]
    for start, stop in intervals[1:]:
        if start == merged[-1][1]:
            merged[-1][1] = stop
        else:
            merged.append(np.array([start, stop], dtype=intervals.dtype))
    intervals = np.asarray(merged)
    epoch = (
        _epoch(reference_time)
        if reference_time is not None
        else _native_decimal(intervals[0, 0])
    )
    epoch = _epoch(epoch)
    indices = np.searchsorted(intervals[:, 0], raw, side="right") - 1
    selected = (indices >= 0) & (raw < intervals[np.maximum(indices, 0), 1])
    values = np.sort(raw[selected], kind="stable")
    offsets = _offsets(values, epoch)
    gti_offsets = _offsets(intervals, epoch)
    if np.any(gti_offsets[:, 1] <= gti_offsets[:, 0]):
        raise ValueError("GTI duration is lost at the declared reference epoch")
    notes = []
    if np.count_nonzero(~selected):
        notes.append(
            f"Excluded {np.count_nonzero(~selected)} input photons outside the half-open GTI union."
        )
    if not len(values):
        notes.append(
            "No photons lie inside the declared observing window; profiles contain zero counts."
        )
    return {
        "times": values.copy(),
        "time_offsets": offsets,
        "gti": intervals.copy(),
        "gti_offsets": gti_offsets,
        "reference_time": epoch,
        "reference_fraction": Fraction(Decimal(epoch)),
        "input_summary": {
            "input_event_count": int(len(raw)),
            "selected_event_count": int(len(values)),
            "excluded_event_count": int(len(raw) - len(values)),
            "gti_count": int(len(intervals)),
            "input_gti_count": int(len(np.asarray(gti))),
            "gti_convention": "[start, stop)",
            "reference_time": epoch,
            "observed_duration": float(np.sum(np.diff(gti_offsets, axis=1))),
            "elapsed_duration": float(gti_offsets[-1, 1] - gti_offsets[0, 0]),
            "input_sorted": bool(np.all(raw[1:] >= raw[:-1])),
        },
        "warnings": notes,
    }


def phase_values(offsets, frequency, derivatives=()):
    """Native pulse phases after callers have subtracted the declared epoch."""
    values = np.asarray(offsets, dtype=float)
    result = np.asarray(
        pulse_phase(values, _frequency(frequency), *derivatives), dtype=float
    )
    # A small negative phase can round to exactly 1 after native floor
    # subtraction. Keep it on the upper side; exact histogram boundaries are
    # subsequently resolved from the original native time and decimal epoch.
    result[result == 1] = np.nextafter(1.0, 0.0)
    if not np.isfinite(result).all() or np.any((result < 0) | (result >= 1)):
        raise ValueError("Pulse phases are not finitely representable in [0, 1)")
    return result


def _phase_precision(data, frequency, nbin):
    span = max(1.0, float(np.max(np.abs(data["gti_offsets"]))))
    bound = frequency
    if data.get("derivatives"):
        a, b = data["derivatives"]
        bound += span * (abs(a) + span * abs(b))
    error = 16 * np.finfo(float).eps * span * bound
    if not np.isfinite(error) or error * nbin > 1e-4:
        raise ValueError(
            "The reference epoch and frequency exceed the phase precision budget; choose a nearby epoch"
        )
    return error


def _exact_phase(time, frequency, reference, derivatives=()):
    return (
        pulsar_spin.turns(
            _rational(time) - reference, _rational(frequency), derivatives
        )
        % 1
    )


def _phases(data, frequency, nbin):
    error = _phase_precision(data, frequency, nbin)
    phases = phase_values(data["time_offsets"], frequency, data.get("derivatives", ()))
    # Histogram boundaries require exact binary-time / decimal-epoch membership.
    scaled = phases * nbin
    near = np.abs(scaled - np.rint(scaled)) <= max(
        32 * np.finfo(float).eps, error * nbin
    )
    for index in np.flatnonzero(near):
        phase = _exact_phase(
            data["times"][index],
            frequency,
            data["reference_fraction"],
            data.get("derivatives", ()),
        )
        value = float(phase)
        if value == 1:
            value = np.nextafter(1.0, 0.0)
        phases[index] = value
    return phases, near


def histogram_profile(offsets, frequency, nbin):
    """Raw native-offset phase histogram (independent of observing exposure)."""
    nbin = _integer(nbin, "Phase bins", 4, 256)
    return np.histogram(phase_values(offsets, frequency), np.linspace(0, 1, nbin + 1))[
        0
    ]


def _exposure_fraction(intervals, frequency, nbin, reference=Fraction(0)):
    """Integrate complete cycles and residual phase arcs, with exact endpoints."""
    result = np.zeros(nbin, dtype=float)
    f = _rational(frequency)
    edges = [Fraction(i, nbin) for i in range(nbin + 1)]
    for start, stop in intervals:
        first = (_rational(start) - reference) * f
        length = (_rational(stop) - _rational(start)) * f
        complete = length.numerator // length.denominator
        residual = length - complete
        result += float(Fraction(complete, nbin) / f)
        phase = first % 1
        if not residual:
            continue
        end = phase + residual
        arcs = [(phase, min(end, Fraction(1)))]
        if end > 1:
            arcs.append((Fraction(0), end - 1))
        for left, right in arcs:
            first_bin = int(left * nbin)
            scaled_right = right * nbin
            last_bin = (scaled_right.numerator - 1) // scaled_right.denominator
            if first_bin == last_bin:
                result[first_bin] += float((right - left) / f)
            else:
                # Add the exact boundary intersections and the identical
                # complete-bin contributions in their original arc order.
                result[first_bin] += float((edges[first_bin + 1] - left) / f)
                if first_bin + 1 < last_bin:
                    result[first_bin + 1 : last_bin] += float(edges[1] / f)
                result[last_bin] += float((right - edges[last_bin]) / f)
    if not np.isfinite(result).all():
        raise ValueError("Phase exposure is not finitely representable")
    return result


def phase_exposure(gti_offsets, frequency, nbin):
    """Absolute seconds per phase bin over supplied relative GTI intervals."""
    return _exposure_fraction(
        np.asarray(gti_offsets),
        _frequency(frequency),
        _integer(nbin, "Phase bins", 4, 256),
    )


def _native_call(function, *args, **kwargs):
    caught = []
    try:
        with collect_warnings(caught):
            result = function(*args, **kwargs)
    except Exception as error:
        error.warnings = list(dict.fromkeys([*getattr(error, "warnings", []), *caught]))
        raise
    return result, caught


def _window(data, frequency, nbin, clipped=None, cancel_check=None):
    if data.get("derivatives"):
        return pulsar_spin.exposure(
            data["relative_gtis"] if clipped is None else clipped,
            frequency,
            nbin,
            data["derivatives"],
            lambda: _cancel(cancel_check),
        )
    if clipped is not None:
        return _exposure_fraction(clipped, frequency, nbin)
    return _exposure_fraction(data["gti"], frequency, nbin, data["reference_fraction"])


def _phase_counts(data, frequency, phases, near, bins):
    nbin = len(bins) - 1
    corrected = np.histogram(phases, bins)[0]
    # A rounded float phase can lie exactly on a bin edge. Determine those bin
    # indices rationally rather than rounding the rational phase back to float.
    for index in np.flatnonzero(near):
        exact = _exact_phase(
            data["times"][index],
            frequency,
            data["reference_fraction"],
            data.get("derivatives", ()),
        )
        actual = min(nbin - 1, int(exact * nbin))
        rounded = min(
            nbin - 1, int(np.searchsorted(bins, phases[index], side="right") - 1)
        )
        if actual != rounded:
            corrected[rounded] -= 1
            corrected[actual] += 1
    return corrected


def _profile(data, frequency, nbin, *, native=True, cancel_check=None):
    phases, near = _phases(data, frequency, nbin)
    bins = np.linspace(0, 1, nbin + 1)
    calls = ["stingray.pulse.pulsar.pulse_phase"]
    messages = []
    if len(phases) >= 2 and native:
        (_, native, _), caught = _native_call(
            fold_events,
            data["time_offsets"],
            frequency,
            *data.get("derivatives", ()),
            nbin=nbin,
            ref_time=0,
            expocorr=False,
            gti=data["gti_offsets"],
        )
        messages.extend(caught)
        counts = np.asarray(native, dtype=np.int64)
        calls.append("stingray.pulse.pulsar.fold_events")
    else:
        counts = np.histogram(phases, bins)[0]
    corrected = _phase_counts(data, frequency, phases, near, bins)
    if not np.array_equal(counts, corrected):
        counts = corrected
        messages.append(
            "Exact binary-time/decimal-epoch phase-boundary correction was applied to the native raw histogram."
        )
    exposure = _window(data, frequency, nbin, cancel_check=cancel_check)
    if np.any(counts < 0) or int(np.sum(counts)) != len(phases):
        raise ValueError("Folding did not retain every selected photon")
    return counts, exposure, phases, calls, messages


def pulsar_profile(data, frequency, nbin):
    """Pure deterministic profile verification without native folding/search."""
    counts, exposure, phases, _, _ = _profile(data, frequency, nbin, native=False)
    return counts, exposure, phases


def _rates(counts, exposure):
    valid = exposure > 0
    if np.any((counts > 0) & ~valid):
        raise ValueError("A counted phase bin has no representable exposure")
    rate = np.zeros_like(exposure, dtype=float)
    error = np.zeros_like(exposure, dtype=float)
    np.divide(counts, exposure, out=rate, where=valid)
    np.divide(np.sqrt(counts), exposure, out=error, where=valid)
    if not np.isfinite(rate).all() or not np.isfinite(error).all():
        raise ValueError("Phase rates and errors are not finitely representable")
    return rate, error, valid


def _uniform(exposure):
    mean = float(np.mean(exposure))
    return bool(
        mean > 0 and np.max(np.abs(exposure - mean)) <= 64 * np.finfo(float).eps * mean
    )


def _continuous_uniform(data, frequency):
    if data.get("derivatives"):
        return False
    # This sufficient condition is deliberately stronger than equal exposure
    # in a finite number of phase bins. The latter is insufficient for Z2.
    f = _rational(frequency)
    return all(
        ((_rational(stop) - _rational(start)) * f).denominator == 1
        for start, stop in data["gti"]
    )


def _probability(statistic, counts, exposure, method, nharm, continuous_uniform):
    total = int(np.sum(counts))
    if not total:
        return None, None, "unavailable_no_photons"
    if method == "h_test":
        return None, None, "unavailable_adaptive_harmonics"
    uniform = _uniform(exposure) if method == "epoch_folding" else continuous_uniform
    if not uniform:
        return None, None, "unavailable_nonuniform_phase_exposure"
    if (method == "epoch_folding" and total / len(counts) < 10) or (
        method == "z2_n" and total < 50
    ):
        return None, None, "unavailable_sparse_asymptotic_reference"
    degrees = len(counts) - 1 if method == "epoch_folding" else 2 * nharm
    probability = float(chi2.sf(statistic, degrees))
    log_probability = float(chi2.logsf(statistic, degrees))
    if not np.isfinite(log_probability):
        log_probability = chi_square_log_survival(statistic, degrees)
    return (
        probability,
        log_probability if np.isfinite(log_probability) else None,
        "asymptotic_uniform_poisson_reference",
    )


def chi_square_log_survival(statistic, degrees):
    """Integer-degree chi-square log tail without linear-tail underflow.

    The Gamma recurrence is finite for integer/half-integer shape. The base
    half-integer term uses erfcx, preserving a finite log even for strong pulses.
    """
    statistic = _number(statistic, "Chi-square statistic")
    degrees = _integer(degrees, "Chi-square degrees", 1, 512)
    if statistic < 0:
        raise ValueError("Chi-square statistic cannot be negative")
    if statistic == 0:
        return 0.0
    x = statistic / 2
    if x == 0:
        return 0.0
    if degrees % 2 == 0:
        indices = np.arange(degrees // 2, dtype=float)
        return float(-x + logsumexp(indices * np.log(x) - gammaln(indices + 1)))
    terms = [float(np.log(erfcx(np.sqrt(x))) - x)]
    for index in range(degrees // 2):
        shape = index + 0.5
        terms.append(float(shape * np.log(x) - x - gammaln(shape + 1)))
    return float(logsumexp(terms))


def _inference(probabilities, logs, statuses, method="epoch_folding"):
    return {
        "local_p_values": probabilities,
        "local_log_p_values": logs,
        "local_probability_status": statuses,
        "global_p_value": None,
        "global_probability_status": "unavailable_without_search_calibration",
        "null_model": "homogeneous_poisson_with_uniform_phase_exposure",
        "approximation": "no_local_reference"
        if method == "h_test"
        else "asymptotic_chi_square",
        "independent_trials": None,
        "interpretation": "Descriptive candidate statistics; no calibrated searched-range detection probability is claimed.",
    }


def evaluate_pulsar_inference(
    statistics,
    count_profiles,
    exposure_profiles,
    method="epoch_folding",
    nharm=1,
    continuous_uniform=None,
):
    """Reconstruct probability claims from persisted sufficient statistics."""
    statistics = np.atleast_1d(statistics)
    counts = np.atleast_2d(count_profiles)
    exposure = np.atleast_2d(exposure_profiles)
    if len(statistics) != len(counts) or counts.shape != exposure.shape:
        raise ValueError("Probability sufficient-statistic shapes disagree")
    flags = (
        np.zeros(len(statistics), dtype=bool)
        if continuous_uniform is None
        else np.asarray(continuous_uniform, dtype=bool)
    )
    if flags.shape != statistics.shape:
        raise ValueError("Continuous phase-uniformity flags disagree")
    rows = [
        _probability(float(statistic), count, window, method, nharm, bool(flag))
        for statistic, count, window, flag in zip(
            statistics, counts, exposure, flags, strict=True
        )
    ]
    return _inference(
        [row[0] for row in rows],
        [row[1] for row in rows],
        [row[2] for row in rows],
        method,
    )


def continuous_phase_uniform(data, frequency):
    """Sufficient exact full-cycle condition for an unbinned uniform null."""
    return _continuous_uniform(data, frequency)


def _cancel(cancel_check):
    if cancel_check is not None and cancel_check():
        raise FitCancelled("Pulsar analysis cancelled")


def _start(kind, times, gti, settings):
    normalized = validate_pulsar_settings(kind, settings)
    data = prepare_pulsar_data(times, gti, normalized["reference_time"])
    validate_pulsar_settings(
        kind,
        normalized,
        len(np.asarray(times)) if times is not None else 0,
        len(data["gti"]),
    )
    normalized["reference_time"] = data["reference_time"]
    if derivatives := pulsar_spin.coefficients(normalized):
        data["derivatives"] = derivatives
        data["relative_gtis"] = [
            (
                _rational(a) - data["reference_fraction"],
                _rational(b) - data["reference_fraction"],
            )
            for a, b in data["gti"]
        ]
        pulsar_spin.validate_model(normalized, data["relative_gtis"])
    _phase_precision(
        data,
        normalized.get("frequency", normalized.get("frequency_max")),
        normalized["nbin"],
    )
    return data, normalized


def validate_pulsar_request(kind, times, gti, settings):
    """Bounded source/phase-precision preflight without calculating a product."""
    data, effective = _start(kind, times, gti, settings)
    normalized_kind = _KINDS[kind]
    frequency = effective.get("frequency", effective.get("frequency_max"))
    _phase_precision(data, frequency, effective["nbin"])
    if normalized_kind == "search" and not len(data["times"]):
        raise ValueError(
            "A frequency search requires at least one photon inside the GTIs"
        )
    if normalized_kind == "phaseogram":
        phaseogram_time_edges(data, effective["nt"])
    return {"settings": effective, "input_summary": data["input_summary"]}


def phaseogram_time_edges(data, nt):
    """Relative binary axis with outer edges rounded outwards over the full GTI."""
    nt = _integer(nt, "Time bins", 1, 512)
    first = _rational(data["gti"][0, 0]) - data["reference_fraction"]
    last = _rational(data["gti"][-1, 1]) - data["reference_fraction"]
    start, stop = float(first), float(last)
    if _rational(start) > first:
        start = np.nextafter(start, -np.inf)
    if _rational(stop) < last:
        stop = np.nextafter(stop, np.inf)
    edges = np.linspace(start, stop, nt + 1)
    if not np.all(np.isfinite(edges)) or not np.all(np.diff(edges) > 0):
        raise ValueError("Phaseogram time bins are not strictly representable")
    return edges


def algorithm(settings):
    return (
        "polynomial_spin_explicit_gti_photon_timing_v1"
        if pulsar_spin.coefficients(settings)
        else PULSAR_ALGORITHM
    )


def limitations(settings):
    notes = list(PULSAR_LIMITATIONS)
    if pulsar_spin.coefficients(settings):
        notes[0] = (
            "Fixed frequency derivatives in the input clock. No barycentric, orbital or clock correction is performed."
        )
    if settings.get("method") == "h_test":
        notes[-2] = (
            "Adaptive harmonic selection has no fixed-order chi-square probability. Optional search calibration repeats the selection for every realization."
        )
    if "calibration" in settings:
        notes[-1] = (
            "Candidates are sampled grid maxima. Calibration applies only to the maximum over this prespecified grid."
        )
    if settings.get("refine_peak"):
        notes[-1] = (
            "The candidate table retains the sampled grid. The separate fit is local to the highest peak."
        )
    return notes


def _base(kind, data, settings):
    return {
        "algorithm": algorithm(settings),
        "kind": kind,
        "settings": settings,
        "input_summary": data["input_summary"],
        "warnings": list(data["warnings"]),
        "limitations": limitations(settings),
        "public_api_calls": [],
        "candidates": [],
    }


def compute_pulsar_fold(
    times, gti, settings, cancel_check=None, progress_callback=None
):
    """Raw profile, absolute exposure and descriptive local EF reference."""
    data, effective = _start("fold", times, gti, settings)
    _cancel(cancel_check)
    nbin, frequency = effective["nbin"], effective["frequency"]
    counts, exposure, _, calls, notes = _profile(
        data, frequency, nbin, cancel_check=cancel_check
    )
    rate, error, valid = _rates(counts, exposure)
    statistic = float(ef_profile_stat(counts)) if np.sum(counts) else 0.0
    probability = _probability(statistic, counts, exposure, "epoch_folding", 1, False)
    result = _base("fold", data, effective)
    edges = np.linspace(0, 1, nbin + 1)
    result["arrays"] = {
        "phase_edges": edges,
        "phase_centers": (edges[:-1] + edges[1:]) / 2,
        "counts": counts,
        "exposure": exposure,
        "rate": rate,
        "rate_error": error,
        "valid_exposure": valid,
    }
    result["statistic"] = statistic
    result["inference"] = _inference(
        [probability[0]], [probability[1]], [probability[2]]
    )
    result["public_api_calls"] = calls + (
        ["stingray.pulse.pulsar.ef_profile_stat"] if np.sum(counts) else []
    )
    result["warnings"].extend(notes)
    if probability[0] == 0.0:
        result["warnings"].append(
            "A linear local probability underflowed to 0.0; its finite natural-log probability is preserved."
        )
    if not _uniform(exposure):
        result["warnings"].append(
            "Uneven phase exposure can create peaks in raw profiles and search statistics; a calibrated probability is unavailable."
        )
    _cancel(cancel_check)
    if progress_callback:
        progress_callback(1.0, "Pulse profile complete")
    return result


def compute_pulsar_phaseogram(
    times, gti, settings, cancel_check=None, progress_callback=None
):
    """Time-by-phase counts and exact window exposure, plus integrated profile."""
    data, effective = _start("phaseogram", times, gti, settings)
    fold_settings = {
        key: value
        for key, value in effective.items()
        if key not in {"nt", "measure_arrivals"}
    }
    result = compute_pulsar_fold(times, gti, fold_settings, cancel_check)
    result["kind"], result["settings"] = "phaseogram", effective
    nbin, frequency, nt = effective["nbin"], effective["frequency"], effective["nt"]
    edges = phaseogram_time_edges(data, nt)
    phases, near = _phases(data, frequency, nbin)
    phase_index = np.minimum((phases * nbin).astype(int), nbin - 1)
    for index in np.flatnonzero(near):
        phase_index[index] = min(
            nbin - 1,
            int(
                _exact_phase(
                    data["times"][index],
                    frequency,
                    data["reference_fraction"],
                    data.get("derivatives", ()),
                )
                * nbin
            ),
        )
    time_index = np.searchsorted(edges, data["time_offsets"], side="right") - 1
    edge_fractions = [_rational(edge) for edge in edges]
    insertion = np.searchsorted(edges, data["time_offsets"])
    left_edge = edges[np.maximum(insertion - 1, 0)]
    right_edge = edges[np.minimum(insertion, nt)]
    distance = np.minimum(
        np.abs(data["time_offsets"] - left_edge),
        np.abs(data["time_offsets"] - right_edge),
    )
    offset_bound = (
        16 * np.finfo(float).eps * np.maximum(1, np.abs(data["time_offsets"]))
    )
    near_time = distance <= offset_bound
    for index in np.flatnonzero(near_time):
        relative = _rational(data["times"][index]) - data["reference_fraction"]
        time_index[index] = bisect_right(edge_fractions, relative) - 1
    if np.any((time_index < 0) | (time_index >= nt)):
        raise ValueError(
            "A selected photon falls outside represented phaseogram time bins"
        )
    matrix = np.zeros((nt, nbin), dtype=np.int64)
    np.add.at(matrix, (time_index, phase_index), 1)
    exposure = np.zeros((nt, nbin), dtype=float)
    # Time-bin edges are explicitly stored binary offsets. Clip exact native
    # GTIs in that same epoch-relative coordinate before exposure integration.
    for row, (start, stop) in enumerate(zip(edges[:-1], edges[1:], strict=True)):
        _cancel(cancel_check)
        first, last = _rational(start), _rational(stop)
        exact_gtis = [
            (
                _rational(a) - data["reference_fraction"],
                _rational(b) - data["reference_fraction"],
            )
            for a, b in data["gti"]
        ]
        clipped = [
            (max(first, a), min(last, b))
            for a, b in exact_gtis
            if a < last and b > first
        ]
        if clipped:
            exposure[row] = _window(data, frequency, nbin, clipped, cancel_check)
        if progress_callback:
            progress_callback((row + 1) / nt, "Calculating phaseogram exposure")
    rate, error, valid = _rates(matrix, exposure)
    if not np.array_equal(matrix.sum(axis=0), result["arrays"]["counts"]):
        raise ValueError("Phaseogram counts disagree with the integrated profile")
    if not np.allclose(
        exposure.sum(axis=0), result["arrays"]["exposure"], rtol=1e-10, atol=1e-12
    ):
        raise ValueError("Phaseogram exposure disagrees with the integrated profile")
    result["arrays"].update(
        time_edges=edges,
        time_centers=(edges[:-1] + edges[1:]) / 2,
        counts_matrix=matrix,
        exposure_matrix=exposure,
        rate_matrix=rate,
        rate_error_matrix=error,
        valid_exposure_matrix=valid,
    )
    if effective.get("measure_arrivals"):
        _cancel(cancel_check)
        result["arrival_times"] = pulsar_arrivals.estimate(
            matrix, exposure, edges, effective
        )
        result["warnings"].append(pulsar_arrivals.WARNING)
    return result


def harmonic_scores(cosine, sine, total):
    """Use the first order within accumulated floating error of the maximum."""
    orders = np.arange(cosine.shape[-1])
    power = np.cumsum(cosine**2 + sine**2, axis=-1) * (2 / total)
    scores = power - 4 * orders
    tolerance = 64 * np.finfo(float).eps * np.maximum(1, power[..., -1:])
    tied = scores.max(axis=-1, keepdims=True) - scores <= tolerance
    return scores, 1 + np.argmax(tied, axis=-1)


def compute_pulsar_search(
    times, gti, settings, cancel_check=None, progress_callback=None
):
    """Evaluate every declared trial without resetting the epoch or dropping photons."""
    data, effective = _start("search", times, gti, settings)
    if not len(data["times"]):
        raise ValueError(
            "A frequency search requires at least one photon inside the GTIs"
        )
    nbin, nharm, method = effective["nbin"], effective["nharm"], effective["method"]
    frequencies = np.linspace(
        effective["frequency_min"],
        effective["frequency_max"],
        effective["frequency_count"],
    )
    simulations = effective.get("calibration", {}).get("simulations", 0)
    statistics = np.empty(len(frequencies))
    counts = np.empty((len(frequencies), nbin), dtype=np.int64)
    exposure = np.empty_like(counts, dtype=float)
    uniform = np.empty(len(frequencies), dtype=bool)
    harmonics = nharm if method != "epoch_folding" else 0
    if method == "h_test":
        from stingray.pulse.pulsar import htest

        selected = np.empty(len(frequencies), dtype=np.int64)
    cosine = np.empty((len(frequencies), harmonics))
    sine = np.empty_like(cosine)
    probabilities, logs, statuses, calls, notes = [], [], [], [], []
    for index, frequency in enumerate(frequencies):
        _cancel(cancel_check)
        profile, window, phases, used, caught = _profile(
            data, float(frequency), nbin, cancel_check=cancel_check
        )
        calls.extend(used)
        notes.extend(caught)
        counts[index], exposure[index] = profile, window
        uniform[index] = _uniform(window)
        if method == "epoch_folding":
            statistics[index] = float(ef_profile_stat(profile))
        else:
            for harmonic in range(1, nharm + 1):
                angle = 2 * np.pi * harmonic * phases
                cosine[index, harmonic - 1] = np.cos(angle).sum()
                sine[index, harmonic - 1] = np.sin(angle).sum()
            if method == "h_test":
                (order, value), caught_z = _native_call(
                    htest, phases, nmax=nharm, datatype="events"
                )
                scores, chosen = harmonic_scores(
                    cosine[index], sine[index], len(phases)
                )
                if not np.isclose(
                    scores[int(order) - 1], value, atol=1e-10, rtol=2e-11
                ):
                    raise ValueError(
                        "The native H statistic disagrees with its harmonic sums"
                    )
                selected[index] = chosen
            else:
                value, caught_z = _native_call(z_n_events, phases, nharm)
            statistics[index] = float(value)
            notes.extend(caught_z)
        p, logp, status = _probability(
            statistics[index],
            profile,
            window,
            method,
            nharm,
            _continuous_uniform(data, float(frequency)),
        )
        probabilities.append(p)
        logs.append(logp)
        statuses.append(status)
        if progress_callback:
            progress_callback(
                (index + 1) / (len(frequencies) * (1 + simulations)),
                "Searching trial frequencies",
            )
    if not np.isfinite(statistics).all() or np.any(statistics < 0):
        raise ValueError("Search statistics must remain finite and nonnegative")
    result = _base("search", data, effective)
    result["arrays"] = {
        "frequencies": frequencies,
        "statistics": statistics,
        "count_profiles": counts,
        "exposure_profiles": exposure,
        "phase_exposure_uniform": uniform,
        "harmonic_cos_sums": cosine,
        "harmonic_sin_sums": sine,
    }
    if method == "h_test":
        result["arrays"]["selected_harmonics"] = selected
    result["inference"] = _inference(probabilities, logs, statuses, method)
    maxima = [
        index
        for index in range(len(frequencies))
        if (index == 0 or statistics[index] >= statistics[index - 1])
        and (index == len(frequencies) - 1 or statistics[index] > statistics[index + 1])
    ]
    ranked = sorted(maxima, key=lambda index: (-statistics[index], index))[:20]
    result["candidates"] = [
        {
            "rank": rank + 1,
            "index": index,
            "frequency": float(frequencies[index]),
            "statistic": float(statistics[index]),
            "local_p_value": probabilities[index],
            "local_probability_status": statuses[index],
        }
        for rank, index in enumerate(ranked)
    ]
    result["public_api_calls"] = list(
        dict.fromkeys(
            calls
            + (
                ["stingray.pulse.pulsar.ef_profile_stat"]
                if method == "epoch_folding"
                else ["stingray.pulse.pulsar.htest"]
                if method == "h_test"
                else ["stingray.pulse.pulsar.z_n_events"]
            )
        )
    )
    result["warnings"].extend(dict.fromkeys(notes))
    if any(probability == 0.0 for probability in probabilities):
        result["warnings"].append(
            "Some linear local probabilities underflowed to 0.0; their finite natural-log probabilities are preserved."
        )
    if effective.get("refine_peak"):
        candidate = result["candidates"][0]
        phases, _ = _phases(data, candidate["frequency"], nbin)
        result["refinement"] = pulsar_refinement.refine(
            effective, data, candidate, phases, lambda: _cancel(cancel_check)
        )
        result["warnings"].append(pulsar_refinement.WARNING)
    if simulations:
        bins = np.linspace(0, 1, nbin + 1)

        def evaluate(times, frequency):
            synthetic = {
                **data,
                "times": times,
                "time_offsets": times,
                "reference_fraction": Fraction(0),
            }
            phases, near = _phases(synthetic, frequency, nbin)
            if method == "h_test":
                return htest(phases, nmax=nharm, datatype="events")[1]
            if method == "z2_n":
                return z_n_events(phases, nharm)
            return pulsar_calibration.fold_statistic(
                _phase_counts(synthetic, frequency, phases, near, bins)
            )

        null = pulsar_calibration.simulate(
            data,
            effective,
            frequencies,
            evaluate,
            lambda: _cancel(cancel_check),
            progress_callback,
        )
        result["inference"] = pulsar_calibration.calibrated(
            result["inference"], effective, np.max(statistics), null, len(data["times"])
        )
        result["warnings"].append(pulsar_calibration.WARNING)
    else:
        result["warnings"].append(
            "No calibrated searched-range false-alarm probability is supplied; oversampled grid points are not assumed independent."
        )
    if not np.all(uniform):
        result["warnings"].append(
            "Some trial frequencies have uneven phase exposure; their raw statistics can contain observing-window structure."
        )
    _cancel(cancel_check)
    return result
