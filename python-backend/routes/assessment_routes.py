"""Authenticated PSD model comparison and candidate-assessment endpoints."""

import asyncio
from typing import Annotated

from fastapi import APIRouter, Depends, Query, Request

from models.assessment import PsdAssessmentRequest
from services.assessment_service import AssessmentService

router = APIRouter()


def get_assessment_service(request: Request):
    return AssessmentService(
        request.app.state.state_manager,
        getattr(request.app.state, "performance_monitor", None),
    )


@router.get("/assessment/inputs")
async def list_assessment_inputs(
    service: AssessmentService = Depends(get_assessment_service),
):
    return await asyncio.to_thread(service.list_inputs)


@router.get("/assessments")
async def list_psd_assessments(
    service: AssessmentService = Depends(get_assessment_service),
):
    return await asyncio.to_thread(service.list_assessments)


@router.get("/assessments/{name}")
async def get_psd_assessment(
    name: str,
    expected_result_id: Annotated[str, Query(min_length=1, max_length=256)],
    service: AssessmentService = Depends(get_assessment_service),
):
    return await asyncio.to_thread(service.get_assessment, name, expected_result_id)


@router.post("/assess")
async def assess_psd(
    request: PsdAssessmentRequest,
    http_request: Request,
    service: AssessmentService = Depends(get_assessment_service),
):
    if request.background:
        return await asyncio.to_thread(
            service.submit_assessment, request, http_request.app.state.job_manager
        )
    return await asyncio.to_thread(service.assess, request)
