from __future__ import annotations

import hashlib
import json
import os
import time
import uuid
from typing import Any, Callable

from .contracts import AttemptState
from .db import connect
from .physical_capacity import PhysicalDispatchToken, probe_and_reserve, model_location


class AttemptCommitError(RuntimeError):
    """Raised when an uncommitted or invalid model attempt tries to drive work."""


def _hash(value: Any) -> str:
    raw = json.dumps(
        value,
        ensure_ascii=False,
        sort_keys=True,
        default=str,
        separators=(",", ":"),
    ).encode()
    return hashlib.sha256(raw).hexdigest()


def _estimate_dispatch_bytes(api_kwargs: dict[str, Any]) -> int:
    """Return a conservative soft-dispatch reservation.

    This is intentionally a *soft* physical-memory gate.  Backends with a real
    VRAM reservation API should replace this probe through their adapter.  The
    default protects unified-memory/local deployments without pretending that a
    point-in-time probe is a hard GPU lock.
    """
    base = int(os.environ.get("LLM_AR_DISPATCH_RESERVE_BYTES", str(256 * 1024 * 1024)))
    chars = len(json.dumps(api_kwargs, ensure_ascii=False, default=str))
    # Prompt material itself plus a conservative activation multiplier.
    dynamic = min(max(chars * 16, 16 * 1024 * 1024), 2 * 1024 * 1024 * 1024)
    return base + dynamic


def _insert_attempt(agent: Any, attempt_id: str, state: AttemptState, *,
                    reservation_id: str | None = None, phase: str = "ADMISSION",
                    abort_reason: str | None = None) -> None:
    session_id = str(getattr(agent, "session_id", "") or "")
    request_id = str(getattr(agent, "_llm_ar_request_id", "") or "") or None
    model_id = str(getattr(agent, "model", "") or "")
    conn = connect()
    try:
        conn.execute(
            """INSERT INTO model_attempts(
                 attempt_id,request_id,session_id,state,model_id,reservation_id,
                 resource_phase,abort_reason
               ) VALUES(?,?,?,?,?,?,?,?)
               ON CONFLICT(attempt_id) DO UPDATE SET
                 state=excluded.state,
                 reservation_id=COALESCE(excluded.reservation_id,model_attempts.reservation_id),
                 resource_phase=excluded.resource_phase,
                 abort_reason=excluded.abort_reason""",
            (attempt_id, request_id, session_id, state.value, model_id,
             reservation_id, phase, abort_reason),
        )
        conn.commit()
    finally:
        conn.close()


def begin_attempt(agent: Any, api_kwargs: dict[str, Any]) -> tuple[str, PhysicalDispatchToken]:
    """Perform ADMISSION and issue a short-lived physical dispatch token."""
    agent._llm_ar_committed_attempt_id = None
    agent._llm_ar_last_validation_report = None
    attempt_id = str(uuid.uuid4())
    _insert_attempt(agent, attempt_id, AttemptState.QUEUED, phase="QUEUED")
    try:
        base_url = getattr(agent, 'base_url', None)
        location = model_location(base_url)
        required = (_estimate_dispatch_bytes(api_kwargs) if location == 'LOCAL_LOOPBACK' else
                    16 * 1024 * 1024 + len(json.dumps(api_kwargs, default=str).encode()) * 4)
        token = probe_and_reserve(
            required,
            target_location=location,
            base_url=base_url,
            ttl_seconds=float(os.environ.get("LLM_AR_DISPATCH_TTL_SECONDS", "5")),
            headroom_ratio=float(os.environ.get("LLM_AR_MEMORY_HEADROOM_RATIO", "0.20")),
        )
    except Exception as exc:
        _insert_attempt(
            agent,
            attempt_id,
            AttemptState.ABORTED_RESOURCE,
            phase="ADMISSION",
            abort_reason=f"physical dispatch denied: {exc}",
        )
        raise

    _insert_attempt(
        agent,
        attempt_id,
        AttemptState.ADMITTED,
        reservation_id=token.token_id,
        phase="ADMISSION",
    )
    conn = connect()
    try:
        conn.execute('INSERT INTO capacity_evidence(attempt_id,evidence_json) VALUES(?,?)',
                     (attempt_id, json.dumps(token.evidence(), sort_keys=True)))
    finally:
        conn.close()
    agent._llm_ar_attempt_id = attempt_id
    agent._llm_ar_dispatch_token = token
    return attempt_id, token


def mark_phase(agent: Any, phase: AttemptState | str) -> None:
    attempt_id = getattr(agent, "_llm_ar_attempt_id", None)
    if not attempt_id:
        raise AttemptCommitError("model phase update without an admitted attempt")
    state = phase if isinstance(phase, AttemptState) else AttemptState(str(phase))
    _insert_attempt(agent, attempt_id, state, phase=state.value)


def abort_attempt(agent: Any, reason: str, *, resource_failure: bool = False) -> None:
    attempt_id = getattr(agent, "_llm_ar_attempt_id", None)
    if not attempt_id:
        return
    state = AttemptState.ABORTED_RESOURCE if resource_failure else AttemptState.ABORTED_PROTOCOL
    _insert_attempt(agent, attempt_id, state, phase="ABORT", abort_reason=reason[:2000])
    agent._llm_ar_committed_attempt_id = None


