"""Finite conditional normal and Cauchy distributions in physical units."""

from collections.abc import Mapping
from math import nextafter
from numbers import Real

import numpy as np
from scipy.special import erf, erfinv, ndtr, ndtri

KINDS = ("truncated_normal", "truncated_cauchy")
BASE_KEYS = {"kind", "lower", "upper"}


def validate_shape(prior):
    if not isinstance(prior, Mapping):
        raise ValueError("Invalid PSD prior")
    kind = prior.get("kind")
    if kind in ("uniform", "log_uniform") and set(prior) == BASE_KEYS:
        return
    if kind not in KINDS or set(prior) != BASE_KEYS | {"location", "scale"}:
        raise ValueError("Invalid PSD prior shape or unrecognized prior fields")
    if any(
        not isinstance(prior[key], Real)
        or isinstance(prior[key], (bool, np.bool_))
        or not np.isfinite(prior[key])
        for key in ("lower", "upper", "location", "scale")
    ):
        raise ValueError("Use finite prior parameters")
    lower, upper, location, scale = (
        float(prior[key]) for key in ("lower", "upper", "location", "scale")
    )
    if not lower < upper or not lower <= location <= upper or not scale > 0:
        raise ValueError(
            "The prior location must lie within the bounds and the scale must be positive"
        )
    a, b = (lower - location) / scale, (upper - location) / scale
    # Spacing at zero is the exact smallest subnormal. Preserve the existing
    # spacing test (including overflow at the largest finite location) while
    # avoiding an underflow diagnostic for that representability check.
    with np.errstate(under="ignore"):
        unresolved = (
            not np.isfinite([a, b, upper - lower]).all()
            or max(abs(a), abs(b)) > 1.0e150
            or not a < b
            or scale < 32 * abs(np.spacing(location))
            or nextafter(lower, upper) >= nextafter(upper, lower)
        )
    if unresolved:
        raise ValueError(
            "The bounded prior is unresolved in floating-point coordinates"
        )


def _mass(kind, z):
    # Signed probability between the location and z, accurate on tiny supports.
    return (
        0.5 * erf(z / np.sqrt(2.0))
        if kind == "truncated_normal"
        else np.arctan(z) / np.pi
    )


def _interval(prior):
    kind, location, scale = prior["kind"], prior["location"], prior["scale"]
    a, b = (prior["lower"] - location) / scale, (prior["upper"] - location) / scale
    return a, b, _mass(kind, a), _mass(kind, b)


def quantile(prior, unit):
    a, b, left, right = _interval(prior)
    h = (1 - unit) * left + unit * right
    span = right - left
    # In a far tail the signed mass may round to exactly +/-0.5.
    # Work with the remaining probability from the nearest endpoint.
    if prior["kind"] == "truncated_normal":
        tail = np.where(h < 0, ndtr(a) + unit * span, ndtr(-b) + (1 - unit) * span)
        z = np.where(
            abs(h) < 0.4,
            np.sqrt(2.0) * erfinv(2 * h),
            np.copysign(-ndtri(np.minimum(0.5, tail)), h),
        )
    else:
        tail = np.where(
            h < 0,
            np.arctan2(1.0, -a) / np.pi + unit * span,
            np.arctan2(1.0, b) / np.pi + (1 - unit) * span,
        )
        with np.errstate(divide="ignore"):
            z = np.where(
                abs(h) < 0.4,
                np.tan(np.pi * h),
                np.copysign(1.0 / np.tan(np.pi * tail), h),
            )
    value = prior["location"] + prior["scale"] * z
    return np.where(
        unit == 0, prior["lower"], np.where(unit == 1, prior["upper"], value)
    )


def cdf(prior, value):
    a, b, left, right = _interval(prior)
    z = (value - prior["location"]) / prior["scale"]
    probability = (_mass(prior["kind"], z) - left) / (right - left)
    if prior["kind"] == "truncated_normal":
        probability = np.where(
            z < -2, (ndtr(z) - ndtr(a)) / (right - left), probability
        )
    else:
        probability = np.where(
            z < -2,
            (np.arctan2(1.0, -z) - np.arctan2(1.0, -a)) / np.pi / (right - left),
            probability,
        )
    return np.clip(probability, 0.0, 1.0)


def log_density(prior, value):
    _, _, left, right = _interval(prior)
    with np.errstate(over="ignore"):
        z = (value - prior["location"]) / prior["scale"]
        kernel = (
            -0.5 * (np.log(2 * np.pi) + z * z)
            if prior["kind"] == "truncated_normal"
            else -np.log(np.pi) - np.log1p(z * z)
        )
    return kernel - np.log(prior["scale"]) - np.log(right - left)
