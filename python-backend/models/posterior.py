"""Explicit, finite-prior requests for identity-bound PSD posterior sampling."""

from typing import Annotated, Literal

from pydantic import BaseModel, ConfigDict, Field, model_validator

from services import bounded_priors
from services import psd_components as builder
from services.utility_helpers import validate_derived_name

FiniteNumber = Annotated[float, Field(strict=True, allow_inf_nan=False)]


class PsdPrior(BaseModel):
    model_config = ConfigDict(extra="forbid")

    kind: Literal["uniform", "log_uniform", "truncated_normal", "truncated_cauchy"]
    lower: FiniteNumber
    upper: FiniteNumber
    location: FiniteNumber | None = Field(default=None, exclude_if=lambda v: v is None)
    scale: FiniteNumber | None = Field(default=None, exclude_if=lambda v: v is None)

    @model_validator(mode="after")
    def validate_support(self):
        if self.kind not in bounded_priors.KINDS and self.model_fields_set & {
            "location",
            "scale",
        }:
            raise ValueError("This prior has no location or scale")
        bounded_priors.validate_shape(self.model_dump())
        if not self.lower < self.upper:
            raise ValueError("Prior lower bound must be below its upper bound")
        if self.kind == "log_uniform" and self.lower <= 0:
            raise ValueError("A log-uniform prior requires a positive lower bound")
        return self


class PsdSampleRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    fit_name: str = Field(min_length=1, max_length=256)
    expected_fit_id: str = Field(min_length=1, max_length=256)
    output_name: str = Field(min_length=1, max_length=64)
    priors: dict[str, PsdPrior] = Field(min_length=1, max_length=builder.MAX_PARAMETERS)
    walkers: int = Field(default=32, ge=4, le=128, strict=True)
    warmup_steps: int = Field(default=500, ge=20, le=10_000, strict=True)
    sample_steps: int = Field(default=2000, ge=20, le=20_000, strict=True)
    seed: int = Field(ge=0, le=2**32 - 1, strict=True)
    predictive_draws: int = Field(default=256, ge=32, le=512, strict=True)
    background: bool = Field(default=True, strict=True)

    @model_validator(mode="after")
    def validate_request(self):
        problem = validate_derived_name(self.output_name)
        if problem:
            raise ValueError(problem)
        if self.walkers % 2:
            raise ValueError("Use an even number of MCMC walkers")
        for name, prior in self.priors.items():
            if builder.positive(name) and prior.lower <= 0:
                raise ValueError(f"{name} requires a positive prior lower bound")
            if name != "continuum_index" and prior.lower < 0:
                raise ValueError(f"{name} requires a nonnegative prior lower bound")
        return self
