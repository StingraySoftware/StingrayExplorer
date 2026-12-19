"""Grant-bound PRESTO X-ray time series with one fixed, lossless count stream."""

from fractions import Fraction
from hashlib import sha256
import io
import json
import re
from zipfile import ZIP_DEFLATED, ZipFile

import numpy as np
from astropy.coordinates import Angle
from astropy import units as u
from pydantic import BaseModel, ConfigDict, Field, model_validator

from .curve_transforms import observed_runs
from .spectral_exchange import publish_exchange_file
from .verified_table import check_export

MAX_BINS = 131_072
CLOCKS = {("TT", "LOCAL"): 0, ("TDB", "SOLARSYSTEM"): 1, ("TDB", "BARYCENTER"): 1}


class PrestoFields(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True, allow_inf_nan=False)
    target: str = Field(
        min_length=1, max_length=39, pattern=r"^[a-zA-Z0-9][a-zA-Z0-9 ._+()-]*$"
    )
    ra_deg: float = Field(ge=0, lt=360)
    dec_deg: float = Field(ge=-90, le=90)
    energy_min: float = Field(ge=0, lt=1e6)
    energy_max: float = Field(gt=0, le=1e6)
    diameter_arcsec: float = Field(gt=0, le=1296000)

    @model_validator(mode="after")
    def check_fields(self):
        if self.target.strip() != self.target or self.energy_max <= self.energy_min:
            raise ValueError("Check the target label and energy bounds")
        return self


def _clock(lc):
    return tuple(
        str(getattr(lc, key, "")).strip().upper() for key in ("timesys", "timeref")
    )


def _label(value):
    return (
        isinstance(value, str)
        and re.fullmatch(r"[a-zA-Z0-9][a-zA-Z0-9 ._+()/-]{0,38}", value)
        and value == value.strip()
        and value.lower() not in {"none", "unknown", "none (artificial data set)"}
    )


def reason(lc, n):
    if not n or n > MAX_BINS or n % 2:
        return (
            "Choose 2 to 131,072 bins with an even length. Trim explicitly if needed."
        )
    epoch = getattr(lc, "mjdref", None)
    if (
        _clock(lc) not in CLOCKS
        or not isinstance(epoch, (int, float, np.integer, np.floating))
        or isinstance(epoch, bool)
        or not 0 < epoch < 1_000_000
    ):
        return "PRESTO requires a positive MJDREF and either TT LOCAL or TDB at the solar system barycentre"
    if not _label(getattr(lc, "mission", None)) or not _label(
        getattr(lc, "instr", None)
    ):
        return "PRESTO requires a recorded mission and instrument"
    if str(getattr(lc, "err_dist", "")).lower() != "poisson":
        return "PRESTO count streams require Poisson data"
    return None


def _samples(lc):
    problem = reason(lc, len(lc.time))
    if problem:
        raise ValueError(problem)
    indices, breaks = observed_runs(lc)
    if len(indices) != len(lc.time) or len(breaks) != 2:
        raise ValueError(
            "Split at gaps or exclude bins outside good times before PRESTO export"
        )
    for key in ("frac_exp", "input_frac_exp"):
        exposure = getattr(lc, key, None)
        if exposure is not None and (
            np.shape(exposure) != np.shape(lc.time)
            or not np.all(np.asarray(exposure) == 1)
        ):
            raise ValueError("PRESTO requires full exposure for every bin")
    t = np.asarray(lc.time, dtype=np.longdouble)
    grid = t[0] + np.arange(len(t), dtype=np.longdouble) * np.longdouble(lc.dt)
    tol = min(4 * np.spacing(float(max(abs(t).max(), 1))), float(lc.dt) * 1e-5)
    if np.any(abs(t - grid) > tol):
        raise ValueError("PRESTO requires a uniform, contiguous grid")
    counts = np.asarray(lc.counts)
    with np.errstate(over="ignore"):
        encoded = counts.astype("<f4")
    if (
        np.any(counts < 0)
        or not np.array_equal(counts, np.floor(counts))
        or not np.array_equal(counts, encoded)
    ):
        raise ValueError(
            "PRESTO requires nonnegative integer counts exactly representable in float32"
        )
    return encoded.tobytes()


def _binary_value(value):
    """Preserve the represented time, including extended-precision clocks."""
    if isinstance(value, np.ndarray):
        value = value.item()
    if isinstance(value, (int, np.integer)):
        return Fraction(int(value))
    return Fraction(*value.as_integer_ratio())


