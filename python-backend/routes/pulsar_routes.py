"""Authenticated, identity-bound Pulsar timing endpoints."""

import asyncio
from typing import Annotated, Literal

from fastapi import APIRouter, Depends, Query, Request

from models.pulsar import (
    EphemerisRequest,
    PulsarFoldRequest,
    PulsarPhaseogramRequest,
    PulsarSearchRequest,
)
from services.pulsar_service import PulsarService
from services.pulsar_delays import DelayRequest, DelayService
from services.pulsar_scan import ScanRequest, ScanService
from services.pulsed_fraction import BandRequest, BandService
from services.phase_dispersion import DispersionRequest, DispersionService

router = APIRouter()


def get_pulsar_service(request: Request):
    return PulsarService(
        request.app.state.state_manager,
        getattr(request.app.state, "performance_monitor", None),
    )


@router.get("/configuration")
async def pulsar_configuration(service: PulsarService = Depends(get_pulsar_service)):
    return await asyncio.to_thread(service.configuration)


@router.get("/results")
async def list_pulsar_results(
    kind: Literal["pulsar_fold", "pulsar_phaseogram", "pulsar_search"] | None = None,
    service: PulsarService = Depends(get_pulsar_service),
):
    return await asyncio.to_thread(service.list_results, kind)


@router.get("/results/{name}")
async def get_pulsar_result(
    name: str,
    expected_result_id: Annotated[str, Query(min_length=1, max_length=256)],
    service: PulsarService = Depends(get_pulsar_service),
):
    return await asyncio.to_thread(service.get_result, name, expected_result_id)


@router.post("/ephemeris")
async def inspect_ephemeris(
    request: EphemerisRequest, service: PulsarService = Depends(get_pulsar_service)
):
    return await asyncio.to_thread(service.inspect_ephemeris, request)


@router.post("/fold")
async def fold_pulsar(
    request: PulsarFoldRequest,
    http_request: Request,
    service: PulsarService = Depends(get_pulsar_service),
):
    if request.background:
        return await asyncio.to_thread(
            service.submit_fold, request, http_request.app.state.job_manager
        )
    return await asyncio.to_thread(service.fold, request)


@router.post("/phaseogram")
async def pulsar_phaseogram(
    request: PulsarPhaseogramRequest,
    http_request: Request,
    service: PulsarService = Depends(get_pulsar_service),
):
    if request.background:
        return await asyncio.to_thread(
            service.submit_phaseogram, request, http_request.app.state.job_manager
        )
    return await asyncio.to_thread(service.phaseogram, request)


@router.post("/search")
async def search_pulsar(
    request: PulsarSearchRequest,
    http_request: Request,
    service: PulsarService = Depends(get_pulsar_service),
):
    if request.background:
        return await asyncio.to_thread(
            service.submit_search, request, http_request.app.state.job_manager
        )
    return await asyncio.to_thread(service.search, request)


@router.post("/phase-dispersion")
async def phase_dispersion(request: DispersionRequest, http_request: Request):
    state = http_request.app.state
    return await asyncio.to_thread(
        DispersionService(state.state_manager).run,
        request,
        getattr(state, "job_manager", None),
    )


@router.post("/correct-times")
async def correct_times(request: DelayRequest, http_request: Request):
    state = http_request.app.state
    return await asyncio.to_thread(
        DelayService(state.state_manager).run,
        request,
        getattr(state, "job_manager", None),
    )


@router.post("/pulsed-fraction")
async def pulsed_fraction(request: BandRequest, http_request: Request):
    state = http_request.app.state
    return await asyncio.to_thread(
        BandService(state.state_manager).run,
        request,
        getattr(state, "job_manager", None),
    )


@router.post("/scan")
async def scan_pulsar(request: ScanRequest, http_request: Request):
    state = http_request.app.state
    return await asyncio.to_thread(
        ScanService(state.state_manager).run,
        request,
        getattr(state, "job_manager", None),
    )
