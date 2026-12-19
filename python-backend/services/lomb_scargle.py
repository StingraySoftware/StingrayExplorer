"""Floating-mean Lomb–Scargle fits on the observed light-curve bin centres."""

import numpy as np

from .analysis_helpers import event_gtis
from .base_service import BaseService
from .curve_exposure import accepted_bins, require_curve_samples
from .scientific_compatibility import stored_gti
from .stored_results import output_name_error, publish_record, stored_result_field

MAX_FREQUENCIES = 8192
MAX_WORK = 20_000_000


def _samples(curve, weighted):
    raw = np.asarray(curve.time)
    values = np.asarray(curve.counts)
    dt = np.asarray(curve.dt)
    if dt.ndim != 0 or dt.dtype.kind not in "fiu" or not np.isfinite(dt) or dt <= 0:
        raise ValueError("A positive scalar bin width is required")
    if (
        raw.ndim != 1
        or raw.dtype.kind not in "fiu"
        or values.dtype.kind not in "fiu"
        or raw.shape != values.shape
        or not np.isfinite(raw).all()
        or not np.isfinite(values).all()
    ):
        raise ValueError("Times and counts must be aligned, finite real samples")
    times = raw.astype(np.longdouble)
    if np.any(np.diff(times) <= 0):
        raise ValueError("Light curve times must be strictly increasing")
    precision = np.finfo(raw.dtype).eps if raw.dtype.kind == "f" else 0
    tol = 4 * precision * np.maximum(1, abs(times))
    if np.any(tol >= dt / 2):
        raise ValueError("The time precision cannot resolve this bin width")
    if np.any(np.diff(times) < dt - tol[1:] - tol[:-1]):
        raise ValueError("Overlapping bins are not independent samples")
    keep = accepted_bins(curve)
    if stored_gti(curve) is not None:
        intervals = event_gtis(curve)
        left = times - np.longdouble(dt) / 2
        right = times + np.longdouble(dt) / 2
        index = np.searchsorted(intervals[:, 0], left + tol, side="right") - 1
        keep &= (index >= 0) & (right <= intervals[index, 1] + tol)
    require_curve_samples(curve, keep, errors=weighted)
    if keep.sum() < 4:
        raise ValueError("At least four complete observed bins are required")
    exposure = getattr(curve, "frac_exp", None)
    if exposure is not None:
        fractions = np.asarray(exposure)
        if fractions.shape != times.shape or not np.all(fractions[keep] == 1):
            raise ValueError("Correct partial exposures before fitting the light curve")
    weights = np.ones(int(keep.sum()))
    if weighted:
        if str(curve.err_dist).lower() != "gauss":
            raise ValueError(
                "Weighted fits require supplied Gaussian measurement errors"
            )
        errors = np.asarray(curve.counts_err, dtype=float)
        if (
            errors.shape != times.shape
            or not np.isfinite(errors[keep]).all()
            or np.any(errors[keep] <= 0)
        ):
            raise ValueError(
                "Supply finite positive measurement errors for every observed bin"
            )
        weights = errors[keep].min() / errors[keep]
    return times[keep], values[keep].astype(float), weights, int((~keep).sum())


