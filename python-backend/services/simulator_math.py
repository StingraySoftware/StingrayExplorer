"""Stationary positive Cox observations and their actual GTI-windowed PSDs.

This is a declared discrete, piecewise-constant intensity model.  Its latent
Gaussian oscillator controls are not exact Lorentzian parameters of the
exponentiated, sampled, windowed and Poisson-observed periodogram.
"""

from collections.abc import Mapping
from copy import deepcopy
from numbers import Real
import warnings

import numpy as np

from .psd_fit_math import FitCancelled

MAX_SIMULATION_BINS = 262_144
MAX_EXPECTED_PHOTONS = 2_000_000
MAX_REALIZED_COUNTS = 2_000_000
MAX_EXPECTED_EVENTS = 80_000
MAX_GENERATED_EVENTS = 100_000
MAX_GTIS = 1024
SIMULATION_ALGORITHM = "stationary_log_gaussian_cox_state_space_v1"
SIMULATION_RNG_ALGORITHM = (
    "SeedSequence(seed,spawn_key=namespace).spawn(4); PCG64 red,qpo,poisson,events v1"
)
STREAM_ORDER = ("red", "qpo", "poisson", "events")
SIMULATION_LIMITS = {
    "max_bins": MAX_SIMULATION_BINS,
    "max_component_rms": 1.0,
    "max_expected_full_photons": MAX_EXPECTED_PHOTONS,
    "max_realized_full_counts": MAX_REALIZED_COUNTS,
    "max_expected_observed_events": MAX_EXPECTED_EVENTS,
    "max_generated_events": MAX_GENERATED_EVENTS,
    "max_gtis": MAX_GTIS,
}
SIMULATION_LIMITATIONS = [
    "The rate is piecewise constant within each simulated bin; the Gaussian process is evaluated at bin centers, not integrated as a continuously varying rate within a bin.",
    "Red and QPO rms controls describe each isolated exponentiated component. Their combined rate rms is determined by both log variances; exponentiation couples components and can generate harmonics.",
    "The QPO frequency and damping width describe the latent Gaussian oscillator, not exact fitted Lorentzian parameters or guaranteed recovered periodogram features.",
    "The hypothetical full trajectory evolves through GTI gaps. Counts outside observed bins are not observations and are excluded from events, light curves and spectral calculations.",
    "No realization mean or rms is forced to its ensemble expectation, no rate/count clipping is used, and no rejected realization or empty segment is redrawn.",
]
RECIPE_FIELDS = {
    "duration",
    "dt",
    "mean_rate",
    "red_rms",
    "red_timescale",
    "qpo_rms",
    "qpo_frequency",
    "qpo_fwhm",
    "segment_size",
    "gti",
    "generate_events",
}


class SimulationFailure(ValueError):
    """An attempted realization failed, retaining its exact consumed RNG states."""

    def __init__(self, message, *, stage, rng, diagnostics=None, partial=None):
        super().__init__(message)
        self.stage = stage
        self.rng = deepcopy(rng)
        self.diagnostics = deepcopy(diagnostics or {})
        self.partial = deepcopy(partial or {})


class PSDUnavailable(ValueError):
    """A valid count observation cannot supply the declared averaged PSD."""

    def __init__(self, message, *, diagnostics=None):
        super().__init__(message)
        self.stage = "psd"
        self.diagnostics = deepcopy(diagnostics or {})


def _number(value, label, *, positive=False, nonnegative=False):
    if (
        isinstance(value, (bool, np.bool_))
        or not isinstance(value, Real)
        or not np.isfinite(value)
        or not np.isfinite(float(value))
    ):
        raise ValueError(f"{label} must be a finite real number")
    value = float(value)
    if (positive and value <= 0) or (nonnegative and value < 0):
        raise ValueError(f"{label} must be {'positive' if positive else 'nonnegative'}")
    return value


def _integer(value, label, lower, upper):
    if (
        isinstance(value, (bool, np.bool_))
        or not isinstance(value, (int, np.integer))
        or not lower <= value <= upper
    ):
        raise ValueError(f"{label} must be an integer between {lower} and {upper}")
    return int(value)


def _ticks(value, dt, label):
    quotient = value / dt
    if not np.isfinite(quotient):
        raise ValueError(f"{label} cannot be represented on the declared bin grid")
    nearest = int(round(quotient))
    tolerance = 16 * np.finfo(float).eps * max(1.0, abs(quotient))
    if abs(quotient - nearest) > tolerance:
        raise ValueError(f"{label} must align exactly with the declared time bins")
    return nearest


