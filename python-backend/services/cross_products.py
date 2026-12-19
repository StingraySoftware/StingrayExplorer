"""Operations requiring the full complex spectrum and its two inputs."""

from typing import Literal

import numpy as np
from pydantic import BaseModel, ConfigDict, Field
from stingray.fourier import cross_to_covariance

from .analysis_helpers import collect_warnings
from .spectrum_binning import frequency_bin_widths, require_spectrum_measurements
from .spectrum_products import spectrum_identity
from .spectrum_service import SpectrumService
from .stored_results import output_name_error, publish_record, stored_result_field


class CrossSource(BaseModel):
    model_config = ConfigDict(strict=True, extra="forbid", allow_inf_nan=False)
    name: str = Field(min_length=1)
    expected_result_id: str = Field(min_length=1)
    output_name: str | None = None


class CrossNormalization(CrossSource):
    norm: Literal["leahy", "frac", "abs", "none"]


class CovarianceRequest(CrossSource):
    background: bool = False
    reference_noise: float | None = Field(default=None, ge=0)


def _events(row):
    if row.get("dataset_id"):
        yield row
    for parent in (row.get("lineage") or {}).get("inputs") or []:
        if isinstance(parent, dict):
            yield from _events(parent)


def _disjoint(first, second):
    a, b = [item.get("selection") or {} for item in (first, second)]
    for key in ("pi_range", "energy_range_kev"):
        if a.get(key) and b.get(key):
            if a[key][1] <= b[key][0] or b[key][1] <= a[key][0]:
                return True
    left, right = a.get("detector_ids"), b.get("detector_ids")
    return bool(left and right and set(left).isdisjoint(right))


def check_channels(parent):
    first, second = parent["inputs"]
    for a in _events(first):
        for b in _events(second):
            if a["dataset_id"] == b["dataset_id"] and not _disjoint(a, b):
                raise ValueError(
                    "Select disjoint detector or energy bands to avoid shared photons"
                )


def cross_source(state, request):
    spectrum = state.copy_spectrum_for_analysis(
        request.name, request.expected_result_id
    )
    if (
        getattr(spectrum, "type", None) != "crossspectrum"
        or getattr(spectrum, "dyn_ps", None) is not None
        or not np.iscomplexobj(spectrum.power)
        or getattr(spectrum, "power_type", "all") != "all"
    ):
        raise ValueError("Choose a stored full complex cross spectrum")
    require_spectrum_measurements(spectrum)
    frequency_bin_widths(spectrum)
    identity = spectrum_identity(spectrum)
    if len(identity["inputs"]) != 2:
        raise ValueError("Two recorded inputs are required")
    if (
        getattr(spectrum, "err_dist", None) != "poisson"
        or not np.all(np.isfinite(spectrum.power))
        or not np.all(np.isfinite(spectrum.freq))
        or np.shape(spectrum.power) != np.shape(spectrum.freq)
        or any(
            np.ndim(value) or not np.isfinite(value) or value <= 0
            for value in (spectrum.nphots1, spectrum.nphots2, spectrum.n, spectrum.dt)
        )
    ):
        raise ValueError(
            "Use finite cross powers with positive Poisson counts in both channels"
        )
    return spectrum, identity


def convert(spectrum, norm):
    """Check that the conversion retains both components and both errors."""
    converted = spectrum.to_norm(norm)
    if converted.norm != norm or not np.array_equal(converted.freq, spectrum.freq):
        raise ValueError("Cross spectrum conversion lost the frequency grid")
    counts = np.sqrt(float(spectrum.nphots1)) * np.sqrt(float(spectrum.nphots2))
    duration = float(spectrum.n * spectrum.dt)
    scale = {
        "none": 1,
        "leahy": 2 / counts,
        "abs": 2 / duration,
        "frac": 2 * duration / counts**2,
    }
    ratio = scale[norm] / scale[spectrum.norm]
    for field in ("power", "power_err"):
        source, target = getattr(spectrum, field, None), getattr(converted, field, None)
        if (
            source is None
            or np.shape(source) != np.shape(spectrum.freq)
            or np.shape(target) != np.shape(source)
            or not np.isfinite(target).all()
            or not np.allclose(target, source * ratio, rtol=1e-10, atol=0)
        ):
            raise ValueError(
                "Stored complex powers or errors cannot be consistently normalized"
            )
    return converted