def guarded_model_call(agent: Any, call: Callable[[], Any], api_kwargs: dict[str, Any], *,
                       streaming: bool = False) -> Any:
    """Run one model invocation through ADMISSION→PREFILL→DECODE.

    COMMIT is deliberately not performed here: the caller must first validate
    finish reason, schema, policy, and tool plan, then call ``stage_and_commit``.
    Thus a transport failure or partial stream can never authorize a tool run.
    """
    _, token = begin_attempt(agent, api_kwargs)
    if not token.valid():
        abort_attempt(agent, "dispatch token expired before model start", resource_failure=True)
        raise MemoryError("physical dispatch token expired before model start")
    try:
        mark_phase(agent, AttemptState.PREFILL)
        result = call()
        mark_phase(agent, AttemptState.DECODE)
        return result
    except (MemoryError, OSError) as exc:
        abort_attempt(agent, f"resource/transport failure: {exc}", resource_failure=True)
        raise
    except Exception as exc:
        # Provider OOM errors are not always typed as MemoryError.
        text = str(exc).lower()
        resource = any(k in text for k in ("out of memory", "oom", "cuda", "metal allocation", "memory pressure"))
        abort_attempt(agent, f"model call failed: {exc}", resource_failure=resource)
        raise


def stage_and_commit(agent: Any, assistant_message: Any, finish_reason: Any, *,
                     schema_valid: bool | None = None, policy_valid: bool | None = None,
                     deferred_schemas=None) -> str:
    """Validate actual input, then commit evidence and the attempt atomically.

    Legacy boolean arguments may veto; True can never manufacture a pass.
    A terminal attempt is immutable. Replaying the exact committed response is
    allowed, while a different response under the same attempt ID is rejected.
    """
    from .validation import validate_attempt, canonical
    attempt_id = str(getattr(agent, "_llm_ar_attempt_id", "") or uuid.uuid4())
    agent._llm_ar_attempt_id = attempt_id
    agent._llm_ar_committed_attempt_id = None
    report = validate_attempt(agent, assistant_message, finish_reason, deferred_schemas=deferred_schemas)
    if schema_valid is False:
        report["schema_valid"] = False
        report["schema_errors"].append("CALLER_SCHEMA_VETO")
    if policy_valid is False:
        report["policy_valid"] = False
        report["policy_errors"].append("CALLER_POLICY_VETO")
    agent._llm_ar_last_validation_report = report
    valid = report["schema_valid"] and report["policy_valid"]
    state = "COMMITTED" if valid else ("ABORTED_POLICY" if not report["policy_valid"] else "ABORTED_PROTOCOL")
    conn = connect()
    try:
        conn.execute("BEGIN IMMEDIATE")
        previous = conn.execute("SELECT state,response_hash FROM model_attempts WHERE attempt_id=?",
                                (attempt_id,)).fetchone()
        if previous and (previous["state"] == "COMMITTED" or previous["state"].startswith("ABORTED")):
            if previous["state"] != "COMMITTED" or previous["response_hash"] != report["response_hash"] or not valid:
                raise AttemptCommitError("terminal attempt cannot be rewritten")
            conn.commit()
            agent._llm_ar_committed_attempt_id = attempt_id
            return attempt_id
        conn.execute(
            """INSERT INTO model_attempts(attempt_id,request_id,session_id,state,model_id,
                 response_hash,finish_reason,schema_valid,policy_valid,resource_phase,abort_reason,committed_at)
               VALUES(?,?,?,?,?,?,?,?,?,?,?,?)
               ON CONFLICT(attempt_id) DO UPDATE SET state=excluded.state,
                 response_hash=excluded.response_hash,finish_reason=excluded.finish_reason,
                 schema_valid=excluded.schema_valid,policy_valid=excluded.policy_valid,
                 resource_phase=excluded.resource_phase,abort_reason=excluded.abort_reason,
                 committed_at=excluded.committed_at""",
            (attempt_id, getattr(agent, "_llm_ar_request_id", None),
             str(getattr(agent, "session_id", "") or ""), state, str(getattr(agent, "model", "") or ""),
             report["response_hash"], str(finish_reason or ""), int(report["schema_valid"]),
             int(report["policy_valid"]), "COMMIT", None if valid else canonical(report["schema_errors"] + report["policy_errors"]),
             time.time() if valid else None))
        conn.execute("INSERT INTO attempt_validations(attempt_id,report_json) VALUES(?,?)",
                     (attempt_id, canonical(report)))
        if valid:
            from .policy_grant import issue_grants_for_report
            from .task_kernel import principal_for_session
            issue_grants_for_report(
                conn,
                principal=principal_for_session(str(getattr(agent, "session_id", "") or "")),
                scope=str(report.get("operation_scope") or attempt_id),
                attempt_id=attempt_id,
                report=report,
            )
        conn.commit()
    except Exception:
        conn.rollback()
        raise
    finally:
        conn.close()
    if not valid:
        raise AttemptCommitError("attempt validation rejected: " + "; ".join(report["schema_errors"] + report["policy_errors"]))
    agent._llm_ar_committed_attempt_id = attempt_id
    return attempt_id


def assert_agent_attempt_committed(agent: Any) -> str:
    attempt_id = getattr(agent, "_llm_ar_committed_attempt_id", None)
    if not attempt_id:
        raise AttemptCommitError("tool dispatch blocked: no committed model attempt")
    conn = connect()
    try:
        row = conn.execute("SELECT state FROM model_attempts WHERE attempt_id=?", (attempt_id,)).fetchone()
    finally:
        conn.close()
    if not row or row["state"] != "COMMITTED":
        raise AttemptCommitError("tool dispatch blocked: model attempt not committed")
    return attempt_id
