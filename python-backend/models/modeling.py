"""Bounded, explicit requests for the initial PSD-fitting workflow."""

from typing import Annotated, Literal

from pydantic import BaseModel, ConfigDict, Field, model_validator

from services.utility_helpers import validate_derived_name

PsdModel = Literal["constant", "power_law_constant", "power_law_lorentzian_constant"]
FiniteNumber = Annotated[float, Field(strict=True, allow_inf_nan=False)]
MODEL_PARAMETERS = {
    "constant": ("noise",),
    "power_law_constant": (
        "noise",
        "continuum_amplitude",
        "continuum_index",
    ),
    "power_law_lorentzian_constant": (
        "noise",
        "continuum_amplitude",
        "continuum_index",
        "lorentzian_amplitude",
        "lorentzian_frequency",
        "lorentzian_fwhm",
    ),
}


class FitParameter(BaseModel):
    model_config = ConfigDict(extra="forbid")

    value: FiniteNumber
    lower: FiniteNumber
    upper: FiniteNumber
    fixed: bool = Field(default=False, strict=True)

    @model_validator(mode="after")
    def validate_interval(self):
        if self.lower > self.upper or (not self.fixed and self.lower == self.upper):
            raise ValueError("Free parameter lower bound must be below its upper bound")
        if not self.lower <= self.value <= self.upper:
            raise ValueError("Parameter starting value must lie inside its bounds")
        return self


class PsdFitRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    name: str = Field(min_length=1, max_length=256)
    expected_result_id: str = Field(min_length=1, max_length=256)
    output_name: str = Field(min_length=1, max_length=64)
    model: PsdModel
    parameters: dict[str, FitParameter]
    min_freq: FiniteNumber = Field(ge=0)
    max_freq: FiniteNumber = Field(gt=0)
    max_iterations: int = Field(default=1000, ge=20, le=3000, strict=True)
    starts: int = Field(default=3, ge=1, le=5, strict=True)
    background: bool = Field(default=True, strict=True)

    @model_validator(mode="after")
    def validate_fit(self):
        problem = validate_derived_name(self.output_name)
        if problem:
            raise ValueError(problem)
        if self.min_freq >= self.max_freq:
            raise ValueError("The lower frequency must be below the upper frequency")
        if set(self.parameters) != set(MODEL_PARAMETERS[self.model]):
            raise ValueError("Parameters must exactly match the selected model preset")
        for name, parameter in self.parameters.items():
            if name in {"noise", "lorentzian_fwhm"}:
                if parameter.lower <= 0:
                    raise ValueError(f"{name} requires a strictly positive lower bound")
            elif name in {
                "continuum_amplitude",
                "lorentzian_amplitude",
                "lorentzian_frequency",
            }:
                if parameter.lower < 0:
                    raise ValueError(f"{name} requires a nonnegative lower bound")
        return self
