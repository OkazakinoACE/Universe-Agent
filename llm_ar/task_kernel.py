"""Phase 3 Task/Step identity: semantic exactly-once across new tool_call_ids.

Phase 1 bound operations to ``tool_call_id``. Models that regenerate a call ID
for the same logical tool+input therefore opened a second operation. This
module adds a stable semantic step key and aliases so identical payloads in the
same scope replay, while a reused call ID with a different payload still
conflicts.
"""
from __future__ import annotations

import time
import uuid
from typing import Any

from .validation import digest


def principal_for_session(session_id: str) -> str:
    return f"session:{session_id or 'anonymous'}"


def semantic_step_key(*, session_id: str, scope: str, tool_name: str, input_hash: str) -> str:
    return "llm-ar-step:" + digest([session_id, scope, tool_name, input_hash])


def resolve_step_operation(
    conn,
    *,
    session_id: str,
    scope: str,
    tool_name: str,
    tool_call_id: str,
    input_hash: str,
) -> tuple[str | None, str]:
    """Return (existing_operation_id_or_None, semantic_key).

    Raises ``ValueError`` with ``IDEMPOTENCY_CONFLICT`` when the same call ID was
    previously bound to a different input hash in this scope.
    """
    semantic_key = semantic_step_key(
        session_id=session_id, scope=scope, tool_name=tool_name, input_hash=input_hash
    )
    alias = conn.execute(
        """SELECT operation_id,input_hash FROM operation_call_aliases
           WHERE session_id=? AND scope=? AND tool_call_id=?""",
        (session_id, scope, tool_call_id),
    ).fetchone()
    if alias is not None:
        if str(alias["input_hash"]) != input_hash:
            raise ValueError("IDEMPOTENCY_CONFLICT")
        return str(alias["operation_id"]), semantic_key

    step = conn.execute(
        """SELECT operation_id,input_hash FROM task_steps WHERE semantic_key=?""",
        (semantic_key,),
    ).fetchone()
    if step is not None:
        if str(step["input_hash"]) != input_hash:
            raise ValueError("IDEMPOTENCY_CONFLICT")
        return str(step["operation_id"]), semantic_key
    return None, semantic_key


def bind_step_and_alias(
    conn,
    *,
    session_id: str,
    scope: str,
    tool_name: str,
    tool_call_id: str,
    input_hash: str,
    operation_id: str,
    semantic_key: str,
    request_id: str | None = None,
) -> str:
    """Persist step + call-id alias for an operation. Returns step_id."""
    now = time.time()
    existing = conn.execute(
        "SELECT step_id FROM task_steps WHERE semantic_key=?", (semantic_key,)
    ).fetchone()
    if existing is not None:
        step_id = str(existing["step_id"])
        conn.execute(
            "UPDATE task_steps SET operation_id=?, updated_at=? WHERE step_id=?",
            (operation_id, now, step_id),
        )
    else:
        step_id = str(uuid.uuid5(uuid.NAMESPACE_URL, semantic_key))
        conn.execute(
            """INSERT INTO task_steps(
                 step_id,session_id,scope,tool_name,semantic_key,input_hash,
                 operation_id,request_id,created_at,updated_at)
               VALUES(?,?,?,?,?,?,?,?,?,?)""",
            (
                step_id,
                session_id,
                scope,
                tool_name,
                semantic_key,
                input_hash,
                operation_id,
                request_id,
                now,
                now,
            ),
        )
    conn.execute(
        """INSERT INTO operation_call_aliases(
             session_id,scope,tool_call_id,operation_id,input_hash,created_at)
           VALUES(?,?,?,?,?,?)
           ON CONFLICT(session_id,scope,tool_call_id) DO UPDATE SET
             operation_id=excluded.operation_id,
             input_hash=excluded.input_hash""",
        (session_id, scope, tool_call_id, operation_id, input_hash, now),
    )
    return step_id


def link_child_operation(conn, *, parent_operation_id: str, child_operation_id: str) -> int:
    row = conn.execute(
        """SELECT COALESCE(MAX(nest_index),-1)+1 AS next_index
           FROM operation_children WHERE parent_operation_id=?""",
        (parent_operation_id,),
    ).fetchone()
    nest_index = int(row["next_index"])
    conn.execute(
        """INSERT OR IGNORE INTO operation_children(
             child_operation_id,parent_operation_id,nest_index)
           VALUES(?,?,?)""",
        (child_operation_id, parent_operation_id, nest_index),
    )
    return nest_index
