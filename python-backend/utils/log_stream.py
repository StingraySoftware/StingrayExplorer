"""
Log streaming utilities for real-time log delivery via SSE.

This module captures Python logging output and warnings, then streams them
to connected frontend clients through Server-Sent Events (SSE).
"""

import asyncio
import logging
import threading
import warnings
from collections import deque
from dataclasses import dataclass
from datetime import datetime, timezone
from typing import Any, AsyncGenerator, Callable, Optional
from uuid import uuid4

# Loggers to skip (reduce noise)
SKIP_LOGGERS = frozenset({
    "uvicorn.access",
    "uvicorn.error",
})


class StreamingLogHandler(logging.Handler):
    """
    Custom logging handler that publishes records to SSE subscribers.

    Maps Python log levels to frontend-compatible levels:
    - DEBUG -> debug
    - INFO -> info
    - WARNING -> warn
    - ERROR/CRITICAL -> error
    """

    LEVEL_MAP = {
        logging.DEBUG: "debug",
        logging.INFO: "info",
        logging.WARNING: "warn",
        logging.ERROR: "error",
        logging.CRITICAL: "error",
    }

    def __init__(
        self,
        manager: "LogStreamManager",
    ) -> None:
        """Publish records through the manager's synchronized log buffers."""
        super().__init__()
        self._manager = manager

    def emit(self, record: logging.LogRecord) -> None:
        """
        Publish a log record to live buffers and retained history.

        Args:
            record: The log record to emit
        """
        # Skip noisy loggers
        if record.name in SKIP_LOGGERS:
            return

        try:
            # Map level to frontend-compatible string
            level = self.LEVEL_MAP.get(record.levelno, "info")

            # Format the message
            message = self.format(record)

            # Create log entry
            log_entry = {
                "type": "log",
                "timestamp": datetime.now(timezone.utc).isoformat(),
                "level": level,
                "source": "python",
                "logger": record.name,
                "message": message,
            }

            self._manager._publish(log_entry)

        except Exception:
            # Don't let logging errors crash the app
            self.handleError(record)


@dataclass(frozen=True)
class _LogRecord:
    sequence: int
    event: dict[str, Any]


@dataclass(eq=False)
class _LogSubscriber:
    replay: deque[_LogRecord]
    pending: deque[_LogRecord]
    closed: bool = False


