"""Strict frequency and spin derivative requests for the Pulsar timing workflow."""

from decimal import Decimal, InvalidOperation
import re
from typing import Annotated, Literal

from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator

from services.utility_helpers import validate_derived_name

PositiveFrequency = Annotated[float, Field(strict=True, allow_inf_nan=False, gt=0)]


class PulsarRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    event_list_name: str = Field(min_length=1, max_length=256, strict=True)
    expected_event_list_id: str = Field(min_length=1, max_length=256, strict=True)
    output_name: str = Field(min_length=1, max_length=64, strict=True)
    reference_time: str | None = Field(default=None, max_length=128, strict=True)
    fdot: float = Field(
        default=0, strict=True, allow_inf_nan=False, exclude_if=lambda v: v == 0
    )
    fddot: float = Field(
        default=0, strict=True, allow_inf_nan=False, exclude_if=lambda v: v == 0
    )
    nbin: int = Field(default=32, ge=4, le=256, strict=True)
    background: bool = Field(default=True, strict=True)

    @field_validator("reference_time")
    @classmethod
    def validate_reference_time(cls, value):
        if value is None:
            return None
        if not re.fullmatch(
            r"[+-]?(?:[0-9]+(?:\.[0-9]*)?|\.[0-9]+)(?:[eE][+-]?[0-9]+)?", value
        ):
            raise ValueError("Reference epoch must be a decimal seconds string")
        try:
            parsed = Decimal(value)
        except InvalidOperation as error:
            raise ValueError(
                "Reference epoch must be a decimal seconds string"
            ) from error
        if not parsed.is_finite():
            raise ValueError("Reference epoch must be finite")
        # Bound the decimal representation before the exact phase arithmetic
        # constructs an integer ratio. A short text such as '1e999999999'
        # otherwise denotes an unbounded integer allocation.
        exponent = parsed.as_tuple().exponent
        if not -128 <= exponent <= 30 or abs(parsed) > Decimal("1e30"):
            raise ValueError(
                "Reference epoch must be within 1e30 seconds with a decimal exponent between -128 and 30"
            )
        return value

    @model_validator(mode="after")
    def validate_names(self):
        problem = validate_derived_name(self.output_name)
        if problem:
            raise ValueError(problem)
        return self


class EphemerisRequest(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)
    event_list_name: str = Field(min_length=1, max_length=256)
    expected_event_list_id: str = Field(min_length=1, max_length=256)
    spin_ephemeris: str = Field(min_length=1, max_length=2048)


class PulsarFoldRequest(PulsarRequest):
    spin_ephemeris: str | None = Field(
        default=None, strict=True, min_length=1, max_length=2048,
        exclude_if=lambda value: value is None,
    )
    frequency: PositiveFrequency


class PulsarPhaseogramRequest(PulsarRequest):
    spin_ephemeris: str | None = Field(
        default=None, strict=True, min_length=1, max_length=2048,
        exclude_if=lambda value: value is None,
    )
    measure_arrivals: bool = Field(
        default=False, strict=True, exclude_if=lambda value: not value
    )
    frequency: PositiveFrequency
    nt: int = Field(default=32, ge=1, le=512, strict=True)


class SearchCalibration(BaseModel):
    model_config = ConfigDict(extra="forbid")
    null_model: Literal["conditional_homogeneous_poisson"]
    simulations: int = Field(strict=True, ge=99, le=4095)
    seed: int = Field(strict=True, ge=0, le=4294967295)


class PulsarSearchRequest(PulsarRequest):
    refine_peak: bool = Field(
        default=False, strict=True, exclude_if=lambda value: not value
    )
    calibration: SearchCalibration | None = Field(
        default=None, exclude_if=lambda value: value is None
    )
    frequency_min: PositiveFrequency
    frequency_max: PositiveFrequency
    frequency_count: int = Field(default=257, ge=2, le=8192, strict=True)
    method: Literal["epoch_folding", "z2_n", "h_test"] = "epoch_folding"
    nharm: int = Field(default=2, ge=1, le=16, strict=True)

    @model_validator(mode="after")
    def validate_grid(self):
        if self.frequency_min >= self.frequency_max:
            raise ValueError("The minimum search frequency must be below the maximum")
        return self
