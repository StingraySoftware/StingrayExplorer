"""Identity-bound PSD fitting with conservative likelihood eligibility checks."""

from copy import deepcopy

import numpy as np
from stingray import AveragedPowerspectrum, Powerspectrum

from models.modeling import MODEL_PARAMETERS, PsdFitRequest
from services import psd_groups
from services.base_service import BaseService
from services.fit_products import (
    MAX_FIT_BINS,
    build_psd_fit_record,
    psd_fit_projection,
)
from services.psd_fit_math import fit_psd
from services.spectrum_binning import frequency_bin_widths, rebin_history
from services.spectrum_products import spectrum_identity


def _require_float64_exact(array, label):
    """Refuse inputs the initial optimizer cannot represent without rounding."""
    if array.dtype.kind not in "fiu":
        raise ValueError(f"PSD {label} must be real numeric values")
    if not np.isfinite(array).all():
        raise ValueError(f"PSD {label} must contain finite real values")
    with np.errstate(over="ignore", invalid="ignore"):
        effective = array.astype(np.float64, copy=False)
        restored = effective.astype(array.dtype, copy=False)
    if not np.isfinite(effective).all() or not np.array_equal(restored, array):
        raise ValueError(
            f"PSD {label} cannot be represented exactly in the float64 optimizer; "
            "recreate the spectrum with supported precision"
        )


def optimizer_frequency_grid(spectrum):
    """Use float64 only for an exactly identified native Fourier grid.

    Stingray can produce a wider-than-float64 frequency axis on native x86.
    Validate its original FFT coordinates in their own precision before a
    model uses the nearest float64 centers. Do not round arbitrary axes.
    """
    frequency = np.asarray(spectrum.freq)
    try:
        _require_float64_exact(frequency, "frequencies")
        return frequency
    except ValueError as loss:
        if (
            frequency.dtype.kind != "f"
            or np.finfo(frequency.dtype).nmant <= np.finfo(np.float64).nmant
            or frequency.ndim != 1
            or not np.isfinite(frequency).all()
        ):
            raise
        n = np.asarray(getattr(spectrum, "n", None))
        dt = np.asarray(getattr(spectrum, "dt", None))
        df = np.asarray(getattr(spectrum, "df", None))
        if (
            any(value.ndim != 0 or value.dtype.kind not in "fiu" or not np.isfinite(value)
                for value in (n, dt, df))
            or n < 4 or n > 2**53 - 1 or n != int(n)
            or dt <= 0 or df <= 0
            or len(frequency) != (int(n) - 1) // 2
        ):
            raise loss
        native = frequency.dtype.type
        fundamental = native(1) / (native(n) * native(dt))
        expected = np.arange(1, len(frequency) + 1, dtype=frequency.dtype) * fundamental
        if native(df) != fundamental or not np.array_equal(frequency, expected):
            raise loss
        with np.errstate(over="ignore", invalid="ignore"):
            evaluated = frequency.astype(np.float64)
        if (
            not np.isfinite(evaluated).all()
            or np.any(evaluated <= 0)
            or np.any(np.diff(evaluated) <= 0)
        ):
            raise loss
        return evaluated


def frequency_grid_encoding(source_frequency, evaluated_frequency, *, grouped=False):
    """Declare a verified grid conversion without changing source coordinates."""
    if np.array_equal(source_frequency, evaluated_frequency):
        return None
    return {
        "grid": "grouped_linear_fourier_centers" if grouped else "original_uniform_fourier",
        "source_precision_bits": np.finfo(np.asarray(source_frequency).dtype).nmant + 1,
        "model_frequency_dtype": "float64",
    }


def _reject_correction_flags(metadata):
    for key in ("white_noise_subtracted", "noise_subtracted", "deadtime_corrected"):
        value = (
            metadata.get(key)
            if isinstance(metadata, dict)
            else getattr(metadata, key, None)
        )
        if value is not None and value is not False:
            try:
                corrected = bool(value)
            except (TypeError, ValueError):
                corrected = True
            if corrected:
                raise ValueError(
                    "Fit an original PSD before noise subtraction or deadtime correction"
                )


