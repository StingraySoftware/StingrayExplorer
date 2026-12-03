"""Disjoint, window-aware count-process calibration and QPO injection recovery.

Every score comes from a new positive time-domain observation, the actual
GTI/Lightcurve/AveragedPowerspectrum path, and the frozen paired PSD fit rule.
Calibration-null scores alone choose a strict finite-rank decision threshold.
Held-out null and injection outcomes retain their original denominators and
unknown failures; no realization is dropped or redrawn to improve a result.
"""

from collections.abc import Mapping
from copy import deepcopy
from fractions import Fraction
from numbers import Real

import numpy as np
from scipy.stats import beta

from .psd_assessment_math import (
    ALTERNATIVE_PARAMETER_ORDER,
    MAX_ASSESSMENT_BINS,
    MAX_ASSESSMENT_WORK,
    NULL_PARAMETER_ORDER,
    SEARCH_STRATEGY,
    _evaluate_dataset,
)
from .psd_fit_math import FitCancelled, _configured_parameters, evaluate_model


RECOVERY_LIMITS = {
    "min_role_trials": 32,
    "max_role_trials": 2048,
    "max_trials": 4096,
    "max_injection_levels": 8,
    "max_trajectory_cells": 4_000_000,
    "max_selected_bins": MAX_ASSESSMENT_BINS,
    "max_fit_work": MAX_ASSESSMENT_WORK,
    "alpha_min": 0.01,
    "alpha_max": 0.5,
    "min_iterations": 20,
    "max_iterations": 3000,
    "min_starts": 1,
    "max_starts": 5,
}
RECOVERY_VERSION = "disjoint_count_process_recovery_v1"
ROLE_NAMES = {0: "calibration_null", 1: "heldout_null", 2: "injected"}
RNG_NAMESPACE_CONVENTION = (
    "SeedSequence(seed, spawn_key=(1, role, injection_index+1, trial_index)); "
    "standalone observations use spawn_key=(0,); children red,qpo,poisson,events"
)
RECOVERY_LIMITATIONS = [
    "Operating characteristics are conditional on the declared positive time-domain process, observing window, binning, segmentation, fit bounds, search and strict decision rule; they are not a universal real-observation QPO probability.",
    "The Gaussian oscillator controls are latent process parameters. Exponentiation, counting, finite windows and averaging do not preserve an exact fitted-Lorentzian amplitude, width or fractional-rms truth.",
    "The finite-rank exchangeability bound is marginal over independent calibration and null realizations for the frozen score rule; it is not a guaranteed conditional false-positive rate for one realized threshold.",
    "Held-out intervals condition on the realized frozen threshold and retain unknown outcomes. They do not include uncertainty from changing the process family or analysis protocol after seeing results.",
    "The paired optimizer is bounded and deterministic with declared starts; stationarity does not certify the global optimum or an exhaustive search.",
]
INVALID_RECOVERY_CONVENTION = (
    "All requested rows are retained. generation_success validates full counts and rate; "
    "psd_success additionally validates selected PSD powers and m; success additionally "
    "validates both fitted vectors and score. Invalid stage outputs are finite zero "
    "placeholders, not observations. Valid earlier stages remain stored when later stages fail."
)


def _number(value, label):
    if (
        isinstance(value, (bool, np.bool_))
        or not isinstance(value, Real)
        or not np.isfinite(value)
        or not np.isfinite(float(value))
    ):
        raise ValueError(f"{label} must be a finite real number")
    return float(value)


def _integer(value, label, lower, upper):
    if (
        isinstance(value, (bool, np.bool_))
        or not isinstance(value, (int, np.integer))
        or not lower <= value <= upper
    ):
        raise ValueError(f"{label} must be an integer between {lower} and {upper}")
    return int(value)


