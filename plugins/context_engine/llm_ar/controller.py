"""Single-flight background event controller for Hermes LLM A.R..

The worker operates on immutable snapshots. Results are committed only when
that snapshot is still an unchanged prefix of the live transcript. New turns
are coalesced instead of spawning an unbounded queue. The worker thread is a
daemon so a slow local B server can never prevent Hermes from exiting.
"""
from __future__ import annotations

import json
import os
import threading
import time
import uuid
from dataclasses import asdict, dataclass
from pathlib import Path
from typing import Any, Callable, Dict, Optional


@dataclass(frozen=True)
class EventSnapshot:
    job_id: str
    session_id: str
    generation: int
    candidate_hash: str
    candidate_exchange_count: int
    raw_exchange_count: int
    source_token_estimate: int
    created_at: float
    payload: Any

    @classmethod
    def create(
        cls,
        *,
        session_id: str,
        generation: int,
        candidate_hash: str,
        candidate_exchange_count: int,
        raw_exchange_count: int,
        source_token_estimate: int,
        payload: Any,
    ) -> "EventSnapshot":
        return cls(
            job_id=f"ar_{uuid.uuid4().hex[:16]}",
            session_id=session_id,
            generation=generation,
            candidate_hash=candidate_hash,
            candidate_exchange_count=candidate_exchange_count,
            raw_exchange_count=raw_exchange_count,
            source_token_estimate=source_token_estimate,
            created_at=time.time(),
            payload=payload,
        )


@dataclass
class EventJobResult:
    snapshot: EventSnapshot
    status: str
    value: Optional[Dict[str, Any]] = None
    error: str = ""
    completed_at: float = 0.0


class BackgroundEventController:
    """One active daemon B job per engine; later turns are coalesced."""

    def __init__(self, *, journal_path: Optional[Path] = None) -> None:
        self._lock = threading.RLock()
        self._thread: Optional[threading.Thread] = None
        self._snapshot: Optional[EventSnapshot] = None
        self._result: Optional[EventJobResult] = None
        self._generation = 0
        self._journal_path = journal_path
        self._last_started_at = 0.0
        self._last_completed_at = 0.0

    @property
    def generation(self) -> int:
        with self._lock:
            return self._generation

    def bind_journal(self, path: Optional[Path]) -> None:
        with self._lock:
            self._journal_path = path
            self._write_journal_locked()

    def _running_locked(self) -> bool:
        return self._thread is not None and self._thread.is_alive()

    def invalidate(self) -> None:
        with self._lock:
            self._generation += 1
            self._result = None
            self._snapshot = None
            # A running daemon cannot be safely killed. Its generation no
            # longer matches, so completion is discarded without blocking exit.
            self._write_journal_locked()

    def schedule(
        self,
        snapshot: EventSnapshot,
        worker: Callable[[EventSnapshot], Dict[str, Any]],
    ) -> bool:
        with self._lock:
            if self._running_locked():
                return False
            if (
                self._result is not None
                and self._result.snapshot.candidate_hash == snapshot.candidate_hash
                and self._result.snapshot.generation == snapshot.generation
            ):
                return False
            self._snapshot = snapshot
            self._result = None
            self._last_started_at = time.time()
            thread = threading.Thread(
                target=self._thread_run,
                args=(snapshot, worker),
                name=f"llm_ar-event-{snapshot.job_id[-6:]}",
                daemon=True,
            )
            self._thread = thread
            self._write_journal_locked()
            thread.start()
            return True

    def _thread_run(
        self,
        snapshot: EventSnapshot,
        worker: Callable[[EventSnapshot], Dict[str, Any]],
    ) -> None:
        try:
            value = worker(snapshot)
            result = EventJobResult(
                snapshot=snapshot,
                status="ready",
                value=value,
                completed_at=time.time(),
            )
        except Exception as exc:
            result = EventJobResult(
                snapshot=snapshot,
                status="failed",
                error=f"{type(exc).__name__}: {exc}",
                completed_at=time.time(),
            )
        with self._lock:
            self._last_completed_at = result.completed_at
            if result.snapshot.generation == self._generation:
                self._result = result
            self._write_journal_locked()

    def poll(self) -> Optional[EventJobResult]:
        with self._lock:
            return self._result

    def wait(self, timeout: float) -> Optional[EventJobResult]:
        thread: Optional[threading.Thread]
        with self._lock:
            if self._result is not None:
                return self._result
            thread = self._thread
        if thread is not None and thread.is_alive():
            thread.join(timeout=max(0.0, timeout))
        return self.poll()

    def consume(self) -> Optional[EventJobResult]:
        with self._lock:
            result = self._result
            self._result = None
            if not self._running_locked():
                self._thread = None
            self._write_journal_locked()
            return result

    def status(self) -> Dict[str, Any]:
        with self._lock:
            running = self._running_locked()
            result = self._result
            snapshot = self._snapshot
            return {
                "generation": self._generation,
                "running": running,
                "job_id": snapshot.job_id if snapshot else None,
                "candidate_exchange_count": snapshot.candidate_exchange_count if snapshot else 0,
                "source_token_estimate": snapshot.source_token_estimate if snapshot else 0,
                "result_status": result.status if result else None,
                "result_error": result.error if result else "",
                "last_started_at": self._last_started_at,
                "last_completed_at": self._last_completed_at,
            }

    def _write_journal_locked(self) -> None:
        path = self._journal_path
        if path is None:
            return
        try:
            path.parent.mkdir(parents=True, exist_ok=True)
            payload = {
                "schema": "llm_ar.background-controller.v0.2.8",
                "generation": self._generation,
                "running": self._running_locked(),
                "job": {
                    key: value
                    for key, value in asdict(self._snapshot).items()
                    if key != "payload"
                } if self._snapshot else None,
                "result": {
                    "status": self._result.status,
                    "error": self._result.error,
                    "completed_at": self._result.completed_at,
                } if self._result else None,
                "updated_at": time.time(),
            }
            temp = path.with_name(path.name + f".tmp-{os.getpid()}-{threading.get_ident()}")
            temp.write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")
            os.chmod(temp, 0o600)
            os.replace(temp, path)
        except Exception:
            # Diagnostics must never affect context safety.
            return

    def shutdown(self) -> None:
        self.invalidate()
