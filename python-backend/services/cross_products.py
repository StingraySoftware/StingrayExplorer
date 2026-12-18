"""Operations requiring the full complex spectrum and its two inputs."""

from typing import Literal

import numpy as np
from pydantic import BaseModel, ConfigDict, Field

from .analysis_helpers import collect_warnings
from .spectrum_binning import frequency_bin_widths
from .spectrum_products import spectrum_identity
from .spectrum_service import SpectrumService


class CrossSource(BaseModel):
    model_config = ConfigDict(strict=True, extra="forbid", allow_inf_nan=False)
    name: str = Field(min_length=1)
    expected_result_id: str = Field(min_length=1)
    output_name: str | None = None


class CrossNormalization(CrossSource):
    norm: Literal["leahy", "frac", "abs", "none"]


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
