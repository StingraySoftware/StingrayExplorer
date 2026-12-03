"""Shared admission allowances for spawned scientific workers and their inputs.

The allowance deliberately leaves memory for the Electron renderer, backend
state and other applications. It is not a whole-application RSS limit: the
existing process watchdog enforces each admitted worker's resident-memory cap.
"""

import sys
import threading
from typing import Any, Callable

import numpy as np
import psutil

MIB = 1024**2
FALLBACK_BUDGET_BYTES = 1024 * MIB
WAIT_SECONDS = 0.1
MAX_PAYLOAD_NODES = 500_000


def _memory_sample() -> tuple[int, int] | None:
    try:
        memory = psutil.virtual_memory()
        total, available = int(memory.total), int(memory.available)
        if total > 0 and 0 <= available <= total:
            return total, available
    except (OSError, ValueError, AttributeError, NotImplementedError):
        pass
    return None


def payload_allocations(payload: Any) -> dict[int, int]:
    """Estimate retained input allocations without copying scientific arrays.

    Shared ndarray owners are counted once, including views and repeated jobs
    referring to the same immutable observation. Container sizes include their
    Python storage; opaque scalar metadata uses its reported object size.
    """
    allocations: dict[int, int] = {}
    visited: set[int] = set()
    pending = [payload]
    while pending:
        value = pending.pop()
        identity = id(value)
        if identity in visited:
            continue
        visited.add(identity)
        if len(visited) > MAX_PAYLOAD_NODES:
            raise ValueError("The analysis input metadata exceeds the queue limit")
        if isinstance(value, np.ndarray):
            owner = value
            while isinstance(owner.base, np.ndarray):
                owner = owner.base
            allocations[id(owner)] = max(
                allocations.get(id(owner), 0), int(owner.nbytes), sys.getsizeof(owner)
            )
            if value.dtype.hasobject:
                pending.extend(value.flat)
            continue
        allocations[identity] = sys.getsizeof(value)
        if isinstance(value, dict):
            pending.extend(value.keys())
            pending.extend(value.values())
        elif isinstance(value, (list, tuple, set, frozenset)):
            pending.extend(value)
        elif hasattr(value, "__dict__"):
            pending.append(vars(value))
    return allocations


