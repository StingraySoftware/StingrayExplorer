"""
API routes for dead-time correction operations.

Implemented per docs/superpowers/plans/2026-07-29-quicklook-remaining-pages.md.
"""

import asyncio
from typing import Literal, Optional

from fastapi import APIRouter, Depends, Request
from pydantic import BaseModel, ConfigDict, Field
from services.analysis_jobs import submit_event_job
from models.event_selection import EventSelection

from services.deadtime_service import DeadtimeService

router = APIRouter()


def get_deadtime_service(request: Request) -> DeadtimeService:
    """Get DeadtimeService instance from app state."""
    return DeadtimeService(
        state_manager=request.app.state.state_manager,
        performance_monitor=request.app.state.performance_monitor,
    )


# Request Models
class PdsCorrectionRequest(BaseModel):
    model_config = ConfigDict(allow_inf_nan=False)
    # No `norm` field: deadtime_correct() assumes the Leahy white-noise level
    # of 2, so the service always builds the spectrum with norm="leahy".
    # No `paralyzable` field: stingray raises NotImplementedError for it.
    event_list_name: str
    expected_dataset_id: Optional[str] = None
    selection: Optional[EventSelection] = None
    # Optional: also store the result under this name (General I/O, projects).
    background: bool = Field(default=False, strict=True)
    output_name: Optional[str] = None
    dt: float = Field(strict=True, gt=0)
    segment_size: float = Field(strict=True, gt=0)
    dead_time: float = Field(strict=True, gt=0)
    background_rate: float = Field(default=0.0, strict=True, ge=0)
    limit_k: int = Field(default=200, strict=True, gt=0)


class FadCorrectionRequest(BaseModel):
    model_config = ConfigDict(allow_inf_nan=False)
    event_list_1_name: str
    event_list_2_name: str
    expected_dataset_ids: Optional[tuple[Optional[str], Optional[str]]] = None
    selection_1: Optional[EventSelection] = None
    selection_2: Optional[EventSelection] = None
    # Optional: also store the result under this name (General I/O, projects).
    background: bool = Field(default=False, strict=True)
    output_name: Optional[str] = None
    dt: float = Field(strict=True, gt=0)
    segment_size: float = Field(strict=True, gt=0)
    norm: Literal["leahy", "frac", "abs", "none"] = "frac"
    smoothing_length: Optional[float] = Field(default=None, strict=True, gt=0)


# Routes
@router.post("/pds-correction")
async def pds_correction(
    request: PdsCorrectionRequest,
    http_request: Request,
    service: DeadtimeService = Depends(get_deadtime_service),
):
    """Apply the model dead-time correction to an averaged power spectrum."""
    if request.background:
        return await asyncio.to_thread(
            submit_event_job, service, http_request.app.state.job_manager,
            "deadtime_pds_correction", request.model_dump(exclude={"background"}),
        )
    return await asyncio.to_thread(
        service.calculate_pds_correction,
        event_list_name=request.event_list_name,
        expected_dataset_id=request.expected_dataset_id,
        selection=request.selection,
        output_name=request.output_name,
        dt=request.dt,
        segment_size=request.segment_size,
        dead_time=request.dead_time,
        background_rate=request.background_rate,
        limit_k=request.limit_k,
    )


@router.post("/fad-correction")
async def fad_correction(
    request: FadCorrectionRequest,
    http_request: Request,
    service: DeadtimeService = Depends(get_deadtime_service),
):
    """Apply the FAD dead-time correction using two independent detectors."""
    if request.background:
        return await asyncio.to_thread(
            submit_event_job, service, http_request.app.state.job_manager,
            "deadtime_fad_correction", request.model_dump(exclude={"background"}),
        )
    return await asyncio.to_thread(
        service.calculate_fad_correction,
        event_list_1_name=request.event_list_1_name,
        event_list_2_name=request.event_list_2_name,
        expected_dataset_ids=request.expected_dataset_ids,
        selection_1=request.selection_1,
        selection_2=request.selection_2,
        output_name=request.output_name,
        dt=request.dt,
        segment_size=request.segment_size,
        norm=request.norm,
        smoothing_length=request.smoothing_length,
    )
