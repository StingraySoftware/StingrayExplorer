"""Authenticated posterior sampling and immutable product retrieval routes."""

import asyncio
from typing import Annotated

from fastapi import APIRouter, Depends, Query, Request

from models.posterior import PsdSampleRequest
from services.posterior_service import PosteriorService

router = APIRouter()


def get_posterior_service(request: Request):
    return PosteriorService(
        request.app.state.state_manager,
        getattr(request.app.state, "performance_monitor", None),
    )


@router.get("/posterior/fits")
async def list_posterior_fit_inputs(
    service: PosteriorService = Depends(get_posterior_service),
):
    return await asyncio.to_thread(service.list_fits)


@router.get("/posteriors")
async def list_psd_posteriors(
    service: PosteriorService = Depends(get_posterior_service),
):
    return await asyncio.to_thread(service.list_posteriors)


@router.get("/posteriors/{name}")
async def get_psd_posterior(
    name: str,
    expected_result_id: Annotated[str, Query(min_length=1, max_length=256)],
    service: PosteriorService = Depends(get_posterior_service),
):
    return await asyncio.to_thread(service.get_posterior, name, expected_result_id)


@router.post("/sample")
async def sample_psd_posterior(
    request: PsdSampleRequest,
    http_request: Request,
    service: PosteriorService = Depends(get_posterior_service),
):
    if request.background:
        return await asyncio.to_thread(
            service.submit_sample, request, http_request.app.state.job_manager
        )
    return await asyncio.to_thread(service.sample, request)
