"""Explicit requests for identity-bound posterior-predictive PSD assessment."""

from pydantic import BaseModel, ConfigDict, Field, model_validator

from services.utility_helpers import validate_derived_name


class PsdAssessmentRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    null_fit_name: str = Field(min_length=1, max_length=256)
    expected_null_fit_id: str = Field(min_length=1, max_length=256)
    alternative_fit_name: str = Field(min_length=1, max_length=256)
    expected_alternative_fit_id: str = Field(min_length=1, max_length=256)
    posterior_name: str = Field(min_length=1, max_length=256)
    expected_posterior_id: str = Field(min_length=1, max_length=256)
    output_name: str = Field(min_length=1, max_length=64)
    simulations: int = Field(default=256, ge=32, le=2048, strict=True)
    seed: int = Field(ge=0, le=2**32 - 1, strict=True)
    max_iterations: int = Field(default=500, ge=20, le=3000, strict=True)
    starts: int = Field(default=3, ge=1, le=5, strict=True)
    background: bool = Field(default=True, strict=True)

    @model_validator(mode="after")
    def validate_request(self):
        problem = validate_derived_name(self.output_name)
        if problem:
            raise ValueError(problem)
        if self.null_fit_name == self.alternative_fit_name:
            raise ValueError("Choose distinct continuum and alternative fits")
        if self.expected_null_fit_id == self.expected_alternative_fit_id:
            raise ValueError("Choose distinct continuum and alternative fit identities")
        return self
