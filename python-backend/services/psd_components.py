"""Finite PSD component grammar. No user expressions or dynamic evaluation."""

from itertools import combinations_with_replacement

import numpy as np

PATTERN = r"^components_(flat_[1-4]|power_[2-4]|bend_[0-4]|cutoff_[0-4])$"
FAMILIES = {
    "flat": (),
    "power": ("continuum_amplitude", "continuum_index"),
    "bend": ("continuum_amplitude", "continuum_index", "bend_frequency", "steepening"),
    "cutoff": ("continuum_amplitude", "continuum_index", "cutoff_frequency"),
}
PEAKS = ("lorentzian", "lorentzian_2", "lorentzian_3", "lorentzian_4")
MODELS = {
    f"components_{family}_{count}": (family, PEAKS[:count])
    for family in FAMILIES
    for count in range(5)
    if count >= {"flat": 1, "power": 2}.get(family, 0)
}
PARAMETERS = {
    model: (
        "noise",
        *FAMILIES[family],
        *(
            peak + "_" + field
            for peak in peaks
            for field in ("amplitude", "frequency", "fwhm")
        ),
    )
    for model, (family, peaks) in MODELS.items()
}
MAX_PARAMETERS = max(map(len, PARAMETERS.values()))
EXTRA = {
    "bend_frequency": dict(
        label="Bend frequency",
        unit="Hz",
        default=1.0,
        lower=1e-9,
        upper=1e6,
        description="Transition scale of the smoothly bending power law",
    ),
    "steepening": dict(
        label="Index increase",
        unit="dimensionless",
        default=1.0,
        lower=0.0,
        upper=10.0,
        description="High-frequency index minus low-frequency index",
    ),
    "cutoff_frequency": dict(
        label="Cutoff frequency",
        unit="Hz",
        default=10.0,
        lower=1e-9,
        upper=1e6,
        description="Exponential e-folding scale",
    ),
}
FORMULAS = {
    "flat": "constant noise only beneath the peaks",
    "power": "A * f^(-index)",
    "bend": "A * f^(-index) * ((bend_frequency + 1) / (bend_frequency + f))^steepening",
    "cutoff": "A * f^(-index) * exp(-f / cutoff_frequency)",
}


def conventions(model):
    if model not in MODELS:
        return {}
    family, peaks = MODELS[model]
    return {
        "continuum_model": FORMULAS[family],
        "frequency_unit": "Hz",
        "peak_components": list(peaks),
    }


def positive(key):
    return key in {"noise", "bend_frequency", "cutoff_frequency"} or key.endswith(
        "_fwhm"
    )


def check_domain(values):
    for key, value in values.items():
        if key != "continuum_index" and (value < 0 or (positive(key) and value == 0)):
            raise ValueError(f"{key} is outside the physical parameter domain")


def definitions(model, base):
    family, peaks = MODELS[model]
    rows = []
    for key in PARAMETERS[model]:
        source = key
        for i, peak in enumerate(peaks):
            if key in (peak + "_amplitude", peak + "_frequency", peak + "_fwhm"):
                source = key.replace(peak, "lorentzian", 1)
                break
        row = dict(name=key, **(EXTRA[key] if key in EXTRA else base[source]))
        if source.startswith("lorentzian"):
            row["label"] += f" {i + 1}"
            if source == "lorentzian_frequency":
                row["default"] *= i + 1
        if key == "continuum_amplitude" and family == "cutoff":
            row.update(
                label="Unattenuated amplitude",
                description="Power-law amplitude at 1 Hz before the exponential cutoff",
            )
        rows.append(row)
    return rows


