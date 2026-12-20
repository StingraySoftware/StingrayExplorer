"""Cross spectra and spectral timing on two stored, co-registered light curves."""

from typing import Literal

import numpy as np
from pydantic import BaseModel, ConfigDict, Field, model_validator
from stingray import AveragedCrossspectrum, Crossspectrum, Lightcurve

from .analysis_helpers import collect_warnings, event_gtis, timing_reference_error
from .base_service import BaseService
from . import dynamical_cross
from .curve_exposure import accepted_bins, exact_bin_grid, require_curve_samples, scaled_fractions
from .scientific_compatibility import stored_gti
from .spectrum_service import SpectrumService
from .state_manager import StateManager
from .stored_results import output_name_error
from .timing_service import TimingService, coherence_product, lag_product
from .utility_helpers import validate_derived_name

SPECTRA = ("cross_spectrum", "averaged_cross_spectrum")


class CurvePairRequest(BaseModel):
    model_config = ConfigDict(extra="forbid", allow_inf_nan=False)
    operation: Literal[
        "cross_spectrum",
        "averaged_cross_spectrum",
        "time_lags",
        "coherence",
        "dynamical_cross_spectrum",
    ]
    lightcurve_names: tuple[str, str]
    expected_lightcurve_ids: tuple[str, str]
    segment_size: float | None = Field(default=None, gt=0, strict=True)
    norm: Literal["leahy", "frac", "abs", "none"] = "leahy"
    freq_range: tuple[float, float] | None = None
    intrinsic_adjust_bias: bool = Field(default=False, strict=True)
    output_name: str | None = None
    background: bool = Field(default=False, strict=True)

    @model_validator(mode="after")
    def check_options(self):
        for pair in (self.lightcurve_names, self.expected_lightcurve_ids):
            if not all(pair) or pair[0] == pair[1]:
                raise ValueError("Select two distinct stored light curves")
        if (
            self.operation
            in ("averaged_cross_spectrum", "coherence", dynamical_cross.OPERATION)
            and self.segment_size is None
        ):
            raise ValueError("A segment size is required")
        if self.operation == "cross_spectrum" and self.segment_size is not None:
            raise ValueError("Single spectra use the complete common interval")
        if (
            self.operation not in (*SPECTRA, dynamical_cross.OPERATION)
            and self.norm != "leahy"
        ):
            raise ValueError("Timing calculations use Leahy normalization")
        if self.freq_range is not None:
            low, high = self.freq_range
            if self.operation != "time_lags" or not 0 <= low < high:
                raise ValueError("Use an increasing frequency interval for lags only")
        if self.intrinsic_adjust_bias and self.operation != "coherence":
            raise ValueError("Bias adjustment applies to coherence only")
        return self


def _observed_grid(curve, origin, dt):
    raw = np.asarray(curve.time)
    times = raw.astype(np.longdouble)
    counts = np.asarray(curve.counts)
    if (
        raw.ndim != 1
        or not raw.size
        or raw.dtype.kind not in "fiu"
        or counts.shape != raw.shape
        or counts.dtype.kind not in "fiu"
        or not np.isfinite(times).all()
        or not np.isfinite(counts).all()
        or np.any(np.diff(times) <= 0)
    ):
        raise ValueError(
            "Expected finite counts aligned with strictly increasing times"
        )
    if str(curve.err_dist).lower() != "poisson" or np.any(counts < 0):
        raise ValueError("Use non-negative light curves with Poisson counting errors")
    precision = np.finfo(raw.dtype).eps if raw.dtype.kind == "f" else 0
    tolerance = 8 * max(precision, np.finfo(float).eps) * np.maximum(1, np.abs(times))
    # At RXTE mission epochs the usual roundoff allowance can span
    # almost a full native tick. In that regime require exact alignment
    # and resolvable half-bin edges, including at the GTI boundaries.
    fine = tolerance >= dt / 4
    if np.any(fine):
        centres = times[fine]
        if (
            np.any(centres - (centres - dt / 2) != dt / 2)
            or np.any((centres + dt / 2) - centres != dt / 2)
            or (raw.dtype.kind == "f" and np.any(np.spacing(np.abs(raw[fine])) > dt / 2))
        ):
            raise ValueError("The timestamp precision cannot resolve the bin edges.")
        tolerance[fine] = 0
    if exact_bin_grid(raw, dt):
        tolerance.fill(0)
    steps = np.rint((times - origin) / dt)
    if (
        np.any(np.abs(steps) >= 2**52)
        or np.any(np.abs((times - origin) - steps * dt) > tolerance)
        or np.any(np.diff(steps) < 1)
    ):
        raise ValueError(
            "Light curves must share one aligned bin grid. No interpolation is applied."
        )
    keep = accepted_bins(curve)
    if stored_gti(curve) is not None:
        intervals = event_gtis(curve)
        index = (
            np.searchsorted(intervals[:, 0], times - dt / 2 + tolerance, side="right")
            - 1
        )
        keep &= (index >= 0) & (times + dt / 2 <= intervals[index, 1] + tolerance)
    require_curve_samples(curve, keep)
    scaled = scaled_fractions(curve, keep)
    if scaled is not None and np.any(scaled != 1):
        raise ValueError("Exposure-scaled counts do not have Poisson counting noise")
    fractions = getattr(curve, "frac_exp", None)
    if fractions is not None:
        fractions = np.asarray(fractions)
        if fractions.shape != times.shape or not np.all(fractions[keep] == 1):
            raise ValueError(
                "Partially exposed bins require an explicit exposure correction"
            )
    return steps[keep].astype(np.int64), counts[keep]