def eligible_psd(spectrum):
    """Validate original scalar-averaged Poisson powers without changing them.

    Every bin is checked; unsupported bins are never silently discarded. A
    caller can explicitly select a smaller frequency interval after this
    validation. Scalar m is temporal averaging only because all frequency
    averaging and unsupported derivations are rejected through full ancestry.
    """
    if type(spectrum) not in (Powerspectrum, AveragedPowerspectrum):
        raise ValueError("Choose a stored single or averaged power spectrum")
    if getattr(spectrum, "norm", None) not in {"leahy", "frac", "abs", "none"}:
        raise ValueError("PSD fitting requires a supported power normalization")
    _reject_correction_flags(spectrum)
    identity = spectrum_identity(spectrum)
    if identity.get("schema") != "stingray-explorer.spectrum-result.v1" or not all(
        isinstance(identity.get(key), str) and identity[key].strip()
        for key in ("result_id", "backend_session_id")
    ):
        raise ValueError("Recreate this spectrum to record its scientific identity")
    warnings = identity.get("warnings", [])
    if not isinstance(warnings, list) or any(
        not isinstance(item, str) for item in warnings
    ):
        raise ValueError("The spectrum's scientific warnings are malformed")
    if getattr(spectrum, "err_dist", None) != "poisson":
        raise ValueError(
            "PSD fitting currently requires explicit Poisson-error metadata"
        )

    provenance = identity.get("provenance")
    seen = set()
    root_operation = None
    while provenance:
        if not isinstance(provenance, dict) or id(provenance) in seen:
            raise ValueError("The spectrum's calculation lineage is malformed")
        seen.add(id(provenance))
        _reject_correction_flags(provenance)
        _reject_correction_flags(provenance.get("parameters", {}))
        _reject_correction_flags(provenance.get("actual_parameters", {}))
        operation = provenance.get("operation")
        if operation not in {
            "power_spectrum",
            "averaged_power_spectrum",
            "renormalize_spectrum",
        }:
            raise ValueError(
                "Fit an original, unrebinned PSD: noise subtraction, frequency "
                "rebinning and other corrections are not supported by this likelihood"
            )
        root_operation = operation
        provenance = provenance.get("parent_provenance")
    if root_operation not in {"power_spectrum", "averaged_power_spectrum"}:
        raise ValueError("The original PSD creation record is unavailable")
    if rebin_history(spectrum):
        raise ValueError("Fit the original PSD before frequency rebinning")

    psd_groups.require_unmasked_spectrum(spectrum)
    if np.ma.isMaskedArray(spectrum.freq) or np.ma.isMaskedArray(spectrum.power):
        raise ValueError("PSD fitting does not support masked frequency or power bins")
    frequency = optimizer_frequency_grid(spectrum)
    power = np.asarray(spectrum.power)
    _require_float64_exact(power, "powers")
    if (
        frequency.ndim != 1
        or power.shape != frequency.shape
        or frequency.size < 3
        or np.iscomplexobj(frequency)
        or np.iscomplexobj(power)
        or not np.isfinite(frequency).all()
        or not np.isfinite(power).all()
        or np.any(frequency <= 0)
        or np.any(power <= 0)
    ):
        raise ValueError(
            "Fit inputs require aligned, strictly positive finite frequencies and powers"
        )

    try:
        count = np.asarray(spectrum.n)
        duration_bin = np.asarray(spectrum.dt)
        averaging = np.asarray(spectrum.m)
        frequency_averaging = np.asarray(getattr(spectrum, "k", 1))
        resolution = np.asarray(spectrum.df)
        if any(
            np.ndim(value) != 0
            for value in (
                count,
                duration_bin,
                averaging,
                frequency_averaging,
                resolution,
            )
        ):
            raise ValueError(
                "PSD fitting requires scalar original binning and averaging metadata"
            )
        if any(
            value.dtype.kind not in "fiu"
            or np.iscomplexobj(value)
            or isinstance(value.item(), (bool, np.bool_))
            for value in (
                count,
                duration_bin,
                averaging,
                frequency_averaging,
                resolution,
            )
        ):
            raise ValueError("PSD binning and averaging metadata must be real numbers")
        count, duration_bin, averaging, frequency_averaging, resolution = (
            float(value)
            for value in (
                count,
                duration_bin,
                averaging,
                frequency_averaging,
                resolution,
            )
        )
    except (AttributeError, TypeError, ValueError) as error:
        raise ValueError(
            f"The original PSD binning and averaging metadata are unavailable or invalid: {error}"
        ) from error
    if (
        not np.isfinite(
            [count, duration_bin, averaging, frequency_averaging, resolution]
        ).all()
        or count < 4
        or count > 2**53 - 1
        or count != int(count)
        or duration_bin <= 0
        or averaging < 1
        or averaging != int(averaging)
        or averaging > 2**53 - 1
        or frequency_averaging != 1
        or resolution <= 0
    ):
        raise ValueError(
            "The original PSD binning or temporal averaging factor is invalid"
        )
    fundamental = 1.0 / (count * duration_bin)
    if (
        not np.isclose(resolution, fundamental, rtol=1e-7, atol=0)
        or not np.allclose(
            frequency_bin_widths(spectrum), fundamental, rtol=1e-7, atol=0
        )
        or not np.allclose(np.diff(frequency), fundamental, rtol=1e-7, atol=0)
        or not np.allclose(
            frequency / fundamental, np.rint(frequency / fundamental), rtol=0, atol=1e-6
        )
        or np.any(frequency >= 0.5 / duration_bin)
    ):
        raise ValueError(
            "PSD fitting requires original uniform positive Fourier bins excluding Nyquist"
        )
    if type(spectrum) is Powerspectrum and averaging != 1:
        raise ValueError("A single power spectrum must have averaging factor one")
    return identity, frequency, power, int(averaging)


