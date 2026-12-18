"""Local Z squared n peak with an event-level sampling error."""

import numpy as np
from scipy.optimize import brentq

WARNING = (
    "Peak refinement is conditional on the selected alias and independent photons. "
    "Local frequency errors exclude timing systematics and search selection. "
    "Grid probabilities do not include the refined frequency."
)


def _derivatives(phases, offsets, nharm):
    """Value, score, curvature and influence of each arrival on the score."""
    total = score = curvature = 0.0
    influence = np.zeros(len(phases))
    for k in range(1, nharm + 1):
        phasor = np.exp(2j * np.pi * k * phases)
        velocity = 2j * np.pi * k * offsets
        derivative = velocity * phasor
        first = phasor.mean()
        second = derivative.mean()
        total += abs(first) ** 2
        score += (first.conjugate() * second).real
        curvature += (
            abs(second) ** 2 + (first.conjugate() * (velocity * derivative).mean()).real
        )
        influence += (first.conjugate() * derivative + second.conjugate() * phasor).real
    return 2 * len(phases) * total, score, curvature, influence


def status(settings, candidate, summary):
    count = settings["frequency_count"]
    if candidate["index"] in (0, count - 1):
        return "grid_edge"
    step = (settings["frequency_max"] - settings["frequency_min"]) / (count - 1)
    if step * summary["elapsed_duration"] * settings["nharm"] > 0.5:
        return "underresolved_grid"
    if summary["selected_event_count"] < 50:
        return "sparse_profile"
    return None


def refine(settings, data, candidate, phases, cancel, *, saved=None):
    """Solve the score locally. Reopening checks the stored stationary point."""
    reason = status(settings, candidate, data["input_summary"])
    if reason:
        return {"status": reason}
    grid = np.linspace(
        settings["frequency_min"],
        settings["frequency_max"],
        settings["frequency_count"],
    )
    index = candidate["index"]
    centre = grid[index]
    left, right = grid[index - 1], grid[index + 1]
    # The common phase rotation from translating the frequency perturbation
    # to the observation centre cancels out of all harmonic powers.
    offsets = data["time_offsets"] - np.mean(data["time_offsets"])

    def evaluate(delta):
        cancel()
        return _derivatives(phases + delta * offsets, offsets, settings["nharm"])

    def score(delta):
        return evaluate(delta)[1]

    if not (score(left - centre) > 0 and score(right - centre) < 0):
        return {"status": "unbracketed"}
    if saved is not None:
        frequency = saved.get("frequency")
        if type(frequency) not in (int, float) or not left < frequency < right:
            raise ValueError("Invalid saved refined frequency")
    else:
        delta = brentq(
            score, left - centre, right - centre, xtol=np.finfo(float).tiny, maxiter=64
        )
        frequency = float(centre + delta)
    value, slope, curvature, contributions = evaluate(frequency - centre)
    if not (
        left < frequency < right
        and np.isfinite(curvature)
        and curvature < 0
        and value >= candidate["statistic"] - 1e-10 * max(1.0, value)
    ):
        raise ValueError(
            "The chosen grid cannot resolve an interior peak. Refine the grid or disable peak fitting."
        )
    if abs(slope / curvature) > 8 * np.spacing(frequency):
        raise ValueError("The refined frequency does not resolve a stationary point")
    error = contributions.std(ddof=1) / (np.sqrt(len(offsets)) * abs(curvature))
    return {
        "status": "fitted",
        "index": int(index),
        "frequency": float(frequency),
        "statistic": float(value),
        "frequency_error": float(error)
        if np.isfinite(error) and error > np.spacing(frequency)
        else None,
        "error_method": "conditional_photon_influence_v1",
    }


def validate_projection(result, settings, candidate, summary):
    if not isinstance(result, dict):
        raise ValueError("Missing peak refinement")
    reason = status(settings, candidate, summary)
    if reason or result.get("status") == "unbracketed":
        if result != {"status": reason or "unbracketed"}:
            raise ValueError("Invalid peak status")
        return
    grid = np.linspace(
        settings["frequency_min"],
        settings["frequency_max"],
        settings["frequency_count"],
    )
    i = candidate["index"]
    error = result.get("frequency_error")
    if (
        set(result)
        != {
            "status",
            "index",
            "frequency",
            "statistic",
            "frequency_error",
            "error_method",
        }
        or result["status"] != "fitted"
        or result["index"] != i
        or result["error_method"] != "conditional_photon_influence_v1"
        or type(result["frequency"]) not in (float, int)
        or not grid[i - 1] < result["frequency"] < grid[i + 1]
        or type(result["statistic"]) not in (float, int)
        or not candidate["statistic"] - 1e-10 * max(1.0, candidate["statistic"])
        <= result["statistic"]
        <= 2 * summary["selected_event_count"] * settings["nharm"] * (1 + 1e-12)
        or (
            error is not None
            and (type(error) not in (float, int) or not 0 < error < np.inf)
        )
    ):
        raise ValueError("Invalid peak refinement")
