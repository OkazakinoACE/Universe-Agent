from __future__ import annotations

"""Optional local vector RAG projection for LLM A.R. 0.3.4.

Design invariants:
* Primary state.db is the only authority.
* The vector database is a rebuildable derived index.
* An embedding profile is optional; no profile means no vector database.
* Initial/rebuild work uses a shadow generation and switches atomically only
  after source, dimension, and hard-scope validation.
* Retrieval always revalidates vector candidates against Primary SQL.
* FTS/SQL overlays remain available when the vector index is stale or down.
"""

from array import array
from dataclasses import dataclass
import hashlib
import json
import math
import os
from pathlib import Path
import sqlite3
import time
import uuid
from typing import Any, Iterable, Iterator, Mapping, Sequence

import yaml

from .db import connect, default_state_db_path
from .embedding import (
    EmbeddingError,
    EmbeddingProfile,
    OpenAICompatibleEmbedder,
    load_embedding_profile,
)
from .vector_schema import ensure_vector_schema
from .storage_pressure import (
    StoragePressureDeferred, guard_background_work, recommended_sync_batch,
)


VECTOR_SCHEMA_VERSION = "llm-ar.vector-rag.v0.2.8"
VECTOR_CONSUMER = "llm_ar.vector_indexer.v0.2.8"
_RELEVANT_TOPICS = {
    "memory.claim.promoted",
    "memory.claim.superseded",
    "memory.claim.retracted",
    "memory.claim.expired",
    "message.index.upsert",
    "message.index.delete",
}
_HIDDEN_SESSION_SOURCES = {"subagent", "tool"}
_SYNTHETIC_PREFIXES = (
    "[LLM_AR_EVENT_CAPSULE_V1]",
    "[LLM_AR_EVENT_ACK_V1]",
    "[LLM_AR_TOOL_CONTEXT_",
)


class VectorIndexError(RuntimeError):
    pass


@dataclass(frozen=True)
class VectorBuildReport:
    generation_id: str
    state: str
    source_watermark: int
    memory_documents: int
    message_documents: int
    chunks: int
    active_generation: str | None
    profile_hash: str
    vector_db_path: str

    def as_dict(self) -> dict[str, Any]:
        return {
            "schema": VECTOR_SCHEMA_VERSION,
            "generation_id": self.generation_id,
            "state": self.state,
            "source_watermark": self.source_watermark,
            "memory_documents": self.memory_documents,
            "message_documents": self.message_documents,
            "chunks": self.chunks,
            "active_generation": self.active_generation,
            "profile_hash": self.profile_hash,
            "vector_db_path": self.vector_db_path,
        }


def _sha256_text(text: str) -> str:
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


def _pack_vector(values: Sequence[float]) -> tuple[bytes, float]:
    vec = array("f", (float(v) for v in values))
    norm = math.sqrt(sum(float(v) * float(v) for v in vec))
    if not math.isfinite(norm) or norm <= 0:
        raise VectorIndexError("embedding vector has zero/non-finite norm")
    return vec.tobytes(), norm


def _unpack_vector(blob: bytes, dimensions: int) -> array:
    vec = array("f")
    vec.frombytes(blob)
    if len(vec) != dimensions:
        raise VectorIndexError(
            f"stored vector dimensions mismatch: expected {dimensions}, got {len(vec)}"
        )
    return vec


def _cosine(query: Sequence[float], query_norm: float, blob: bytes, dimensions: int, norm: float) -> float:
    if norm <= 0 or query_norm <= 0:
        return -1.0
    vec = _unpack_vector(blob, dimensions)
    dot = sum(float(a) * float(b) for a, b in zip(query, vec))
    return dot / (query_norm * norm)


def _chunk_text(text: str, *, max_chars: int = 6000, overlap: int = 300) -> list[str]:
    value = " ".join(str(text or "").split())
    if not value:
        return []
    if len(value) <= max_chars:
        return [value]
    chunks: list[str] = []
    start = 0
    step = max(1, max_chars - max(0, overlap))
    while start < len(value):
        chunk = value[start : start + max_chars].strip()
        if chunk:
            chunks.append(chunk)
        if start + max_chars >= len(value):
            break
        start += step
    return chunks


def _json_loads(value: Any, fallback: Any) -> Any:
    if not value:
        return fallback
    try:
        return json.loads(value)
    except Exception:
        return fallback


def _safe_expand(path: str | os.PathLike[str]) -> Path:
    return Path(os.path.expandvars(str(path))).expanduser()


def default_config_path() -> Path:
    return default_state_db_path().parent / "config.yaml"


def default_vector_db_path() -> Path:
    return default_state_db_path().parent / "vector" / "llm_ar_vector.db"


def _table_exists(conn: sqlite3.Connection, table: str) -> bool:
    return (
        conn.execute(
            "SELECT 1 FROM sqlite_master WHERE type='table' AND name=?", (table,)
        ).fetchone()
        is not None
    )


def _column_exists(conn: sqlite3.Connection, table: str, column: str) -> bool:
    if not _table_exists(conn, table):
        return False
    return any(row[1] == column for row in conn.execute(f"PRAGMA table_info({table})"))


def vector_settings(config_path: str | Path) -> dict[str, Any]:
    path = Path(config_path).expanduser()
    if not path.exists():
        return {}
    data = yaml.safe_load(path.read_text(encoding="utf-8")) or {}
    row = dict(data.get("vector_rag") or {})
    if row.get("database_path"):
        row["database_path"] = str(_safe_expand(row["database_path"]))
    return row


def vector_enabled(config_path: str | Path) -> bool:
    settings = vector_settings(config_path)
    return bool(settings.get("enabled", False) and load_embedding_profile(config_path))


