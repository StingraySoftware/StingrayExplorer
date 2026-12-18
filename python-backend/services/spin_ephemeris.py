"""A bounded, inert spin-only solution with explicit absolute clock labels."""

from decimal import Decimal, localcontext
import math
import re
from types import SimpleNamespace

from .analysis_helpers import _reference_value

_REQUIRED = {"UNITS", "TIMEREF", "EPHEM", "F0", "PEPOCH"}
_NUMBER = re.compile(r"[+-]?(?:[0-9]+(?:\.[0-9]*)?|\.[0-9]+)(?:[DdEe][+-]?[0-9]{1,3})?")


def _number(text, label):
    if not isinstance(text, str) or len(text) > 64 or not _NUMBER.fullmatch(text):
        raise ValueError(f"Expected a decimal value for {label}")
    value = Decimal(text.upper().replace("D", "E"))
    if not -128 <= value.as_tuple().exponent <= 30 or abs(value) > Decimal("1e30"):
        raise ValueError(f"{label} is outside the supported numeric range")
    return value


def _clock(key, value):
    if isinstance(value, str):
        if key == "timeref" and value.strip().upper() == "SOURCE":
            return "source"
        if key == "ephem" and value.strip().upper() == "ERFA-EPV00":
            return "erfa-epv00"
    return _reference_value(SimpleNamespace(**{key: value}), key)


def resolve(text, metadata):
    fields = {}
    if not text.isascii() or any(
        ord(char) < 32 and char not in "\r\n\t" for char in text
    ):
        raise ValueError("Use plain ASCII spin parameters")
    for line in text.splitlines():
        if not line.strip():
            continue
        tokens = line.split()
        if len(tokens) != 2 or tokens[0] not in _REQUIRED | {"F1", "F2"}:
            raise ValueError(
                "Use only UNITS, TIMEREF, EPHEM, PEPOCH, F0, F1 and F2 with one value per line"
            )
        key, value = tokens
        if key in fields:
            raise ValueError(f"Duplicate spin parameter {key}")
        fields[key] = value
    missing = _REQUIRED - fields.keys()
    if missing:
        raise ValueError("Missing spin parameters " + ", ".join(sorted(missing)))
    if fields["UNITS"] != "TDB" or fields["TIMEREF"] not in {"SOLARSYSTEM", "SOURCE"}:
        raise ValueError("Use a TDB spin solution at SOLARSYSTEM or SOURCE")
    for key, label in (
        ("timesys", "UNITS"),
        ("timeref", "TIMEREF"),
        ("ephem", "EPHEM"),
    ):
        clock = _clock(key, metadata.get(key))
        if clock is None or clock != _clock(key, fields[label]):
            raise ValueError(
                f"The spin ephemeris {label} must match the declared event clock"
            )
    epoch = _number(fields["PEPOCH"], "PEPOCH")
    origin = _number(metadata.get("mjdref"), "MJDREF")
    if min(epoch, origin) <= 0:
        raise ValueError("Positive PEPOCH and MJDREF are required")
    # Keep the low digits when subtracting two almost equal absolute epochs.
    with localcontext() as context:
        context.prec = 180
        elapsed = (epoch - origin) * 86400
        if abs(elapsed) > Decimal("1e30"):
            raise ValueError("Reference epoch exceeds 1e30 seconds")
        seconds = format(elapsed, "f")
    if "." in seconds:
        seconds = seconds.rstrip("0").rstrip(".")
    if len(seconds) > 128:
        raise ValueError("Use an epoch representable in 128 decimal characters")
    solution = dict(reference_time=seconds, spin_ephemeris=text)
    for field, key in (("F0", "frequency"), ("F1", "fdot"), ("F2", "fddot")):
        value = _number(fields.get(field, "0"), field)
        number = float(value)
        if not math.isfinite(number) or (value and not number):
            raise ValueError(f"{field} cannot be represented")
        if value or field == "F0":
            solution[key] = number
    if not 1e-12 <= solution["frequency"] <= 1e6:
        raise ValueError("F0 must be between 1e-12 and 1e6 Hz")
    return solution


def validate_solution(request, metadata):
    if "spin_ephemeris" not in request:
        return
    resolved = resolve(request["spin_ephemeris"], metadata)
    for key in ("reference_time", "frequency", "fdot", "fddot"):
        if request.get(key) != resolved.get(key):
            raise ValueError(f"The spin ephemeris does not match the requested {key}")