def aligned_cross(curves, request, warnings):
    first, second = curves
    error = timing_reference_error(first, second)
    if error:
        raise ValueError(error)
    for curve in curves:
        if np.ndim(curve.dt) or not np.isfinite(curve.dt) or curve.dt <= 0:
            raise ValueError(
                "Each light curve needs a finite positive scalar bin width"
            )
        if curve.time is None or not len(curve.time):
            raise ValueError("Empty light curve")
    if first.dt != second.dt:
        raise ValueError(
            "Bin widths differ. Rebin the light curves explicitly before pairing."
        )
    dt = np.longdouble(first.dt)
    origin = np.longdouble(first.time[0])
    x, a = _observed_grid(first, origin, dt)
    y, b = _observed_grid(second, origin, dt)
    common, ia, ib = np.intersect1d(x, y, assume_unique=True, return_indices=True)
    if len(common) < 3:
        raise ValueError("Fewer than three complete common bins")
    splits = np.flatnonzero(np.diff(common) > 1) + 1
    starts = np.r_[0, splits]
    stops = np.r_[splits, len(common)]
    segment = request.segment_size
    if segment is None:
        if splits.size:
            raise ValueError(
                "Single spectra need one continuous common interval. Average over segments instead."
            )
        expected = 1
    else:
        n = round(segment / dt)
        if n < 3 or not np.isclose(n * dt, segment, rtol=1e-12, atol=0):
            raise ValueError(
                "Choose a segment spanning an integer number of at least three bins"
            )
        expected = int(np.sum((stops - starts) // n))
        if not expected:
            raise ValueError(
                "No complete segment fits inside the common good-time intervals"
            )
    centres = origin + common * dt
    gti = np.column_stack((centres[starts] - dt / 2, centres[stops - 1] + dt / 2))
    if any(len(common) != len(curve.time) for curve in curves):
        warnings.append(
            f"Using {len(common)} complete bins shared by both light curves."
        )
    warnings.append(
        "Shared photons can bias cross spectra, lags and coherence. Check the two input selections."
    )
    if request.operation == dynamical_cross.OPERATION:
        return dynamical_cross.calculate(
            centres, (a[ia], b[ib]), starts, stops, n, dt, request.norm, warnings
        )
    # Match the stored carrier precision for the Fourier calculation. Keep
    # ordinary widths at binary64, while an extended native width retains its
    # exact representation for the frequency axis and derived quantities.
    width = np.asarray(first.dt)
    fft_dt = width.astype(np.result_type(width.dtype, np.float64)).item()
    with collect_warnings(warnings):
        pair = [
            Lightcurve(
                centres.copy(),
                counts,
                dt=fft_dt,
                gti=gti.copy(),
                mjdref=first.mjdref,
                skip_checks=True,
            )
            for counts in (a[ia], b[ib])
        ]
        cls = Crossspectrum if segment is None else AveragedCrossspectrum
        cs = cls.from_lightcurve(
            *pair, segment_size=segment, norm=request.norm, gti=gti, silent=True
        )
    if int(cs.m) != expected or not np.isfinite(cs.power).all():
        raise ValueError(
            "The spectrum did not retain all complete segments with finite powers"
        )
    return cs


def compute_curve_pair(payload, emit=None):
    request = CurvePairRequest.model_validate(payload["request"])
    state = StateManager()
    state.session_id = payload["session"]
    spectra = SpectrumService(state)
    curves, inputs, warnings = [], [], []
    for name, result_id in zip(
        request.lightcurve_names, request.expected_lightcurve_ids
    ):
        state.add_lightcurve_data_with_identity(
            name, payload["curves"][name], result_id
        )
        curve, source = spectra._lightcurve_source(name, None, None, result_id)
        source["timing"] = {
            field: getattr(curve, field, None)
            for field in ("timesys", "timeref", "ephem", "mission", "instr")
        }
        curves.append(curve)
        inputs.append(source)
        warnings.extend(source["lineage"].get("warnings") or [])
    if emit:
        emit("progress", (0.25, "Aligning complete observed bins"))
    if any(
        getattr(curves[0], attr, None) != getattr(curves[1], attr, None)
        for attr in ("mission", "instr")
    ):
        warnings.append(
            "Different instruments or missions. Check absolute clock calibration, barycentric corrections and residual offsets before interpreting phase."
        )
    cs = aligned_cross(curves, request, warnings)
    if emit:
        emit("progress", (0.8, "Checking the paired spectrum"))
    name = request.output_name
    if request.operation == dynamical_cross.OPERATION:
        return {"data": cs, "inputs": inputs}
    if request.operation in SPECTRA:
        parameters = {"dt": float(cs.dt), "norm": request.norm, "output_name": name}
        if request.segment_size is not None:
            parameters["segment_size"] = request.segment_size
        data = spectra._complete(
            cs, name, request.operation, inputs, parameters, warnings
        )
        return {"data": data, "stored": cs if name else None}
    source = {
        "kind": "lightcurve_pair",
        "names": list(request.lightcurve_names),
        "result_ids": list(request.expected_lightcurve_ids),
        "inputs": inputs,
        "selections": [None, None],
        "analysis_gti": np.asarray(cs.gti, dtype=np.longdouble).astype(str).tolist(),
    }
    settings = dict(
        input_source=source,
        output_name=name,
        scientific_warnings=warnings,
        segment_size=request.segment_size,
    )
    if request.operation == "time_lags":
        data = lag_product(
            cs,
            **settings,
            spectrum_type="averaged" if request.segment_size else "single",
            freq_range=request.freq_range,
        )
    else:
        data = coherence_product(
            cs, **settings, intrinsic_adjust_bias=request.intrinsic_adjust_bias
        )
    return {"data": data}


class CurvePairService(BaseService):
    def run(self, request, manager=None):
        session = self.state.session_id
        name = request.output_name
        spectral = request.operation in SPECTRA
        ids = dict(zip(request.lightcurve_names, request.expected_lightcurve_ids))
        try:
            if spectral and name is not None:
                problem = validate_derived_name(name)
                if self.state.get_spectrum_data(name) is not None:
                    problem = "Spectrum already exists. Choose a new name."
            else:
                problem = output_name_error(self.state, name)
            if problem:
                return self.create_result(False, message=problem)
            curves = self.state.snapshot_lightcurve_group(
                ids,
                max_each=4_000_000
                if request.operation == dynamical_cross.OPERATION
                else None,
            )
            payload = {
                "session": session,
                "request": request.model_dump(),
                "curves": curves,
            }

            def publish(result):
                data = result["data"]
                warnings = data["warnings"]
                if spectral:
                    inputs = data["inputs"]
                    stored = result["stored"]
                    if (
                        data["backend_session_id"] != session
                        or data["operation"] != request.operation
                        or data["name"] != name
                        or not data["result_id"]
                        or (
                            name
                            and stored.result_identity["result_id"] != data["result_id"]
                        )
                    ):
                        raise ValueError("Spectrum identity changed")
                elif request.operation == dynamical_cross.OPERATION:
                    inputs = result["inputs"]
                    if data["norm"] != request.norm:
                        raise ValueError("Cross normalization changed")
                else:
                    provenance = data["provenance"]
                    inputs = provenance["input_source"]["inputs"]
                    if (
                        data["name"] != name
                        or provenance["operation"] != "timing_" + request.operation
                    ):
                        raise ValueError("Timing identity changed")
                if [(i["name"], i["result_id"]) for i in inputs] != list(ids.items()):
                    raise ValueError("The submitted light curves changed")
                with self.state.guard_lightcurve_group(ids, curves):
                    if spectral:
                        self.state.publish_spectrum_job(name, stored, session, {}, ids)
                        response = self.create_result(
                            True, data, "Cross spectrum computed", warnings=warnings
                        )
                        identity = data["result_id"]
                    else:
                        if session != self.state.session_id or any(
                            self.state.get_lightcurve_identity(k) != v
                            for k, v in ids.items()
                        ):
                            raise ValueError(
                                "A light curve was deleted or replaced during the calculation"
                            )
                        if request.operation == dynamical_cross.OPERATION:
                            response = dynamical_cross.publish(
                                self, request, inputs, data
                            )
                        else:
                            response = TimingService(self.state)._timing_result(
                                name, data, "Paired timing analysis complete", warnings
                            )
                        if not response["success"]:
                            raise ValueError(response["message"])
                        identity = response.get("stored_result", {}).get(
                            "result_id", ""
                        )
                return {
                    "name": name or "",
                    "kind": request.operation,
                    "result_id": identity,
                }, response

            if not request.background:
                return publish(compute_curve_pair(payload))[1]
            job = manager.submit_analysis_job(
                target="services.curve_pairs:compute_curve_pair",
                payload=payload,
                display_name=request.operation.replace("_", " ").capitalize()
                + " (light curves)",
                publish=publish,
            )
            return self.create_result(
                True, {"job_id": job.id}, "Light curve pair submitted"
            )
        except Exception as exc:
            return self.handle_error(exc, "Analysing paired light curves")