class LogStreamManager:
    """
    Manages log streaming infrastructure for SSE delivery.

    Captures Python logging output and warnings into bounded live buffers
    and retained history. Each SSE reader receives the published stream
    independently.
    """

    def __init__(self, max_queue_size: int = 1000, max_history: int = 100) -> None:
        """
        Initialize the log stream manager.

        Args:
            max_queue_size: Maximum pending entries per reader or offline backlog
            max_history: Maximum log entries retained for session-local replay
        """
        self._capacity = max_queue_size if max_queue_size > 0 else None
        self._offline: deque[_LogRecord] = deque(maxlen=self._capacity)
        self._history: deque[_LogRecord] = deque(maxlen=max_history)
        self._subscribers: set[_LogSubscriber] = set()
        self._lock = threading.Lock()
        self._stream_id = uuid4().hex
        self._sequence = 0
        self._handler: Optional[StreamingLogHandler] = None
        self._original_showwarning: Optional[Callable[..., None]] = None
        self._installed = False

    def install(self, log_level: int = logging.DEBUG) -> None:
        """
        Install the log handler and warning capture.

        Args:
            log_level: Minimum log level to capture (default: DEBUG)
        """
        if self._installed:
            return

        # Create and configure handler
        self._handler = StreamingLogHandler(self)
        self._handler.setLevel(log_level)

        # Set formatter
        formatter = logging.Formatter("%(message)s")
        self._handler.setFormatter(formatter)

        # Add to root logger
        root_logger = logging.getLogger()
        root_logger.addHandler(self._handler)

        # Capture warnings
        self._original_showwarning = warnings.showwarning
        warnings.showwarning = self._capture_warning

        with self._lock:
            self._installed = True
        logging.getLogger(__name__).info("Log streaming installed")

    def uninstall(self) -> None:
        """Remove the log handler and restore original warning handling."""
        if not self._installed:
            return

        # Remove handler from root logger
        if self._handler:
            root_logger = logging.getLogger()
            root_logger.removeHandler(self._handler)
            self._handler = None

        # Restore original showwarning
        if self._original_showwarning:
            warnings.showwarning = self._original_showwarning
            self._original_showwarning = None

        # A stopped capture cannot carry previous-session records into a
        # later installation. Existing generators finish on their next read.
        with self._lock:
            self._installed = False
            self._offline.clear()
            self._history.clear()
            for subscriber in self._subscribers:
                subscriber.closed = True
                subscriber.replay.clear()
                subscriber.pending.clear()
            self._subscribers.clear()
        logging.getLogger(__name__).info("Log streaming uninstalled")

    def _publish(self, log_entry: dict[str, Any]) -> None:
        """Assign ordered delivery and fan out one event to every subscriber."""
        with self._lock:
            if not self._installed:
                return
            self._sequence += 1
            log_entry["id"] = f"{self._stream_id}:{self._sequence}"
            record = _LogRecord(self._sequence, log_entry)
            self._history.append(record)
            if self._subscribers:
                for subscriber in self._subscribers:
                    subscriber.pending.append(record)
            else:
                # Preserve the larger startup/disconnected backlog while no
                # reader is active. Each deque drops only its oldest records.
                self._offline.append(record)

    def _capture_warning(
        self,
        message: Warning | str,
        category: type[Warning],
        filename: str,
        lineno: int,
        file: Any = None,
        line: str | None = None,
    ) -> None:
        """
        Capture warnings and route them to the log stream.

        Args:
            message: The warning message
            category: The warning category class
            filename: The file where the warning occurred
            lineno: The line number
            file: File to write to (ignored, we capture it)
            line: Source code line (optional)
        """
        # Format warning message
        warning_msg = f"{category.__name__}: {message}"
        if filename and lineno:
            warning_msg = f"{filename}:{lineno}: {warning_msg}"

        # Create log entry
        log_entry = {
            "type": "log",
            "timestamp": datetime.now(timezone.utc).isoformat(),
            "level": "warn",
            "source": "python",
            "logger": f"warnings.{category.__name__}",
            "message": warning_msg,
        }

        self._publish(log_entry)

        # Also call original handler if it exists (for console output)
        if self._original_showwarning:
            self._original_showwarning(message, category, filename, lineno, file, line)

    async def stream_logs(
        self,
        heartbeat_interval: float = 30.0,
    ) -> AsyncGenerator[dict[str, Any], None]:
        """
        Async generator that yields log entries for SSE streaming.

        Replays history to new connections, then continues with live stream.
        Includes periodic heartbeat events to keep the connection alive.

        Args:
            heartbeat_interval: Seconds between heartbeat events (default: 30)

        Yields:
            Log entry dictionaries ready for JSON serialization
        """
        # Replay capture and subscriber registration must be atomic with
        # publishing, so a concurrent logger cannot fall between them.
        with self._lock:
            if self._subscribers:
                replay = deque(self._history)
            else:
                # Offline records may overlap retained history or include
                # earlier undelivered startup records. Merge by sequence once.
                retained = {record.sequence: record for record in self._history}
                retained.update((record.sequence, record) for record in self._offline)
                replay = deque(retained[key] for key in sorted(retained))
                self._offline.clear()
            subscriber = _LogSubscriber(replay, deque(maxlen=self._capacity))
            self._subscribers.add(subscriber)
        loop = asyncio.get_running_loop()
        last_heartbeat = loop.time()

        try:
            while True:
                with self._lock:
                    if subscriber.closed:
                        return
                    available = subscriber.replay or subscriber.pending
                    record = available.popleft() if available else None
                if record is not None:
                    yield record.event
                    last_heartbeat = loop.time()
                    # Drain bursts promptly without starving other readers.
                    await asyncio.sleep(0)
                    continue
                if loop.time() - last_heartbeat >= heartbeat_interval:
                    yield {
                        "type": "heartbeat",
                        "timestamp": datetime.now(timezone.utc).isoformat(),
                    }
                    last_heartbeat = loop.time()
                await asyncio.sleep(0.1)

        finally:
            with self._lock:
                self._subscribers.discard(subscriber)
                if not subscriber.closed and not self._subscribers:
                    # The last reader may leave with unread records. Keep
                    # their bounded suffix for the next connection.
                    self._offline.extend(subscriber.replay)
                    self._offline.extend(subscriber.pending)

    @property
    def is_installed(self) -> bool:
        """Check if log streaming is currently installed."""
        with self._lock:
            return self._installed

    @property
    def active_connections(self) -> int:
        """Get the number of active SSE connections."""
        with self._lock:
            return len(self._subscribers)

    @property
    def queue_size(self) -> int:
        """Count pending deliveries across active readers or the offline backlog."""
        with self._lock:
            return len(self._offline) + sum(
                len(subscriber.replay) + len(subscriber.pending)
                for subscriber in self._subscribers
            )


# Global singleton instance
log_stream_manager = LogStreamManager()
