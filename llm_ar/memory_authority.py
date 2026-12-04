"""Phase 3 single authoritative memory writer + legacy backfill.

All SQL memory mutations for Hermes MEMORY.md / USER.md style entries must go
through ``MemoryAuthority``. Direct ``BitemporalMemoryStore.promote`` remains
for lower-level tests, but the product write path uses this lease-guarded
writer. Legacy backfill never elevates historical high-trust flags.
"""
from __future__ import annotations

import json
import time
import uuid
from contextlib import contextmanager
from pathlib import Path
from typing import Any, Iterator, Mapping

from .control_plane import ControlPlane
from .memory import BitemporalMemoryStore, scope_hash
from .validation import canonical


class MemoryAuthorityError(RuntimeError):
    pass


class MemoryAuthority:
    """Lease-guarded sole writer for entry-scoped SQL memory claims."""

    WRITER_ID = "authoritative"

    def __init__(self, conn=None, db_path=None, *, lease_seconds: float = 30.0):
        self.store = BitemporalMemoryStore(conn=conn, db_path=db_path)
        self.conn = self.store.conn
        self.lease_seconds = float(lease_seconds)
        self._owner = uuid.uuid4().hex
        self._in_atomic = False

    def _acquire(self) -> None:
        now = time.time()
        self.conn.execute("BEGIN IMMEDIATE")
        try:
            row = self.conn.execute(
                "SELECT * FROM memory_writer_leases WHERE writer_id=?",
                (self.WRITER_ID,),
            ).fetchone()
            if row is None:
                self.conn.execute(
                    """INSERT INTO memory_writer_leases(writer_id,lease_owner,lease_until,epoch)
                       VALUES(?,?,?,1)""",
                    (self.WRITER_ID, self._owner, now + self.lease_seconds),
                )
            else:
                until = float(row["lease_until"] or 0)
                owner = row["lease_owner"]
                if owner not in (None, self._owner) and until > now:
                    raise MemoryAuthorityError("MEMORY_WRITER_LEASE_HELD")
                self.conn.execute(
                    """UPDATE memory_writer_leases
                       SET lease_owner=?, lease_until=?, epoch=epoch+1
                       WHERE writer_id=?""",
                    (self._owner, now + self.lease_seconds, self.WRITER_ID),
                )
            self.conn.commit()
        except Exception:
            self.conn.rollback()
            raise

    def _release(self) -> None:
        self.conn.execute(
            """UPDATE memory_writer_leases
               SET lease_owner=NULL, lease_until=0
               WHERE writer_id=? AND lease_owner=?""",
            (self.WRITER_ID, self._owner),
        )
        self.conn.commit()

    @contextmanager
    def atomic(self) -> Iterator["MemoryAuthority"]:
        """Hold the writer lease and commit every entry mutation as one unit.

        Nested ``promote``/``retract`` calls use ControlPlane savepoints, so a
        mid-batch failure rolls the whole mirror sync back (Phase 1 contract).
        """
        if self._in_atomic:
            yield self
            return
        self._acquire()
        try:
            with ControlPlane(self.conn).tx():
                self._in_atomic = True
                try:
                    yield self
                finally:
                    self._in_atomic = False
        finally:
            self._release()

    def write_entry(
        self,
        *,
        target: str,
        subject: str,
        value: Any,
        source_ref: str,
        trust_level: str = "LOW",
        derived_from_untrusted: bool = True,
        transformation_trust: float = 0.35,
        lineage_chain: list | None = None,
    ) -> str:
        def _do() -> str:
            return self.store.promote(
                subject=subject,
                predicate="entry",
                value=value,
                scope={"target": target},
                trust_level=trust_level,
                source_ref=source_ref,
                derived_from_untrusted=derived_from_untrusted,
                transformation_trust=transformation_trust,
                lineage_chain=lineage_chain
                or [{"kind": "memory_authority", "source_ref": source_ref}],
            )

        if self._in_atomic:
            return _do()
        self._acquire()
        try:
            return _do()
        finally:
            self._release()

    def retract_entry(self, *, claim_id: str) -> bool:
        def _do() -> bool:
            now = time.time()
            with ControlPlane(self.conn).tx():
                row = self.conn.execute(
                    "SELECT * FROM memory_claims WHERE claim_id=?", (claim_id,)
                ).fetchone()
                if row is None:
                    return False
                changed = self.conn.execute(
                    """UPDATE memory_claims SET status='RETRACTED', system_to=?
                       WHERE claim_id=? AND status='ACTIVE'""",
                    (now, claim_id),
                )
                if changed.rowcount:
                    self.conn.execute(
                        "DELETE FROM memory_current WHERE current_claim_id=?",
                        (claim_id,),
                    )
                    self.store._outbox(
                        "memory.claim.retracted",
                        claim_id,
                        {
                            "claim_id": claim_id,
                            "version": row["version"],
                            "tenant_id": row["tenant_id"],
                            "scope_hash": row["scope_hash"],
                        },
                    )
                    return True
                return False

        if self._in_atomic:
            return _do()
        self._acquire()
        try:
            return _do()
        finally:
            self._release()


