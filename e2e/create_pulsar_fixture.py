"""Create a declared coherent Poisson observation for Pulsar acceptance.

This fixture is independent of the application simulator and timing kernels.
It samples a positive, deterministic two-harmonic intensity by Poisson
thinning, then serializes the arrival times as ordinary FITS float64 seconds.
The large mission-clock origin exercises reference-epoch subtraction. The gap
contains an integer number of true cycles; its absence must remain exposure,
never a run of measured zero counts.
"""

import argparse
import hashlib
import json
from pathlib import Path

from astropy.io import fits
import numpy as np

SEED = 2026111608
FREQUENCY = 7.125
REFERENCE_TIME = 300_000_000.0
MEAN_RATE = 200.0
DURATION = 256.0
RELATIVE_GTIS = ((0.0, 96.0), (112.0, 256.0))


def create_fixture(
    destination: Path, metadata_destination: Path | None = None
) -> dict:
    """Write a native EventList FITS and optionally its full independent truth."""
    destination = Path(destination)
    if destination.exists():
        raise FileExistsError(f"Refusing to replace an existing fixture: {destination}")
    if metadata_destination is not None and Path(metadata_destination).exists():
        raise FileExistsError("Refusing to replace existing fixture metadata")
    destination.parent.mkdir(parents=True, exist_ok=True)
    count_rng, time_rng, thinning_rng, channel_rng = [
        np.random.Generator(np.random.PCG64(child))
        for child in np.random.SeedSequence(SEED).spawn(4)
    ]
    fundamental_amplitude = 0.55
    harmonic_amplitude = 0.15
    phase_offset = 0.17
    envelope = MEAN_RATE * (1 + fundamental_amplitude + harmonic_amplitude)
    arrivals = []
    proposal_counts = []
    for start, stop in RELATIVE_GTIS:
        proposals = int(count_rng.poisson(envelope * (stop - start)))
        local_times = start + (stop - start) * time_rng.random(proposals)
        phase = 2 * np.pi * (FREQUENCY * local_times + phase_offset)
        intensity = MEAN_RATE * (
            1
            + fundamental_amplitude * np.sin(phase)
            + harmonic_amplitude * np.cos(2 * phase + 0.3)
        )
        if not np.all((intensity > 0) & (intensity <= envelope)):
            raise AssertionError("The declared intensity must fit its thinning envelope")
        keep = thinning_rng.random(proposals) * envelope < intensity
        arrivals.append(local_times[keep])
        proposal_counts.append(proposals)
    times = np.sort(
        np.asarray(REFERENCE_TIME + np.concatenate(arrivals), dtype=np.float64)
    )
    gtis = np.asarray(RELATIVE_GTIS, dtype=np.float64) + REFERENCE_TIME
    channels = channel_rng.integers(100, 900, times.size, dtype=np.int32)
    header_values = {
        "TELESCOP": "NICER",
        "INSTRUME": "XTI",
        "MJDREFI": 58000,
        "MJDREFF": 0.125,
        "TIMESYS": "TT",
        "TIMEREF": "LOCAL",
        "TIMEUNIT": "s",
        "TIMEZERO": 0.0,
        "TIMEDEL": 0.0,
        "TSTART": REFERENCE_TIME,
        "TSTOP": REFERENCE_TIME + DURATION,
    }
    primary = fits.PrimaryHDU()
    primary.header.update(
        TELESCOP="NICER", INSTRUME="XTI", OBJECT="SYNTHETIC-COHERENT-PULSE"
    )
    events = fits.BinTableHDU.from_columns(
        [
            fits.Column(name="TIME", format="D", unit="s", array=times),
            fits.Column(name="PI", format="J", array=channels),
        ],
        name="EVENTS",
    )
    events.header.update(header_values)
    gti = fits.BinTableHDU.from_columns(
        [
            fits.Column(name="START", format="D", unit="s", array=gtis[:, 0]),
            fits.Column(name="STOP", format="D", unit="s", array=gtis[:, 1]),
        ],
        name="GTI",
    )
    gti.header.update(header_values)
    fits.HDUList([primary, events, gti]).writeto(destination, checksum=True)
    summary = {
        "schema": "stingray-explorer.independent-pulsar-fixture.v1",
        "seed": SEED,
        "photons": int(times.size),
        "duration_seconds": DURATION,
        "observed_seconds": float(sum(b - a for a, b in RELATIVE_GTIS)),
        "frequency": FREQUENCY,
        "reference_time": str(int(REFERENCE_TIME)),
        "phase0": phase_offset,
        "mean_rate": MEAN_RATE,
        "fundamental_amplitude": fundamental_amplitude,
        "harmonic_amplitude": harmonic_amplitude,
        "harmonic_phase": 0.3,
        "proposal_counts": proposal_counts,
        "generator": "Independent positive deterministic-intensity Poisson thinning",
        "precision": "Continuous proposals rounded once to FITS float64 mission seconds",
        "timing_metadata": {
            "mjdref": 58000.125,
            "timesys": "TT",
            "timeref": "LOCAL",
            "ephem": None,
            "timeunit": "s",
            "barycentric_correction_applied": False,
        },
        "event_times": times.tolist(),
        "gti": gtis.tolist(),
        "fits_path": str(destination.resolve()),
        "fits_sha256": hashlib.sha256(destination.read_bytes()).hexdigest(),
        "event_times_float64_le_sha256": hashlib.sha256(
            times.astype("<f8").tobytes()
        ).hexdigest(),
    }
    if metadata_destination is not None:
        metadata_destination = Path(metadata_destination)
        metadata_destination.parent.mkdir(parents=True, exist_ok=True)
        metadata_destination.write_text(json.dumps(summary, indent=2) + "\n")
    return summary


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("destination", type=Path)
    parser.add_argument("--summary", type=Path)
    arguments = parser.parse_args()
    result = create_fixture(arguments.destination, arguments.summary)
    print(json.dumps({key: value for key, value in result.items() if key != "event_times"}))
