"""Phase 3 PolicyGrant: principal + approved input hash evidence.

Session policy still decides which tools are available. A grant records that a
specific principal was approved to run a specific tool with a specific input
hash inside a scope. Dispatch refuses work without a matching active grant.
"""
from __future__ import annotations

import time
import uuid
from dataclasses import dataclass
from typing import Any, Mapping

from .validation import canonical


class PolicyGrantError(RuntimeError):
    pass


@dataclass(frozen=True)
class PolicyGrant:
    grant_id: str
    principal: str
    tool_name: str
    approved_input_hash: str
    scope: str
    attempt_id: str


def issue_grants_for_report(
    conn,
    *,
    principal: str,
    scope: str,
    attempt_id: str,
    report: Mapping[str, Any],
    ttl_seconds: float | None = None,
) -> list[str]:
    """Create ACTIVE grants for each validated call in a committed attempt."""
    if not report.get("schema_valid") or not report.get("policy_valid"):
        raise PolicyGrantError("cannot issue grants for an invalid attempt")
    now = time.time()
    expires = (now + float(ttl_seconds)) if ttl_seconds else None
    issued: list[str] = []
    for call in report.get("calls") or []:
        tool_name = str(call["tool_name"])
        input_hash = str(call["input_hash"])
        grant_id = str(
            uuid.uuid5(
                uuid.NAMESPACE_URL,
                f"llm-ar-grant:{principal}:{scope}:{tool_name}:{input_hash}:{attempt_id}",
            )
        )
        evidence = canonical(
            {
                "attempt_id": attempt_id,
                "validator": report.get("validator"),
                "tool_call_id": call.get("tool_call_id"),
                "principal": principal,
                "scope": scope,
            }
        )
        # Replace any prior active grant for the same principal/tool/hash/scope.
        conn.execute(
            """UPDATE policy_grants SET status='REVOKED'
               WHERE principal=? AND tool_name=? AND approved_input_hash=? AND scope=?
                 AND status='ACTIVE'""",
            (principal, tool_name, input_hash, scope),
        )
        conn.execute(
            """INSERT INTO policy_grants(
                 grant_id,principal,tool_name,approved_input_hash,scope,attempt_id,
                 evidence_json,status,created_at,expires_at)
               VALUES(?,?,?,?,?,?,?,'ACTIVE',?,?)
               ON CONFLICT(grant_id) DO UPDATE SET
                 status='ACTIVE',
                 attempt_id=excluded.attempt_id,
                 evidence_json=excluded.evidence_json,
                 created_at=excluded.created_at,
                 expires_at=excluded.expires_at""",
            (
                grant_id,
                principal,
                tool_name,
                input_hash,
                scope,
                attempt_id,
                evidence,
                now,
                expires,
            ),
        )
        issued.append(grant_id)
    return issued


def require_grant(
    conn,
    *,
    principal: str,
    tool_name: str,
    input_hash: str,
    scope: str,
    now: float | None = None,
) -> PolicyGrant:
    """Fail closed unless an active, unexpired grant matches."""
    now = time.time() if now is None else float(now)
    row = conn.execute(
        """SELECT * FROM policy_grants
           WHERE principal=? AND tool_name=? AND approved_input_hash=? AND scope=?
             AND status='ACTIVE'
           ORDER BY created_at DESC LIMIT 1""",
        (principal, tool_name, input_hash, scope),
    ).fetchone()
    if row is None:
        raise PolicyGrantError("POLICY_GRANT_REQUIRED")
    expires = row["expires_at"]
    if expires is not None and float(expires) <= now:
        conn.execute(
            "UPDATE policy_grants SET status='REVOKED' WHERE grant_id=?",
            (row["grant_id"],),
        )
        raise PolicyGrantError("POLICY_GRANT_EXPIRED")
    return PolicyGrant(
        grant_id=str(row["grant_id"]),
        principal=str(row["principal"]),
        tool_name=str(row["tool_name"]),
        approved_input_hash=str(row["approved_input_hash"]),
        scope=str(row["scope"]),
        attempt_id=str(row["attempt_id"]),
    )
