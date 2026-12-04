"""External idempotency adapters — durable keys without inventing provider APIs.

Product tools that talk to third-party services can ask this module to bind an
``Idempotency-Key`` (or equivalent) to a payload hash before the network call.
This module never invents vendor endpoints; HTTP helpers only format headers.
"""
from __future__ import annotations

import time
import uuid
from dataclasses import dataclass
from typing import Any, Mapping, Protocol

from .control_plane import ControlPlane
from .db import connect
from .validation import canonical, digest


class ExternalIdempotencyError(RuntimeError):
    pass


class ExternalIdempotencyAdapter(Protocol):
    def lookup(self, key: str) -> "IdempotencyRecord | None": ...
    def begin(self, key: str, *, payload_hash: str, meta: Mapping[str, Any] | None = None) -> "IdempotencyRecord": ...
    def complete(self, key: str, *, result: Any, status: str = "COMPLETED") -> "IdempotencyRecord": ...


@dataclass(frozen=True)
class IdempotencyRecord:
    key: str
    payload_hash: str
    status: str
    result_json: str | None
    adapter_id: str
    created_at: float
    updated_at: float


def http_idempotency_headers(key: str, *, header_name: str = "Idempotency-Key") -> dict[str, str]:
    """Return headers a trusted HTTP client may attach. Does not perform I/O."""
    if not key or len(key) > 256:
        raise ExternalIdempotencyError("invalid idempotency key")
    if not header_name or any(ch in header_name for ch in "\r\n:"):
        raise ExternalIdempotencyError("invalid header name")
    return {header_name: key}


class SqlExternalIdempotencyStore:
    """Profile-local durable ledger for external attempt keys."""

    ADAPTER_ID = "sql_external_idempotency_v1"

    def __init__(self, conn=None):
        self.conn = conn or connect()
        self._owns = conn is None

    def close(self) -> None:
        if self._owns:
            self.conn.close()

    def lookup(self, key: str) -> IdempotencyRecord | None:
        row = self.conn.execute(
            "SELECT * FROM external_idempotency_keys WHERE idempotency_key=?",
            (key,),
        ).fetchone()
        if row is None:
            return None
        return IdempotencyRecord(
            key=str(row["idempotency_key"]),
            payload_hash=str(row["payload_hash"]),
            status=str(row["status"]),
            result_json=row["result_json"],
            adapter_id=str(row["adapter_id"]),
            created_at=float(row["created_at"]),
            updated_at=float(row["updated_at"]),
        )

    def begin(self, key: str, *, payload_hash: str, meta: Mapping[str, Any] | None = None) -> IdempotencyRecord:
        if not key or not payload_hash:
            raise ExternalIdempotencyError("key and payload_hash required")
        now = time.time()
        with ControlPlane(self.conn).tx():
            existing = self.lookup(key)
            if existing is not None:
                if existing.payload_hash != payload_hash:
                    raise ExternalIdempotencyError("EXTERNAL_IDEMPOTENCY_CONFLICT")
                return existing
            self.conn.execute(
                """INSERT INTO external_idempotency_keys(
                     idempotency_key,payload_hash,status,result_json,adapter_id,meta_json,created_at,updated_at)
                   VALUES(?,?,?,?,?,?,?,?)""",
                (
                    key,
                    payload_hash,
                    "IN_FLIGHT",
                    None,
                    self.ADAPTER_ID,
                    canonical(dict(meta or {})),
                    now,
                    now,
                ),
            )
        return self.lookup(key)  # type: ignore[return-value]

    def complete(self, key: str, *, result: Any, status: str = "COMPLETED") -> IdempotencyRecord:
        if status not in {"COMPLETED", "FAILED", "UNKNOWN"}:
            raise ExternalIdempotencyError("invalid completion status")
        now = time.time()
        with ControlPlane(self.conn).tx():
            row = self.lookup(key)
            if row is None:
                raise ExternalIdempotencyError("unknown idempotency key")
            if row.status == "COMPLETED" and status == "COMPLETED":
                # Same logical completion may be retried; payload already bound.
                if row.result_json == canonical(result):
                    return row
                raise ExternalIdempotencyError("EXTERNAL_IDEMPOTENCY_RESULT_CONFLICT")
            self.conn.execute(
                """UPDATE external_idempotency_keys
                   SET status=?, result_json=?, updated_at=? WHERE idempotency_key=?""",
                (status, canonical(result), now, key),
            )
        return self.lookup(key)  # type: ignore[return-value]


def mint_external_key(*, operation_id: str, tool_name: str, input_hash: str) -> str:
    """Deterministic external key derived from AR operation identity."""
    return "llm-ar-ext:" + digest([operation_id, tool_name, input_hash])


def begin_for_operation(operation_id: str, tool_name: str, input_hash: str, *,
                        conn=None, meta: Mapping[str, Any] | None = None) -> tuple[str, IdempotencyRecord]:
    store = SqlExternalIdempotencyStore(conn=conn)
    key = mint_external_key(operation_id=operation_id, tool_name=tool_name, input_hash=input_hash)
    record = store.begin(key, payload_hash=input_hash, meta={"operation_id": operation_id, **dict(meta or {})})
    if conn is None:
        store.close()
    return key, record