def _fields(lc, params):
    # PRESTO reads these fields positionally. Epoch denotes the first left
    # edge, not its bin centre. No clock or barycentric correction is made.
    start = _binary_value(lc.time[0]) - _binary_value(lc.dt) / 2
    epoch = _binary_value(lc.mjdref) + start / 86400
    if not 0 < epoch < 1_000_000:
        raise ValueError("Invalid PRESTO start epoch")
    # Shortest round-trip display strings can shift a mission epoch by
    # nanoseconds. Round only once, at the observation file's precision.
    days, ticks = divmod(round(epoch * 10**16), 10**16)
    epoch_text = f"{days}.{ticks:016d}"
    ra = Angle(params.ra_deg, unit=u.deg).to_string(
        unit=u.hourangle, sep=":", precision=6, pad=True
    )
    if ra.startswith("24:"):
        ra = "00:" + ra[3:]
    dec = Angle(params.dec_deg, unit=u.deg).to_string(
        unit=u.deg, sep=":", precision=6, pad=True, alwayssign=True
    )
    return [
        ("Data file name without suffix", "curve"),
        ("Telescope used", lc.mission),
        ("Instrument used", lc.instr),
        ("Object being observed", params.target),
        ("J2000 Right Ascension (hh:mm:ss)", ra),
        ("J2000 Declination (dd:mm:ss)", dec),
        ("Data observed by", "Unspecified"),
        ("Epoch of observation (MJD)", epoch_text),
        ("Barycentered? (1=yes, 0=no)", str(CLOCKS[_clock(lc)])),
        ("Number of bins in the time series", str(len(lc.time))),
        ("Width of each time series bin (sec)", str(lc.dt)),
        ("Any breaks in the data? (1 yes, 0 no)", "0"),
        ("Type of observation (EM band)", "X-ray"),
        ("Field-of-view diameter (arcsec)", str(params.diameter_arcsec)),
        ("Central energy (kev)", str((params.energy_min + params.energy_max) / 2)),
        ("Energy bandpass (kev)", str(params.energy_max - params.energy_min)),
        ("Data analyzed by", "Unspecified"),
    ]


def export_presto(publication, lc, payload, expected_id, warnings, fields):
    params = PrestoFields.model_validate(fields)
    identity = getattr(lc, "result_identity", None)
    if not identity or not expected_id or identity["result_id"] != expected_id:
        raise ValueError("Select the original light curve by ID for PRESTO export")
    data = _samples(lc)
    info = _fields(lc, params)
    lines = [f" {label:<39}=  {value}" for label, value in info]
    scale, frame = _clock(lc)
    lines.extend(
        [
            " Any additional notes:",
            f"    {scale} {frame}. Little-endian float32 counts. No timing correction applied on export.",
        ]
    )
    source = json.dumps(
        payload, allow_nan=False, ensure_ascii=True, separators=(",", ":")
    ).encode()
    if len(source) > 8 * 1024**2:
        raise ValueError("PRESTO source JSON exceeds 8 MiB. Choose a smaller interval.")
    digest = sha256(source).hexdigest()
    observation = dict(
        parameters=params.model_dump(),
        source_sha256=digest,
        time_scale=scale,
        time_reference=frame,
        source_result_id=expected_id,
        epoch_mjd=info[7][1],
        barycentered=bool(CLOCKS[_clock(lc)]),
    )
    buffer = io.BytesIO()
    with ZipFile(buffer, "w", compression=ZIP_DEFLATED) as bundle:
        bundle.writestr("curve.dat", data)
        bundle.writestr("curve.inf", ("\n".join(lines) + "\n").encode("ascii"))
        bundle.writestr("observation.json", json.dumps(observation, allow_nan=False))
        bundle.writestr("source.json", source)

    def verify(raw):
        with ZipFile(io.BytesIO(raw)) as bundle:
            if (
                bundle.read("source.json") != source
                or json.loads(bundle.read("observation.json")) != observation
            ):
                raise ValueError("PRESTO source or parameters changed")
            if not np.array_equal(
                np.frombuffer(bundle.read("curve.dat"), dtype="<f4"), lc.counts
            ):
                raise ValueError("PRESTO counts changed")
            records = bundle.read("curve.inf").decode("ascii").splitlines()
            if records != lines or any(
                row[40:41] != "=" or row[41:].strip() != value
                for row, (_, value) in zip(records[: len(info)], info, strict=True)
            ):
                raise ValueError("PRESTO observation fields changed")

    _, limitation = check_export(source, digest)
    receipt = publish_exchange_file(
        publication,
        payload,
        identity,
        warnings,
        "presto",
        ".zip",
        buffer.getvalue(),
        verify,
        [
            "PRESTO count stream and observation fields",
            "Original JSON and export parameters",
        ],
    )
    receipt["source_sha256"] = digest
    if limitation:
        receipt["import_limitation"] = limitation
    receipt["observation"] = observation
    return receipt