class CrossProductService(SpectrumService):
    def renormalize_cross(self, request):
        try:
            spectrum, parent = cross_source(self.state, request)
            if spectrum.norm == request.norm:
                raise ValueError("Choose a different normalization")
            warnings = []
            with collect_warnings(warnings):
                converted = convert(spectrum, request.norm)
            data = self._complete(
                converted,
                request.output_name,
                "renormalize_cross_spectrum",
                parent["inputs"],
                dict(
                    norm=request.norm,
                    from_norm=spectrum.norm,
                    output_name=request.output_name,
                ),
                warnings,
                parent=(parent, request.name),
                pinned=True,
            )
            return self.create_result(
                True, data, "Cross spectrum renormalized", warnings=warnings
            )
        except Exception as exc:
            return self.handle_error(exc, "Renormalizing cross spectrum")

    def complex_covariance(self, request, manager=None):
        """Second channel is the reference. Preserve the saved cross phase."""
        try:
            name = request.output_name
            issue = output_name_error(self.state, name)
            if issue:
                raise ValueError(issue)
            spectrum, parent = cross_source(self.state, request)
            check_channels(parent)
            if len(spectrum.freq) > 65_536:
                raise ValueError("Rebin to at most 65,536 frequency bins first")
            session = self.state.session_id
            payload = dict(
                request=request.model_dump(),
                spectrum=spectrum,
                warnings=parent.get("warnings") or [],
            )

            def publish(data):
                with self.state.guard_spectrum_source(
                    request.name, request.expected_result_id
                ):
                    if (
                        session != self.state.session_id
                        or data["parent_result_id"] != request.expected_result_id
                        or data["spectrum_name"] != request.name
                    ):
                        raise ValueError("The selected spectrum changed")
                    error_message = publish_record(
                        self.state,
                        name,
                        data,
                        operation="complex_covariance",
                        input_source={
                            "kind": "cross_spectrum",
                            "name": request.name,
                            "result_id": request.expected_result_id,
                            "lineage": parent,
                        },
                        parameters={
                            **request.model_dump(exclude={"background"}),
                            "normalization": "abs",
                            "reference_input": 2,
                            "effective_noise": data["reference_noise"],
                            "conditional_errors": True,
                        },
                        units={
                            "freq": "Hz",
                            "frequency_width": "Hz",
                            "reference_power": "ct2 / (Hz s2)",
                            "covariance_real": "ct / s",
                            "covariance_imag": "ct / s",
                            "error_real": "ct / s",
                            "error_imag": "ct / s",
                        },
                    )
                    if error_message:
                        raise ValueError(error_message)
                    stored = stored_result_field(self.state, name)
                return {
                    "kind": "complex_covariance",
                    "name": name or "",
                    "result_id": stored.get("stored_result", {}).get("result_id", ""),
                }, self.create_result(
                    True,
                    data,
                    "Complex covariance computed",
                    warnings=data["warnings"],
                    **stored,
                )

            if not request.background:
                return publish(covariance_columns(payload))[1]
            job = manager.submit_analysis_job(
                target="services.cross_products:covariance_columns",
                payload=payload,
                display_name="Complex covariance",
                publish=publish,
            )
            return self.create_result(True, {"job_id": job.id}, "Covariance submitted")
        except Exception as exc:
            return self.handle_error(exc, "Computing complex covariance")


def covariance_columns(payload, emit=None):
    request = CovarianceRequest.model_validate(payload["request"])
    spectrum = payload["spectrum"]
    if emit:
        emit("progress", (0.25, "Converting the reference spectrum"))
    warnings = list(payload["warnings"])
    warnings.append(
        "Input 2 is the reference. Retain the phase of conjugate(input 1) times input 2. "
        "Check for shared photons and correlated noise. Errors are conditional on fixed reference power and noise."
    )
    widths = frequency_bin_widths(spectrum)
    with collect_warnings(warnings):
        absolute = spectrum if spectrum.norm == "abs" else convert(spectrum, "abs")
    reference = absolute.pds2
    power = np.asarray(reference.power)
    if (
        reference.norm != "abs"
        or not np.array_equal(reference.freq, spectrum.freq)
        or power.shape != spectrum.freq.shape
        or np.iscomplexobj(power)
        or not np.isfinite(power).all()
        or np.any(power < 0)
        or not np.allclose(
            power,
            reference.unnorm_power * (2 / (spectrum.n * spectrum.dt)),
            rtol=1e-10,
            atol=0,
        )
    ):
        raise ValueError("The reference power spectrum is missing or misaligned")
    noise = request.reference_noise
    if noise is None:
        noise = float(2 * spectrum.nphots2 / (spectrum.n * spectrum.dt))
        warnings.append(
            "Poisson reference noise assumes no dead time or background corrections."
        )
    if not np.isfinite(noise):
        raise ValueError("Invalid reference noise level")
    valid = power > noise
    invalid = int(len(power) - np.count_nonzero(valid))
    if invalid:
        warnings.append(
            f"Covariance is undefined in {invalid} bins with nonpositive reference excess."
        )
    if not valid.any():
        raise ValueError("No reference power exceeds the selected noise level")
    error = np.asarray(absolute.power_err)
    if (
        error.shape != power.shape
        or not np.isfinite(error[valid]).all()
        or not np.iscomplexobj(error)
    ):
        raise ValueError("Separate real and imaginary cross-power errors are required")
    covariance = cross_to_covariance(
        absolute.power[valid], power[valid], noise, widths[valid]
    )
    uncertainty = error[valid] * np.sqrt(widths[valid] / (power[valid] - noise))
    if not np.isfinite(covariance).all() or not np.isfinite(uncertainty).all():
        raise ValueError("Covariance is outside the finite output range")

    def aligned(column):
        values = np.full(len(power), None, dtype=object)
        values[valid] = np.asarray(column, dtype=float)
        return values.tolist()

    return dict(
        spectrum_name=request.name,
        parent_result_id=request.expected_result_id,
        freq=spectrum.freq.astype(float).tolist(),
        frequency_width=widths.tolist(),
        reference_power=power.astype(float).tolist(),
        reference_noise=noise,
        defined=valid.tolist(),
        covariance_real=aligned(covariance.real),
        covariance_imag=aligned(covariance.imag),
        error_real=aligned(uncertainty.real),
        error_imag=aligned(uncertainty.imag),
        warnings=warnings,
    )
