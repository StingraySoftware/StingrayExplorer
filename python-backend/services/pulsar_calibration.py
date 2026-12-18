"""Conditional, full-grid Monte Carlo under a constant rate on the GTI union."""

from hashlib import sha256
import json

import numpy as np


WARNING = (
    "Search-wide calibration assumes continuous homogeneous Poisson arrivals "
    "conditional on the selected count and fixed GTIs. It excludes red noise, "
    "dead time and trials outside this grid, including data-driven grid selection."
)


def simulate(data, settings, frequencies, evaluate, cancel, progress):
    """Reuse each null realization across every frequency, preserving dependencies."""
    config = settings["calibration"]
    count = config["simulations"]
    rng = np.random.Generator(np.random.PCG64(config["seed"]))
    starts, stops = data["gti_offsets"].T
    edges = np.r_[0.0, np.cumsum(stops - starts)]
    if not np.all(np.diff(edges) > 0):
        raise ValueError("The observing window loses precision in calibration")
    maxima = []
    for index in range(count):
        cancel()
        # Conditional on the count, arrival times are uniform in live time.
        elapsed = rng.random(len(data["times"])) * edges[-1]
        rows = np.searchsorted(edges[1:], elapsed, side="right")
        if np.any(rows >= len(starts)):
            raise ValueError("The calibration clock cannot resolve a GTI boundary")
        times = starts[rows] + (elapsed - edges[rows])
        if np.any(times >= stops[rows]):
            raise ValueError("The calibration clock cannot resolve a GTI boundary")
        times.sort()
        best = -np.inf
        for frequency in frequencies:
            cancel()
            value = evaluate(times, float(frequency))
            if not np.isfinite(value) or value < 0:
                raise ValueError("Nonfinite or negative simulated search statistic")
            best = max(best, float(value))
        maxima.append(best)
        if progress and (index + 1 == count or index % max(1, count // 100) == 0):
            progress((index + 2) / (count + 1), "Calibrating the full search grid")
    return maxima


def fold_statistic(profile):
    """Integer Pearson numerator keeps all permutations of a profile tied."""
    n = int(profile.sum())
    return (len(profile) * int(profile @ profile) - n * n) / n


def calibrated(inference, settings, observed, maxima, photons):
    """Reconstruct probability and digest from saved draws without rerunning a job."""
    config = settings["calibration"]
    count = config["simulations"]
    if (
        not isinstance(maxima, list)
        or len(maxima) != count
        or any(
            type(x) not in (float, int) or not 0 <= x <= 256 * photons for x in maxima
        )
    ):
        raise ValueError("Invalid search calibration maxima")
    maxima = list(map(float, maxima))
    if settings["method"] == "epoch_folding":
        # The public kernel divides by sqrt(mean)**2 and sums in phase order.
        # Recover the discrete sum-of-squares lattice for exact inclusive ties.
        bins = settings["nbin"]
        squares = round((float(observed) + photons) * photons / bins)
        observed = (bins * squares - photons * photons) / photons
    exceedances = sum(x >= float(observed) for x in maxima)
    digest = sha256(
        json.dumps(
            [settings, maxima], sort_keys=True, allow_nan=False, separators=(",", ":")
        ).encode()
    ).hexdigest()
    return {
        **inference,
        "global_p_value": (1 + exceedances) / (1 + count),
        "global_probability_status": "conditional_monte_carlo_grid_maximum",
        "interpretation": WARNING,
        "calibration": {
            **config,
            "algorithm": "pcg64_uniform_gti_maximum_v1",
            "observed_maximum": float(observed),
            "exceedances": exceedances,
            "resolution": 1 / (1 + count),
            "maxima": maxima,
            "sha256": digest,
        },
    }
