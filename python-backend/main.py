"""
Stingray Explorer Python Backend

FastAPI server providing REST API endpoints for X-ray timing analysis
using the Stingray library.
"""

import json
import logging
import os
import secrets
import signal
import socket
import sys
import threading
from collections.abc import AsyncGenerator
from contextlib import asynccontextmanager
from pathlib import Path

from fastapi import FastAPI, Request
from fastapi.exceptions import RequestValidationError
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import JSONResponse
from routes import (
    archive_routes,
    correlation_routes,
    data_routes,
    deadtime_routes,
    gti_routes,
    internal_grant_routes,
    io_utility_routes,
    dashboard_routes,
    project_routes,
    result_routes,
    schema_routes,
    job_routes,
    lightcurve_routes,
    log_routes,
    misc_routes,
    mission_io_routes,
    modeling_routes,
    posterior_routes,
    assessment_routes,
    simulator_routes,
    pulsar_routes,
    spectrum_routes,
    statistics_routes,
    timing_routes,
    varenergy_routes,
)
from services.event_selection import EventSelectionError
from services.job_manager import JobManager
from services.state_manager import StateManager
from starlette.types import ASGIApp, Message, Receive, Scope, Send
from utils.log_stream import log_stream_manager

from services.data_service import DataService
from utils.performance_monitor import PerformanceMonitor

MAX_REQUEST_BODY_BYTES = 8 * 1024**2
MAX_SERIALIZED_VALIDATION_ERRORS = 50
MAX_VALIDATION_MESSAGE_CHARS = 512
MAX_VALIDATION_LOCATION_PARTS = 16
BACKEND_SESSION_ENV = "STINGRAY_BACKEND_SESSION_SECRET"
BACKEND_SESSION_HEADER = "x-stingray-session"
MIN_BACKEND_SESSION_SECRET_BYTES = 32
ALLOWED_RENDERER_ORIGINS = ("http://localhost:5173", "null")
ALLOWED_CORS_METHODS = ("GET", "POST", "DELETE", "OPTIONS")
ALLOWED_CORS_HEADERS = ("Accept", "Content-Type", "X-Stingray-Session")
APPLICATION_VERSION_ENV = "STINGRAY_EXPLORER_VERSION"
PACKAGE_JSON = Path(__file__).resolve().parents[1] / "package.json"
#: How long a graceful shutdown may take after Electron exits before the
#: backend exits regardless.
PARENT_EXIT_GRACE_SECONDS = 15.0


def application_version() -> str:
    """Return the package.json version, the application's only version source.

    Electron passes it in the environment because a packaged backend has no
    package.json beside it; development runs read the file directly.
    """

    passed = os.environ.get(APPLICATION_VERSION_ENV)
    if passed:
        return passed
    try:
        return json.loads(PACKAGE_JSON.read_text(encoding="utf-8"))["version"]
    except (OSError, ValueError, KeyError, TypeError):
        return "0+unknown"


def _scope_header_values(scope: Scope, header_name: bytes) -> list[bytes]:
    """Return every value for one ASGI header without hiding duplicates."""

    return [
        value for name, value in scope.get("headers", []) if name.lower() == header_name
    ]


class BackendSessionMiddleware:
    """Authenticate every state-bearing loopback request before route execution."""

    def __init__(self, app: ASGIApp, session_secret: str | None) -> None:
        self.app = app
        encoded = session_secret.encode("utf-8") if session_secret else b""
        self.session_secret = (
            encoded if len(encoded) >= MIN_BACKEND_SESSION_SECRET_BYTES else None
        )

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] != "http":
            await self.app(scope, receive, send)
            return

        origin_values = _scope_header_values(scope, b"origin")
        if len(origin_values) > 1:
            await self._reject(scope, receive, send, 403, "Origin is not allowed")
            return
        if origin_values:
            try:
                origin = origin_values[0].decode("ascii")
            except UnicodeDecodeError:
                origin = ""
            if origin not in ALLOWED_RENDERER_ORIGINS:
                await self._reject(scope, receive, send, 403, "Origin is not allowed")
                return

        # A health probe is intentionally public, but contains no application state.
        if scope.get("path") == "/health":
            await self.app(scope, receive, send)
            return

        # Browser preflights cannot carry the per-launch credential. The outer
        # CORSMiddleware validates the requested origin, method, and headers and
        # terminates genuine preflights before they reach this middleware.
        if scope.get("method") == "OPTIONS":
            await self.app(scope, receive, send)
            return

        if self.session_secret is None:
            await self._reject(
                scope,
                receive,
                send,
                503,
                "Backend session authentication is not configured",
            )
            return

        credential_values = _scope_header_values(
            scope, BACKEND_SESSION_HEADER.encode("ascii")
        )
        authenticated = len(credential_values) == 1 and secrets.compare_digest(
            credential_values[0], self.session_secret
        )
        if not authenticated:
            await self._reject(
                scope, receive, send, 401, "Backend session authentication required"
            )
            return

        await self.app(scope, receive, send)

    async def _reject(
        self,
        scope: Scope,
        receive: Receive,
        send: Send,
        status_code: int,
        detail: str,
    ) -> None:
        response = JSONResponse(status_code=status_code, content={"detail": detail})
        await response(scope, receive, send)


