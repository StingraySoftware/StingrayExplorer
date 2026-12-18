"""Reusable, data-only QuickLook dashboards."""

import asyncio

from fastapi import APIRouter, Request
from models.dashboard import DashboardRun
from routes.utility_models import UtilityResponse
from services.dashboard_service import DashboardService

router = APIRouter()


@router.post("/run", response_model=UtilityResponse)
async def run_dashboard(request: Request, run: DashboardRun):
    service = DashboardService(request.app.state.state_manager)
    return await asyncio.to_thread(service.submit, request.app.state.job_manager, run)