def compute_psd_fit(payload, emit=None):
    """Shared pure-input calculation used by direct calls and real workers."""
    request = payload["request"]
    if emit is not None:
        emit("progress", (0.15, "Fitting the selected PSD model"))
    result = fit_psd(
        payload["freq"],
        payload["power"],
        payload["m"],
        request["model"],
        request["parameters"],
        **payload.get("grouping", {}),
        max_iterations=request["max_iterations"],
        starts=request["starts"],
    )
    if not result["convergence"]["success"]:
        return {
            "success": False,
            "data": None,
            "message": "The optimizer did not converge; no fit was stored. "
            + result["convergence"]["message"],
            "error": "The PSD optimizer did not converge",
            "warnings": list(
                dict.fromkeys(
                    [
                        *payload["parent_identity"].get("warnings", []),
                        *result.get("warnings", []),
                    ]
                )
            ),
            "convergence": result["convergence"],
        }
    record = build_psd_fit_record(
        name=request["output_name"],
        backend_session_id=payload["session_id"],
        parent_name=request["name"],
        parent_identity=payload["parent_identity"],
        request_dict=request,
        math_result=result,
        freq=payload["freq"],
        power=payload["power"],
        m=payload["m"],
        frequency_indices=payload["frequency_indices"],
        norm=payload["norm"],
        frequency_encoding=payload.get("frequency_grid_encoding"),
    )
    if emit is not None:
        emit("progress", (0.95, "Preparing the immutable fit result"))
    return {"success": True, "record": record}