class RequestBodyLimitMiddleware:
    """Reject oversized HTTP bodies even when Content-Length is absent or false."""

    def __init__(
        self, app: ASGIApp, max_body_size: int, project_body_size: int | None = None
    ) -> None:
        self.app = app
        self.max_body_size = max_body_size
        self.project_body_size = project_body_size or max_body_size

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] != "http":
            await self.app(scope, receive, send)
            return

        limit = (
            self.project_body_size
            if scope.get("path") == "/api/projects/save"
            and scope.get("method") == "POST"
            else self.max_body_size
        )
        for name, value in scope.get("headers", []):
            if name.lower() != b"content-length":
                continue
            try:
                declared_size = int(value)
            except ValueError:
                # The server normally rejects malformed Content-Length values.
                # Counting the received bytes is still safe if one reaches here.
                continue
            if declared_size > limit:
                await self._send_too_large(scope, receive, send, limit)
                return

        buffered_messages: list[Message] = []
        received_size = 0
        while True:
            message = await receive()
            buffered_messages.append(message)
            if message["type"] == "http.disconnect":
                break
            if message["type"] != "http.request":
                continue

            received_size += len(message.get("body", b""))
            if received_size > limit:
                await self._send_too_large(scope, receive, send, limit)
                return
            if not message.get("more_body", False):
                break

        message_index = 0

        async def replay_receive() -> Message:
            nonlocal message_index
            if message_index < len(buffered_messages):
                message = buffered_messages[message_index]
                message_index += 1
                return message
            # Streaming responses keep listening for a real client disconnect
            # after the request body has been consumed.  Fabricating one here
            # would cancel their response producer before it can finish.
            return await receive()

        await self.app(scope, replay_receive, send)

    async def _send_too_large(
        self, scope: Scope, receive: Receive, send: Send, limit: int
    ) -> None:
        limit_mib = limit // 1024**2
        response = JSONResponse(
            status_code=413,
            content={"detail": f"Request body exceeds the {limit_mib} MiB limit"},
        )
        await response(scope, receive, send)


def _bounded_validation_errors(exception: RequestValidationError) -> list[dict]:
    """Return useful validation details without reflecting attacker-sized input."""

    errors = exception.errors()
    result: list[dict] = []
    for error in errors[:MAX_SERIALIZED_VALIDATION_ERRORS]:
        location = []
        for part in error.get("loc", ())[:MAX_VALIDATION_LOCATION_PARTS]:
            if isinstance(part, int):
                location.append(part)
            else:
                location.append(str(part)[:MAX_VALIDATION_MESSAGE_CHARS])
        result.append(
            {
                "type": str(error.get("type", "value_error"))[
                    :MAX_VALIDATION_MESSAGE_CHARS
                ],
                "loc": location,
                "msg": str(error.get("msg", "Invalid value"))[
                    :MAX_VALIDATION_MESSAGE_CHARS
                ],
                "input": None,
            }
        )

    omitted = len(errors) - len(result)
    if omitted:
        result.append(
            {
                "type": "validation_errors_omitted",
                "loc": ["body"],
                "msg": f"{omitted} additional validation error(s) omitted",
                "input": None,
            }
        )
    return result