def validate_simulation_recipe(recipe):
    """Validate all geometry and allocation controls before drawing random data."""
    if not isinstance(recipe, Mapping) or set(recipe) - RECIPE_FIELDS:
        raise ValueError("The simulation recipe must contain only declared controls")
    required = RECIPE_FIELDS - {"gti", "generate_events"}
    if not required.issubset(recipe):
        raise ValueError("The simulation recipe is missing required physical controls")
    duration = _number(recipe["duration"], "Duration", positive=True)
    dt = _number(recipe["dt"], "Time bin width", positive=True)
    bins = _ticks(duration, dt, "Duration")
    if not 1 <= bins <= MAX_SIMULATION_BINS:
        raise ValueError(
            f"Simulation requires between 1 and {MAX_SIMULATION_BINS} full time bins"
        )
    duration = bins * dt
    if not np.isfinite(duration) or dt / 2 <= 0:
        raise ValueError(
            "The bin centers and duration are not representable in float64"
        )
    first, last = dt / 2, (bins - 0.5) * dt
    if not 0 < first <= last < duration:
        raise ValueError(
            "The bin centers must remain strictly inside the declared exposure"
        )
    segment_size = _number(recipe["segment_size"], "Segment size", positive=True)
    segment_bins = _ticks(segment_size, dt, "Segment size")
    if not 4 <= segment_bins <= MAX_SIMULATION_BINS:
        raise ValueError(
            f"Segment size requires between 4 and {MAX_SIMULATION_BINS} complete bins"
        )
    segment_size = segment_bins * dt
    mean_rate = _number(recipe["mean_rate"], "Ensemble mean rate", positive=True)
    red_rms = _number(recipe["red_rms"], "Red component rms", nonnegative=True)
    qpo_rms = _number(recipe["qpo_rms"], "QPO component rms", nonnegative=True)
    if max(red_rms, qpo_rms) > 1:
        raise ValueError("Each isolated component rms is limited to 1")
    red_timescale = _number(
        recipe["red_timescale"], "Red correlation timescale", positive=True
    )
    qpo_frequency = _number(
        recipe["qpo_frequency"], "Latent QPO frequency", positive=True
    )
    qpo_fwhm = _number(recipe["qpo_fwhm"], "Latent QPO damping width", positive=True)
    if not qpo_frequency * dt < 0.5:
        raise ValueError(
            "The latent QPO frequency must lie strictly below the sampling Nyquist frequency"
        )
    generate_events = recipe.get("generate_events", False)
    if not isinstance(generate_events, bool):
        raise ValueError("The optional event output flag must be boolean")
    supplied_gti = recipe.get("gti")
    if supplied_gti is None:
        tick_intervals = [[0, bins]]
    else:
        if np.ma.isMaskedArray(supplied_gti):
            raise ValueError("GTIs cannot contain masked edges")
        intervals = np.asarray(supplied_gti)
        if (
            intervals.ndim != 2
            or intervals.shape[1:] != (2,)
            or not 1 <= len(intervals) <= MAX_GTIS
            or intervals.dtype.kind not in "fiu"
            or not np.isfinite(intervals).all()
        ):
            raise ValueError(
                "GTIs must be a bounded nonempty array of finite start/stop pairs"
            )
        tick_intervals = []
        previous_stop = 0
        for start, stop in intervals:
            start, stop = (
                _number(start, "GTI start", nonnegative=True),
                _number(stop, "GTI stop", positive=True),
            )
            lo, hi = _ticks(start, dt, "GTI start"), _ticks(stop, dt, "GTI stop")
            if lo < previous_stop or not 0 <= lo < hi <= bins:
                raise ValueError(
                    "GTIs must be sorted nonoverlapping intervals within the declared duration"
                )
            tick_intervals.append([lo, hi])
            previous_stop = hi
    gti = [[lo * dt, hi * dt] for lo, hi in tick_intervals]
    observed_bins = sum(hi - lo for lo, hi in tick_intervals)
    expected_full = mean_rate * duration
    expected_observed = mean_rate * (observed_bins * dt)
    if not np.isfinite(expected_full) or expected_full > MAX_EXPECTED_PHOTONS:
        raise ValueError(
            f"The expected full-grid photon count is limited to {MAX_EXPECTED_PHOTONS}"
        )
    if expected_full <= 0 or mean_rate * dt <= 0:
        raise ValueError(
            "The expected positive photon mean is too small to represent in float64"
        )
    if generate_events and expected_observed > MAX_EXPECTED_EVENTS:
        raise ValueError(
            f"Optional event output requires at most {MAX_EXPECTED_EVENTS} expected observed photons"
        )
    with np.errstate(over="ignore", under="ignore", invalid="ignore"):
        red_step = dt / red_timescale
        qpo_step = (qpo_fwhm * dt) * np.pi
        red_phi = float(np.exp(-red_step))
        qpo_rho = float(np.exp(-qpo_step))
        red_variance = float(np.log1p(red_rms * red_rms))
        qpo_variance = float(np.log1p(qpo_rms * qpo_rms))
        red_innovation = float(np.sqrt(red_variance * (-np.expm1(-2 * red_step))))
        qpo_innovation = float(np.sqrt(qpo_variance * (-np.expm1(-2 * qpo_step))))
    if (red_variance > 0 and not 0 <= red_phi < 1) or (
        qpo_variance > 0 and not 0 <= qpo_rho < 1
    ):
        raise ValueError(
            "The correlation step is too small to represent a damped stationary transition in float64"
        )
    if (red_rms > 0 and red_variance == 0) or (qpo_rms > 0 and qpo_variance == 0):
        raise ValueError(
            "A positive component variance is too small to represent in float64"
        )
    if (red_variance > 0 and red_innovation <= 0) or (
        qpo_variance > 0 and qpo_innovation <= 0
    ):
        raise ValueError(
            "A stationary component innovation is too small to represent in float64"
        )
    total_variance = red_variance + qpo_variance
    fractional_variance = float(np.expm1(total_variance))
    if fractional_variance == 0:
        rate_variance = 0.0
    else:
        with np.errstate(over="ignore", under="ignore", invalid="ignore"):
            rate_variance = float(
                np.exp(2 * np.log(mean_rate) + np.log(fractional_variance))
            )
        if not np.isfinite(rate_variance) or rate_variance <= 0:
            raise ValueError(
                "The nonzero theoretical rate variance is not representable in float64; choose a supported rate and component rms"
            )
    angle = float((qpo_frequency * dt) * (2 * np.pi))
    return {
        "duration": duration,
        "dt": dt,
        "bins": bins,
        "mean_rate": mean_rate,
        "red_rms": red_rms,
        "red_timescale": red_timescale,
        "qpo_rms": qpo_rms,
        "qpo_frequency": qpo_frequency,
        "qpo_fwhm": qpo_fwhm,
        "segment_size": segment_size,
        "segment_bins": segment_bins,
        "gti": gti,
        "gti_ticks": tick_intervals,
        "observed_bins": observed_bins,
        "generate_events": generate_events,
        "expected_full_photons": expected_full,
        "expected_observed_photons": expected_observed,
        "red_log_variance": red_variance,
        "qpo_log_variance": qpo_variance,
        "red_coefficient": red_phi,
        "qpo_damping": qpo_rho,
        "qpo_angle": angle,
        "red_innovation_scale": red_innovation,
        "qpo_innovation_scale": qpo_innovation,
        "combined_rate_fractional_rms": float(
            np.sqrt(np.expm1(red_variance + qpo_variance))
        ),
        "theoretical_rate_variance": rate_variance,
        "time_origin": 0.0,
    }


