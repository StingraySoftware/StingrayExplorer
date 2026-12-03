"""Strict declarative recipes for observations and empirical QPO recovery."""

from typing import Annotated

from pydantic import BaseModel, ConfigDict, Field, model_validator

from models.modeling import FitParameter, MODEL_PARAMETERS
from services.utility_helpers import validate_derived_name

FiniteNumber = Annotated[float, Field(strict=True, allow_inf_nan=False)]
PositiveNumber = Annotated[float, Field(strict=True, allow_inf_nan=False, gt=0)]
GtiInterval = Annotated[list[FiniteNumber], Field(min_length=2, max_length=2)]


class SimulationRecipe(BaseModel):
    model_config = ConfigDict(extra="forbid")

    duration: PositiveNumber = 64.0
    dt: PositiveNumber = 1.0 / 64.0
    mean_rate: PositiveNumber = 200.0
    red_rms: FiniteNumber = Field(default=0.1, ge=0, le=1)
    red_timescale: PositiveNumber = 2.0
    qpo_rms: FiniteNumber = Field(default=0.2, ge=0, le=1)
    qpo_frequency: PositiveNumber = 8.0
    qpo_fwhm: PositiveNumber = 1.0
    segment_size: PositiveNumber = 8.0
    gti: list[GtiInterval] | None = Field(default=None, min_length=1, max_length=1024)
    generate_events: bool = Field(default=False, strict=True)


class SimulateObservationRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    output_name: str = Field(min_length=1, max_length=64)
    recipe: SimulationRecipe = Field(default_factory=SimulationRecipe)
    seed: int = Field(ge=0, le=2**32 - 1, strict=True)
    background: bool = Field(default=True, strict=True)

    @model_validator(mode="after")
    def validate_output_names(self):
        names = [self.output_name, f"{self.output_name}_lc", f"{self.output_name}_psd"]
        if self.recipe.generate_events:
            names.append(f"{self.output_name}_events")
        for name in names:
            problem = validate_derived_name(name)
            if problem:
                raise ValueError(
                    f"Invalid simulator output name '{name}': {problem}. "
                    "Choose a name that also leaves room for the native output suffixes"
                )
        return self


class QpoRecoveryRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    observation_name: str = Field(min_length=1, max_length=256)
    expected_observation_id: str = Field(min_length=1, max_length=256)
    output_name: str = Field(min_length=1, max_length=64)
    calibration_trials: int = Field(default=64, ge=32, le=2048, strict=True)
    null_trials: int = Field(default=32, ge=32, le=2048, strict=True)
    injection_trials: int = Field(default=32, ge=32, le=2048, strict=True)
    injection_rms: list[Annotated[FiniteNumber, Field(gt=0, le=1)]] = Field(
        default_factory=lambda: [0.1, 0.25], min_length=1, max_length=8
    )
    alpha: FiniteNumber = Field(default=0.05, ge=0.01, le=0.5)
    min_freq: FiniteNumber = Field(ge=0)
    max_freq: PositiveNumber
    parameters: dict[str, FitParameter]
    localization_tolerance_hz: PositiveNumber | None = None
    seed: int = Field(ge=0, le=2**32 - 1, strict=True)
    max_iterations: int = Field(default=500, ge=20, le=3000, strict=True)
    starts: int = Field(default=3, ge=1, le=5, strict=True)
    background: bool = Field(default=True, strict=True)

    @model_validator(mode="after")
    def validate_protocol(self):
        problem = validate_derived_name(self.output_name)
        if problem:
            raise ValueError(problem)
        if self.min_freq >= self.max_freq:
            raise ValueError(
                "The lower fitted frequency must be below the upper frequency"
            )
        if set(self.parameters) != set(
            MODEL_PARAMETERS["power_law_lorentzian_constant"]
        ):
            raise ValueError(
                "Declare all six named continuum and Lorentzian fit parameters"
            )
        for name, parameter in self.parameters.items():
            if name in {"noise", "lorentzian_fwhm"} and parameter.lower <= 0:
                raise ValueError(f"{name} requires a positive lower bound")
            if (
                name
                in {
                    "continuum_amplitude",
                    "lorentzian_amplitude",
                    "lorentzian_frequency",
                }
                and parameter.lower < 0
            ):
                raise ValueError(f"{name} requires a nonnegative lower bound")
        amplitude = self.parameters["lorentzian_amplitude"]
        if amplitude.fixed or amplitude.lower != 0 or amplitude.upper <= 0:
            raise ValueError(
                "The alternative Lorentzian amplitude must be free with zero and positive powers in its bounds"
            )
        return self