# Polling /api/status every two seconds would flood the access log.
class AccessLogFilter(logging.Filter):
    """Keep useful access diagnostics without logging raw query parameters."""

    def filter(self, record: logging.LogRecord) -> bool:
        # Uvicorn's access formatter receives five arguments: client, method,
        # quoted request path with query string, HTTP version and status.
        if not isinstance(record.args, tuple) or len(record.args) != 5:
            return True
        client, method, target, version, status = record.args
        if not isinstance(target, str):
            return True
        path = target.partition("?")[0]
        if path == "/api/status":
            return False
        record.args = (client, method, path, version, status)
        return True


# Global instances
state_manager: StateManager = None
performance_monitor: PerformanceMonitor = None
data_service: DataService = None
job_manager: JobManager = None


def parse_requested_port(value: str) -> int:
    """Parse an explicit port using one canonical decimal representation."""
    if (
        not isinstance(value, str)
        or not value
        or not value.isascii()
        or not value.isdigit()
        or value[0] == "0"
    ):
        raise ValueError("PORT must be a canonical decimal port between 1 and 65535")
    port = int(value)
    if port < 1 or port > 65535:
        raise ValueError("PORT must be a canonical decimal port between 1 and 65535")
    return port


def bind_backend_socket(
    start_port: int = 8765,
    max_attempts: int = 100,
    requested_port: str | None = None,
) -> socket.socket:
    """Bind and listen on the selected loopback port before announcing it."""
    if requested_port is not None:
        candidates = (parse_requested_port(requested_port),)
    else:
        if not isinstance(start_port, int) or not 1 <= start_port <= 65535:
            raise ValueError("start_port must be between 1 and 65535")
        if not isinstance(max_attempts, int) or max_attempts <= 0:
            raise ValueError("max_attempts must be positive")
        candidates = range(start_port, min(65536, start_port + max_attempts))

    last_error: OSError | None = None
    for port in candidates:
        listener = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
        try:
            if sys.platform == "win32":
                exclusive = getattr(socket, "SO_EXCLUSIVEADDRUSE", None)
                if exclusive is not None:
                    listener.setsockopt(socket.SOL_SOCKET, exclusive, 1)
            else:
                listener.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
            listener.bind(("127.0.0.1", port))
            listener.listen()
            return listener
        except OSError as error:
            last_error = error
            listener.close()
            if requested_port is not None:
                break

    if requested_port is not None and last_error is not None:
        raise RuntimeError("The requested backend port is unavailable") from last_error
    raise RuntimeError(
        f"Could not find a free port in range {start_port}-{start_port + max_attempts}"
    ) from last_error


def run_backend(requested_port: str | None = None) -> None:
    """Own the listener for the complete Uvicorn lifetime."""
    import uvicorn
    from utils.parent_watchdog import parent_from_environment, watch_parent

    parent_pid = parent_from_environment(os.environ)
    listener = bind_backend_socket(8765, 100, requested_port)
    actual_port = listener.getsockname()[1]
    print(f"BACKEND_PORT:{actual_port}", flush=True)
    config = uvicorn.Config(
        "main:app",
        host="127.0.0.1",
        port=actual_port,
        reload=False,
        log_level="info",
        workers=1,
    )
    server = uvicorn.Server(config)
    if parent_pid is not None:

        def stop_for_parent_exit() -> None:
            # Never outlive the app, even if the graceful shutdown stalls.
            backstop = threading.Timer(PARENT_EXIT_GRACE_SECONDS, os._exit, args=(0,))
            backstop.daemon = True
            backstop.start()
            # A graceful exit runs the lifespan shutdown, which stops the
            # analysis workers.
            server.should_exit = True
            # Electron read this process's output, so the pipe is usually gone
            # with it; a failed write must not stop the shutdown above.
            try:
                print("Electron exited; shutting down the backend", flush=True)
            except OSError:
                pass

        watch_parent(parent_pid, stop_for_parent_exit)
    try:
        server.run(sockets=[listener])
    finally:
        listener.close()