def simulation_geometry(recipe):
    """Return exact grid/GTI/segment membership without any random generation."""
    effective = validate_simulation_recipe(recipe)
    bins, dt, segment_bins = (
        effective["bins"],
        effective["dt"],
        effective["segment_bins"],
    )
    time = (np.arange(bins, dtype=float) + 0.5) * dt
    observed = np.zeros(bins, dtype=bool)
    starts, tails = [], []
    for lo, hi in effective["gti_ticks"]:
        observed[lo:hi] = True
        segment_starts = list(range(lo, hi - segment_bins + 1, segment_bins))
        starts.extend(segment_starts)
        used_stop = lo + len(segment_starts) * segment_bins
        if used_stop < hi:
            tails.append([used_stop, hi])
    used_bins = len(starts) * segment_bins
    return {
        "effective": effective,
        "time": time,
        "observed_mask": observed,
        "gti": np.asarray(effective["gti"], dtype=float),
        "segment_start_indices": np.asarray(starts, dtype=np.int64),
        "segments_available": len(starts),
        "used_bins": used_bins,
        "discarded_observed_bins": int(np.count_nonzero(observed)) - used_bins,
        "discarded_tail_ranges": tails,
        "gap_bins": bins - int(np.count_nonzero(observed)),
    }


def _rng_record(seed, stream_key, rngs, initial):
    return {
        "algorithm": SIMULATION_RNG_ALGORITHM,
        "seed": seed,
        "stream_key": list(stream_key),
        "stream_order": list(STREAM_ORDER),
        "initial_states": deepcopy(initial),
        "final_states": {
            name: deepcopy(rngs[name].bit_generator.state) for name in STREAM_ORDER
        },
    }


