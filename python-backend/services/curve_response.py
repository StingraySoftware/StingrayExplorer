"""Causal transfer of a measured driver through Stingray impulse responses."""

from copy import deepcopy

import numpy as np
from stingray import Lightcurve

from .curve_corrections import require_normalized
from .curve_exposure import measurement_variance


def _tutorial_kernel(simulator, details):
    """Use exactly the two-peak preset of the Stingray simulator tutorial."""
    dt = simulator.dt
    rate = 1 / dt
    # The upstream grids truncate the time offsets and evaluate an
    # unnormalized exponential up to exp(0.6 * 4 / dt) before scaling.
    if not 2 <= rate <= 256 or not rate.is_integer():
        raise ValueError("Use a regular grid with 2 to 256 whole bins per second")
    parameters = dict(t1=3, t2=4, t3=10, p1=1, p2=1.4, rise=0.6, decay=0.1)
    kernel = simulator.relativistic_ir(**parameters)
    if (
        len(kernel) != int(10 * rate) + 1
        or np.count_nonzero(kernel) != int(7 * rate) + 1
        or not np.isfinite(kernel).all()
        or np.any(kernel < 0)
    ):
        raise ValueError("Stingray cannot represent the tutorial response on this grid")
    details.update(
        kernel_bins=len(kernel), response_parameters=parameters,
        response_gain=float(np.sum(kernel)),
    )
    return kernel


def predict_response(source, indices, breaks, request, warnings, details):
    from stingray.simulator.simulator import Simulator

    delay, width = request.delay_bins, request.width_bins
    if len(indices) > 262_144 or len(breaks) > 1025:
        raise ValueError("Choose at most 262,144 observed bins and 1,024 continuous runs")
    require_normalized(source, indices)
    dt = float(source.dt)
    counts = np.asarray(source.counts[indices], dtype=float)
    variance = measurement_variance(source, indices)
    if not np.isfinite(counts).all() or not np.isfinite(variance).all():
        raise ValueError("The driver values or variances exceed working precision")
    # Only the deterministic convolution branch is used. It consumes no
    # random draws, and never rescales the supplied driver to a target rms.
    simulator = Simulator(dt=dt, N=len(indices), mean=float(counts.mean()), rms=0)
    if request.method == "relativistic":
        kernel = _tutorial_kernel(simulator, details)
        warnings.append(
            "Stingray two-peak tutorial response. Its gain depends on the time bin. "
            "This is an illustrative transfer function, not a fit to a physical geometry."
        )
    else:
        # simple_ir truncates time / dt to an integer. The request specifies
        # exact bins, so avoid rounding just below the intended integer.
        kernel = simulator.simple_ir(
            np.nextafter(delay * dt, np.inf),
            np.nextafter(width * dt, np.inf),
            request.intensity,
        )
        if len(kernel) != delay + width or np.count_nonzero(kernel) != width:
            raise ValueError("Cannot represent this response on the selected time grid")
    size = len(kernel)
    if np.any(np.diff(breaks) < size):
        raise ValueError(
            "Each observed run must span the full response. "
            "Shorten the response or trim the input."
        )

    times, predictions, errors, gtis = [], [], [], []
    for left, right in zip(breaks[:-1], breaks[1:], strict=True):
        # Full mode works for a single tap as well. Keep bins whose
        # complete causal support is in the same observed run.
        values = counts[left:right]
        convolution = simulator.simulate(values, kernel, "full")
        predicted = convolution.counts[size - 1 : len(values)]
        rows = indices[left + size - 1 : right]
        centres = source.time[rows]
        # Independent measurement errors propagate with squared weights.
        if request.method == "relativistic":
            noise = np.convolve(variance[left:right], kernel**2, mode="valid")
            sigma = np.asarray(np.sqrt(noise), dtype=float)
        else:
            # A rectangular kernel makes this a sliding sum of variances.
            cumulative = np.r_[0, np.cumsum(variance[left : right - delay], dtype=np.longdouble)]
            noise = cumulative[width:] - cumulative[:-width]
            sigma = np.asarray(np.sqrt(noise) * request.intensity, dtype=float)
        if (
            len(predicted) != len(rows)
            or not np.isfinite(predicted).all()
            or not np.isfinite(sigma).all()
        ):
            raise ValueError("The response or propagated errors exceed working precision")
        times.append(centres)
        predictions.append(predicted)
        errors.append(sigma)
        gtis.append([centres[0] - dt / 2, centres[-1] + dt / 2])

    result = Lightcurve(
        np.concatenate(times), np.concatenate(predictions), dt=source.dt,
        mjdref=source.mjdref, gti=np.asarray(gtis), err=np.concatenate(errors),
        err_dist="gauss", mission=source.mission, instr=source.instr, skip_checks=True,
    )
    for key in ("timesys", "timeref", "ephem"):
        setattr(result, key, deepcopy(getattr(source, key, None)))
    warnings.append(
        "Model prediction only. No photon noise was added. Errors assume independent "
        "input measurements and exclude correlations between overlapping predictions. "
        f"Removed the first {size - 1} bins of each run for complete response history."
    )
    return result