@asynccontextmanager
async def lifespan(app: FastAPI) -> AsyncGenerator[None, None]:
    """Application lifespan handler for startup/shutdown events."""
    global state_manager, performance_monitor, data_service, job_manager

    # Startup
    print("Starting Stingray Explorer Backend...")
    state_manager = StateManager()
    performance_monitor = PerformanceMonitor()
    data_service = DataService(state_manager, performance_monitor)
    job_manager = JobManager(state_manager, data_service, max_workers=4)

    # Store in app state for access in routes
    app.state.state_manager = state_manager
    app.state.performance_monitor = performance_monitor
    app.state.data_service = data_service
    app.state.job_manager = job_manager

    # Install log streaming to capture Python logs and warnings
    log_stream_manager.install(log_level=logging.DEBUG)

    print("Backend initialized successfully")
    yield

    # Shutdown
    print("Shutting down Stingray Explorer Backend...")
    # Shutdown job manager
    if job_manager:
        job_manager.shutdown()
    # Uninstall log streaming
    log_stream_manager.uninstall()


def create_app(
    *,
    session_secret: str | None = None,
    file_grant_secret: str | None = None,
) -> FastAPI:
    """Create and configure the FastAPI application."""
    resolved_session_secret = (
        session_secret
        if session_secret is not None
        else os.environ.get(BACKEND_SESSION_ENV)
    )
    resolved_file_grant_secret = (
        file_grant_secret
        if file_grant_secret is not None
        else os.environ.get("STINGRAY_FILE_GRANT_SECRET")
    )
    app = FastAPI(
        title="Stingray Explorer API",
        description="REST API for X-ray timing analysis using the Stingray library",
        version=application_version(),
        lifespan=lifespan,
    )
    # This value is consumed only by the hidden main-process issuance route.
    # It is never returned by an endpoint or added to renderer request headers.
    app.state._file_grant_secret = resolved_file_grant_secret

    app.add_middleware(
        RequestBodyLimitMiddleware,
        max_body_size=MAX_REQUEST_BODY_BYTES,
        project_body_size=64 * 1024**2,
    )
    app.add_middleware(BackendSessionMiddleware, session_secret=resolved_session_secret)

    # The renderer is either the fixed development origin or an authenticated
    # packaged file origin (serialized by Chromium as "null"). CORS is only a
    # browser response policy; BackendSessionMiddleware remains the auth boundary.
    app.add_middleware(
        CORSMiddleware,
        allow_origins=list(ALLOWED_RENDERER_ORIGINS),
        allow_credentials=False,
        allow_methods=list(ALLOWED_CORS_METHODS),
        allow_headers=list(ALLOWED_CORS_HEADERS),
    )

    @app.exception_handler(EventSelectionError)
    async def event_selection_error(
        _request: Request, exception: EventSelectionError
    ) -> JSONResponse:
        """Report a selection that cannot be applied to the requested data."""
        return JSONResponse(status_code=422, content={"detail": str(exception)})

    @app.exception_handler(RequestValidationError)
    async def json_safe_validation_error(
        _request: Request, exception: RequestValidationError
    ) -> JSONResponse:
        """Serialize bounded strict JSON without reflecting the rejected payload."""
        return JSONResponse(
            status_code=422,
            content={"detail": _bounded_validation_errors(exception)},
        )

    # Register routes
    app.include_router(dashboard_routes.router, prefix="/api/dashboard", tags=["Dashboard"])
    app.include_router(project_routes.router, prefix="/api/projects", tags=["Projects"])
    app.include_router(internal_grant_routes.router, prefix="/internal")
    app.include_router(data_routes.router, prefix="/api/data", tags=["Data"])
    app.include_router(result_routes.router, prefix="/api/results", tags=["Results"])
    app.include_router(schema_routes.router, prefix="/api/schemas", tags=["Schemas"])
    app.include_router(
        lightcurve_routes.router, prefix="/api/lightcurve", tags=["Lightcurve"]
    )
    app.include_router(
        spectrum_routes.router, prefix="/api/spectrum", tags=["Spectrum"]
    )
    app.include_router(
        modeling_routes.router, prefix="/api/modeling", tags=["Modeling"]
    )
    app.include_router(
        posterior_routes.router, prefix="/api/modeling", tags=["Modeling"]
    )
    app.include_router(
        assessment_routes.router, prefix="/api/modeling", tags=["Modeling"]
    )
    app.include_router(
        simulator_routes.router, prefix="/api/simulator", tags=["Simulator"]
    )
    app.include_router(
        pulsar_routes.router, prefix="/api/pulsar", tags=["Pulsar"]
    )
    app.include_router(timing_routes.router, prefix="/api/timing", tags=["Timing"])
    app.include_router(log_routes.router, prefix="/api/logs", tags=["Logs"])
    if not getattr(sys, "frozen", False):
        app.include_router(log_routes.development_router, prefix="/api/logs", tags=["Logs"])
    app.include_router(archive_routes.router, prefix="/api/archive", tags=["Archive"])
    app.include_router(job_routes.router, prefix="/api/jobs", tags=["Jobs"])
    app.include_router(
        correlation_routes.router, prefix="/api/correlation", tags=["Correlation"]
    )
    app.include_router(
        varenergy_routes.router, prefix="/api/varenergy", tags=["VarEnergy"]
    )
    app.include_router(
        deadtime_routes.router, prefix="/api/deadtime", tags=["Deadtime"]
    )
    app.include_router(
        statistics_routes.router,
        prefix="/api/utilities/statistics",
        tags=["Utilities - Statistics"],
    )
    app.include_router(
        gti_routes.router,
        prefix="/api/utilities/gti",
        tags=["Utilities - GTI"],
    )
    app.include_router(
        io_utility_routes.router,
        prefix="/api/utilities/io",
        tags=["Utilities - General I/O"],
    )
    app.include_router(
        mission_io_routes.router,
        prefix="/api/utilities/mission-io",
        tags=["Utilities - Mission I/O"],
    )
    app.include_router(
        misc_routes.router,
        prefix="/api/utilities/misc",
        tags=["Utilities - Miscellaneous"],
    )

    @app.get("/")
    async def root():
        """Root endpoint - health check."""
        return {"status": "ok", "message": "Stingray Explorer API is running"}

    @app.get("/health")
    async def health_check():
        """Health check endpoint for Electron to verify backend is ready."""
        return {"status": "healthy", "service": "stingray-explorer-backend"}

    @app.get("/api/status")
    async def get_status():
        """Get current application status including process-specific resources."""
        backend_resources = None

        if performance_monitor:
            mem_info = performance_monitor.get_memory_usage()
            cpu_info = performance_monitor.get_cpu_usage()

            backend_resources = {
                # Process-specific metrics (Python backend only)
                "memory_mb": mem_info.get("process_mb", 0),
                "memory_percent": mem_info.get("process_percent", 0),
                "cpu_percent": cpu_info.get("process_percent", 0),
                # System totals (for reference and percentage calculations)
                "system_memory_total_mb": mem_info.get("system_total_gb", 0) * 1024,
                "system_memory_available_mb": mem_info.get("system_available_gb", 0)
                * 1024,
                "system_cpu_count": cpu_info.get("cpu_count", 1),
            }

        return {
            "event_lists_loaded": len(state_manager.get_event_data())
            if state_manager
            else 0,
            "lightcurves_loaded": len(state_manager.get_lightcurve_data())
            if state_manager
            else 0,
            "backend_resources": backend_resources,
        }

    @app.post("/api/shutdown")
    async def shutdown():
        """Shutdown the backend server."""
        import asyncio
        import os

        async def shutdown_server():
            await asyncio.sleep(0.5)  # Give time for response to be sent
            os._exit(0)

        asyncio.create_task(shutdown_server())
        return {"status": "shutting_down"}

    return app


# Create app instance
app = create_app()


def run():
    """Start the existing server from a source or frozen entry point."""
    logging.getLogger("uvicorn.access").addFilter(AccessLogFilter())

    # Get port from environment or command line, or find a free one
    requested_port = os.environ.get("PORT") or (
        sys.argv[1] if len(sys.argv) > 1 else None
    )

    # Handle signals for graceful shutdown
    def signal_handler(signum, frame):
        print(f"\nReceived signal {signum}, shutting down...")
        sys.exit(0)

    signal.signal(signal.SIGINT, signal_handler)
    signal.signal(signal.SIGTERM, signal_handler)

    run_backend(requested_port)


if __name__ == "__main__":
    # Frozen distributions use frozen_main.py so worker diversion happens
    # before application/scientific imports. Keep direct source launches safe
    # on platforms that use multiprocessing's frozen command-line convention.
    import multiprocessing

    multiprocessing.freeze_support()
    run()