def validate_psd_geometry(recipe):
    """Check native complete-bin membership using only fixed geometry, before RNG."""
    from stingray.gti import bin_intervals_from_gtis

    geometry = simulation_geometry(recipe)
    effective = geometry["effective"]
    starts = geometry["segment_start_indices"]
    if not len(starts):
        raise PSDUnavailable("No declared GTI contains a complete PSD segment")
    observed_indices = np.flatnonzero(geometry["observed_mask"])
    try:
        compact_start, compact_stop = bin_intervals_from_gtis(
            geometry["gti"],
            effective["segment_size"],
            geometry["time"][geometry["observed_mask"]],
            dt=effective["dt"],
        )
    except (ValueError, AssertionError, IndexError) as error:
        raise PSDUnavailable(
            f"The declared bin/GTI geometry is unsupported by the native segment iterator: {error}"
        ) from error
    if len(compact_start) != len(starts):
        raise PSDUnavailable(
            "Stingray's complete-segment membership differs from the declared GTI grid"
        )
    for full_start, lo, hi in zip(starts, compact_start, compact_stop):
        if hi - lo != effective["segment_bins"] or not np.array_equal(
            observed_indices[lo:hi],
            np.arange(full_start, full_start + effective["segment_bins"]),
        ):
            raise PSDUnavailable(
                "Stingray's segment would cross a gap or change the declared full-bin membership"
            )
    return geometry


