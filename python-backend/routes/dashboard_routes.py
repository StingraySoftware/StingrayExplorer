"""Reusable, data-only QuickLook dashboards."""

import asyncio

from fastapi import APIRouter, Request
from pydantic import Field
from models.dashboard import (
    DashboardConfig,
    DashboardModel,
    DashboardReport,
    DashboardRun,
)
from services.dashboard_files import read_config, write_dashboard
from routes.utility_models import UtilityResponse
from services.dashboard_service import DashboardService

router = APIRouter()


@router.post("/run", response_model=UtilityResponse)
async def run_dashboard(request: Request, run: DashboardRun):
    service = DashboardService(request.app.state.state_manager)
    return await asyncio.to_thread(service.submit, request.app.state.job_manager, run)


class DashboardFile(DashboardModel):
    path: str = Field(min_length=1, max_length=4096)
    grant: str = Field(min_length=1, max_length=512)


class DashboardExport(DashboardFile):
    document: DashboardConfig | DashboardReport


@router.post("/open", response_model=UtilityResponse)
async def open_config(source: DashboardFile):
    try:
        config = await asyncio.to_thread(read_config, source.path, source.grant)
        return UtilityResponse(
            success=True,
            data=config.model_dump(mode="json", exclude_none=True),
            message="Configuration loaded",
            error=None,
        )
    except (OSError, ValueError) as exc:
        return UtilityResponse(success=False, data=None, message=str(exc), error=None)


@router.post("/save", response_model=UtilityResponse)
async def save_dashboard(target: DashboardExport):
    try:
        size, warnings = await asyncio.to_thread(
            write_dashboard, target.path, target.grant, target.document
        )
        return UtilityResponse(
            success=True,
            data={"bytes": size},
            message="Saved and verified",
            error=None,
            warnings=warnings,
        )
    except (OSError, ValueError) as exc:
        return UtilityResponse(success=False, data=None, message=str(exc), error=None)


class ReplayExport(DashboardFile):
    report: DashboardReport


@router.post("/replay", response_model=UtilityResponse)
async def save_replay(target: ReplayExport):
    from services.dashboard_files import write_replay_script

    try:
        size, warnings = await asyncio.to_thread(
            write_replay_script, target.path, target.grant, target.report
        )
        return UtilityResponse(
            success=True,
            data={"bytes": size},
            message="Python replay saved and verified",
            error=None,
            warnings=warnings,
        )
    except (OSError, ValueError) as exc:
        return UtilityResponse(success=False, data=None, message=str(exc), error=None)
