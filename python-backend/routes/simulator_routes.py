"""Authenticated observation generation and empirical QPO-recovery routes."""

import asyncio
from typing import Annotated

from fastapi import APIRouter, Depends, Query, Request

from models.simulator import QpoRecoveryRequest, SimulateObservationRequest
from services.simulator_service import SimulatorService
from services.psd_simulation import PsdSimulationRequest, PsdSimulationService
from services.pulse_recovery import PulseRecoveryRequest, PulseRecoveryService

router = APIRouter()


def get_simulator_service(request: Request):
    return SimulatorService(
        request.app.state.state_manager,
        getattr(request.app.state, "performance_monitor", None),
    )


@router.get("/configuration")
async def simulator_configuration(
    service: SimulatorService = Depends(get_simulator_service),
):
    return await asyncio.to_thread(service.configuration)


@router.get("/observations")
async def list_simulated_observations(
    service: SimulatorService = Depends(get_simulator_service),
):
    return await asyncio.to_thread(service.list_observations)


@router.get("/observations/{name}")
async def get_simulated_observation(
    name: str,
    expected_result_id: Annotated[str, Query(min_length=1, max_length=256)],
    service: SimulatorService = Depends(get_simulator_service),
):
    return await asyncio.to_thread(service.get_observation, name, expected_result_id)


@router.post("/psd")
async def simulate_psd(request: PsdSimulationRequest, http_request: Request):
    state = http_request.app.state
    return await asyncio.to_thread(
        PsdSimulationService(state.state_manager).submit, request, state.job_manager
    )


@router.post("/pulse-recovery")
async def pulse_recovery(request: PulseRecoveryRequest, http_request: Request):
    state = http_request.app.state
    return await asyncio.to_thread(
        PulseRecoveryService(state.state_manager).submit, request, state.job_manager
    )


@router.post("/generate")
async def generate_simulated_observation(
    request: SimulateObservationRequest,
    http_request: Request,
    service: SimulatorService = Depends(get_simulator_service),
):
    if request.background:
        return await asyncio.to_thread(
            service.submit_generation, request, http_request.app.state.job_manager
        )
    return await asyncio.to_thread(service.generate, request)


@router.get("/recoveries")
async def list_qpo_recoveries(
    service: SimulatorService = Depends(get_simulator_service),
):
    return await asyncio.to_thread(service.list_recoveries)


@router.get("/recoveries/{name}")
async def get_qpo_recovery(
    name: str,
    expected_result_id: Annotated[str, Query(min_length=1, max_length=256)],
    service: SimulatorService = Depends(get_simulator_service),
):
    return await asyncio.to_thread(service.get_recovery, name, expected_result_id)


@router.post("/recover")
async def recover_simulated_qpo(
    request: QpoRecoveryRequest,
    http_request: Request,
    service: SimulatorService = Depends(get_simulator_service),
):
    if request.background:
        return await asyncio.to_thread(
            service.submit_recovery, request, http_request.app.state.job_manager
        )
    return await asyncio.to_thread(service.recover, request)