def backfill_legacy_memory(
    *,
    entries: list[Mapping[str, Any]],
    target: str = "MEMORY.md",
    backup_dir: str | Path | None = None,
    source: str = "legacy_markdown",
) -> dict[str, Any]:
    """Migrate legacy entry values into SQL without elevating trust.

    ``entries`` items: ``{"text": str, "legacy_trust": optional str}``.
    Historical USER_ASSERTED / AUTHORITATIVE flags are forced down to LOW.
    """
    run_id = uuid.uuid4().hex
    authority = MemoryAuthority()
    conn = authority.conn
    backup_path = None
    if backup_dir is not None:
        backup_root = Path(backup_dir)
        backup_root.mkdir(parents=True, exist_ok=True)
        backup_path = backup_root / f"memory-backfill-{run_id}.json"
        backup_path.write_text(
            canonical({"source": source, "target": target, "entries": list(entries)}),
            encoding="utf-8",
        )
    compared = migrated = skipped = 0
    report_rows: list[dict[str, Any]] = []
    sh = scope_hash({"target": target})
    try:
        conn.execute(
            """INSERT INTO memory_backfill_runs(
                 run_id,source,status,backup_path,compared,migrated,skipped,report_json,created_at)
               VALUES(?,?,?,?,?,?,?,?,?)""",
            (
                run_id,
                source,
                "RUNNING",
                str(backup_path) if backup_path else None,
                0,
                0,
                0,
                canonical([]),
                time.time(),
            ),
        )
        conn.commit()
        for item in entries:
            text = str(item.get("text") or "")
            if not text.strip():
                skipped += 1
                continue
            compared += 1
            existing = conn.execute(
                """SELECT c.claim_id,c.value_json,c.trust_level FROM memory_current mc
                   JOIN memory_claims c ON c.claim_id=mc.current_claim_id
                   WHERE c.tenant_id='default' AND c.predicate='entry' AND c.scope_hash=?
                     AND c.status='ACTIVE' AND c.system_to IS NULL
                     AND c.value_json=?""",
                (sh, json.dumps(text, ensure_ascii=False, sort_keys=True)),
            ).fetchone()
            if existing is not None:
                skipped += 1
                report_rows.append(
                    {
                        "text_hash": scope_hash({"text": text}),
                        "status": "ALREADY_PRESENT",
                        "claim_id": existing["claim_id"],
                    }
                )
                continue
            subject = f"memory:{target}:{uuid.uuid4().hex}"
            # Never re-credit legacy elevated trust.
            claim_id = authority.write_entry(
                target=target,
                subject=subject,
                value=text,
                source_ref=f"backfill:{source}:{run_id}",
                trust_level="LOW",
                derived_from_untrusted=True,
                transformation_trust=0.35,
                lineage_chain=[
                    {
                        "kind": "legacy_backfill",
                        "source": source,
                        "legacy_trust": item.get("legacy_trust"),
                        "run_id": run_id,
                    }
                ],
            )
            migrated += 1
            report_rows.append(
                {"text_hash": scope_hash({"text": text}), "status": "MIGRATED", "claim_id": claim_id}
            )
        conn.execute(
            """UPDATE memory_backfill_runs
               SET status='COMPLETED', compared=?, migrated=?, skipped=?,
                   report_json=?, completed_at=?
               WHERE run_id=?""",
            (
                compared,
                migrated,
                skipped,
                canonical(report_rows),
                time.time(),
                run_id,
            ),
        )
        conn.commit()
        return {
            "success": True,
            "run_id": run_id,
            "backup_path": str(backup_path) if backup_path else None,
            "compared": compared,
            "migrated": migrated,
            "skipped": skipped,
        }
    except Exception as exc:
        conn.execute(
            """UPDATE memory_backfill_runs
               SET status='FAILED', report_json=?, completed_at=? WHERE run_id=?""",
            (canonical({"error": str(exc)}), time.time(), run_id),
        )
        conn.commit()
        raise
    finally:
        conn.close()