class VectorIndexManager:
    def __init__(
        self,
        *,
        state_conn: sqlite3.Connection | None = None,
        state_db_path: str | os.PathLike[str] | None = None,
        config_path: str | os.PathLike[str] | None = None,
        profile: EmbeddingProfile | None = None,
        embedder: Any | None = None,
        vector_db_path: str | os.PathLike[str] | None = None,
    ) -> None:
        self._owns_state = state_conn is None
        self.state = state_conn or connect(state_db_path)
        self.state.row_factory = sqlite3.Row
        self.config_path = Path(config_path).expanduser() if config_path else default_config_path()
        self.profile = profile or load_embedding_profile(self.config_path)
        settings = vector_settings(self.config_path)
        configured_path = settings.get("database_path")
        self.vector_path = _safe_expand(
            vector_db_path or configured_path or default_vector_db_path()
        )
        self.embedder = embedder or (
            OpenAICompatibleEmbedder(self.profile) if self.profile is not None else None
        )
        self._vector: sqlite3.Connection | None = None

    def close(self) -> None:
        if self._vector is not None:
            self._vector.close()
            self._vector = None
        if self._owns_state:
            self.state.close()

    def __enter__(self) -> "VectorIndexManager":
        return self

    def __exit__(self, exc_type, exc, tb) -> None:
        self.close()

    @property
    def vector(self) -> sqlite3.Connection:
        if self._vector is None:
            self.vector_path.parent.mkdir(parents=True, exist_ok=True)
            try:
                os.chmod(self.vector_path.parent, 0o700)
            except OSError:
                pass
            conn = sqlite3.connect(str(self.vector_path), timeout=30, isolation_level=None)
            conn.row_factory = sqlite3.Row
            conn.execute("PRAGMA foreign_keys=ON")
            conn.execute("PRAGMA busy_timeout=30000")
            try:
                conn.execute("PRAGMA journal_mode=WAL")
            except sqlite3.DatabaseError:
                pass
            ensure_vector_schema(conn)
            try:
                os.chmod(self.vector_path, 0o600)
            except OSError:
                pass
            self._vector = conn
        return self._vector

    def _state_db_path(self) -> str | None:
        row = self.state.execute("PRAGMA database_list").fetchone()
        if row is None:
            return None
        try:
            value = row["file"]
        except (TypeError, IndexError):
            value = row[2]
        return str(value) if value else None

    def require_profile(self) -> EmbeddingProfile:
        if self.profile is None or self.embedder is None:
            raise VectorIndexError("embedding profile is not configured")
        return self.profile

    def _max_outbox_watermark(self) -> int:
        if not _table_exists(self.state, "outbox_events"):
            return 0
        row = self.state.execute("SELECT COALESCE(MAX(rowid),0) FROM outbox_events").fetchone()
        return int(row[0] or 0)

    def _state_upsert(
        self,
        *,
        status: str,
        generation_id: str | None,
        source_watermark: int,
        error: str | None = None,
        last_build_report: Mapping[str, Any] | None = None,
    ) -> None:
        profile = self.require_profile()
        self.state.execute(
            """
            INSERT INTO vector_index_state(
              index_name,enabled,backend,database_path,embedding_profile,
              profile_hash,model,dimensions,active_generation,source_watermark,
              status,last_error,last_sync_at,last_build_report,schema_version
            ) VALUES('default',1,'sqlite_local',?,?,?,?,?,?,?,?,?,?,?,?)
            ON CONFLICT(index_name) DO UPDATE SET
              enabled=excluded.enabled,
              backend=excluded.backend,
              database_path=excluded.database_path,
              embedding_profile=excluded.embedding_profile,
              profile_hash=excluded.profile_hash,
              model=excluded.model,
              dimensions=excluded.dimensions,
              active_generation=excluded.active_generation,
              source_watermark=excluded.source_watermark,
              status=excluded.status,
              last_error=excluded.last_error,
              last_sync_at=excluded.last_sync_at,
              last_build_report=COALESCE(excluded.last_build_report,vector_index_state.last_build_report),
              schema_version=excluded.schema_version
            """,
            (
                str(self.vector_path),
                profile.name,
                profile.fingerprint,
                profile.model,
                profile.dimensions,
                generation_id,
                int(source_watermark),
                status,
                error,
                time.time(),
                json.dumps(last_build_report, ensure_ascii=False, sort_keys=True)
                if last_build_report is not None
                else None,
                VECTOR_SCHEMA_VERSION,
            ),
        )
        self.state.commit()

    def active_generation(self) -> sqlite3.Row | None:
        try:
            return self.vector.execute(
                "SELECT * FROM vector_generations WHERE state='ACTIVE'"
            ).fetchone()
        except sqlite3.DatabaseError as exc:
            raise VectorIndexError(f"vector database unavailable: {exc}") from exc

    def _insert_generation(self, generation_id: str, watermark: int) -> None:
        profile = self.require_profile()
        self.vector.execute(
            """
            INSERT INTO vector_generations(
              generation_id,profile_name,profile_hash,provider,base_url,model,
              dimensions,state,source_watermark
            ) VALUES(?,?,?,?,?,?,?,'BUILDING',?)
            """,
            (
                generation_id,
                profile.name,
                profile.fingerprint,
                profile.provider,
                profile.base_url,
                profile.model,
                profile.dimensions,
                int(watermark),
            ),
        )
        self.vector.commit()

    def _memory_rows(self) -> list[dict[str, Any]]:
        if not (_table_exists(self.state, "memory_current") and _table_exists(self.state, "memory_claims")):
            return []
        now = time.time()
        rows = self.state.execute(
            """
            SELECT c.*
            FROM memory_current mc
            JOIN memory_claims c ON c.claim_id=mc.current_claim_id
            WHERE c.status='ACTIVE'
              AND c.system_to IS NULL
              AND c.superseded_by IS NULL
              AND c.valid_from<=?
              AND (c.valid_to IS NULL OR c.valid_to>?)
            ORDER BY c.claim_id
            """,
            (now, now),
        ).fetchall()
        result: list[dict[str, Any]] = []
        for row in rows:
            value = _json_loads(row["value_json"], row["value_json"])
            if isinstance(value, str):
                rendered = value
            else:
                rendered = json.dumps(value, ensure_ascii=False, sort_keys=True)
            text = f"{row['subject']} | {row['predicate']} | {rendered}"
            result.append({
                "source_type": "memory_claim",
                "source_id": str(row["claim_id"]),
                "source_version": str(row["version"]),
                "tenant_id": str(row["tenant_id"]),
                "user_id": row["user_id"],
                "session_id": None,
                "subject": row["subject"],
                "predicate": row["predicate"],
                "scope_hash": row["scope_hash"],
                "role": None,
                "text": text,
                "trust_score": float(row["trust_score"]),
                "derived_from_untrusted": int(row["derived_from_untrusted"]),
                "valid_from": row["valid_from"],
                "valid_to": row["valid_to"],
                "system_from": row["system_from"],
            })
        return result

    def _message_rows(self) -> list[dict[str, Any]]:
        if not _table_exists(self.state, "messages"):
            return []
        has_sessions = _table_exists(self.state, "sessions")
        active_expr = "COALESCE(m.active,1)=1" if _column_exists(self.state, "messages", "active") else "1=1"
        compacted_expr = "COALESCE(m.compacted,0)=0" if _column_exists(self.state, "messages", "compacted") else "1=1"
        if has_sessions:
            sql = f"""
                SELECT m.id,m.session_id,m.role,m.content,m.timestamp,
                       s.user_id,s.source,s.title
                FROM messages m
                LEFT JOIN sessions s ON s.id=m.session_id
                WHERE {active_expr} AND {compacted_expr}
                  AND m.role IN ('user','assistant')
                  AND m.content IS NOT NULL AND length(trim(m.content))>0
                ORDER BY m.id
            """
        else:
            sql = f"""
                SELECT m.id,m.session_id,m.role,m.content,m.timestamp,
                       NULL AS user_id,NULL AS source,NULL AS title
                FROM messages m
                WHERE {active_expr} AND {compacted_expr}
                  AND m.role IN ('user','assistant')
                  AND m.content IS NOT NULL AND length(trim(m.content))>0
                ORDER BY m.id
            """
        result: list[dict[str, Any]] = []
        for row in self.state.execute(sql):
            content = str(row["content"] or "").strip()
            if not content or content.startswith(_SYNTHETIC_PREFIXES):
                continue
            if str(row["source"] or "") in _HIDDEN_SESSION_SOURCES:
                continue
            result.append({
                "source_type": "message",
                "source_id": str(row["id"]),
                "source_version": _sha256_text(
                    json.dumps(
                        [row["id"], row["session_id"], row["role"], content, row["timestamp"]],
                        ensure_ascii=False,
                        separators=(",", ":"),
                    )
                ),
                "tenant_id": "default",
                "user_id": row["user_id"],
                "session_id": row["session_id"],
                "subject": row["title"],
                "predicate": "session_message",
                "scope_hash": _sha256_text(str(row["session_id"] or "")),
                "role": row["role"],
                "text": content,
                "trust_score": 0.7 if row["role"] == "user" else 0.5,
                "derived_from_untrusted": 0,
                "valid_from": row["timestamp"],
                "valid_to": None,
                "system_from": row["timestamp"],
            })
        return result

    def _insert_documents(
        self,
        generation_id: str,
        rows: Sequence[Mapping[str, Any]],
        *,
        source_watermark: int,
    ) -> tuple[int, int]:
        profile = self.require_profile()
        prepared: list[tuple[Mapping[str, Any], int, str]] = []
        document_ids: set[tuple[str, str]] = set()
        for row in rows:
            chunks = _chunk_text(str(row.get("text") or ""))
            for index, chunk in enumerate(chunks):
                prepared.append((row, index, chunk))
                document_ids.add((str(row["source_type"]), str(row["source_id"])))
        if not prepared:
            return 0, 0

        texts = [item[2] for item in prepared]
        vectors = self.embedder.embed_texts(texts)
        if len(vectors) != len(prepared):
            raise VectorIndexError("embedder returned an unexpected vector count")

        self.vector.execute("BEGIN IMMEDIATE")
        try:
            for (row, chunk_index, content), vector in zip(prepared, vectors):
                if len(vector) != profile.dimensions:
                    raise VectorIndexError("embedding dimensions changed during index build")
                blob, norm = _pack_vector(vector)
                self.vector.execute(
                    """
                    INSERT OR REPLACE INTO vector_documents(
                      generation_id,source_type,source_id,source_version,chunk_index,
                      tenant_id,user_id,session_id,subject,predicate,scope_hash,role,
                      content,content_hash,vector_blob,dimensions,vector_norm,
                      trust_score,derived_from_untrusted,valid_from,valid_to,system_from,
                      source_watermark,indexed_at
                    ) VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)
                    """,
                    (
                        generation_id,
                        row["source_type"],
                        str(row["source_id"]),
                        str(row["source_version"]),
                        int(chunk_index),
                        str(row.get("tenant_id") or "default"),
                        row.get("user_id"),
                        row.get("session_id"),
                        row.get("subject"),
                        row.get("predicate"),
                        row.get("scope_hash"),
                        row.get("role"),
                        content,
                        _sha256_text(content),
                        blob,
                        profile.dimensions,
                        norm,
                        row.get("trust_score"),
                        int(row.get("derived_from_untrusted") or 0),
                        row.get("valid_from"),
                        row.get("valid_to"),
                        row.get("system_from"),
                        int(source_watermark),
                        time.time(),
                    ),
                )
            self.vector.commit()
        except Exception:
            self.vector.rollback()
            raise
        return len(document_ids), len(prepared)

    def _delete_source(self, generation_id: str, source_type: str, source_id: str) -> int:
        cur = self.vector.execute(
            "DELETE FROM vector_documents WHERE generation_id=? AND source_type=? AND source_id=?",
            (generation_id, source_type, str(source_id)),
        )
        return int(cur.rowcount or 0)

    def _source_row(self, source_type: str, source_id: str) -> dict[str, Any] | None:
        if source_type == "memory_claim":
            rows = [row for row in self._memory_rows() if row["source_id"] == str(source_id)]
            return rows[0] if rows else None
        if source_type == "message":
            rows = [row for row in self._message_rows() if row["source_id"] == str(source_id)]
            return rows[0] if rows else None
        return None

    def _reconcile_source(
        self,
        generation_id: str,
        source_type: str,
        source_id: str,
        watermark: int,
    ) -> str:
        """Atomically reconcile one source against Primary SQL.

        Embedding happens before the derived-index transaction. If the endpoint
        fails, the previously indexed source remains intact and the Outbox event
        is retried; readers never observe a delete-then-failed-upsert gap.
        """
        row = self._source_row(source_type, source_id)
        if row is None:
            self.vector.execute("BEGIN IMMEDIATE")
            try:
                self._delete_source(generation_id, source_type, source_id)
                self.vector.commit()
            except Exception:
                self.vector.rollback()
                raise
            return "deleted"

        profile = self.require_profile()
        chunks = _chunk_text(str(row.get("text") or ""))
        vectors = self.embedder.embed_texts(chunks) if chunks else []
        if len(vectors) != len(chunks):
            raise VectorIndexError("embedder returned an unexpected vector count")
        prepared = []
        for chunk_index, (content, vector) in enumerate(zip(chunks, vectors)):
            if len(vector) != profile.dimensions:
                raise VectorIndexError("embedding dimensions changed during incremental sync")
            blob, norm = _pack_vector(vector)
            prepared.append((chunk_index, content, blob, norm))

        self.vector.execute("BEGIN IMMEDIATE")
        try:
            self._delete_source(generation_id, source_type, source_id)
            for chunk_index, content, blob, norm in prepared:
                self.vector.execute(
                    """
                    INSERT INTO vector_documents(
                      generation_id,source_type,source_id,source_version,chunk_index,
                      tenant_id,user_id,session_id,subject,predicate,scope_hash,role,
                      content,content_hash,vector_blob,dimensions,vector_norm,
                      trust_score,derived_from_untrusted,valid_from,valid_to,system_from,
                      source_watermark,indexed_at
                    ) VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)
                    """,
                    (
                        generation_id,
                        row["source_type"],
                        str(row["source_id"]),
                        str(row["source_version"]),
                        int(chunk_index),
                        str(row.get("tenant_id") or "default"),
                        row.get("user_id"),
                        row.get("session_id"),
                        row.get("subject"),
                        row.get("predicate"),
                        row.get("scope_hash"),
                        row.get("role"),
                        content,
                        _sha256_text(content),
                        blob,
                        profile.dimensions,
                        norm,
                        row.get("trust_score"),
                        int(row.get("derived_from_untrusted") or 0),
                        row.get("valid_from"),
                        row.get("valid_to"),
                        row.get("system_from"),
                        int(watermark),
                        time.time(),
                    ),
                )
            self.vector.commit()
        except Exception:
            self.vector.rollback()
            raise
        return "upserted"

    def _event_source_ids(self, event: sqlite3.Row) -> list[tuple[str, str]]:
        topic = str(event["topic"])
        payload = _json_loads(event["payload"], {})
        if topic.startswith("memory.claim."):
            ids: list[str] = []
            for key in (
                "claim_id",
                "old_claim_id",
                "superseded_claim_id",
                "new_claim_id",
            ):
                value = payload.get(key) if isinstance(payload, dict) else None
                if value and str(value) not in ids:
                    ids.append(str(value))
            if str(event["aggregate_id"]) not in ids:
                ids.append(str(event["aggregate_id"]))
            return [("memory_claim", item) for item in ids]
        if topic.startswith("message.index."):
            source_id = (
                str(payload.get("message_id"))
                if isinstance(payload, dict) and payload.get("message_id") is not None
                else str(event["aggregate_id"])
            )
            return [("message", source_id)]
        return []

    def _record_dead_letter(self, generation_id: str, event: sqlite3.Row, error: Exception) -> None:
        self.vector.execute(
            """
            INSERT INTO vector_dead_letters(
              generation_id,event_id,source_watermark,topic,aggregate_id,attempts,last_error
            ) VALUES(?,?,?,?,?,1,?)
            ON CONFLICT(generation_id,event_id) DO UPDATE SET
              attempts=vector_dead_letters.attempts+1,
              last_error=excluded.last_error,
              updated_at=unixepoch('subsec')
            """,
            (
                generation_id,
                event["event_id"],
                int(event["watermark"]),
                event["topic"],
                event["aggregate_id"],
                f"{type(error).__name__}: {error}"[:2000],
            ),
        )
        self.vector.commit()

    def sync_once(self, *, max_events: int = 200, expire_claims: bool = True) -> dict[str, Any]:
        try:
            pressure = guard_background_work(
                "vector_sync",
                config_path=self.config_path,
                state_db_path=self._state_db_path(),
            )
        except StoragePressureDeferred as exc:
            return {
                "schema": VECTOR_SCHEMA_VERSION,
                "status": "DEFERRED_PRESSURE",
                "work_type": "vector_sync",
                "pressure_level": exc.snapshot.level_name,
                "used_ratio": exc.snapshot.used_ratio,
            }
        max_events = recommended_sync_batch(max_events, config_path=self.config_path)
        if max_events <= 0:
            return {
                "schema": VECTOR_SCHEMA_VERSION,
                "status": "DEFERRED_PRESSURE",
                "work_type": "vector_sync",
                "pressure_level": pressure.level_name,
            }
        profile = self.require_profile()
        generation = self.active_generation()
        if generation is None:
            return {"schema": VECTOR_SCHEMA_VERSION, "status": "NO_ACTIVE_GENERATION"}
        generation_id = str(generation["generation_id"])
        if str(generation["profile_hash"]) != profile.fingerprint:
            self._state_upsert(
                status="STALE_PROFILE_REBUILD_REQUIRED",
                generation_id=generation_id,
                source_watermark=int(generation["source_watermark"]),
                error="embedding profile differs from active generation",
            )
            return {
                "schema": VECTOR_SCHEMA_VERSION,
                "status": "STALE_PROFILE_REBUILD_REQUIRED",
                "generation_id": generation_id,
            }

        if expire_claims:
            try:
                from .memory import BitemporalMemoryStore
                BitemporalMemoryStore(conn=self.state).expire_claims()
            except Exception:
                # Expiration is safety-enhancing but must not make all retrieval
                # unavailable. Hard-scope SQL still rejects expired claims.
                pass

        watermark = int(generation["source_watermark"] or 0)
        if not _table_exists(self.state, "outbox_events"):
            return {
                "schema": VECTOR_SCHEMA_VERSION,
                "status": "SYNCED",
                "generation_id": generation_id,
                "processed": 0,
                "source_watermark": watermark,
            }
        events = self.state.execute(
            """
            SELECT rowid AS watermark,event_id,topic,aggregate_id,payload
            FROM outbox_events
            WHERE rowid>?
            ORDER BY rowid
            LIMIT ?
            """,
            (watermark, max(1, int(max_events))),
        ).fetchall()
        processed = 0
        relevant = 0
        for event in events:
            event_watermark = int(event["watermark"])
            try:
                result = "ignored"
                if str(event["topic"]) in _RELEVANT_TOPICS:
                    relevant += 1
                    outcomes = []
                    for source_type, source_id in self._event_source_ids(event):
                        outcomes.append(
                            f"{source_type}:{source_id}:{self._reconcile_source(generation_id, source_type, source_id, event_watermark)}"
                        )
                    result = ",".join(outcomes) or "no-source"
                self.vector.execute("BEGIN IMMEDIATE")
                self.vector.execute(
                    """
                    INSERT OR REPLACE INTO vector_event_receipts(
                      generation_id,event_id,source_watermark,result
                    ) VALUES(?,?,?,?)
                    """,
                    (generation_id, event["event_id"], event_watermark, result),
                )
                self.vector.execute(
                    "UPDATE vector_generations SET source_watermark=? WHERE generation_id=?",
                    (event_watermark, generation_id),
                )
                self.vector.commit()
                watermark = event_watermark
                processed += 1
            except Exception as exc:
                try:
                    self.vector.rollback()
                except Exception:
                    pass
                self._record_dead_letter(generation_id, event, exc)
                self._state_upsert(
                    status="DEGRADED_RETRYING",
                    generation_id=generation_id,
                    source_watermark=watermark,
                    error=f"{type(exc).__name__}: {exc}"[:2000],
                )
                return {
                    "schema": VECTOR_SCHEMA_VERSION,
                    "status": "DEGRADED_RETRYING",
                    "generation_id": generation_id,
                    "processed": processed,
                    "failed_event_id": event["event_id"],
                    "source_watermark": watermark,
                    "error": f"{type(exc).__name__}: {exc}",
                }

        counts = self.vector.execute(
            """
            SELECT COUNT(DISTINCT source_type||':'||source_id) AS documents,
                   COUNT(*) AS chunks
            FROM vector_documents WHERE generation_id=?
            """,
            (generation_id,),
        ).fetchone()
        self.vector.execute(
            """
            UPDATE vector_generations
            SET document_count=?,chunk_count=?,source_watermark=?
            WHERE generation_id=?
            """,
            (int(counts["documents"] or 0), int(counts["chunks"] or 0), watermark, generation_id),
        )
        self.vector.commit()
        current = self._max_outbox_watermark()
        status = "READY" if watermark >= current else "CATCHING_UP"
        self._state_upsert(
            status=status,
            generation_id=generation_id,
            source_watermark=watermark,
            error=None,
        )
        return {
            "schema": VECTOR_SCHEMA_VERSION,
            "status": status,
            "generation_id": generation_id,
            "processed": processed,
            "relevant": relevant,
            "source_watermark": watermark,
            "current_watermark": current,
            "lag": max(0, current - watermark),
        }

    def _validate_generation(self, generation_id: str) -> dict[str, Any]:
        profile = self.require_profile()
        row = self.vector.execute(
            """
            SELECT COUNT(DISTINCT source_type||':'||source_id) AS documents,
                   COUNT(*) AS chunks,
                   MIN(dimensions) AS min_dims,
                   MAX(dimensions) AS max_dims,
                   MIN(vector_norm) AS min_norm
            FROM vector_documents WHERE generation_id=?
            """,
            (generation_id,),
        ).fetchone()
        orphan_memory = 0
        orphan_message = 0
        for doc in self.vector.execute(
            "SELECT DISTINCT source_type,source_id FROM vector_documents WHERE generation_id=?",
            (generation_id,),
        ):
            if self._source_row(doc["source_type"], doc["source_id"]) is None:
                if doc["source_type"] == "memory_claim":
                    orphan_memory += 1
                else:
                    orphan_message += 1
        if row["chunks"] and (
            int(row["min_dims"]) != profile.dimensions
            or int(row["max_dims"]) != profile.dimensions
            or float(row["min_norm"] or 0) <= 0
        ):
            raise VectorIndexError("generation dimension/norm validation failed")
        if orphan_memory or orphan_message:
            raise VectorIndexError(
                f"generation has orphan projections: memory={orphan_memory}, message={orphan_message}"
            )
        return {
            "documents": int(row["documents"] or 0),
            "chunks": int(row["chunks"] or 0),
            "orphan_memory": orphan_memory,
            "orphan_message": orphan_message,
            "dimensions": profile.dimensions,
        }

    def build_shadow_generation(self, *, reason: str = "initial_build") -> VectorBuildReport:
        _has_active = self.vector_path.exists() and self.active_generation() is not None
        guard_background_work(
            "vector_rebuild" if _has_active else "vector_initial_build",
            config_path=self.config_path,
            state_db_path=self._state_db_path(),
        )
        profile = self.require_profile()
        generation_id = str(uuid.uuid4())
        watermark = self._max_outbox_watermark()
        job_id = str(uuid.uuid4())
        self.state.execute(
            """
            INSERT INTO vector_index_jobs(
              job_id,index_name,job_type,generation_id,status,started_at
            ) VALUES(?,'default',?,?, 'RUNNING',?)
            """,
            (job_id, "REBUILD" if self.active_generation() else "INITIAL_BUILD", generation_id, time.time()),
        )
        self.state.commit()
        self._insert_generation(generation_id, watermark)
        memory_rows = self._memory_rows()
        message_rows = self._message_rows()
        try:
            memory_docs, memory_chunks = self._insert_documents(
                generation_id, memory_rows, source_watermark=watermark
            )
            message_docs, message_chunks = self._insert_documents(
                generation_id, message_rows, source_watermark=watermark
            )
            # Catch changes committed after the initial snapshot watermark.
            # Temporarily make the shadow generation active inside the sidecar
            # only if there is no active generation; otherwise reconcile the
            # delta directly against the shadow.
            for event in self.state.execute(
                """
                SELECT rowid AS watermark,event_id,topic,aggregate_id,payload
                FROM outbox_events WHERE rowid>? ORDER BY rowid
                """,
                (watermark,),
            ).fetchall() if _table_exists(self.state, "outbox_events") else []:
                event_watermark = int(event["watermark"])
                if str(event["topic"]) in _RELEVANT_TOPICS:
                    for source_type, source_id in self._event_source_ids(event):
                        self._reconcile_source(generation_id, source_type, source_id, event_watermark)
                self.vector.execute(
                    "INSERT OR REPLACE INTO vector_event_receipts(generation_id,event_id,source_watermark,result) VALUES(?,?,?,'shadow-catchup')",
                    (generation_id, event["event_id"], event_watermark),
                )
                watermark = event_watermark
            validation = self._validate_generation(generation_id)
            report_payload = {
                "schema": VECTOR_SCHEMA_VERSION,
                "reason": reason,
                "profile": profile.safe_metadata(),
                "source_watermark": watermark,
                "memory_documents": memory_docs,
                "message_documents": message_docs,
                "chunks": memory_chunks + message_chunks,
                "validation": validation,
            }
            self.vector.execute("BEGIN IMMEDIATE")
            try:
                old = self.vector.execute(
                    "SELECT generation_id FROM vector_generations WHERE state='ACTIVE'"
                ).fetchone()
                if old:
                    self.vector.execute(
                        "UPDATE vector_generations SET state='RETIRED',retired_at=? WHERE generation_id=?",
                        (time.time(), old["generation_id"]),
                    )
                self.vector.execute(
                    """
                    UPDATE vector_generations
                    SET state='ACTIVE',source_watermark=?,document_count=?,chunk_count=?,
                        build_report=?,activated_at=?,error=NULL
                    WHERE generation_id=?
                    """,
                    (
                        watermark,
                        validation["documents"],
                        validation["chunks"],
                        json.dumps(report_payload, ensure_ascii=False, sort_keys=True),
                        time.time(),
                        generation_id,
                    ),
                )
                self.vector.commit()
            except Exception:
                self.vector.rollback()
                raise
            self._prune_generations(keep=2)
            self.state.execute(
                """
                UPDATE vector_index_jobs SET status='COMPLETED',completed_at=?,
                  source_count=?,chunk_count=?,source_watermark=?,report_json=?
                WHERE job_id=?
                """,
                (
                    time.time(),
                    validation["documents"],
                    validation["chunks"],
                    watermark,
                    json.dumps(report_payload, ensure_ascii=False, sort_keys=True),
                    job_id,
                ),
            )
            event_id = str(uuid.uuid4())
            self.state.execute(
                """
                INSERT INTO outbox_events(event_id,topic,aggregate_id,payload,schema_version)
                VALUES(?,?,?,?,?)
                """,
                (
                    event_id,
                    "vector.index.activated",
                    generation_id,
                    json.dumps(
                        {
                            "generation_id": generation_id,
                            "profile_hash": profile.fingerprint,
                            "source_watermark": watermark,
                            "documents": validation["documents"],
                            "chunks": validation["chunks"],
                        },
                        sort_keys=True,
                    ),
                    "llm-ar/0.2.8",
                ),
            )
            self.state.commit()
            final_report = VectorBuildReport(
                generation_id=generation_id,
                state="ACTIVE",
                source_watermark=watermark,
                memory_documents=memory_docs,
                message_documents=message_docs,
                chunks=memory_chunks + message_chunks,
                active_generation=generation_id,
                profile_hash=profile.fingerprint,
                vector_db_path=str(self.vector_path),
            )
            self._state_upsert(
                status="READY",
                generation_id=generation_id,
                source_watermark=watermark,
                error=None,
                last_build_report=final_report.as_dict(),
            )
            return final_report
        except Exception as exc:
            try:
                self.vector.execute(
                    "UPDATE vector_generations SET state='FAILED',error=? WHERE generation_id=?",
                    (f"{type(exc).__name__}: {exc}"[:2000], generation_id),
                )
                self.vector.commit()
            except Exception:
                pass
            self.state.execute(
                """
                UPDATE vector_index_jobs SET status='FAILED',completed_at=?,error=?
                WHERE job_id=?
                """,
                (time.time(), f"{type(exc).__name__}: {exc}"[:2000], job_id),
            )
            self.state.commit()
            active = self.active_generation()
            self._state_upsert(
                status="DEGRADED_REBUILD_FAILED" if active else "INITIAL_BUILD_FAILED",
                generation_id=str(active["generation_id"]) if active else None,
                source_watermark=int(active["source_watermark"] or 0) if active else 0,
                error=f"{type(exc).__name__}: {exc}"[:2000],
            )
            raise

    def _prune_generations(self, *, keep: int = 2) -> None:
        rows = self.vector.execute(
            """
            SELECT generation_id FROM vector_generations
            WHERE state IN ('RETIRED','FAILED')
            ORDER BY COALESCE(retired_at,created_at) DESC
            """
        ).fetchall()
        for row in rows[max(0, keep - 1) :]:
            self.vector.execute(
                "DELETE FROM vector_generations WHERE generation_id=?",
                (row["generation_id"],),
            )
        self.vector.commit()

    def status(self) -> dict[str, Any]:
        profile = self.profile
        current_watermark = self._max_outbox_watermark()
        active = None
        try:
            active = self.active_generation() if self.vector_path.exists() else None
        except Exception as exc:
            return {
                "schema": VECTOR_SCHEMA_VERSION,
                "enabled": profile is not None,
                "status": "CORRUPT_OR_UNAVAILABLE",
                "vector_db_path": str(self.vector_path),
                "error": f"{type(exc).__name__}: {exc}",
            }
        result = {
            "schema": VECTOR_SCHEMA_VERSION,
            "enabled": profile is not None,
            "configured": profile is not None,
            "vector_db_path": str(self.vector_path),
            "active_generation": str(active["generation_id"]) if active else None,
            "profile_hash": profile.fingerprint if profile else None,
            "active_profile_hash": str(active["profile_hash"]) if active else None,
            "model": profile.model if profile else None,
            "dimensions": profile.dimensions if profile else None,
            "source_watermark": int(active["source_watermark"] or 0) if active else 0,
            "current_watermark": current_watermark,
            "lag": max(0, current_watermark - int(active["source_watermark"] or 0)) if active else current_watermark,
            "documents": int(active["document_count"] or 0) if active else 0,
            "chunks": int(active["chunk_count"] or 0) if active else 0,
            "status": "READY" if active and profile and active["profile_hash"] == profile.fingerprint else (
                "STALE_PROFILE_REBUILD_REQUIRED" if active and profile else "NOT_BUILT"
            ),
        }
        return result

    def _vector_candidates(
        self,
        query: str,
        *,
        source_type: str | None,
        tenant_id: str,
        user_id: str | None,
        limit: int,
        minimum_trust: float,
    ) -> tuple[list[dict[str, Any]], dict[str, Any]]:
        profile = self.require_profile()
        active = self.active_generation()
        if active is None:
            return [], {"status": "NO_ACTIVE_GENERATION"}
        if active["profile_hash"] != profile.fingerprint:
            return [], {"status": "STALE_PROFILE_REBUILD_REQUIRED"}
        query_vector = self.embedder.embed_texts([query])[0]
        if len(query_vector) != profile.dimensions:
            raise VectorIndexError("query embedding dimensions differ from active index")
        query_norm = math.sqrt(sum(float(v) * float(v) for v in query_vector))
        sql = """
            SELECT * FROM vector_documents
            WHERE generation_id=? AND tenant_id=?
        """
        args: list[Any] = [active["generation_id"], tenant_id]
        if source_type:
            sql += " AND source_type=?"
            args.append(source_type)
        if user_id is not None:
            sql += " AND (user_id IS NULL OR user_id=?)"
            args.append(user_id)
        sql += " AND COALESCE(trust_score,0)>=?"
        args.append(float(minimum_trust))
        scored: list[dict[str, Any]] = []
        for row in self.vector.execute(sql, args):
            try:
                score = _cosine(
                    query_vector,
                    query_norm,
                    row["vector_blob"],
                    int(row["dimensions"]),
                    float(row["vector_norm"]),
                )
            except Exception:
                continue
            item = dict(row)
            item.pop("vector_blob", None)
            item["vector_score"] = score
            scored.append(item)
        scored.sort(key=lambda item: item["vector_score"], reverse=True)
        dedup: dict[tuple[str, str], dict[str, Any]] = {}
        for item in scored:
            key = (str(item["source_type"]), str(item["source_id"]))
            if key not in dedup:
                dedup[key] = item
            if len(dedup) >= max(limit * 4, limit):
                break
        metadata = {
            "status": "READY",
            "generation_id": str(active["generation_id"]),
            "index_generation": str(active["generation_id"]),
            "source_watermark": int(active["source_watermark"] or 0),
            "current_watermark": self._max_outbox_watermark(),
        }
        metadata["lag"] = max(0, metadata["current_watermark"] - metadata["source_watermark"])
        return list(dedup.values()), metadata

    def _revalidate_memory(
        self,
        candidates: Sequence[Mapping[str, Any]],
        *,
        tenant_id: str,
        user_id: str | None,
        minimum_trust: float,
        as_of: float,
    ) -> list[dict[str, Any]]:
        ids = [str(item["source_id"]) for item in candidates if item["source_type"] == "memory_claim"]
        if not ids:
            return []
        placeholders = ",".join("?" for _ in ids)
        sql = f"""
            SELECT c.* FROM memory_current mc
            JOIN memory_claims c ON c.claim_id=mc.current_claim_id
            WHERE c.claim_id IN ({placeholders})
              AND c.tenant_id=?
              AND c.status='ACTIVE'
              AND c.system_to IS NULL
              AND c.superseded_by IS NULL
              AND c.valid_from<=?
              AND (c.valid_to IS NULL OR c.valid_to>?)
              AND c.trust_score>=?
        """
        args: list[Any] = ids + [tenant_id, as_of, as_of, minimum_trust]
        if user_id is not None:
            sql += " AND (c.user_id IS NULL OR c.user_id=?)"
            args.append(user_id)
        valid = {str(row["claim_id"]): dict(row) for row in self.state.execute(sql, args)}
        output: list[dict[str, Any]] = []
        for candidate in candidates:
            row = valid.get(str(candidate["source_id"]))
            if not row:
                continue
            value = _json_loads(row.pop("value_json"), None)
            output.append({
                "source_type": "memory_claim",
                "claim_id": row["claim_id"],
                "subject": row["subject"],
                "predicate": row["predicate"],
                "value": value,
                "trust_score": row["trust_score"],
                "derived_from_untrusted": bool(row["derived_from_untrusted"]),
                "valid_from": row["valid_from"],
                "valid_to": row["valid_to"],
                "source_ref": row["source_ref"],
                "vector_score": float(candidate["vector_score"]),
                "index_generation": candidate["generation_id"],
                "source_watermark": candidate["source_watermark"],
            })
        return output

    def _revalidate_messages(
        self,
        candidates: Sequence[Mapping[str, Any]],
        *,
        current_session_id: str | None,
    ) -> list[dict[str, Any]]:
        ids = [int(item["source_id"]) for item in candidates if item["source_type"] == "message" and str(item["source_id"]).isdigit()]
        if not ids or not _table_exists(self.state, "messages"):
            return []
        placeholders = ",".join("?" for _ in ids)
        active_expr = "COALESCE(m.active,1)=1" if _column_exists(self.state, "messages", "active") else "1=1"
        compacted_expr = "COALESCE(m.compacted,0)=0" if _column_exists(self.state, "messages", "compacted") else "1=1"
        if _table_exists(self.state, "sessions"):
            sql = f"""
                SELECT m.id,m.session_id,m.role,m.content,m.timestamp,
                       s.user_id,s.source,s.model,s.title,s.started_at AS session_started
                FROM messages m LEFT JOIN sessions s ON s.id=m.session_id
                WHERE m.id IN ({placeholders}) AND {active_expr} AND {compacted_expr}
            """
        else:
            sql = f"""
                SELECT m.id,m.session_id,m.role,m.content,m.timestamp,
                       NULL AS user_id,NULL AS source,NULL AS model,NULL AS title,NULL AS session_started
                FROM messages m WHERE m.id IN ({placeholders}) AND {active_expr} AND {compacted_expr}
            """
        valid = {int(row["id"]): dict(row) for row in self.state.execute(sql, ids)}
        output: list[dict[str, Any]] = []
        for candidate in candidates:
            try:
                source_id = int(candidate["source_id"])
            except (TypeError, ValueError):
                continue
            row = valid.get(source_id)
            if not row:
                continue
            if current_session_id and row["session_id"] == current_session_id:
                continue
            if str(row.get("source") or "") in _HIDDEN_SESSION_SOURCES:
                continue
            output.append({
                "source_type": "message",
                "id": source_id,
                "session_id": row["session_id"],
                "role": row["role"],
                "content": row["content"],
                "timestamp": row["timestamp"],
                "user_id": row.get("user_id"),
                "source": row.get("source"),
                "model": row.get("model"),
                "title": row.get("title"),
                "session_started": row.get("session_started"),
                "vector_score": float(candidate["vector_score"]),
                "index_generation": candidate["generation_id"],
                "source_watermark": candidate["source_watermark"],
            })
        return output

    def _lexical_memory_overlay(
        self,
        query: str,
        *,
        tenant_id: str,
        user_id: str | None,
        minimum_trust: float,
        as_of: float,
        limit: int,
    ) -> list[dict[str, Any]]:
        if not (_table_exists(self.state, "memory_current") and _table_exists(self.state, "memory_claims")):
            return []
        terms = [part for part in query.lower().split() if len(part) >= 2][:8]
        if not terms:
            terms = [query.lower()]
        clauses = ["lower(c.subject||' '||c.predicate||' '||c.value_json) LIKE ?" for _ in terms]
        sql = """
            SELECT c.* FROM memory_current mc
            JOIN memory_claims c ON c.claim_id=mc.current_claim_id
            WHERE c.tenant_id=? AND c.status='ACTIVE' AND c.system_to IS NULL
              AND c.superseded_by IS NULL AND c.valid_from<=?
              AND (c.valid_to IS NULL OR c.valid_to>?) AND c.trust_score>=?
        """
        args: list[Any] = [tenant_id, as_of, as_of, minimum_trust]
        if user_id is not None:
            sql += " AND (c.user_id IS NULL OR c.user_id=?)"
            args.append(user_id)
        sql += " AND (" + " OR ".join(clauses) + ") LIMIT ?"
        args.extend([f"%{term}%" for term in terms])
        args.append(max(1, limit))
        output = []
        for row in self.state.execute(sql, args):
            output.append({
                "source_type": "memory_claim",
                "claim_id": row["claim_id"],
                "subject": row["subject"],
                "predicate": row["predicate"],
                "value": _json_loads(row["value_json"], row["value_json"]),
                "trust_score": row["trust_score"],
                "derived_from_untrusted": bool(row["derived_from_untrusted"]),
                "valid_from": row["valid_from"],
                "valid_to": row["valid_to"],
                "source_ref": row["source_ref"],
                "lexical_score": 1.0,
                "overlay": True,
            })
        return output

    def hybrid_search(
        self,
        query: str,
        *,
        tenant_id: str = "default",
        user_id: str | None = None,
        current_session_id: str | None = None,
        limit: int = 10,
        minimum_trust: float = 0.0,
        include_memory: bool = True,
        include_messages: bool = True,
    ) -> dict[str, Any]:
        now = time.time()
        trace_id = str(uuid.uuid4())
        vector_candidates: list[dict[str, Any]] = []
        metadata: dict[str, Any] = {"status": "DISABLED"}
        error = None
        try:
            vector_candidates, metadata = self._vector_candidates(
                query,
                source_type=None,
                tenant_id=tenant_id,
                user_id=user_id,
                limit=max(10, int(limit)),
                minimum_trust=minimum_trust,
            )
        except Exception as exc:
            error = f"{type(exc).__name__}: {exc}"
            metadata = {"status": "DEGRADED_SQL_FTS_ONLY", "error": error}

        memory_vector = self._revalidate_memory(
            vector_candidates,
            tenant_id=tenant_id,
            user_id=user_id,
            minimum_trust=minimum_trust,
            as_of=now,
        ) if include_memory else []
        message_vector = self._revalidate_messages(
            vector_candidates, current_session_id=current_session_id
        ) if include_messages else []
        lexical_memory = self._lexical_memory_overlay(
            query,
            tenant_id=tenant_id,
            user_id=user_id,
            minimum_trust=minimum_trust,
            as_of=now,
            limit=limit,
        ) if include_memory else []

        memory_by_id: dict[str, dict[str, Any]] = {}
        for item in lexical_memory:
            memory_by_id[str(item["claim_id"])] = item
        for item in memory_vector:
            key = str(item["claim_id"])
            current = memory_by_id.get(key, {})
            current.update(item)
            current["hybrid_score"] = max(
                float(current.get("lexical_score", 0.0)),
                (float(current.get("vector_score", -1.0)) + 1.0) / 2.0,
            )
            memory_by_id[key] = current
        for item in memory_by_id.values():
            item.setdefault("hybrid_score", float(item.get("lexical_score", 0.0)))
        memory_results = sorted(
            memory_by_id.values(), key=lambda item: item.get("hybrid_score", 0.0), reverse=True
        )[:limit]
        message_results = sorted(
            message_vector, key=lambda item: item.get("vector_score", -1.0), reverse=True
        )[: max(limit * 3, limit)]

        try:
            self.state.execute(
                """
                INSERT INTO retrieval_traces(
                  trace_id,query_hash,tenant_id,user_id,retrieval_mode,index_generation,
                  index_watermark,current_watermark,index_lag,vector_candidates,
                  lexical_candidates,selected_candidates,status,error,created_at
                ) VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)
                """,
                (
                    trace_id,
                    _sha256_text(query),
                    tenant_id,
                    user_id,
                    "HYBRID",
                    metadata.get("generation_id") or metadata.get("index_generation"),
                    int(metadata.get("source_watermark") or 0),
                    int(metadata.get("current_watermark") or self._max_outbox_watermark()),
                    int(metadata.get("lag") or 0),
                    len(vector_candidates),
                    len(lexical_memory),
                    len(memory_results) + len(message_results),
                    metadata.get("status", "UNKNOWN"),
                    error,
                    now,
                ),
            )
            self.state.commit()
        except Exception:
            pass

        return {
            "schema": VECTOR_SCHEMA_VERSION,
            "trace_id": trace_id,
            "status": metadata.get("status", "UNKNOWN"),
            "index_generation": metadata.get("generation_id") or metadata.get("index_generation"),
            "source_watermark": int(metadata.get("source_watermark") or 0),
            "current_watermark": int(metadata.get("current_watermark") or self._max_outbox_watermark()),
            "index_lag": int(metadata.get("lag") or 0),
            "memory_results": memory_results,
            "message_results": message_results,
            "fallback": "SQL_FTS" if metadata.get("status") != "READY" else None,
            "error": error,
        }