def _rank(count, alpha):
    """Resolve the rank from the exact submitted float, including its boundary."""
    probability = Fraction.from_float(_number(alpha, "False-positive target"))
    if not 0 < probability < 1:
        raise ValueError(
            "The false-positive target must lie strictly between zero and one"
        )
    if probability < Fraction(1, count + 1):
        raise ValueError(
            "The calibration count cannot resolve the requested false-positive target; "
            "increase calibration trials or choose alpha at least 1/(calibration_trials+1)"
        )
    target = (count + 1) * (1 - probability)
    rank = -(-target.numerator // target.denominator)
    if not 1 <= rank <= count:
        raise ValueError("The requested calibration rank is unattainable")
    return rank


def recovery_threshold(calibration_statistics, calibration_success, alpha):
    """Strict upper-rank threshold, with no exclusion of failed calibrations."""
    if np.ma.isMaskedArray(calibration_statistics) or np.ma.isMaskedArray(
        calibration_success
    ):
        raise ValueError(
            "Calibration scores and validity flags cannot contain masked values"
        )
    scores = np.asarray(calibration_statistics)
    success = np.asarray(calibration_success)
    if (
        scores.ndim != 1
        or not 1 <= scores.size <= RECOVERY_LIMITS["max_role_trials"]
        or scores.dtype.kind not in "fiu"
        or success.dtype.kind != "b"
        or success.shape != scores.shape
        or not np.isfinite(scores).all()
        or np.any(scores < 0)
    ):
        raise ValueError("Calibration scores and their validity mask are invalid")
    count = int(scores.size)
    rank = _rank(count, alpha)
    valid_count = int(np.count_nonzero(success))
    failed = count - valid_count
    return {
        "status": "unavailable" if failed else "available",
        "alpha": float(alpha),
        "calibration_trials": count,
        "successful_trials": valid_count,
        "failed_trials": failed,
        "rank": rank,
        "value": None if failed else float(np.sort(scores)[rank - 1]),
        "comparison": "strict_greater_than",
        "exchangeability_bound": None if failed else (count + 1 - rank) / (count + 1),
        "method": "finite_upper_rank_v1",
        "reason": (
            "A calibration-null trial failed; no threshold is selected by dropping unknown scores"
            if failed
            else None
        ),
    }


def summarize_recovery(detected, valid, confidence=0.95):
    """Conditional binomial interval retaining every unknown requested outcome."""
    if np.ma.isMaskedArray(detected) or np.ma.isMaskedArray(valid):
        raise ValueError(
            "Recovery outcomes and validity flags cannot contain masked values"
        )
    detected = np.asarray(detected)
    valid = np.asarray(valid)
    confidence = _number(confidence, "Monte Carlo confidence")
    if (
        detected.ndim != 1
        or not 1 <= detected.size <= RECOVERY_LIMITS["max_role_trials"]
        or detected.dtype.kind != "b"
        or valid.dtype.kind != "b"
        or valid.shape != detected.shape
        or not 0 < confidence < 1
    ):
        raise ValueError(
            "Recovery decisions, their validity mask or confidence are invalid"
        )
    count = int(detected.size)
    valid_count = int(np.count_nonzero(valid))
    unknown = count - valid_count
    detections = int(np.count_nonzero(detected & valid))
    alpha = (1 - confidence) / 2
    lower = (
        0.0
        if detections == 0
        else float(beta.ppf(alpha, detections, count - detections + 1))
    )
    maximum_detections = detections + unknown
    upper = (
        1.0
        if maximum_detections == count
        else float(
            beta.ppf(1 - alpha, maximum_detections + 1, count - maximum_detections)
        )
    )
    return {
        "detections": detections,
        "valid_trials": valid_count,
        "unknown_trials": unknown,
        "total_trials": count,
        "estimate": detections / count if unknown == 0 else None,
        "interval": [lower, upper],
        "confidence": confidence,
        "method": "clopper_pearson_with_unknown_outcomes",
        "status": "complete" if unknown == 0 else "incomplete",
    }


def classify_recovery(
    lrt,
    success,
    role,
    fitted_centroid_offset_hz,
    threshold,
    localization_tolerance_hz,
):
    """Apply the frozen decision and separate target-localization predicates."""
    if any(
        np.ma.isMaskedArray(value)
        for value in (lrt, success, role, fitted_centroid_offset_hz)
    ):
        raise ValueError("Recovery classification arrays cannot contain masked values")
    statistic = np.asarray(lrt)
    valid_fit = np.asarray(success)
    roles = np.asarray(role)
    offsets = np.asarray(fitted_centroid_offset_hz)
    tolerance = _number(localization_tolerance_hz, "Localization tolerance")
    if (
        statistic.ndim != 1
        or not 1 <= statistic.size <= RECOVERY_LIMITS["max_trials"]
        or statistic.dtype.kind not in "fiu"
        or valid_fit.dtype.kind != "b"
        or roles.dtype.kind not in "iu"
        or offsets.dtype.kind not in "fiu"
        or any(array.shape != statistic.shape for array in (valid_fit, roles, offsets))
        or not np.isfinite(statistic).all()
        or np.any(statistic < 0)
        or not np.isfinite(offsets).all()
        or np.any((roles < 0) | (roles > 2))
        or tolerance <= 0
        or not isinstance(threshold, Mapping)
        or threshold.get("status") not in ("available", "unavailable")
        or threshold.get("comparison") != "strict_greater_than"
    ):
        raise ValueError("Recovery classification inputs are invalid")
    decisions = {
        key: np.zeros(statistic.shape, dtype=bool)
        for key in ("decision_valid", "detected", "localized")
    }
    if threshold["status"] == "unavailable":
        if threshold.get("value") is not None:
            raise ValueError(
                "An unavailable recovery threshold cannot declare a cutoff"
            )
        return decisions
    cutoff = _number(threshold.get("value"), "Recovery threshold")
    if cutoff < 0:
        raise ValueError("The recovery threshold must be nonnegative")
    decisions["decision_valid"][:] = valid_fit
    decisions["detected"][:] = valid_fit & (statistic > cutoff)
    decisions["localized"][:] = (
        (roles == 2) & decisions["detected"] & (np.abs(offsets) <= tolerance)
    )
    return decisions


def _simulator():
    # Keep pure threshold/interval helpers independently usable while the
    # scientific application imports its actual native analysis dependency.
    from . import simulator_math

    return simulator_math


def _geometry(effective):
    bins = int(effective["bins"])
    segment_bins = int(effective["segment_bins"])
    dt = float(effective["dt"])
    time = (np.arange(bins, dtype=float) + 0.5) * dt
    gti = np.asarray(effective["gti"], dtype=float)
    mask = np.zeros(bins, dtype=bool)
    starts = []
    for lower, upper in gti:
        first, stop = int(round(lower / dt)), int(round(upper / dt))
        mask[first:stop] = True
        starts.extend(range(first, stop - segment_bins + 1, segment_bins))
    if not starts:
        raise ValueError("The declared GTIs contain no complete analysis segment")
    frequencies = np.fft.fftfreq(segment_bins, dt)
    frequencies = frequencies[frequencies > 0]
    return time, mask, gti, np.asarray(starts, dtype=np.int64), frequencies


def validate_recovery_inputs(
    recipe,
    fit_protocol,
    *,
    injection_rms,
    calibration_trials=64,
    null_trials=32,
    injection_trials=32,
    alpha=0.05,
    max_iterations=500,
    starts=3,
    localization_tolerance_hz=None,
):
    """Validate geometry, a frozen matched fit family, rank and work budgets."""
    if not isinstance(recipe, Mapping) or not isinstance(fit_protocol, Mapping):
        raise ValueError(
            "Recovery requires a stored simulation recipe and explicit fit protocol"
        )
    if set(fit_protocol) != {"min_freq", "max_freq", "parameters"}:
        raise ValueError(
            "The recovery fit protocol requires only min_freq, max_freq and parameters"
        )
    effective_recipe = _simulator().validate_simulation_recipe(
        {**deepcopy(recipe), "generate_events": False}
    )
    calibration_trials = _integer(calibration_trials, "Calibration trials", 32, 2048)
    null_trials = _integer(null_trials, "Held-out null trials", 32, 2048)
    injection_trials = _integer(
        injection_trials, "Injection trials per level", 32, 2048
    )
    max_iterations = _integer(max_iterations, "Maximum fit iterations", 20, 3000)
    starts = _integer(starts, "Starting attempts", 1, 5)
    alpha = _number(alpha, "False-positive target")
    if not RECOVERY_LIMITS["alpha_min"] <= alpha <= RECOVERY_LIMITS["alpha_max"]:
        raise ValueError(
            "The recovery false-positive target must lie between 0.01 and 0.5"
        )
    rank = _rank(calibration_trials, alpha)
    if (
        not isinstance(injection_rms, (list, tuple, np.ndarray))
        or np.ma.isMaskedArray(injection_rms)
        or (isinstance(injection_rms, np.ndarray) and injection_rms.ndim != 1)
        or not 1 <= len(injection_rms) <= 8
    ):
        raise ValueError("Declare between one and eight injection RMS levels")
    levels = [_number(value, "Injection RMS") for value in injection_rms]
    if any(not 0 < value <= 1 for value in levels) or len(set(levels)) != len(levels):
        raise ValueError(
            "Injection RMS levels must be distinct positive values no greater than one"
        )
    # Every deterministic recipe variant is known at admission.  A stronger
    # injection can have unrepresentable rate/covariance controls even when
    # the stored example is numerically valid.  Refuse that protocol before
    # any RNG draw or large trial allocation, rather than calling it a random
    # realization failure later.
    for amplitude in (0.0, *levels):
        _simulator().validate_simulation_recipe(
            {
                **deepcopy(recipe),
                "qpo_rms": amplitude,
                "generate_events": False,
            }
        )
    total = calibration_trials + null_trials + injection_trials * len(levels)
    if total > RECOVERY_LIMITS["max_trials"]:
        raise ValueError(
            "Recovery is limited to 4096 total calibration, held-out and injection trials"
        )
    trajectory_cells = 2 * total * int(effective_recipe["bins"])
    if trajectory_cells > RECOVERY_LIMITS["max_trajectory_cells"]:
        raise ValueError(
            "The requested full rate/count trajectories exceed the four-million-cell recovery limit"
        )
    # Native segment membership depends only on this fixed geometry, not on
    # counts or RNG.  Reject unsupported membership before generating any
    # cohort rather than converting a known protocol error into trial losses.
    _simulator().validate_psd_geometry({**deepcopy(recipe), "generate_events": False})
    time, mask, gti, segment_starts, full_frequency = _geometry(effective_recipe)
    minimum = _number(fit_protocol["min_freq"], "Minimum fitted frequency")
    maximum = _number(fit_protocol["max_freq"], "Maximum fitted frequency")
    if minimum < 0 or minimum >= maximum:
        raise ValueError(
            "The fitted frequency range must be nonnegative and increasing"
        )
    selected = np.flatnonzero((full_frequency >= minimum) & (full_frequency <= maximum))
    frequency = full_frequency[selected]
    parameters = fit_protocol["parameters"]
    names, alternative = _configured_parameters(
        "power_law_lorentzian_constant", parameters
    )
    null = {name: deepcopy(alternative[name]) for name in NULL_PARAMETER_ORDER}
    if alternative["noise"]["lower"] <= 0:
        raise ValueError("The recovery noise bound must be strictly positive")
    amplitude = alternative["lorentzian_amplitude"]
    if amplitude["fixed"] or amplitude["lower"] != 0 or amplitude["upper"] <= 0:
        raise ValueError(
            "The recovery Lorentzian amplitude must be free with a zero lower bound"
        )
    free = [name for name in names if not alternative[name]["fixed"]]
    if not max(3, len(free) + 1) <= len(frequency) <= MAX_ASSESSMENT_BINS:
        raise ValueError(
            "The selected band must have more bins than free parameters and at most 8192 bins"
        )
    centroid = alternative["lorentzian_frequency"]
    centroid_range = (
        [centroid["value"], centroid["value"]]
        if centroid["fixed"]
        else [centroid["lower"], centroid["upper"]]
    )
    if centroid_range[0] < frequency[0] or centroid_range[1] > frequency[-1]:
        raise ValueError(
            "The declared centroid search or fixed template must lie in the actual selected PSD bins"
        )
    if not centroid["fixed"] and starts < 2:
        raise ValueError(
            "A free-centroid recovery requires at least two starting attempts"
        )
    width = alternative["lorentzian_fwhm"]
    minimum_width = width["value"] if width["fixed"] else width["lower"]
    resolution = 1.0 / (int(effective_recipe["segment_bins"]) * effective_recipe["dt"])
    if minimum_width < resolution and not np.isclose(
        minimum_width, resolution, rtol=1e-12, atol=0
    ):
        raise ValueError(
            "Recovery Lorentzian widths must be at least the Fourier resolution"
        )
    for model, configured in (
        ("power_law_constant", null),
        ("power_law_lorentzian_constant", alternative),
    ):
        evaluate_model(
            frequency, model, {name: row["value"] for name, row in configured.items()}
        )
    work = total * len(frequency) * starts * max_iterations * 2
    if work > MAX_ASSESSMENT_WORK:
        raise ValueError(
            "The requested trial, PSD-bin and fitting controls exceed the recovery fit-work limit"
        )
    tolerance = _number(
        effective_recipe["qpo_fwhm"]
        if localization_tolerance_hz is None
        else localization_tolerance_hz,
        "Localization tolerance",
    )
    if tolerance <= 0:
        raise ValueError("The localization tolerance must be positive")
    target_frequency = effective_recipe["qpo_frequency"]
    target_in_search = centroid_range[0] <= target_frequency <= centroid_range[1]
    localization_overlap = (
        centroid_range[1] >= target_frequency - tolerance
        and centroid_range[0] <= target_frequency + tolerance
    )
    return {
        "version": RECOVERY_VERSION,
        "statistic": "paired_full_gamma_likelihood_improvement",
        "null_model": "power_law_constant",
        "alternative_model": "power_law_lorentzian_constant",
        "normalization": "leahy",
        "fit_protocol": {
            "min_freq": minimum,
            "max_freq": maximum,
            "parameters": deepcopy(alternative),
        },
        "search_strategy": SEARCH_STRATEGY,
        "starts": starts,
        "max_iterations": max_iterations,
        "frequency_range": [float(frequency[0]), float(frequency[-1])],
        "selected_frequency_indices": selected.tolist(),
        "selected_frequency": frequency.tolist(),
        "frequency_resolution": float(resolution),
        "n_bins": int(len(frequency)),
        "segment_start_indices": segment_starts.tolist(),
        "segments_used": int(len(segment_starts)),
        "psd": {
            "method": "AveragedPowerspectrum.from_lightcurve",
            "normalization": "leahy",
            "use_common_mean": True,
            "segment_size": effective_recipe["segment_size"],
            "segment_bins": effective_recipe["segment_bins"],
            "segments_used": int(len(segment_starts)),
            "used_bins": int(len(segment_starts))
            * int(effective_recipe["segment_bins"]),
            "discarded_observed_bins": int(np.count_nonzero(mask))
            - int(len(segment_starts)) * int(effective_recipe["segment_bins"]),
            "gap_bins": int(len(time) - np.count_nonzero(mask)),
            "complete_segment_policy": "Refuse any zero-total complete segment; never omit, replace or redraw it",
            "fourier_endpoints": "Strictly positive np.fft.fftfreq bins; even-length Nyquist excluded",
        },
        "calibration_trials": calibration_trials,
        "null_trials": null_trials,
        "injection_trials": injection_trials,
        "injection_rms": levels,
        "total_trials": total,
        "alpha": alpha,
        "calibration_rank": rank,
        "localization_tolerance_hz": tolerance,
        "localization_target_hz": effective_recipe["qpo_frequency"],
        "target_within_centroid_search": bool(target_in_search),
        "localization_window_overlaps_search": bool(localization_overlap),
        "localization_rule": "Detected injection with absolute fitted-centroid offset from the latent recipe target no greater than the declared tolerance",
        "trajectory_cells": trajectory_cells,
        "trajectory_cell_limit": RECOVERY_LIMITS["max_trajectory_cells"],
        "work_estimate": work,
        "work_limit": MAX_ASSESSMENT_WORK,
        "role_names": {str(key): value for key, value in ROLE_NAMES.items()},
        "metric_sources": "Only heldout_null rows estimate false-positive frequency; injection levels are separate evaluations; calibration decisions are descriptive only",
        "decision_rule": "Strict lrt > upper-rank calibration threshold; ties are nondetections",
        "invalid_trial_convention": INVALID_RECOVERY_CONVENTION,
        "limitations": list(RECOVERY_LIMITATIONS),
        "effective_recipe": effective_recipe,
        "observed_bins": int(np.count_nonzero(mask)),
        "gti": gti.tolist(),
        "time_bins": int(len(time)),
    }


def _row_schedule(protocol):
    for role, count in (
        (0, protocol["calibration_trials"]),
        (1, protocol["null_trials"]),
    ):
        for trial in range(count):
            yield role, -1, trial, 0.0
    for level, amplitude in enumerate(protocol["injection_rms"]):
        for trial in range(protocol["injection_trials"]):
            yield 2, level, trial, amplitude


def recover_qpo(
    recipe,
    fit_protocol,
    *,
    injection_rms,
    calibration_trials=64,
    null_trials=32,
    injection_trials=32,
    alpha=0.05,
    seed,
    max_iterations=500,
    starts=3,
    localization_tolerance_hz=None,
    emit=None,
    should_cancel=None,
):
    """Run all disjoint reference/evaluation observations through actual PSD fits."""
    seed = _integer(seed, "Random seed", 0, 2**32 - 1)
    protocol = validate_recovery_inputs(
        recipe,
        fit_protocol,
        injection_rms=injection_rms,
        calibration_trials=calibration_trials,
        null_trials=null_trials,
        injection_trials=injection_trials,
        alpha=alpha,
        max_iterations=max_iterations,
        starts=starts,
        localization_tolerance_hz=localization_tolerance_hz,
    )
    simulator = _simulator()
    effective = protocol["effective_recipe"]
    time, mask, gti, segment_starts, full_frequency = _geometry(effective)
    selected = np.asarray(protocol["selected_frequency_indices"], dtype=np.int64)
    frequency = full_frequency[selected]
    total = protocol["total_trials"]
    bins = len(time)
    null_parameters = {
        name: deepcopy(protocol["fit_protocol"]["parameters"][name])
        for name in NULL_PARAMETER_ORDER
    }
    alternative_parameters = deepcopy(protocol["fit_protocol"]["parameters"])
    trials = {
        "index": np.arange(total, dtype=np.int64),
        **{
            key: np.zeros(total, dtype=np.int64)
            for key in ("role", "injection_index", "trial_index", "m")
        },
        **{
            key: np.zeros(total, dtype=bool)
            for key in (
                "generation_success",
                "psd_success",
                "success",
                "detected",
                "decision_valid",
                "localized",
            )
        },
        **{
            key: np.zeros(total, dtype=float)
            for key in (
                "qpo_rms",
                "null_log_likelihood",
                "alternative_log_likelihood",
                "lrt",
                "fitted_centroid_offset_hz",
            )
        },
        "counts": np.zeros((total, bins), dtype=np.int64),
        "latent_rate": np.zeros((total, bins), dtype=float),
        "psd_power": np.zeros((total, len(frequency)), dtype=float),
        "segment_totals": np.zeros((total, len(segment_starts)), dtype=np.int64),
        "null_parameters": np.zeros((total, len(NULL_PARAMETER_ORDER)), dtype=float),
        "alternative_parameters": np.zeros(
            (total, len(ALTERNATIVE_PARAMETER_ORDER)), dtype=float
        ),
    }
    failures = []
    trial_states = []
    generation_diagnostics = []
    fit_diagnostics = []
    warnings = []
    cancel = should_cancel or (lambda: False)

    def check_cancelled():
        if cancel():
            raise FitCancelled("The count-process recovery experiment was cancelled")

    for index, (role, level, trial, amplitude) in enumerate(_row_schedule(protocol)):
        check_cancelled()
        namespace = (1, role, level + 1, trial)
        trials["role"][index] = role
        trials["injection_index"][index] = level
        trials["trial_index"][index] = trial
        trials["qpo_rms"][index] = amplitude
        state = {"seed": seed, "stream_key": list(namespace)}
        generated_diagnostics = {}
        fit_info = {"index": index, "null": None, "alternative": None}
        stage = "generation"
        try:
            observation = simulator.simulate_observation(
                {**deepcopy(recipe), "qpo_rms": amplitude, "generate_events": False},
                seed=seed,
                stream_key=namespace,
                should_cancel=cancel,
            )
            state = deepcopy(observation["rng"])
            generated_diagnostics = {
                "diagnostics": deepcopy(observation["diagnostics"]),
                "latent_initial_state": deepcopy(observation["latent_initial_state"]),
                "latent_final_state": deepcopy(observation["latent_final_state"]),
            }
            if (
                not np.array_equal(observation["time"], time)
                or not np.array_equal(observation["observed_mask"], mask)
                or not np.array_equal(observation["gti"], gti)
            ):
                raise ValueError(
                    "A generated recovery observation changed its declared grid or observing window"
                )
            trials["counts"][index] = observation["counts"]
            trials["latent_rate"][index] = observation["latent_rate"]
            trials["generation_success"][index] = True
            trials["segment_totals"][index] = [
                np.sum(
                    observation["counts"][start : start + effective["segment_bins"]],
                    dtype=np.int64,
                )
                for start in segment_starts
            ]
            warnings.extend(observation.get("warnings", []))
            stage = "psd"
            snapshot = simulator.compute_observation_psd(observation)
            if not np.array_equal(snapshot["freq"], full_frequency) or len(
                snapshot["power"]
            ) != len(full_frequency):
                raise ValueError(
                    "The actual PSD frequency grid disagrees with the declared complete-segment geometry"
                )
            powers = np.asarray(snapshot["power"])[selected]
            averaging = _integer(snapshot["m"], "Actual PSD averaging", 1, 2**53 - 1)
            if (
                averaging != len(segment_starts)
                or not np.isfinite(powers).all()
                or np.any(powers < 0)
            ):
                raise ValueError(
                    "The actual selected PSD is negative/nonfinite or its complete-segment averaging changed"
                )
            trials["psd_power"][index] = powers
            trials["m"][index] = averaging
            trials["psd_success"][index] = True
            warnings.extend(snapshot.get("warnings", []))
            stage = "fit_input"
            if np.any(powers <= 0):
                raise ValueError(
                    "The actual PSD is retained, but the Gamma paired fit requires strictly positive selected powers"
                )
            stage = "paired_fit"
            result, failure, diagnostics = _evaluate_dataset(
                frequency,
                powers,
                averaging,
                null_parameters,
                alternative_parameters,
                max_iterations,
                starts,
                cancel,
            )
            fit_info = {"index": index, **diagnostics}
            if failure:
                failures.append({"index": index, **failure})
            else:
                trials["success"][index] = True
                trials["lrt"][index] = result["lrt"]
                for model_key, order in (
                    ("null", NULL_PARAMETER_ORDER),
                    ("alternative", ALTERNATIVE_PARAMETER_ORDER),
                ):
                    fitted = result[f"{model_key}_fit"]
                    values = {row["name"]: row["value"] for row in fitted["parameters"]}
                    trials[f"{model_key}_parameters"][index] = [
                        values[name] for name in order
                    ]
                    trials[f"{model_key}_log_likelihood"][index] = fitted["statistics"][
                        "log_likelihood"
                    ]
                    warnings.extend(fitted.get("warnings", []))
                trials["fitted_centroid_offset_hz"][index] = (
                    trials["alternative_parameters"][index, 4]
                    - effective["qpo_frequency"]
                )
        except FitCancelled:
            raise
        except (ValueError, FloatingPointError, OverflowError) as error:
            partial_rng = getattr(error, "rng", None)
            if isinstance(partial_rng, Mapping):
                state = deepcopy(partial_rng)
            partial_diagnostics = getattr(error, "diagnostics", None)
            if isinstance(partial_diagnostics, Mapping):
                if stage == "psd":
                    generated_diagnostics["psd_unavailable"] = deepcopy(
                        partial_diagnostics
                    )
                else:
                    generated_diagnostics["diagnostics"] = deepcopy(partial_diagnostics)
            partial_values = getattr(error, "partial", None)
            if isinstance(partial_values, Mapping):
                generated_diagnostics.update(deepcopy(partial_values))
            failures.append(
                {
                    "index": index,
                    "stage": str(getattr(error, "stage", stage)),
                    "message": str(error),
                }
            )
        trial_states.append(state)
        generation_diagnostics.append(generated_diagnostics)
        fit_diagnostics.append(fit_info)
        if emit is not None:
            emit(
                "progress",
                (
                    (index + 1) / total * 0.98,
                    f"Completed {index + 1} of {total} disjoint recovery observations; {len(failures)} failures retained",
                ),
            )
    check_cancelled()
    calibration_mask = trials["role"] == 0
    threshold = recovery_threshold(
        trials["lrt"][calibration_mask], trials["success"][calibration_mask], alpha
    )
    trials.update(
        classify_recovery(
            trials["lrt"],
            trials["success"],
            trials["role"],
            trials["fitted_centroid_offset_hz"],
            threshold,
            protocol["localization_tolerance_hz"],
        )
    )
    heldout = trials["role"] == 1
    metrics = {
        "heldout_null": summarize_recovery(
            trials["detected"][heldout], trials["decision_valid"][heldout]
        ),
        "injected": [],
    }
    for level, amplitude in enumerate(protocol["injection_rms"]):
        group = (trials["role"] == 2) & (trials["injection_index"] == level)
        metrics["injected"].append(
            {
                "injection_index": level,
                "qpo_rms": amplitude,
                **summarize_recovery(
                    trials["detected"][group], trials["decision_valid"][group]
                ),
                "localized_recovery": summarize_recovery(
                    trials["localized"][group], trials["decision_valid"][group]
                ),
            }
        )
    if threshold["status"] != "available":
        warnings.append(
            "A calibration-null score is unknown; the frozen threshold is unavailable and all evaluation point estimates are withheld."
        )
    if failures:
        warnings.append(
            "Every failed generation, PSD or fit remains recorded; earlier valid trajectories and spectra are retained, and no observation was redrawn."
        )
    if not protocol["target_within_centroid_search"]:
        warnings.append(
            "The latent injection target is outside the declared centroid search or fixed template; this is an off-target recovery control."
        )
    if not protocol["localization_window_overlaps_search"]:
        warnings.append(
            "The declared search cannot enter the localization window, so a detected off-target peak cannot satisfy localized injection recovery."
        )
    warnings.extend(
        [
            "Rates, false-positive frequencies and localization recovery are conditional on this fixed process recipe and decision rule, not a general significance statement for an observed source.",
            "The source example is not an evaluation trial; calibration, held-out null and every injection level use separate SeedSequence namespaces.",
        ]
    )
    return {
        "recipe": {"requested": deepcopy(recipe), "effective": deepcopy(effective)},
        "protocol": protocol,
        "effective_injection_rms": list(protocol["injection_rms"]),
        "axes": {
            "time": time,
            "observed_mask": mask,
            "gti": gti,
            "freq": frequency,
            "segment_start_indices": segment_starts,
        },
        "trials": trials,
        "rng": {
            "algorithm": "Disjoint SeedSequence count-process recovery v1",
            "seed": seed,
            "namespace_convention": RNG_NAMESPACE_CONVENTION,
            "trial_states": trial_states,
        },
        "generation_diagnostics": generation_diagnostics,
        "fit_diagnostics": fit_diagnostics,
        "failures": failures,
        "threshold": threshold,
        "metrics": metrics,
        "warnings": list(dict.fromkeys(warnings)),
        "limitations": list(RECOVERY_LIMITATIONS),
    }
