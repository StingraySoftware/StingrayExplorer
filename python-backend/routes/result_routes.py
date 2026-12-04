"""Registered result kinds, for renderer plots and the General I/O workbench."""

import asyncio

from fastapi import APIRouter, Request

from services.result_registry import describe_kinds
from services.stored_results import list_stored_records

router = APIRouter()


@router.get("/kinds")
async def list_result_kinds():
    """Every stored result kind with its store, exporter and default plot."""
    kinds = describe_kinds()
    return {
        "success": True,
        "data": kinds,
        "message": f"{len(kinds)} result kinds",
        "error": None,
    }


@router.get("/stored")
async def list_stored_results(request: Request):
    """Name, kind and identity of each stored var-energy, correlation and
    dead-time record.

    A light check for the pages that show one of these results: unlike the
    General I/O catalogue it builds no export table and counts no rows.
    """
    entries = await asyncio.to_thread(
        list_stored_records, request.app.state.state_manager
    )
    return {
        "success": True,
        "data": entries,
        "message": f"{len(entries)} stored results",
        "error": None,
    }
