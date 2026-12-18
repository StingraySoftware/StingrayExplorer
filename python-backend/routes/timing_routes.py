"""
API routes for timing analysis operations.
"""

import asyncio
from typing import Dict, Literal, Optional, Tuple

from fastapi import APIRouter, Depends, Request
from pydantic import BaseModel, field_validator
from models.event_selection import EventSelection

from services.timing_service import TimingService

router = APIRouter()


def get_timing_service(request: Request) -> TimingService:
    """Get TimingService instance from app state."""
    return TimingService(
        state_manager=request.app.state.state_manager,
        performance_monitor=request.app.state.performance_monitor,
    )


# Request Models
class CreateBispectrumRequest(BaseModel):
    event_list_name: str
    expected_dataset_id: Optional[str] = None
    selection: Optional[EventSelection] = None
    dt: float
    maxlag: int = 25
    scale: Literal["biased", "unbiased"] = "unbiased"
    window: Literal[
        "uniform",
        "parzen",
        "hamming",
        "hanning",
        "triangular",
        "welch",
        "blackmann",
        "flat-top",
    ] = "uniform"
    output_name: Optional[str] = None
    background: bool = False

    @field_validator("maxlag")
    @classmethod
    def validate_maxlag(cls, value):
        # Stingray accepts signed lags and uses the absolute value.
        if value == 0:
            raise ValueError("maxlag must be nonzero")
        return value

    @field_validator("window", "scale", mode="before")
    @classmethod
    def normalize_option(cls, value):
        return value.lower() if isinstance(value, str) else value


class CalculatePowerColorsRequest(BaseModel):
    event_list_name: str
    expected_dataset_id: Optional[str] = None
    selection: Optional[EventSelection] = None
    dt: float
    segment_size: float
    freq_ranges: Dict[str, Tuple[float, float]]
    output_name: Optional[str] = None
    background: bool = False


class CalculateTimeLagsRequest(BaseModel):
    event_list_1_name: str
    event_list_2_name: str
    selection_1: Optional[EventSelection] = None
    selection_2: Optional[EventSelection] = None
    expected_dataset_ids: Optional[Tuple[str, str]] = None
    dt: float
    # Required for averaged spectra; a single cross spectrum spans the one
    # common good-time interval and ignores it.
    segment_size: Optional[float] = None
    freq_range: Optional[Tuple[float, float]] = None
    output_name: Optional[str] = None
    background: bool = False
    spectrum_type: Literal["averaged", "single"] = "averaged"


class CalculateCoherenceRequest(BaseModel):
    event_list_1_name: str
    event_list_2_name: str
    selection_1: Optional[EventSelection] = None
    selection_2: Optional[EventSelection] = None
    expected_dataset_ids: Optional[Tuple[str, str]] = None
    dt: float
    segment_size: float
    output_name: Optional[str] = None
    background: bool = False
    intrinsic_adjust_bias: bool = False


# Routes
@router.post("/bispectrum")
async def create_bispectrum(
    request: CreateBispectrumRequest,
    http_request: Request,
    service: TimingService = Depends(get_timing_service),
):
    """Create a bispectrum from an EventList."""
    if request.background:
        return await asyncio.to_thread(
            service.submit_timing_job,
            http_request.app.state.job_manager,
            "create_bispectrum",
            request.model_dump(exclude={"background"}),
        )
    return await asyncio.to_thread(
        service.create_bispectrum,
        event_list_name=request.event_list_name,
        expected_dataset_id=request.expected_dataset_id,
        selection=request.selection,
        dt=request.dt,
        maxlag=request.maxlag,
        scale=request.scale,
        window=request.window,
        output_name=request.output_name,
    )


@router.post("/power-colors")
async def calculate_power_colors(
    request: CalculatePowerColorsRequest,
    http_request: Request,
    service: TimingService = Depends(get_timing_service),
):
    """Calculate power colors from frequency bands."""
    if request.background:
        return await asyncio.to_thread(
            service.submit_timing_job,
            http_request.app.state.job_manager,
            "calculate_power_colors",
            request.model_dump(exclude={"background"}),
        )
    return await asyncio.to_thread(
        service.calculate_power_colors,
        event_list_name=request.event_list_name,
        expected_dataset_id=request.expected_dataset_id,
        selection=request.selection,
        dt=request.dt,
        segment_size=request.segment_size,
        freq_ranges=request.freq_ranges,
        output_name=request.output_name,
    )


@router.post("/time-lags")
async def calculate_time_lags(
    request: CalculateTimeLagsRequest,
    http_request: Request,
    service: TimingService = Depends(get_timing_service),
):
    """Calculate time lags between two event lists."""
    if request.background:
        return await asyncio.to_thread(
            service.submit_timing_job,
            http_request.app.state.job_manager,
            "calculate_time_lags",
            request.model_dump(exclude={"background"}),
        )
    return await asyncio.to_thread(
        service.calculate_time_lags,
        event_list_1_name=request.event_list_1_name,
        event_list_2_name=request.event_list_2_name,
        selection_1=request.selection_1,
        selection_2=request.selection_2,
        expected_dataset_ids=request.expected_dataset_ids,
        dt=request.dt,
        segment_size=request.segment_size,
        freq_range=request.freq_range,
        output_name=request.output_name,
        spectrum_type=request.spectrum_type,
    )


@router.post("/coherence")
async def calculate_coherence(
    request: CalculateCoherenceRequest,
    http_request: Request,
    service: TimingService = Depends(get_timing_service),
):
    """Calculate coherence between two event lists."""
    if request.background:
        return await asyncio.to_thread(
            service.submit_timing_job,
            http_request.app.state.job_manager,
            "calculate_coherence",
            request.model_dump(exclude={"background"}),
        )
    return await asyncio.to_thread(
        service.calculate_coherence,
        event_list_1_name=request.event_list_1_name,
        event_list_2_name=request.event_list_2_name,
        selection_1=request.selection_1,
        selection_2=request.selection_2,
        expected_dataset_ids=request.expected_dataset_ids,
        dt=request.dt,
        segment_size=request.segment_size,
        output_name=request.output_name,
        intrinsic_adjust_bias=request.intrinsic_adjust_bias,
    )
