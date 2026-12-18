"""Bounded interpolation of granted, explicitly geocentric GCRS position rows."""

from decimal import Context, Decimal
from hashlib import sha256
from pathlib import Path
import re

import numpy as np
from pydantic import BaseModel, ConfigDict, Field

from .pulsar_products import _decimal
from .scientific_compatibility import stored_gti
from .utility_helpers import open_verified_read_grant

MAX_BYTES = 8 * 1024**2
HEADER = "MJDREF_TT,TIME_S,GCRS_X_KM,GCRS_Y_KM,GCRS_Z_KM"
NUMBER = re.compile(r"[+-]?(?:[0-9]+(?:\.[0-9]*)?|\.[0-9]+)(?:[eE][+-]?[0-9]{1,3})?")


class OrbitFile(BaseModel):
    model_config = ConfigDict(strict=True, extra="forbid")
    path: str = Field(min_length=1, max_length=4096, repr=False)
    grant: str = Field(min_length=1, max_length=512, repr=False)


def read_orbit(file, events, max_gap_s):
    if file is None or Path(file.path).suffix.lower() != ".csv":
        raise ValueError("Select a GCRS spacecraft orbit CSV")
    with open_verified_read_grant(file.path, file.grant) as source:
        raw = source.stream.read(MAX_BYTES + 1)
    if len(raw) > MAX_BYTES or raw.count(b"\n") > 100001:
        raise ValueError("Use an orbit CSV up to 8 MiB and 100,000 samples")
    try:
        lines = raw.decode("ascii").split("\n")
    except UnicodeError as exc:
        raise ValueError("Use an ASCII GCRS orbit CSV") from exc
    if lines[-1] == "":
        lines.pop()
    if not 3 <= len(lines) <= 100001 or lines[0].rstrip("\r") != HEADER:
        raise ValueError(f"Expected {HEADER} and 2–100,000 samples")
    epoch = Decimal(_decimal(events.mjdref))
    dtype = np.result_type(np.asarray(events.time).dtype, np.float64)
    time = np.empty(len(lines) - 1, dtype=dtype)
    xyz = np.empty((len(time), 3))
    # Compare the declared cadence before rounding to the event clock.
    # A difference of binary64 stamps 0.4 and 0.3 exceeds 0.1 seconds.
    too_wide = np.empty(len(time) - 1, dtype=bool)
    gap = Decimal(str(max_gap_s))
    arithmetic = Context(prec=2200)  # two 64-character numbers with 3-digit exponents
    previous = None
    for i, line in enumerate(lines[1:]):
        if len(line) > 512:
            raise ValueError("Orbit rows must be at most 512 characters")
        row = [value.strip() for value in line.split(",")]
        if len(row) != 5 or any(len(x) > 64 or not NUMBER.fullmatch(x) for x in row):
            raise ValueError(f"Invalid numeric orbit row {i + 2}")
        if Decimal(row[0]) != epoch:
            raise ValueError(
                "The TT orbit MJDREF does not match the selected observation"
            )
        stamp = Decimal(row[1])
        if previous is not None:
            too_wide[i - 1] = arithmetic.subtract(stamp, previous) > gap
        previous = stamp
        time[i] = dtype.type(row[1])
        xyz[i] = [float(x) for x in row[2:]]
    delta = np.diff(time)
    if (
        not np.all(np.isfinite(time))
        or not np.all(np.isfinite(delta))
        or not np.all(delta > 0)
    ):
        raise ValueError("Orbit sample times must be finite and strictly increasing")
    radius = np.linalg.norm(xyz, axis=1)
    if (
        not np.all(np.isfinite(radius))
        or np.any(radius <= 0)
        or np.any(radius > 100000)
    ):
        raise ValueError(
            "Use nonzero Earth-orbit positions within 100,000 km of the geocentre"
        )
    if np.any(np.linalg.norm(np.diff(xyz, axis=0), axis=1) >= 299792.458 * delta):
        raise ValueError("Orbit displacement implies a speed at or above light speed")
    gti = stored_gti(events)
    if gti is None or len(gti) == 0 or gti[0][0] < time[0] or gti[-1][1] > time[-1]:
        raise ValueError("Orbit rows must cover every GTI boundary")
    # Check exposure even in the absence of photons. A gap entirely between
    # observing intervals is allowed, but never interpolate a photon in it.
    if np.any(too_wide):
        intervals = np.asarray(gti)
        starts = np.searchsorted(intervals[:, 0], time[1:][too_wide], side="left")
        stops = np.searchsorted(intervals[:, 1], time[:-1][too_wide], side="right")
        if np.any(starts > stops):
            raise ValueError(
                "Orbit sampling exceeds the chosen maximum gap inside a GTI"
            )
    return dict(
        time=time,
        too_wide=too_wide,
        xyz=xyz,
        summary=dict(
            sha256=sha256(raw).hexdigest(),
            samples=len(time),
            frame="GCRS",
            time_scale="TT",
            position_unit="km",
            interpolation="linear",
            first_s=_decimal(time[0]),
            last_s=_decimal(time[-1]),
            mjdref_tt=str(epoch),
            max_gap_s=max_gap_s,
        ),
    )


def positions(orbit, time):
    samples, xyz = orbit["time"], orbit["xyz"]
    if time[0] < samples[0] or time[-1] > samples[-1]:
        raise ValueError("Orbit samples do not cover every photon")
    right = np.maximum(1, np.searchsorted(samples, time, side="left"))
    left = right - 1
    step = samples[right] - samples[left]
    if np.any(
        orbit["too_wide"][left] & (time > samples[left]) & (time < samples[right])
    ):
        raise ValueError("Cannot interpolate photons across an orbit gap")
    fraction = np.asarray((time - samples[left]) / step, dtype=float)
    return (xyz[left] + fraction[:, None] * (xyz[right] - xyz[left])) * 1000
