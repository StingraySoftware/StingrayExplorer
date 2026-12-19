"""
API routes for correlation operations.

Implemented per docs/superpowers/plans/2026-07-29-quicklook-remaining-pages.md.
"""

import asyncio
from typing import Optional

from fastapi import APIRouter, Depends, Request
from pydantic import BaseModel, ConfigDict, Field
from services.analysis_jobs import submit_event_job
from models.event_selection import EventSelection
from services.correlation_service import CorrelationService

router = APIRouter()


def get_correlation_service(request: Request) -> CorrelationService:
    """Get CorrelationService instance from app state."""
    return CorrelationService(
        state_manager=request.app.state.state_manager,
        performance_monitor=request.app.state.performance_monitor,
    )


# Form metadata for generated parameter forms. It is JSON-schema
# documentation only: the services validate these values themselves, so
# requests are accepted and rejected exactly as before.
DT_FIELD = Field(
    title="Time bin dt (s)",
    description="Light-curve bin width; the lag axis is sampled at this step",
    json_schema_extra={"exclusiveMinimum": 0, "examples": [0.1]},
)
MODE_FIELD = Field(
    "same",
    title="Mode",
    description="'same' keeps the input length; 'full' keeps every overlap",
    json_schema_extra={"enum": ["same", "full"]},
)
NORM_FIELD = Field(
    "none",
    title="Normalization",
    description="Variance normalization uses noise-subtracted variances and can exceed one in magnitude.",
    json_schema_extra={"enum": ["none", "variance"]},
)

OUTPUT_NAME_FIELD = Field(
    None,
    title="Store as (optional)",
    description="Also store the result under this name for General I/O and projects",
)


# Request Models
class StoredCorrelationRequest(BaseModel):
    model_config = ConfigDict(strict=True, extra="forbid")
    name: str = Field(min_length=1, max_length=64)
    expected_result_id: str = Field(min_length=1, max_length=128)


@router.post("/stored")
async def inspect_correlation(
    request: StoredCorrelationRequest,
    service: CorrelationService = Depends(get_correlation_service),
):
    return await asyncio.to_thread(service.inspect_stored, **request.model_dump())


class AutoCorrelationRequest(BaseModel):
    event_list_name: str
    expected_dataset_id: Optional[str] = None
    selection: Optional[EventSelection] = None
    background: bool = False
    output_name: Optional[str] = OUTPUT_NAME_FIELD
    dt: float = DT_FIELD
    mode: str = MODE_FIELD
    norm: str = NORM_FIELD


class CrossCorrelationRequest(BaseModel):
    event_list_1_name: str
    event_list_2_name: str
    expected_dataset_ids: Optional[tuple[str, str]] = None
    selection_1: Optional[EventSelection] = None
    selection_2: Optional[EventSelection] = None
    background: bool = False
    output_name: Optional[str] = OUTPUT_NAME_FIELD
    dt: float = DT_FIELD
    mode: str = MODE_FIELD
    norm: str = NORM_FIELD


# Routes
@router.post("/auto-correlation")
async def auto_correlation(
    request: AutoCorrelationRequest,
    http_request: Request,
    service: CorrelationService = Depends(get_correlation_service),
):
    """Auto-correlate an EventList's light curve with itself."""
    if request.background:
        return await asyncio.to_thread(
            submit_event_job, service, http_request.app.state.job_manager,
            "correlation_auto", request.model_dump(exclude={"background"}),
        )
    return await asyncio.to_thread(
        service.auto_correlation,
        event_list_name=request.event_list_name,
        expected_dataset_id=request.expected_dataset_id,
        selection=request.selection,
        output_name=request.output_name,
        dt=request.dt,
        mode=request.mode,
        norm=request.norm,
    )


@router.post("/cross-correlation")
async def cross_correlation(
    request: CrossCorrelationRequest,
    http_request: Request,
    service: CorrelationService = Depends(get_correlation_service),
):
    """Cross-correlate two EventLists binned onto a shared time grid."""
    if request.background:
        return await asyncio.to_thread(
            submit_event_job, service, http_request.app.state.job_manager,
            "correlation_cross", request.model_dump(exclude={"background"}),
        )
    return await asyncio.to_thread(
        service.cross_correlation,
        event_list_1_name=request.event_list_1_name,
        event_list_2_name=request.event_list_2_name,
        expected_dataset_ids=request.expected_dataset_ids,
        selection_1=request.selection_1,
        selection_2=request.selection_2,
        output_name=request.output_name,
        dt=request.dt,
        mode=request.mode,
        norm=request.norm,
    )
