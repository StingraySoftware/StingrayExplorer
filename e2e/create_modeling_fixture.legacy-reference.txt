"""Generate a reproducible stochastic observation for packaged PSD fitting.

The positive Cox intensity contains a damped stochastic oscillator near 5 Hz
and a weak red component. Poisson sampling, lognormal intensity and the finite
window modify its PSD, so the oscillator settings are not fit-recovery truth.
Exact likelihood and parameter-recovery oracles belong in the independent
Gamma-periodogram tests. This fixture exercises the real observation workflow.
"""

import argparse
import json
from pathlib import Path

from astropy.io import fits
import numpy as np
from scipy.signal import lfilter

SEED = 20261112
SIMULATION_DT = 1 / 256


def create_fixture(destination: Path, duration: float = 1024.0) -> dict:
    if not np.isfinite(duration) or duration <= 0:
        raise ValueError("The synthetic observation duration must be positive")
    sample_count = int(round(duration / SIMULATION_DT))
    if not np.isclose(sample_count * SIMULATION_DT, duration, rtol=0, atol=1e-12):
        raise ValueError("The duration must be a multiple of the simulation time step")
    rng = np.random.default_rng(SEED)
    burn_in = 4096
    count = sample_count + burn_in
    centroid, width = 5.0, 0.8
    damping = np.exp(-np.pi * width * SIMULATION_DT)
    pole = damping * np.exp(2j * np.pi * centroid * SIMULATION_DT)
    complex_noise = (
        rng.standard_normal(count) + 1j * rng.standard_normal(count)
    ) / np.sqrt(2)
    oscillator = (
        np.sqrt(2)
        * lfilter([np.sqrt(1 - damping**2)], [1, -pole], complex_noise).real[burn_in:]
    )
    red_pole = np.exp(-SIMULATION_DT)
    red = lfilter(
        [np.sqrt(1 - red_pole**2)],
        [1, -red_pole],
        rng.standard_normal(count),
    )[burn_in:]
    oscillator_scale, red_scale = 0.2, 0.03
    intensity = 1000 * np.exp(
        oscillator_scale * oscillator
        + red_scale * red
        - 0.5 * (oscillator_scale**2 + red_scale**2)
    )
    counts = rng.poisson(intensity * SIMULATION_DT)
    bins = np.repeat(np.arange(sample_count, dtype=np.int64), counts)
    times = (bins + rng.random(bins.size)) * SIMULATION_DT
    times.sort()
    channels = rng.integers(100, 900, times.size, dtype=np.int32)
    primary = fits.PrimaryHDU()
    primary.header.update(TELESCOP="NICER", INSTRUME="XTI", OBJECT="SYNTHETIC-COX")
    events = fits.BinTableHDU.from_columns(
        [
            fits.Column(name="TIME", format="D", unit="s", array=times),
            fits.Column(name="PI", format="J", array=channels),
        ],
        name="EVENTS",
    )
    events.header.update(
        TELESCOP="NICER",
        INSTRUME="XTI",
        MJDREFI=58000,
        MJDREFF=0.0,
        TIMESYS="TT",
        TIMEREF="LOCAL",
        TIMEUNIT="s",
        TIMEZERO=0.0,
        TIMEDEL=SIMULATION_DT,
        TSTART=0.0,
        TSTOP=duration,
    )
    gti = fits.BinTableHDU.from_columns(
        [
            fits.Column(name="START", format="D", unit="s", array=[0.0]),
            fits.Column(name="STOP", format="D", unit="s", array=[duration]),
        ],
        name="GTI",
    )
    fits.HDUList([primary, events, gti]).writeto(destination, checksum=True)
    return {
        "seed": SEED,
        "photons": int(times.size),
        "duration_seconds": duration,
        "simulation_dt_seconds": SIMULATION_DT,
        "intensity": "Poisson sampling of positive lognormal Cox intensity",
        "oscillator_centroid_hz": centroid,
        "oscillator_fwhm_hz": width,
        "caveat": "Oscillator inputs are not exact fitted-PSD parameter truth",
    }


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("destination", type=Path)
    parser.add_argument("--duration", type=float, default=1024.0)
    arguments = parser.parse_args()
    print(json.dumps(create_fixture(arguments.destination, arguments.duration)))
