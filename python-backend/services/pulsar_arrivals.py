"""First-harmonic pulse arrival estimates in the original event clock."""

from fractions import Fraction
from math import floor

import numpy as np
from scipy.optimize import brentq

from .pulsar_spin import coefficients, turns


WARNING = (
    "Arrival times mark the fitted fundamental maximum nearest the row centre in phase. "
    "Approximate independent Poisson errors omit profile evolution, clock uncertainty, "
    "binning systematics and uncertainty in the timing solution."
)


def _row(counts, window, start, stop, settings):
    if not window.any():
        return {"status": "no_exposure"}
    if np.any(window <= 0):
        return {"status": "incomplete_phase"}
    if not np.isclose(window.sum(), stop - start, atol=0, rtol=2e-12):
        return {"status": "interrupted_window"}
    if counts.sum() < 50:
        return {"status": "sparse_profile"}
    angles = 2 * np.pi * (np.arange(len(counts)) + 0.5) / len(counts)
    # Centre phases correspond to the stored exposure-corrected rates.
    rates = counts / window
    variance = counts / window**2
    fundamental = np.dot(rates, np.exp(1j * angles))
    strength = abs(fundamental)
    if not np.isfinite(strength) or strength < 3 * np.sqrt(variance.sum()):
        return {"status": "weak_fundamental"}
    angle = np.angle(fundamental)
    phase = float((angle / (2 * np.pi)) % 1)
    if phase == 1:
        phase = 0.0
    gradient = np.sin(angles - angle) / (2 * np.pi * strength)
    sigma = float(np.sqrt(np.dot(variance, gradient**2)))
    if not np.isfinite(sigma) or sigma <= 32 * np.finfo(float).eps:
        return {"status": "unresolved_error"}

    middle = Fraction(float((start + stop) / 2))
    derivatives = coefficients(settings)
    f = Fraction(settings["frequency"])
    target = Fraction(phase)
    centre = turns(middle, f, derivatives)
    cycle = floor(centre - target + Fraction(1, 2))
    delta = float(cycle + target - centre)
    a, b = map(Fraction, derivatives or (0, 0))
    speed = float(f + middle * (a + middle * b / 2))
    slope = float(a + middle * b)

    def residual(x):
        return x * (speed + x * (slope / 2 + x * float(b) / 6)) - delta

    lo, hi = start - float(middle), stop - float(middle)
    if residual(lo) > 0 or residual(hi) <= 0:
        return {"status": "outside_row"}
    offset = brentq(residual, lo, hi, xtol=np.finfo(float).tiny)
    arrival = float(middle) + offset
    instantaneous = speed + offset * (slope + offset * float(b) / 2)
    if (
        not start <= arrival < stop
        or instantaneous <= 0
        or sigma / instantaneous <= abs(np.spacing(arrival))
    ):
        return {"status": "unresolved_error"}
    return {
        "status": "measured",
        "time_offset": float(arrival),
        "time_error": float(sigma / instantaneous),
        "phase": phase,
        "phase_error": sigma,
        "cycle": cycle,
    }


def estimate(matrix, exposure, edges, settings):
    return [
        _row(counts, window, start, stop, settings)
        for counts, window, start, stop in zip(
            matrix, exposure, edges[:-1], edges[1:], strict=True
        )
    ]


def verify(record, matrix, exposure, edges, settings):
    if not settings.get("measure_arrivals"):
        if "arrival_times" in record:
            raise ValueError("Unexpected phaseogram arrival times")
        return
    rows = record.get("arrival_times")
    if (
        WARNING not in record["warnings"]
        or not isinstance(rows, list)
        or len(rows) != len(matrix)
    ):
        raise ValueError("Missing phaseogram arrival times or warning")
    for row, expected in zip(
        rows, estimate(matrix, exposure, edges, settings), strict=True
    ):
        if not isinstance(row, dict) or set(row) != set(expected):
            raise ValueError("Invalid phaseogram arrival fields")
        for key, value in expected.items():
            actual = row[key]
            if isinstance(value, float):
                if type(actual) not in (int, float) or not np.isclose(
                    actual, value, atol=1e-14, rtol=2e-12
                ):
                    raise ValueError("Invalid phaseogram arrival measurement")
            elif type(actual) is not type(value) or actual != value:
                raise ValueError("Invalid phaseogram arrival status or cycle")