def initialize_vector_rag(
    *,
    config_path: str | Path,
    profile: EmbeddingProfile,
    state_db_path: str | Path | None = None,
    vector_db_path: str | Path | None = None,
    embedder: Any | None = None,
    reason: str = "embedding_configured",
) -> dict[str, Any]:
    with VectorIndexManager(
        state_db_path=state_db_path,
        config_path=config_path,
        profile=profile,
        embedder=embedder,
        vector_db_path=vector_db_path,
    ) as manager:
        report = manager.build_shadow_generation(reason=reason)
        return report.as_dict()


def sync_configured_vector_index(*, max_events: int = 200) -> dict[str, Any]:
    config = default_config_path()
    if not vector_enabled(config):
        return {"schema": VECTOR_SCHEMA_VERSION, "status": "DISABLED"}
    with VectorIndexManager(config_path=config) as manager:
        try:
            return manager.sync_once(max_events=max_events)
        except Exception as exc:
            try:
                active = manager.active_generation() if manager.vector_path.exists() else None
                manager._state_upsert(
                    status="DEGRADED_SQL_FTS_ONLY",
                    generation_id=str(active["generation_id"]) if active is not None else None,
                    source_watermark=int(active["source_watermark"] or 0) if active is not None else 0,
                    error=f"{type(exc).__name__}: {exc}"[:2000],
                )
            except Exception:
                pass
            return {
                "schema": VECTOR_SCHEMA_VERSION,
                "status": "DEGRADED_SQL_FTS_ONLY",
                "error": f"{type(exc).__name__}: {exc}",
            }


def hybrid_retrieve_configured(
    query: str,
    *,
    tenant_id: str = "default",
    user_id: str | None = None,
    current_session_id: str | None = None,
    limit: int = 10,
    minimum_trust: float = 0.0,
) -> dict[str, Any]:
    config = default_config_path()
    if not vector_enabled(config):
        return {
            "schema": VECTOR_SCHEMA_VERSION,
            "status": "DISABLED",
            "memory_results": [],
            "message_results": [],
            "source_watermark": 0,
            "current_watermark": 0,
            "index_lag": 0,
        }
    with VectorIndexManager(config_path=config) as manager:
        return manager.hybrid_search(
            query,
            tenant_id=tenant_id,
            user_id=user_id,
            current_session_id=current_session_id,
            limit=limit,
            minimum_trust=minimum_trust,
        )