class ModelingService(BaseService):
    def list_spectra(self):
        entries = []
        for name, _ in self.state.get_spectrum_data():
            spectrum = self.state.copy_spectrum_for_analysis(name)
            if spectrum is None:
                continue
            identity = getattr(spectrum, "result_identity", {}) or {}
            if not isinstance(identity, dict):
                identity = {}
            frequency = np.asarray(getattr(spectrum, "freq", []))
            entry = {
                "name": name,
                "result_id": identity.get("result_id"),
                "backend_session_id": identity.get("backend_session_id"),
                "kind": type(spectrum).__name__,
                "norm": getattr(spectrum, "norm", None),
                "n_bins": int(frequency.size),
                "frequency_range": None,
                "averages": None,
                "eligible": False,
                "reason": None,
                "warnings": list(identity.get("warnings") or [])
                if isinstance(identity.get("warnings", []), list)
                else [],
            }
            try:
                _, frequency, _, averages = eligible_psd(spectrum)
                entry.update(
                    eligible=True,
                    averages=averages,
                    frequency_range=[float(frequency[0]), float(frequency[-1])],
                )
            except (ValueError, TypeError, AttributeError) as error:
                entry["reason"] = str(error)
                provenance = identity.get("provenance")
                if (
                    isinstance(provenance, dict)
                    and provenance.get("operation") == "rebin_spectrum"
                ):
                    try:
                        with self.state._lock:
                            _, frequency, _, averages, counts, _, original_id = (
                                psd_groups.verify_source(self.state, spectrum)
                            )
                        entry.update(
                            grouped_parent_id=original_id,
                            averages=averages,
                            group_range=[int(min(counts)), int(max(counts))],
                            frequency_range=[float(frequency[0]), float(frequency[-1])],
                            reason="Requires explicit grouped Gamma likelihood",
                        )
                    except (ValueError, TypeError, AttributeError) as reason:
                        entry["reason"] = str(reason)
            entries.append(entry)
        return self.create_result(True, entries, "Stored PSD fitting inputs")

    def _prepare(self, request):
        request = (
            request
            if isinstance(request, PsdFitRequest)
            else PsdFitRequest.model_validate(request)
        )
        with self.state._lock:
            session_id = self.state.session_id
            if self.state.get_analysis_result(request.output_name) is not None:
                raise ValueError(
                    "A fit or analysis result already uses that output name; choose a new name"
                )
            spectrum = self.state.copy_spectrum_for_analysis(
                request.name, request.expected_result_id
            )
            if spectrum is None:
                raise ValueError("The selected spectrum is no longer available")
            grouping = {}
            if request.grouped_parent_id is not None:
                identity, frequency, power, averages, counts, resolution, _ = (
                    psd_groups.verify_source(
                        self.state, spectrum, request.grouped_parent_id
                    )
                )
            else:
                identity, frequency, power, averages = eligible_psd(spectrum)
            start = int(np.searchsorted(frequency, request.min_freq, side="left"))
            stop = int(np.searchsorted(frequency, request.max_freq, side="right"))
            if not 3 <= stop - start <= MAX_FIT_BINS:
                raise ValueError(f"Select between 3 and {MAX_FIT_BINS} frequency bins")
            if stop - start <= sum(
                not parameter.fixed for parameter in request.parameters.values()
            ):
                raise ValueError(
                    "Select more frequency bins than free model parameters"
                )
            if request.grouped_parent_id is not None:
                grouping = dict(
                    bin_counts=counts[start:stop].copy(), fourier_resolution=resolution
                )
            return {
                "grouping": grouping,
                "session_id": session_id,
                "request": request.model_dump(exclude={"background"}),
                "parent_identity": deepcopy(identity),
                "norm": str(spectrum.norm),
                "freq": np.array(frequency[start:stop], copy=True),
                "power": np.array(power[start:stop], copy=True),
                "m": averages,
                "frequency_indices": np.arange(start, stop, dtype=np.int64),
                "frequency_grid_encoding": frequency_grid_encoding(
                    spectrum.freq, frequency, grouped=request.grouped_parent_id is not None
                ),
            }

    def _publish(self, payload, outcome):
        if not outcome.get("success"):
            message = outcome.get("message") or "The PSD fit failed"
            warnings = outcome.get("warnings", [])
            if warnings:
                message += " Scientific warnings: " + "; ".join(warnings)
            raise ValueError(message)
        record = outcome["record"]
        request = payload["request"]
        projection = psd_fit_projection(record)
        if (
            record["model"] != request["model"]
            or record["settings"]["requested"] != request
            or record["norm"] != payload["norm"]
            or record["m"] != payload["m"]
            or record.get("frequency_grid_encoding") != payload.get("frequency_grid_encoding")
            or not np.array_equal(
                record["input_snapshot"]["frequency_indices"],
                payload["frequency_indices"],
            )
            or any(
                not np.array_equal(record[key], payload[key])
                for key in ("freq", "power")
            )
            or any(
                request["parameters"][row["name"]]
                != dict(
                    value=row["initial_value"],
                    lower=row["lower"],
                    upper=row["upper"],
                    fixed=row["fixed"],
                )
                for row in record["parameters"]
            )
        ):
            raise ValueError("The fit disagrees with the captured spectrum or request")
        if not self.state.publish_psd_fit_if_parent_current(
            request["output_name"],
            record,
            request["name"],
            request["expected_result_id"],
            payload["session_id"],
        ):
            raise ValueError(
                "A fit or analysis result already uses that output name; choose a new name"
            )
        return self.create_result(
            True,
            projection,
            "PSD fit completed and stored",
            warnings=projection["warnings"],
        )

    def fit(self, request):
        try:
            payload = self._prepare(request)
            outcome = compute_psd_fit(payload)
            if not outcome.get("success"):
                return outcome
            return self._publish(payload, outcome)
        except Exception as error:
            return self.handle_error(error, "Fitting the PSD")

    def submit_fit(self, request, job_manager):
        try:
            payload = self._prepare(request)

            def publish(outcome):
                response = self._publish(payload, outcome)
                data = response["data"]
                return {
                    "name": data["name"],
                    "kind": "psd_fit",
                    "result_id": data["result_id"],
                }, response

            job = job_manager.submit_analysis_job(
                target="services.analysis_jobs:psd_fit",
                payload=payload,
                display_name="PSD model fit",
                publish=publish,
            )
            return self.create_result(
                True, {"job_id": job.id}, "PSD fit started as a background job"
            )
        except Exception as error:
            return self.handle_error(error, "Starting the PSD fit")

    def get_fit(self, name, expected_result_id):
        try:
            record = self.state.copy_psd_fit(name, expected_result_id)
            if record is None:
                raise ValueError("The selected fit is no longer available")
            return self.create_result(
                True, psd_fit_projection(record), "Stored PSD fit"
            )
        except Exception as error:
            return self.handle_error(error, "Reading the PSD fit")

    def list_fits(self):
        entries = [
            {
                key: deepcopy(record.get(key))
                for key in ("name", "result_id", "parent", "created_at", "model")
            }
            for _, record in self.state.get_analysis_result()
            if isinstance(record, dict)
            and record.get("schema") == "stingray-explorer.psd-fit.v1"
        ]
        return self.create_result(True, entries, "Stored PSD fits")

    def list_models(self):
        labels = {
            "constant": "Constant noise",
            "power_law_constant": "Power law + constant",
            "power_law_lorentzian_constant": "Power law + constant + one Lorentzian",
        }
        return self.create_result(
            True,
            [
                {
                    "key": key,
                    "label": labels[key],
                    "parameters": list(parameters),
                    "reference_frequency": 1.0,
                }
                for key, parameters in MODEL_PARAMETERS.items()
            ],
            "Supported PSD model presets; Lorentzian amplitude is peak height",
        )
