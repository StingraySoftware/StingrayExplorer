"""Disposable renderer server for live, read-only NICER and RXTE browsing."""

import asyncio
from contextlib import redirect_stdout
import socket
import sys

from fastapi import FastAPI, Request, Response
import uvicorn

from routes.archive_routes import get_catalogs, list_observation_files, search_by_obsid
from services.state_manager import StateManager


async def run():
    app = FastAPI(docs_url=None, redoc_url=None, openapi_url=None)
    app.state.state_manager = StateManager()
    app.state.performance_monitor = None
    app.add_api_route("/api/archive/catalogs", get_catalogs, methods=["GET"])
    app.add_api_route("/api/archive/search/obsid", search_by_obsid, methods=["POST"])
    app.add_api_route("/api/archive/list-files", list_observation_files, methods=["POST"])

    @app.middleware("http")
    async def restrict(request: Request, call_next):
        # The unauthenticated renderer test fixture exposes only the catalog
        # list and two exact observations. No download, filesystem, generic query or other backend route
        # is available. Requests originate from the disposable Node renderer.
        if (request.headers.get("host") != f"127.0.0.1:{port}"
                or "origin" in request.headers):
            return Response(status_code=403)
        if request.method == "GET" and request.url.path == "/api/archive/catalogs":
            return await call_next(request)
        if (request.method != "POST"
                or not 0 < int(request.headers.get("content-length", 0)) <= 4096):
            return Response(status_code=403)
        payload = await request.json()
        if request.url.path == "/api/archive/search/obsid":
            expected = [
                {"mission": "NICER", "obsid": "2300020114"},
                {"mission": "RXTE", "obsid": "93087-01-02-11"},
            ]
        elif request.url.path == "/api/archive/list-files":
            expected = [
                {
                    "mission": "NICER", "obsid": "2300020114", "obs_time": "58827.7332407407",
                    "recursive": True, "max_depth": 3,
                },
                {
                    "mission": "RXTE", "obsid": "93087-01-02-11", "obs_time": "54478.52994",
                    "obs_data": {"ra": 250.2292, "dec": -53.7514, "prnb": "93087", "cycle": 12},
                    "recursive": True, "max_depth": 3,
                },
            ]
        else:
            return Response(status_code=403)
        if payload not in expected:
            return Response(status_code=403)
        return await call_next(request)

    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as listener:
        listener.bind(("127.0.0.1", 0))
        port = listener.getsockname()[1]
        server = uvicorn.Server(uvicorn.Config(app, access_log=False, log_level="warning"))
        task = asyncio.create_task(server.serve(sockets=[listener]))
        while not server.started:
            if task.done():
                await task
                raise RuntimeError("Archive renderer server did not start")
            await asyncio.sleep(.01)
        print(port, file=sys.__stdout__, flush=True)
        try:
            await asyncio.to_thread(sys.stdin.read)
        finally:
            server.should_exit = True
            await task


if __name__ == "__main__":
    with redirect_stdout(sys.stderr):
        asyncio.run(run())