def simulate_observation(
    recipe, *, seed, stream_key=(0,), emit=None, should_cancel=None
):
    """Generate once from exact stationary Gaussian initial states and Poisson bins."""
    geometry = simulation_geometry(recipe)
    effective = geometry["effective"]
    seed = _integer(seed, "Simulation seed", 0, 2**32 - 1)
    if not isinstance(stream_key, (tuple, list)) or len(stream_key) > 16:
        raise ValueError(
            "The simulation RNG namespace must be a bounded integer sequence"
        )
    stream_key = tuple(
        _integer(value, "RNG namespace component", 0, 2**32 - 1) for value in stream_key
    )
    cancel = should_cancel or (lambda: False)

    def check_cancelled():
        if cancel():
            raise FitCancelled("The count simulation was cancelled")

    check_cancelled()
    sequences = np.random.SeedSequence(seed, spawn_key=stream_key).spawn(4)
    rngs = {
        name: np.random.Generator(np.random.PCG64(child))
        for name, child in zip(STREAM_ORDER, sequences)
    }
    initial = {name: deepcopy(rngs[name].bit_generator.state) for name in STREAM_ORDER}
    diagnostics = {
        key: effective[key]
        for key in (
            "expected_full_photons",
            "expected_observed_photons",
            "observed_bins",
        )
    }
    partial = {}

    def fail(message, stage):
        raise SimulationFailure(
            message,
            stage=stage,
            rng=_rng_record(seed, stream_key, rngs, initial),
            diagnostics=diagnostics,
            partial=partial,
        )

    n = effective["bins"]
    if emit is not None:
        emit("progress", (0.05, "Drawing stationary red and oscillator initial states"))
    red_initial = float(
        rngs["red"].standard_normal() * np.sqrt(effective["red_log_variance"])
    )
    red_noise = rngs["red"].standard_normal(n - 1)
    qpo_initial = rngs["qpo"].standard_normal(2) * np.sqrt(
        effective["qpo_log_variance"]
    )
    qpo_noise = rngs["qpo"].standard_normal((n - 1, 2))
    red = np.empty(n, dtype=float)
    qpo_x = np.empty(n, dtype=float)
    red[0] = red_initial
    qpo_x[0] = float(qpo_initial[0])
    x, y = map(float, qpo_initial)
    real = effective["qpo_damping"] * np.cos(effective["qpo_angle"])
    imaginary = effective["qpo_damping"] * np.sin(effective["qpo_angle"])
    partial["latent_initial_state"] = {"red": red_initial, "qpo_x": x, "qpo_y": y}
    for index in range(1, n):
        if index % 4096 == 0:
            check_cancelled()
        red[index] = (
            effective["red_coefficient"] * red[index - 1]
            + effective["red_innovation_scale"] * red_noise[index - 1]
        )
        next_x = (
            real * x
            - imaginary * y
            + effective["qpo_innovation_scale"] * qpo_noise[index - 1, 0]
        )
        next_y = (
            imaginary * x
            + real * y
            + effective["qpo_innovation_scale"] * qpo_noise[index - 1, 1]
        )
        x, y = float(next_x), float(next_y)
        qpo_x[index] = x
    partial["latent_final_state"] = {"red": float(red[-1]), "qpo_x": x, "qpo_y": y}
    check_cancelled()
    with np.errstate(over="ignore", under="ignore", invalid="ignore"):
        latent_rate = effective["mean_rate"] * np.exp(
            red
            + qpo_x
            - (effective["red_log_variance"] + effective["qpo_log_variance"]) / 2
        )
        conditional_mean = latent_rate * effective["dt"]
    if (
        not np.isfinite(latent_rate).all()
        or np.any(latent_rate <= 0)
        or not np.isfinite(conditional_mean).all()
        or np.any(conditional_mean <= 0)
    ):
        fail(
            "A positive finite Cox intensity or Poisson mean could not be represented; no rate was clipped",
            "intensity",
        )
    with np.errstate(over="ignore", invalid="ignore"):
        conditional_full = float(np.sum(conditional_mean))
        conditional_observed = float(
            np.sum(conditional_mean[geometry["observed_mask"]])
        )
    if not np.isfinite(conditional_full) or not np.isfinite(conditional_observed):
        fail("The total conditional photon mean is not finite", "intensity")
    diagnostics["conditional_full_photons"] = conditional_full
    diagnostics["conditional_observed_photons"] = conditional_observed
    if emit is not None:
        emit(
            "progress",
            (0.55, "Drawing Poisson counts once on the complete hypothetical grid"),
        )
    try:
        counts = np.asarray(
            rngs["poisson"].poisson(conditional_mean, size=n), dtype=np.int64
        )
    except (ValueError, OverflowError) as error:
        fail(
            f"The Poisson generator refused this intensity; no draw was replaced. {error}",
            "poisson",
        )
    full_counts = sum(map(int, counts))
    observed_counts = sum(map(int, counts[geometry["observed_mask"]]))
    diagnostics.update(
        realized_full_counts=full_counts, realized_observed_counts=observed_counts
    )
    if full_counts > MAX_REALIZED_COUNTS:
        fail(
            f"The realized full-grid count exceeds {MAX_REALIZED_COUNTS}; this realization was not truncated or redrawn",
            "count_budget",
        )
    check_cancelled()
    events = None
    if effective["generate_events"]:
        if observed_counts > MAX_GENERATED_EVENTS:
            fail(
                f"The realized observed event count exceeds {MAX_GENERATED_EVENTS}; no event array was allocated and no draw was replaced",
                "event_budget",
            )
        bins = np.repeat(
            np.flatnonzero(geometry["observed_mask"]), counts[geometry["observed_mask"]]
        )
        uniforms = rngs["events"].random(observed_counts)
        left = bins.astype(float) * effective["dt"]
        right = (bins.astype(float) + 1) * effective["dt"]
        events = left + uniforms * effective["dt"]
        if (
            not np.isfinite(events).all()
            or np.any(events < left)
            or np.any(events >= right)
        ):
            fail(
                "A uniform event time rounded outside its original half-open bin; no time was clipped or redrawn",
                "event_precision",
            )
        events.sort()
    check_cancelled()
    mean_count = effective["mean_rate"] * effective["dt"]
    total_variance = effective["red_log_variance"] + effective["qpo_log_variance"]
    log_covariance_one = effective["red_log_variance"] * effective[
        "red_coefficient"
    ] + effective["qpo_log_variance"] * effective["qpo_damping"] * np.cos(
        effective["qpo_angle"]
    )
    theory = {
        "rate_mean": effective["mean_rate"],
        "rate_variance": effective["theoretical_rate_variance"],
        "count_mean_per_bin": mean_count,
        "count_variance_per_bin": mean_count
        + mean_count**2 * float(np.expm1(total_variance)),
        "count_covariance_lag_one": mean_count**2 * float(np.expm1(log_covariance_one)),
        "combined_rate_fractional_rms": effective["combined_rate_fractional_rms"],
        "log_rate_covariance": "v_red*phi**abs(k) + v_qpo*rho**abs(k)*cos(k*angle)",
        "rate_covariance": "mean_rate**2 * expm1(log_rate_covariance(k))",
        "count_covariance": "dt**2 * rate_covariance(k) + (mean_rate*dt if k==0 else 0)",
    }
    largest_rate = float(np.max(latent_rate))
    scaled_rate = latent_rate / largest_rate
    scaled_mean = float(np.mean(scaled_rate))
    diagnostics.update(
        sample_rate_mean=largest_rate * scaled_mean,
        sample_rate_fractional_rms=float(np.std(scaled_rate) / scaled_mean),
        observed_exposure=effective["observed_bins"] * effective["dt"],
        segments_available=geometry["segments_available"],
        used_bins=geometry["used_bins"],
        discarded_observed_bins=geometry["discarded_observed_bins"],
        discarded_tail_ranges=geometry["discarded_tail_ranges"],
        gap_bins=geometry["gap_bins"],
    )
    if emit is not None:
        emit(
            "progress",
            (
                0.95,
                "Preparing the full count observation, GTIs and reproducibility record",
            ),
        )
    messages = []
    if geometry["gap_bins"]:
        messages.append(
            "The latent process and hypothetical counts evolve through GTI gaps; only observed-mask bins contribute to events and spectral products."
        )
    if geometry["discarded_observed_bins"]:
        messages.append(
            "Incomplete observed GTI tails do not form a complete PSD segment; their original counts remain preserved in the observation."
        )
    if observed_counts == 0:
        messages.append(
            "This valid Poisson realization contains zero observed photons; no replacement draw was made and its PSD is unavailable."
        )
    return {
        "recipe": {"requested": deepcopy(dict(recipe)), "effective": effective},
        "time": geometry["time"],
        "latent_rate": latent_rate,
        "counts": counts,
        "observed_mask": geometry["observed_mask"],
        "gti": geometry["gti"],
        "events": events,
        "rng": _rng_record(seed, stream_key, rngs, initial),
        **partial,
        "theory": theory,
        "diagnostics": diagnostics,
        "warnings": messages,
        "limitations": list(SIMULATION_LIMITATIONS),
    }


