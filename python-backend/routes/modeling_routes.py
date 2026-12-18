"""Registered, authenticated modeling routes for stored PSD products."""

import asyncio
from typing import Annotated

from fastapi import APIRouter, Depends, Query, Request

from models.modeling import PsdFitRequest
from services.cross_delay import DelayRequest, DelayService
from services.curve_likelihood import CurveLikelihood, LikelihoodRequest
from services.fit_comparison import CompareRequest, CompareService
from services.modeling_service import ModelingService

router = APIRouter()


def get_modeling_service(request: Request):
    return ModelingService(
        request.app.state.state_manager,
        getattr(request.app.state, "performance_monitor", None),
    )


@router.get("/spectra")
async def list_psd_inputs(service: ModelingService = Depends(get_modeling_service)):
    return await asyncio.to_thread(service.list_spectra)


@router.get("/models")
async def list_psd_models(service: ModelingService = Depends(get_modeling_service)):
    return service.list_models()


@router.get("/fits")
async def list_psd_fits(service: ModelingService = Depends(get_modeling_service)):
    return await asyncio.to_thread(service.list_fits)


@router.get("/fits/{name}")
async def get_psd_fit(
    name: str,
    expected_result_id: Annotated[str, Query(min_length=1, max_length=256)],
    service: ModelingService = Depends(get_modeling_service),
):
    return await asyncio.to_thread(service.get_fit, name, expected_result_id)


@router.post("/fit")
async def fit_psd(
    request: PsdFitRequest,
    http_request: Request,
    service: ModelingService = Depends(get_modeling_service),
):
    if request.background:
        return await asyncio.to_thread(
            service.submit_fit, request, http_request.app.state.job_manager
        )
    return await asyncio.to_thread(service.fit, request)


@router.post("/compare")
async def compare_psd_fits(request: CompareRequest, http_request: Request):
    state = http_request.app.state
    service = CompareService(state.state_manager)
    return await asyncio.to_thread(
        service.run, request, state.job_manager if request.background else None
    )


@router.post("/lightcurve")
async def fit_lightcurve(request: LikelihoodRequest, http_request: Request):
    state = http_request.app.state
    service = CurveLikelihood(state.state_manager)
    return await asyncio.to_thread(
        service.run, request, state.job_manager if request.background else None
    )


@router.post("/cross-delay")
async def fit_delay(request: DelayRequest, http_request: Request):
    state = http_request.app.state
    service = DelayService(state.state_manager)
    return await asyncio.to_thread(
        service.run, request, state.job_manager if request.background else None
    )
