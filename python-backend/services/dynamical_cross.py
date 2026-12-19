"""Time-resolved complex cross spectra on aligned complete light-curve bins."""

import numpy as np
from scipy.fft import rfft, rfftfreq
from stingray.fourier import normalize_periodograms

from .analysis_helpers import collect_warnings
from .stored_results import publish_record, stored_result_field

OPERATION = "dynamical_cross_spectrum"
UNITS = {"leahy": "", "none": "ct2", "abs": "ct2 / (Hz s2)", "frac": "1 / Hz"}


def calculate(centres, counts, starts, stops, samples, dt, norm, warnings):
    """Preserve gaps and start a fresh segmentation grid at each common run."""
    lengths = stops - starts
    segments = int((lengths // samples).sum())
    frequencies = (samples - 1) // 2
    if segments * frequencies > 65_536:
        raise ValueError(
            "Select a shorter interval or rebin the curves to at most 65,536 time-frequency cells"
        )
    tails = int((lengths % samples).sum())
    if tails:
        warnings.append(f"Excluded {tails} trailing bins across common observing runs.")
    offsets = np.concatenate(
        [
            start + samples * np.arange(length // samples)
            for start, length in zip(starts, lengths)
            if length >= samples
        ]
    )
    indices = offsets[:, None] + np.arange(samples)
    x, y = [np.asarray(c[indices], dtype=float) for c in counts]
    mask = np.any(x != 0, axis=1) & np.any(y != 0, axis=1)
    if not mask.any():
        raise ValueError("No complete segment has photons in both channels")
    if not mask.all():
        warnings.append(
            f"Excluded {int((~mask).sum())} segments with an empty channel."
        )
    x, y = x[mask], y[mask]
    beginning = centres[offsets[mask]] - dt / 2
    duration = samples * dt
    time = np.asarray(beginning + duration / 2, dtype=float)
    if not np.isfinite(time).all() or np.any(np.diff(time) <= 0):
        raise ValueError("Shift the time reference to resolve the segment centres")
    freq = rfftfreq(samples, float(dt))[1 : 1 + frequencies]
    with collect_warnings(warnings):
        a, b = [rfft(array, axis=1)[:, 1 : 1 + frequencies] for array in (x, y)]
        photons = np.sqrt(x.sum(axis=1).mean() * y.sum(axis=1).mean())
        cross = normalize_periodograms(
            a.conj() * b,
            float(dt),
            samples,
            photons / samples,
            n_ph=photons,
            norm=norm,
            power_type="all",
        )
    if not np.isfinite(cross).all() or not np.isfinite(freq).all():
        raise ValueError("Invalid cross powers or frequencies")
    phase = np.angle(cross).ravel().astype(object)
    phase[cross.ravel() == 0] = None
    warnings.append(
        "Each cell is one Fourier estimate. Single-segment phase uncertainties are unavailable."
    )
    return dict(
        time=np.repeat(time, frequencies).tolist(),
        freq=np.tile(freq, len(time)).tolist(),
        power_real=cross.real.ravel().tolist(),
        power_imag=cross.imag.ravel().tolist(),
        phase=phase.tolist(),
        n_segments=len(time),
        n_freq=frequencies,
        dt=float(dt),
        segment_size=float(duration),
        norm=norm,
        dropped_tail_bins=tails,
        empty_segments=int((~mask).sum()),
        warnings=warnings,
    )


def publish(service, request, inputs, data):
    unit = UNITS[request.norm]
    name = request.output_name
    units = {
        "time": "s",
        "freq": "Hz",
        "phase": "rad",
        "power_real": unit,
        "power_imag": unit,
    }
    error = publish_record(
        service.state,
        name,
        data,
        operation=OPERATION,
        input_source={
            "kind": "lightcurve_pair",
            "inputs": inputs,
            "result_ids": list(request.expected_lightcurve_ids),
            "names": list(request.lightcurve_names),
        },
        parameters={
            "dt": data["dt"],
            "segment_size": data["segment_size"],
            "requested_segment_size": request.segment_size,
            "norm": request.norm,
            "common_mean": True,
            "phase_definition": "arg(conj(FFT1) * FFT2)",
        },
        units=units,
    )
    if error:
        raise ValueError(error)
    return service.create_result(
        True,
        {**data, "metadata": {"units": units}},
        "Dynamical cross spectrum computed",
        warnings=data["warnings"],
        **stored_result_field(service.state, name),
    )