def compute_observation_psd(observation, *, norm="leahy", return_object=False):
    """Use actual observed GTI bins and Stingray, refusing silent empty-segment loss."""
    from stingray import AveragedPowerspectrum, Lightcurve
    from stingray.gti import bin_intervals_from_gtis

    if not isinstance(observation, Mapping) or not isinstance(
        observation.get("recipe"), Mapping
    ):
        raise ValueError("An actual generated count observation is required")
    recipe = observation["recipe"].get("requested")
    geometry = simulation_geometry(recipe)
    effective = geometry["effective"]
    if any(
        np.ma.isMaskedArray(observation.get(key))
        for key in ("time", "observed_mask", "counts", "gti")
    ):
        raise ValueError("Generated observation arrays cannot contain hidden masks")
    time = np.asarray(observation.get("time"))
    mask = np.asarray(observation.get("observed_mask"))
    counts = np.asarray(observation.get("counts"))
    if (
        time.dtype.kind not in "fiu"
        or not np.array_equal(time, geometry["time"])
        or mask.dtype.kind != "b"
        or not np.array_equal(mask, geometry["observed_mask"])
        or counts.shape != time.shape
        or counts.dtype.kind not in "iu"
        or np.any(counts < 0)
        or not np.array_equal(observation.get("gti"), geometry["gti"])
    ):
        raise ValueError(
            "Generated counts, grid, observed mask or GTIs are inconsistent"
        )
    if sum(map(int, counts)) > MAX_REALIZED_COUNTS:
        raise ValueError(
            "The generated count observation exceeds its full-count budget"
        )
    if norm not in {"leahy", "frac", "abs", "none"}:
        raise ValueError("Choose a supported PSD normalization")
    starts = geometry["segment_start_indices"]
    segment_bins = effective["segment_bins"]
    totals = np.asarray(
        [sum(map(int, counts[start : start + segment_bins])) for start in starts],
        dtype=np.int64,
    )
    segment_metadata = {
        "segment_start_indices": starts.copy(),
        "segment_totals": totals,
        "segments_available": len(starts),
        "segment_bins": segment_bins,
        "used_bins": geometry["used_bins"],
        "discarded_observed_bins": geometry["discarded_observed_bins"],
        "discarded_tail_ranges": geometry["discarded_tail_ranges"],
        "gap_bins": geometry["gap_bins"],
    }
    if not len(starts):
        raise PSDUnavailable(
            "No declared GTI contains a complete PSD segment; the original observation remains valid",
            diagnostics=segment_metadata,
        )
    if np.any(totals == 0):
        zero = np.flatnonzero(totals == 0).tolist()
        raise PSDUnavailable(
            f"Complete PSD segment(s) {zero} contain zero total counts. Stingray would omit them silently; this PSD is unavailable and no segment was dropped or redrawn",
            diagnostics=segment_metadata,
        )
    observed_indices = np.flatnonzero(mask)
    observed_time, observed_counts = time[mask], counts[mask]
    with warnings.catch_warnings(record=True) as caught:
        warnings.simplefilter("always")
        compact_start, compact_stop = bin_intervals_from_gtis(
            geometry["gti"],
            effective["segment_size"],
            observed_time,
            dt=effective["dt"],
        )
        if len(compact_start) != len(starts):
            raise PSDUnavailable(
                "Stingray's complete-segment membership differs from the declared GTI grid",
                diagnostics=segment_metadata,
            )
        for full_start, lo, hi in zip(starts, compact_start, compact_stop):
            if hi - lo != segment_bins or not np.array_equal(
                observed_indices[lo:hi],
                np.arange(full_start, full_start + segment_bins),
            ):
                raise PSDUnavailable(
                    "Stingray's segment would cross a gap or change the declared full-bin membership",
                    diagnostics=segment_metadata,
                )
        lc = Lightcurve(
            observed_time,
            observed_counts,
            dt=effective["dt"],
            gti=geometry["gti"],
            input_counts=True,
            err_dist="poisson",
        )
        psd = AveragedPowerspectrum.from_lightcurve(
            lc,
            segment_size=effective["segment_size"],
            norm=norm,
            silent=True,
            use_common_mean=True,
        )
    if np.ndim(psd.m) != 0 or int(psd.m) != len(starts):
        raise PSDUnavailable(
            "The actual PSD did not retain every declared complete nonempty segment",
            diagnostics=segment_metadata,
        )
    freq, power = np.asarray(psd.freq), np.asarray(psd.power)
    expected_freq = np.fft.fftfreq(segment_bins, effective["dt"])
    expected_freq = expected_freq[expected_freq > 0]
    if (
        not np.array_equal(freq, expected_freq)
        or power.shape != freq.shape
        or np.iscomplexobj(power)
        or not np.isfinite(power).all()
        or np.any(power < 0)
    ):
        raise PSDUnavailable(
            "The actual PSD has unsupported Fourier bins or nonfinite/negative powers",
            diagnostics=segment_metadata,
        )
    messages = [str(item.message) for item in caught]
    if geometry["discarded_observed_bins"]:
        messages.append(
            "Incomplete GTI tail bins are excluded from this PSD and remain stored in the original count observation."
        )
    snapshot = {
        "freq": np.array(freq, copy=True),
        "power": np.array(power, copy=True),
        "m": int(psd.m),
        "norm": norm,
        "df": float(psd.df),
        "dt": effective["dt"],
        "n": segment_bins,
        "segment_size": effective["segment_size"],
        "segment_bins": segment_bins,
        "segments_used": len(starts),
        "use_common_mean": True,
        "mean_segment_counts": float(np.mean(totals)),
        **segment_metadata,
        "warnings": list(dict.fromkeys(messages)),
    }
    return (snapshot, psd) if return_object else snapshot
