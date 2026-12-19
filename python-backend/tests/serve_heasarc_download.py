"""Constrained live archive service for the renderer's real SSE client."""

import asyncio
from contextlib import redirect_stdout
from hashlib import sha256
import json
from pathlib import Path
import socket
import sys
import tempfile
import threading

from astropy.io import fits
from fastapi import FastAPI, Request, Response
import uvicorn

from routes.archive_routes import download_to_disk
from services.state_manager import StateManager
from tests.mission_session import _start_session, grant


ASCA_NAME = "ad60000000g200270l.evt.gz"
ASCA_URL = f"https://heasarc.gsfc.nasa.gov/FTP/asca/data/rev2/60000000/screened/{ASCA_NAME}"
NUSTAR_NAME = "nu10002007001B01_cl.evt.gz"
NUSTAR_URL = f"https://heasarc.gsfc.nasa.gov/FTP/nustar/data/obs/00/1/10002007001/event_cl/{NUSTAR_NAME}"


async def run(directory):
    _start_session()
    state = StateManager()
    targets = {"complete": directory / ASCA_NAME, "cancel": directory / NUSTAR_NAME}
    sources = {"complete": ASCA_URL, "cancel": NUSTAR_URL}
    allowed = {
        name: {"url": sources[name], "destination_path": str(path), "destination_grant": grant(path, "write")}
        for name, path in targets.items()
    }
    requests = {"complete": 0, "cancel": 0}
    reported = False
    app = FastAPI(docs_url=None, redoc_url=None, openapi_url=None)
    app.state.state_manager = state
    app.state.performance_monitor = None
    app.add_api_route("/api/archive/download-to-disk", download_to_disk, methods=["POST"])

    @app.middleware("http")
    async def restrict(request: Request, call_next):
        # The disposable DOM renderer has no Electron session bridge. Only
        # these exact real destination grants and public archive products are
        # admitted on loopback; the production route still validates each grant.
        if request.headers.get("host") != f"127.0.0.1:{port}" or "origin" in request.headers:
            return Response(status_code=403)
        if request.method == "GET" and request.url.path == "/qualification/status":
            return await call_next(request)
        if (request.method != "POST" or request.url.path != "/api/archive/download-to-disk"
                or not 0 < int(request.headers.get("content-length", 0)) <= 4096
                or request.headers.get("content-type") != "application/json"):
            return Response(status_code=403)
        payload = await request.json()
        for name, accepted in allowed.items():
            if payload == accepted:
                requests[name] += 1
                return await call_next(request)
        return Response(status_code=403)

    @app.get("/qualification/status")
    async def status():
        nonlocal reported
        published = targets["complete"]
        evidence = None
        if published.exists():
            raw = published.read_bytes()
            with fits.open(published) as hdus:
                hdus.verify("exception")
                events = next(hdu for hdu in hdus if isinstance(hdu, fits.BinTableHDU) and "TIME" in hdu.columns.names)
                evidence = {
                    "file_name": published.name, "size_bytes": len(raw), "sha256": sha256(raw).hexdigest(),
                    "event_rows": len(events.data), "mission": events.header.get("TELESCOP", hdus[0].header.get("TELESCOP")),
                    "sequence": str(events.header.get("SEQ_NUM", events.header.get("SEQUENCE", events.header.get("OBS_ID", "")))),
                    "integrity": [{"name": hdu.name, "checksum": hdu.verify_checksum(), "datasum": hdu.verify_datasum()} for hdu in hdus],
                }
            if not reported:
                print("Actual ASCA receipt:", json.dumps(evidence), file=sys.stderr, flush=True)
                reported = True
        return {
            "published": evidence, "cancelled_file_present": targets["cancel"].exists(),
            "staging_count": len([entry for entry in directory.iterdir() if entry not in targets.values()]),
            "writer_count": sum(thread.name == "archive-artifact-writer" for thread in threading.enumerate()),
            "datasets": state.list_event_names(), "requests": requests,
        }

    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as listener:
        listener.bind(("127.0.0.1", 0))
        port = listener.getsockname()[1]
        server = uvicorn.Server(uvicorn.Config(app, access_log=False, log_level="warning"))
        task = asyncio.create_task(server.serve(sockets=[listener]))
        while not server.started:
            if task.done():
                await task
                raise RuntimeError("Archive download renderer server did not start")
            await asyncio.sleep(.01)
        # This one-time test handshake stays in the renderer test process. The
        # ephemeral native write grants are excluded from all evidence output.
        print(json.dumps({"port": port, **allowed}), file=sys.__stdout__, flush=True)
        try:
            await asyncio.to_thread(sys.stdin.read)
        finally:
            server.should_exit = True
            await task


if __name__ == "__main__":
    with tempfile.TemporaryDirectory(prefix="stingray-heasarc-renderer-download.") as temporary:
        with redirect_stdout(sys.stderr):
            asyncio.run(run(Path(temporary).resolve()))
