from __future__ import annotations

import hashlib
import json
import time
import uuid
from typing import Any, Mapping

from .contracts import TRUST_SCORE, TrustLevel
from .db import connect
from .storage_pressure import (
    PressureLevel, StoragePressureDeferred, guard_background_work,
)


class MemoryPolicyError(RuntimeError):
    pass


def scope_hash(scope: Mapping[str, Any] | None) -> str:
    return hashlib.sha256(
        json.dumps(scope or {}, sort_keys=True, separators=(",", ":")).encode()
    ).hexdigest()


def derived_trust(source_trust: str, transformation_trust: float) -> float:
    return min(
        TRUST_SCORE.get(source_trust, 0.2),
        max(0.0, min(1.0, float(transformation_trust))),
    )


class BitemporalMemoryStore:
    def __init__(self, conn=None, db_path=None):
        self.conn = conn or connect(db_path)

    def _outbox(self, topic: str, aggregate_id: str, payload: Mapping[str, Any]) -> str:
        event_id = str(uuid.uuid4())
        self.conn.execute(
            """
            INSERT INTO outbox_events(event_id,topic,aggregate_id,payload,schema_version)
            VALUES(?,?,?,?,?)
            """,
            (
                event_id,
                topic,
                aggregate_id,
                json.dumps(dict(payload), ensure_ascii=False, sort_keys=True),
                "llm-ar/0.2.8",
            ),
        )
        return event_id

    def _state_db_path(self):
        row = self.conn.execute("PRAGMA database_list").fetchone()
        if row is None:
            return None
        try:
            value = row["file"]
        except (TypeError, IndexError):
            value = row[2]
        return value or None

    def _config_path(self):
        db_path = self._state_db_path()
        if not db_path:
            return None
        from pathlib import Path
        return Path(db_path).expanduser().parent / "config.yaml"

    @staticmethod
    def _promotion_payload(**kwargs):
        return {
            "tenant_id": kwargs.get("tenant_id", "default"),
            "user_id": kwargs.get("user_id"),
            "subject": kwargs["subject"],
            "predicate": kwargs["predicate"],
            "value": kwargs.get("value"),
            "scope": kwargs.get("scope"),
            "valid_from": kwargs.get("valid_from"),
            "valid_to": kwargs.get("valid_to"),
            "trust_level": kwargs.get("trust_level", "USER_ASSERTED"),
            "source_ref": kwargs.get("source_ref"),
            "derived_from_untrusted": bool(kwargs.get("derived_from_untrusted", False)),
            "transformation_trust": kwargs.get("transformation_trust"),
            "lineage_chain": kwargs.get("lineage_chain"),
            "elevation_reason": kwargs.get("elevation_reason"),
        }

    def _enqueue_deferred_promotion(self, payload: Mapping[str, Any]) -> str:
        canonical = json.dumps(dict(payload), ensure_ascii=False, sort_keys=True, separators=(",", ":"))
        key = hashlib.sha256(canonical.encode("utf-8")).hexdigest()
        queue_id = str(uuid.uuid5(uuid.NAMESPACE_URL, f"llm-ar-memory-promotion:{key}"))
        self.conn.execute("BEGIN IMMEDIATE")
        try:
            self.conn.execute(
                """
                INSERT INTO memory_promotion_queue(queue_id,idempotency_key,payload_json,state)
                VALUES(?,?,?,'PENDING')
                ON CONFLICT(idempotency_key) DO UPDATE SET
                  payload_json=excluded.payload_json,
                  state=CASE WHEN memory_promotion_queue.state='COMPLETED' THEN 'COMPLETED' ELSE 'PENDING' END,
                  updated_at=unixepoch('subsec')
                """,
                (queue_id, key, canonical),
            )
            self.conn.commit()
            return queue_id
        except Exception:
            self.conn.rollback()
            raise

    def promote(
        self,
        *,
        tenant_id="default",
        user_id=None,
        subject: str,
        predicate: str,
        value: Any,
        scope=None,
        valid_from: float | None = None,
        valid_to: float | None = None,
        trust_level="USER_ASSERTED",
        source_ref=None,
        derived_from_untrusted=False,
        transformation_trust=None,
        lineage_chain=None,
        elevation_reason=None,
        background: bool = False,
    ) -> str:
        payload = self._promotion_payload(
            tenant_id=tenant_id, user_id=user_id, subject=subject,
            predicate=predicate, value=value, scope=scope,
            valid_from=valid_from, valid_to=valid_to,
            trust_level=trust_level, source_ref=source_ref,
            derived_from_untrusted=derived_from_untrusted,
            transformation_trust=transformation_trust,
            lineage_chain=lineage_chain, elevation_reason=elevation_reason,
        )
        if background:
            try:
                guard_background_work(
                    "memory_promotion",
                    config_path=self._config_path(),
                    state_db_path=self._state_db_path(),
                )
            except StoragePressureDeferred:
                return "deferred:" + self._enqueue_deferred_promotion(payload)
        return self._promote_now(**payload)

    def _promote_now(
        self,
        *,
        tenant_id="default",
        user_id=None,
        subject: str,
        predicate: str,
        value: Any,
        scope=None,
        valid_from: float | None = None,
        valid_to: float | None = None,
        trust_level="USER_ASSERTED",
        source_ref=None,
        derived_from_untrusted=False,
        transformation_trust=None,
        lineage_chain=None,
        elevation_reason=None,
    ) -> str:
        if predicate in {"POLICY", "IDENTITY"} and elevation_reason is not None:
            raise MemoryPolicyError("POLICY/IDENTITY cannot be trust-elevated")
        now = time.time()
        valid_from = now if valid_from is None else valid_from
        sh = scope_hash(scope)
        score = TRUST_SCORE.get(trust_level, 0.2)
        if derived_from_untrusted:
            score = derived_trust(
                trust_level,
                transformation_trust if transformation_trust is not None else 0.8,
            )
            if elevation_reason is None:
                trust_level = (
                    TrustLevel.UNTRUSTED.value if score <= 0.2 else TrustLevel.LOW.value
                )
        cid = str(uuid.uuid4())
        from .control_plane import ControlPlane
        with ControlPlane(self.conn).tx():
            old = self.conn.execute(
                """
                SELECT current_claim_id,version FROM memory_current
                WHERE tenant_id=? AND subject=? AND predicate=? AND scope_hash=?
                """,
                (tenant_id, subject, predicate, sh),
            ).fetchone()
            version = (int(old["version"]) + 1) if old else 1
            self.conn.execute(
                """
                INSERT INTO memory_claims(
                  claim_id,tenant_id,user_id,subject,predicate,value_json,scope_hash,
                  valid_from,valid_to,status,trust_level,trust_score,
                  derived_from_untrusted,transformation_trust,elevation_reason,
                  lineage_chain,source_ref,version
                ) VALUES(?,?,?,?,?,?,?,?,?,'ACTIVE',?,?,?,?,?,?,?,?)
                """,
                (
                    cid, tenant_id, user_id, subject, predicate,
                    json.dumps(value, ensure_ascii=False, sort_keys=True), sh,
                    valid_from, valid_to, trust_level, score,
                    1 if derived_from_untrusted else 0, transformation_trust,
                    json.dumps(elevation_reason, ensure_ascii=False) if elevation_reason else None,
                    json.dumps(lineage_chain or [], ensure_ascii=False), source_ref, version,
                ),
            )
            old_claim_id = None
            if old:
                old_claim_id = str(old["current_claim_id"])
                updated = self.conn.execute(
                    """UPDATE memory_claims
                       SET status='SUPERSEDED',superseded_by=?,system_to=?
                       WHERE claim_id=? AND status='ACTIVE' AND system_to IS NULL""",
                    (cid, now, old_claim_id),
                )
                if updated.rowcount != 1:
                    raise MemoryPolicyError("old current claim changed during promotion")
                cas = self.conn.execute(
                    """UPDATE memory_current
                       SET current_claim_id=?,version=?,updated_at=?
                       WHERE tenant_id=? AND subject=? AND predicate=? AND scope_hash=?
                         AND version=? AND current_claim_id=?""",
                    (cid, version, now, tenant_id, subject, predicate, sh,
                     int(old["version"]), old_claim_id),
                )
                if cas.rowcount != 1:
                    raise MemoryPolicyError("memory_current CAS conflict")
                self._outbox(
                    "memory.claim.superseded", old_claim_id,
                    {"old_claim_id": old_claim_id, "superseded_claim_id": old_claim_id,
                     "new_claim_id": cid, "claim_id": old_claim_id,
                     "tenant_id": tenant_id, "scope_hash": sh},
                )
            else:
                self.conn.execute(
                    """INSERT INTO memory_current(
                         tenant_id,subject,predicate,scope_hash,current_claim_id,version
                       ) VALUES(?,?,?,?,?,?)""",
                    (tenant_id, subject, predicate, sh, cid, version),
                )
            self._outbox(
                "memory.claim.promoted", cid,
                {"claim_id": cid, "new_claim_id": cid, "old_claim_id": old_claim_id,
                 "version": version, "tenant_id": tenant_id, "scope_hash": sh},
            )
            return cid

    def drain_deferred_promotions(self, *, limit: int = 50) -> dict[str, Any]:
        try:
            current = guard_background_work(
                "memory_promotion",
                config_path=self._config_path(),
                state_db_path=self._state_db_path(),
            )
        except StoragePressureDeferred as exc:
            pending = self.conn.execute(
                "SELECT COUNT(*) FROM memory_promotion_queue WHERE state IN ('PENDING','FAILED')"
            ).fetchone()[0]
            return {"schema": "llm-ar.memory-promotion.v0.2.8", "status": "DEFERRED_PRESSURE",
                    "level": exc.snapshot.level_name, "pending": int(pending)}
        rows = self.conn.execute(
            """SELECT queue_id,payload_json FROM memory_promotion_queue
               WHERE state IN ('PENDING','FAILED') ORDER BY created_at LIMIT ?""",
            (max(1, int(limit)),),
        ).fetchall()
        completed = failed = 0
        for row in rows:
            qid = str(row["queue_id"])
            self.conn.execute(
                "UPDATE memory_promotion_queue SET state='PROCESSING',attempts=attempts+1,updated_at=? WHERE queue_id=?",
                (time.time(), qid),
            )
            self.conn.commit()
            try:
                payload = json.loads(row["payload_json"])
                claim_id = self._promote_now(**payload)
                self.conn.execute(
                    "UPDATE memory_promotion_queue SET state='COMPLETED',last_error=NULL,completed_at=?,updated_at=? WHERE queue_id=?",
                    (time.time(), time.time(), qid),
                )
                self.conn.commit()
                completed += 1
            except Exception as exc:
                self.conn.rollback()
                self.conn.execute(
                    "UPDATE memory_promotion_queue SET state='FAILED',last_error=?,updated_at=? WHERE queue_id=?",
                    (f"{type(exc).__name__}: {exc}"[:2000], time.time(), qid),
                )
                self.conn.commit()
                failed += 1
        pending = self.conn.execute(
            "SELECT COUNT(*) FROM memory_promotion_queue WHERE state IN ('PENDING','FAILED')"
        ).fetchone()[0]
        return {"schema": "llm-ar.memory-promotion.v0.2.8", "status": "DRAINED",
                "pressure_level": current.level_name, "completed": completed,
                "failed": failed, "pending": int(pending)}

    def hard_scope_current(
        self,
        *,
        tenant_id="default",
        user_id=None,
        as_of: float | None = None,
        minimum_trust: float = 0.0,
        subject=None,
        predicate=None,
    ) -> list[dict]:
        as_of = time.time() if as_of is None else as_of
        sql = """
        SELECT c.* FROM memory_current mc
        JOIN memory_claims c ON c.claim_id=mc.current_claim_id
        WHERE c.tenant_id=?
          AND c.status='ACTIVE'
          AND c.system_to IS NULL
          AND c.superseded_by IS NULL
          AND c.valid_from<=?
          AND (c.valid_to IS NULL OR c.valid_to>?)
          AND c.trust_score>=?
        """
        args: list[Any] = [tenant_id, as_of, as_of, minimum_trust]
        if user_id is not None:
            sql += " AND (c.user_id IS NULL OR c.user_id=?)"
            args.append(user_id)
        if subject is not None:
            sql += " AND c.subject=?"
            args.append(subject)
        if predicate is not None:
            sql += " AND c.predicate=?"
            args.append(predicate)
        rows = self.conn.execute(sql, args).fetchall()
        out = []
        for row in rows:
            item = dict(row)
            item["value"] = json.loads(item.pop("value_json"))
            item["lineage_chain"] = json.loads(item.get("lineage_chain") or "[]")
            out.append(item)
        return out

    def retract_matching(self, *, tenant_id="default", text: str) -> int:
        now = time.time()
        rows = self.conn.execute(
            """
            SELECT c.claim_id,c.subject,c.predicate,c.scope_hash,c.version
            FROM memory_current mc
            JOIN memory_claims c ON c.claim_id=mc.current_claim_id
            WHERE c.tenant_id=? AND c.value_json LIKE ?
              AND c.status='ACTIVE' AND c.system_to IS NULL
            """,
            (tenant_id, f"%{text}%"),
        ).fetchall()
        self.conn.execute("BEGIN IMMEDIATE")
        try:
            count = 0
            for row in rows:
                changed = self.conn.execute(
                    """
                    UPDATE memory_claims
                    SET status='RETRACTED',system_to=?
                    WHERE claim_id=? AND status='ACTIVE' AND system_to IS NULL
                    """,
                    (now, row["claim_id"]),
                )
                if changed.rowcount != 1:
                    continue
                self.conn.execute(
                    """
                    DELETE FROM memory_current
                    WHERE tenant_id=? AND subject=? AND predicate=? AND scope_hash=?
                      AND current_claim_id=?
                    """,
                    (
                        tenant_id,
                        row["subject"],
                        row["predicate"],
                        row["scope_hash"],
                        row["claim_id"],
                    ),
                )
                self._outbox(
                    "memory.claim.retracted",
                    str(row["claim_id"]),
                    {
                        "claim_id": str(row["claim_id"]),
                        "version": int(row["version"]),
                        "tenant_id": tenant_id,
                        "scope_hash": row["scope_hash"],
                    },
                )
                count += 1
            self.conn.commit()
            return count
        except Exception:
            self.conn.rollback()
            raise

    def expire_claims(self, *, now: float | None = None, limit: int = 500) -> int:
        """Close expired current claims and emit vector-deletion events.

        Expiration remains a Primary SQL decision.  The vector indexer only
        consumes the resulting Outbox events and may lag without making an
        expired claim eligible for retrieval, because query-time SQL
        revalidation still applies.
        """
        now = time.time() if now is None else float(now)
        rows = self.conn.execute(
            """
            SELECT c.claim_id,c.tenant_id,c.subject,c.predicate,c.scope_hash,c.version
            FROM memory_current mc
            JOIN memory_claims c ON c.claim_id=mc.current_claim_id
            WHERE c.status='ACTIVE' AND c.system_to IS NULL
              AND c.valid_to IS NOT NULL AND c.valid_to<=?
            LIMIT ?
            """,
            (now, max(1, int(limit))),
        ).fetchall()
        if not rows:
            return 0
        self.conn.execute("BEGIN IMMEDIATE")
        try:
            count = 0
            for row in rows:
                changed = self.conn.execute(
                    """
                    UPDATE memory_claims SET status='RETRACTED',system_to=?
                    WHERE claim_id=? AND status='ACTIVE' AND system_to IS NULL
                    """,
                    (now, row["claim_id"]),
                )
                if changed.rowcount != 1:
                    continue
                self.conn.execute(
                    """
                    DELETE FROM memory_current
                    WHERE tenant_id=? AND subject=? AND predicate=? AND scope_hash=?
                      AND current_claim_id=?
                    """,
                    (
                        row["tenant_id"],
                        row["subject"],
                        row["predicate"],
                        row["scope_hash"],
                        row["claim_id"],
                    ),
                )
                self._outbox(
                    "memory.claim.expired",
                    str(row["claim_id"]),
                    {
                        "claim_id": str(row["claim_id"]),
                        "version": int(row["version"]),
                        "tenant_id": row["tenant_id"],
                        "scope_hash": row["scope_hash"],
                        "expired_at": now,
                    },
                )
                count += 1
            self.conn.commit()
            return count
        except Exception:
            self.conn.rollback()
            raise