def periodogram(payload, emit=None):
    """Standard normalization is the fractional decrease in weighted residuals."""
    curve = payload["curve"]
    start, stop, count = payload["freq_min"], payload["freq_max"], payload["n_freq"]
    if (
        not isinstance(count, int)
        or not 2 <= count <= MAX_FREQUENCIES
        or not np.isfinite([start, stop]).all()
        or not 0 < start < stop
    ):
        raise ValueError("Choose 2–8192 frequencies with 0 < minimum < maximum")
    times, values, weights, omitted = _samples(curve, payload["weighted"])
    if count * len(times) > MAX_WORK:
        raise ValueError(
            "Reduce frequencies or samples to at most 20 million sample-frequency pairs"
        )
    if stop * curve.dt >= 0.5:
        raise ValueError(
            "Use frequencies strictly below 1/(2 dt) for these binned samples"
        )
    freq = np.linspace(start, stop, count)
    if not np.all(np.diff(freq) > 0):
        raise ValueError("Frequency step is too small to resolve")
    t = np.asarray(times - times[0], dtype=float)
    if not np.isfinite(t).all() or np.any(np.diff(t) <= 0):
        raise ValueError("Relative times cannot be resolved at this precision")
    centered = values - values[0]
    centered -= np.average(centered, weights=weights**2)
    target = weights * centered
    baseline = target @ target
    if not np.isfinite(baseline) or baseline <= 0:
        raise ValueError("Lomb–Scargle requires finite, nonconstant observations")
    powers = np.empty(count)
    design = np.empty((len(times), 3))
    design[:, 0] = weights
    for i, f in enumerate(freq):
        if emit and i % max(1, count // 50) == 0:
            emit("progress", (i / count, f"Fitting frequency {i + 1} of {count}"))
        angle = 2 * np.pi * f * t
        design[:, 1] = weights * np.cos(angle)
        design[:, 2] = weights * np.sin(angle)
        fit, _, rank, _ = np.linalg.lstsq(design, target, rcond=1e-10)
        if rank != 3:
            raise ValueError(f"Sampling cannot distinguish the sinusoid at {f:.12g} Hz")
        residual = target - design @ fit
        powers[i] = 1 - (residual @ residual) / baseline
    if not np.isfinite(powers).all() or np.any(powers < -1e-12):
        raise ValueError("The fitted powers are numerically unstable")
    peak = int(np.argmax(powers))
    warnings = list((getattr(curve, "result_identity", None) or {}).get("warnings", []))
    if omitted:
        warnings.append(f"Excluded {omitted} bins outside complete good-time exposure.")
    warnings.append(
        "The largest sampled power is not a detection probability. No search-wide significance is inferred."
    )
    return {
        "freq": freq.tolist(),
        "power": powers.tolist(),
        "peak_frequency": float(freq[peak]),
        "peak_power": float(powers[peak]),
        "freq_min": float(start),
        "freq_max": float(stop),
        "n_freq": count,
        "weighted": payload["weighted"],
        "normalization": "standard",
        "n_samples": len(t),
        "excluded_bins": omitted,
        "dt": float(curve.dt),
        "time_origin": str(times[0]),
        "mjdref": str(getattr(curve, "mjdref", None)),
        "warnings": warnings,
        "lightcurve_name": payload["lightcurve_name"],
        "lightcurve_id": payload["lightcurve_id"],
    }


class LombScargleService(BaseService):
    def calculate(
        self,
        lightcurve_name,
        freq_min,
        freq_max,
        n_freq,
        weighted=False,
        expected_lightcurve_id=None,
        output_name=None,
        manager=None,
    ):
        try:
            problem = output_name_error(self.state, output_name)
            if problem:
                return self.create_result(False, message=problem)
            session = self.state.session_id
            captured = self.state.copy_lightcurve_data_with_identity(
                lightcurve_name,
                expected_result_id=expected_lightcurve_id,
                freeze_samples=True,
            )
            if captured is None:
                raise ValueError("The selected light curve no longer exists")
            curve, identity = captured
            params = dict(
                freq_min=freq_min, freq_max=freq_max, n_freq=n_freq, weighted=weighted
            )
            payload = dict(
                **params,
                curve=curve,
                lightcurve_name=lightcurve_name,
                lightcurve_id=identity,
            )

            def publish(data):
                with self.state.guard_lightcurve_source(
                    lightcurve_name, identity, snapshot=curve
                ):
                    if (
                        self.state.session_id != session
                        or data["lightcurve_id"] != identity
                        or data["lightcurve_name"] != lightcurve_name
                    ):
                        raise ValueError(
                            "The original light curve was replaced or deleted"
                        )
                    error = publish_record(
                        self.state,
                        output_name,
                        data,
                        operation="lomb_scargle",
                        input_source={
                            "kind": "lightcurve",
                            "name": lightcurve_name,
                            "result_id": identity,
                        },
                        parameters={
                            **params,
                            "normalization": "standard",
                            "fit_mean": True,
                            "numpy_version": np.__version__,
                            "scalar_units": {"dt": "s", "peak_frequency": "Hz"},
                        },
                        units={"freq": "Hz", "power": ""},
                    )
                    if error:
                        raise ValueError(error)
                    stored = stored_result_field(self.state, output_name)
                return {
                    "kind": "lomb_scargle",
                    "name": output_name or "",
                    "result_id": stored.get("stored_result", {}).get("result_id", ""),
                }, self.create_result(
                    True,
                    data,
                    "Lomb–Scargle periodogram computed",
                    warnings=data["warnings"],
                    **stored,
                )

            if manager is None:
                return publish(periodogram(payload))[1]
            job = manager.submit_analysis_job(
                target="services.lomb_scargle:periodogram",
                payload=payload,
                display_name="Lomb-Scargle periodogram",
                publish=publish,
            )
            return self.create_result(True, {"job_id": job.id}, "Periodogram started")
        except Exception as exc:
            return self.handle_error(exc, "Computing Lomb–Scargle periodogram")