def _continuum_geometry(f, family, v):
    # Derivatives of log(shape) allow a zero continuum amplitude.
    logf = np.log(f)
    exponent = -v["continuum_index"] * logf
    d = {"continuum_index": -logf}
    dd = {}
    if family == "cutoff":
        b = v["cutoff_frequency"]
        exponent = exponent - f / b
        d["cutoff_frequency"] = (f / b) / b
        dd["cutoff_frequency", "cutoff_frequency"] = -2 * d["cutoff_frequency"] / b
    if family == "bend":
        b, s = v["bend_frequency"], v["steepening"]
        change = np.log1p(b) - np.log(b + f)
        exponent = exponent + s * change
        slope = (f - 1) / (b + 1) / (b + f)
        d["bend_frequency"] = s * slope
        d["steepening"] = change
        dd["bend_frequency", "bend_frequency"] = (
            -s * slope * (1 / (b + 1) + 1 / (b + f))
        )
        dd["bend_frequency", "steepening"] = slope
    return np.exp(exponent), d, dd


def evaluate(f, model, v, *, derivatives=False, second=False):
    """Return additive curves, first derivatives and sparse second derivatives."""
    family, peaks = MODELS[model]
    curves = {"noise": np.ones_like(f) * v["noise"]}
    first = {"noise": np.ones_like(f)} if derivatives else {}
    seconds = {}
    with np.errstate(over="ignore", invalid="ignore", divide="ignore", under="ignore"):
        if family != "flat":
            shape, d, dd = _continuum_geometry(f, family, v)
            amp = v["continuum_amplitude"]
            curve = np.where(amp == 0, 0.0, amp * shape)
            curves["continuum"] = curve
            if derivatives:
                first["continuum_amplitude"] = shape
                first.update({key: curve * a for key, a in d.items()})
            if second:
                for key in d:
                    seconds["continuum_amplitude", key] = shape * d[key]
                for a, b in combinations_with_replacement(d, 2):
                    seconds[a, b] = curve * (d[a] * d[b] + dd.get((a, b), 0.0))
        for peak in peaks:
            height, center, width = (
                peak + "_" + part for part in ("amplitude", "frequency", "fwhm")
            )
            w = v[width]
            z = 2 * (f - v[center]) / w
            profile = 1 / (1 + z * z)
            curves[peak] = v[height] * profile
            if not derivatives:
                continue
            dp = -2 * z * profile**2
            dz = {center: -2 / w, width: -z / w}
            first[height] = profile
            for key, delta in dz.items():
                first[key] = v[height] * dp * delta
                if second:
                    seconds[height, key] = dp * delta
            if second:
                d2p = (6 * z * z - 2) * profile**3
                d2z = {(center, width): 2 / w**2, (width, width): 2 * z / w**2}
                for a, b in combinations_with_replacement(dz, 2):
                    seconds[a, b] = v[height] * (
                        d2p * dz[a] * dz[b] + dp * d2z.get((a, b), 0.0)
                    )
    return curves, first, seconds


def width_names(model):
    if model == "power_law_lorentzian_constant":
        return ("lorentzian_fwhm",)
    return tuple(key for key in PARAMETERS.get(model, ()) if key.endswith("_fwhm"))


def seed_peaks(frequency, power, model, guess, configured):
    """Seed each new peak from remaining excess inside its centroid bounds."""
    components, _, _ = evaluate(frequency, model, guess)
    residual = power - components["noise"] - components.get("continuum", 0)
    for peak in MODELS[model][1]:
        centroid = peak + "_frequency"
        height = peak + "_amplitude"
        row = configured[centroid]
        allowed = (frequency >= row["lower"]) & (frequency <= row["upper"])
        if not row["fixed"] and np.any(allowed):
            index = np.argmax(np.where(allowed, residual, -np.inf))
            guess[centroid] = float(frequency[index])
        if not configured[height]["fixed"]:
            p = np.argmin(abs(frequency - guess[centroid]))
            guess[height] = float(
                np.clip(
                    max(residual[p], 0.1 * guess["noise"]),
                    configured[height]["lower"],
                    configured[height]["upper"],
                )
            )
        residual -= evaluate(frequency, model, guess)[0][peak]