class JobMemoryBudget:
    """Reserve complete worker caps; never multiply a per-process RAM fraction."""

    def __init__(
        self,
        max_workers: int,
        *,
        budget_bytes: int | None = None,
        memory_probe: Callable[[], tuple[int, int] | None] = _memory_sample,
    ) -> None:
        self._probe = memory_probe
        sample = memory_probe()
        if budget_bytes is not None and (
            isinstance(budget_bytes, bool)
            or not isinstance(budget_bytes, int)
            or budget_bytes < 4
        ):
            raise ValueError(
                "The shared job memory budget must be a positive byte count"
            )
        if budget_bytes is None:
            budget_bytes = (
                max(4, min(sample[0] // 2, sample[1] // 2))
                if sample is not None
                else FALLBACK_BUDGET_BYTES
            )
        self.budget_bytes = budget_bytes
        self.payload_budget_bytes = max(1, budget_bytes // 4)
        self.worker_budget_bytes = budget_bytes - self.payload_budget_bytes
        self.default_worker_cap_bytes = max(
            1, self.worker_budget_bytes // min(max(1, max_workers), 2)
        )
        self.admission_headroom_bytes = (
            min(sample[0] // 8, sample[1] // 4) if sample is not None else 0
        )
        self.policy_source = (
            "measured-memory" if sample is not None else "conservative-fallback"
        )
        self._condition = threading.Condition()
        self._closed = False
        self._payloads: dict[str, dict[int, int]] = {}
        self._allocations: dict[int, tuple[int, int]] = {}
        self._payload_bytes = 0
        self._workers: dict[str, int] = {}
        self._waiting: dict[str, int] = {}
        self._peak_reserved_bytes = 0

    def worker_cap(self, requested: int | None) -> int:
        cap = self.default_worker_cap_bytes if requested is None else requested
        if (
            isinstance(cap, bool)
            or not isinstance(cap, int)
            or cap <= 0
            or cap > self.worker_budget_bytes
        ):
            raise ValueError(
                "The requested worker cap exceeds the shared job memory budget"
            )
        return cap

    def _remember_peak(self) -> None:
        self._peak_reserved_bytes = max(
            self._peak_reserved_bytes, self._payload_bytes + sum(self._workers.values())
        )

    def retain_payload(self, job_id: str, payload: Any) -> Callable[[], None]:
        allocations = payload_allocations(payload)
        with self._condition:
            if self._closed:
                raise RuntimeError("The background job manager is shutting down")
            additional = sum(
                size
                for identity, size in allocations.items()
                if identity not in self._allocations
            )
            if self._payload_bytes + additional > self.payload_budget_bytes:
                raise RuntimeError(
                    "The queued analysis inputs exceed the shared memory budget; "
                    "wait for another analysis to finish or use a smaller input"
                )
            self._payloads[job_id] = allocations
            for identity, size in allocations.items():
                previous = self._allocations.get(identity)
                if previous is None:
                    self._allocations[identity] = (size, 1)
                    self._payload_bytes += size
                else:
                    self._allocations[identity] = (previous[0], previous[1] + 1)
            self._remember_peak()

        def release() -> None:
            with self._condition:
                retained = self._payloads.pop(job_id, None)
                if retained is None:
                    return
                for identity in retained:
                    size, references = self._allocations[identity]
                    if references == 1:
                        self._payload_bytes -= size
                        del self._allocations[identity]
                    else:
                        self._allocations[identity] = (size, references - 1)
                self._condition.notify_all()

        return release

    def acquire_worker(
        self, job_id: str, cap: int, should_cancel: Callable[[], bool]
    ) -> Callable[[], None] | None:
        cap = self.worker_cap(cap)
        with self._condition:
            self._waiting[job_id] = cap
        try:
            while not should_cancel():
                with self._condition:
                    if self._closed:
                        return None
                    sample = self._probe()
                    host_allows = sample is None or (
                        sample[1] >= cap + self.admission_headroom_bytes
                    )
                    if (
                        next(iter(self._waiting), None) == job_id
                        and host_allows
                        and sum(self._workers.values()) + cap
                        <= self.worker_budget_bytes
                    ):
                        self._workers[job_id] = cap
                        self._waiting.pop(job_id, None)
                        self._remember_peak()
                        break
                    self._condition.wait(WAIT_SECONDS)
            else:
                return None
        finally:
            with self._condition:
                self._waiting.pop(job_id, None)
                self._condition.notify_all()

        def release() -> None:
            with self._condition:
                self._workers.pop(job_id, None)
                self._condition.notify_all()

        return release

    def wake(self) -> None:
        with self._condition:
            self._condition.notify_all()

    def close(self) -> None:
        with self._condition:
            self._closed = True
            self._condition.notify_all()

    def snapshot(self) -> dict[str, int | str]:
        sample = self._probe()
        with self._condition:
            worker_bytes = sum(self._workers.values())
            return {
                "scope": "analysis-workers-and-retained-inputs",
                "policy_source": self.policy_source,
                "budget_bytes": self.budget_bytes,
                "worker_budget_bytes": self.worker_budget_bytes,
                "payload_budget_bytes": self.payload_budget_bytes,
                "default_worker_cap_bytes": self.default_worker_cap_bytes,
                "admission_headroom_bytes": self.admission_headroom_bytes,
                "available_memory_bytes": sample[1] if sample is not None else 0,
                "reserved_bytes": worker_bytes + self._payload_bytes,
                "worker_reserved_bytes": worker_bytes,
                "retained_payload_bytes": self._payload_bytes,
                "peak_reserved_bytes": self._peak_reserved_bytes,
                "running_jobs": len(self._workers),
                "waiting_jobs": len(self._waiting),
                "retained_payload_jobs": len(self._payloads),
            }
