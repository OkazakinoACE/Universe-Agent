from __future__ import annotations

"""Local, rebuildable vector index schema.

Primary SQL remains the sole authority.  This sidecar database contains only
rebuildable projections and may be deleted/rebuilt without losing truth.
"""

import sqlite3

VECTOR_SCHEMA_SQL = r"""
CREATE TABLE IF NOT EXISTS vector_meta (
  key TEXT PRIMARY KEY,
  value TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS vector_generations (
  generation_id TEXT PRIMARY KEY,
  profile_name TEXT NOT NULL,
  profile_hash TEXT NOT NULL,
  provider TEXT NOT NULL,
  base_url TEXT NOT NULL,
  model TEXT NOT NULL,
  dimensions INTEGER NOT NULL CHECK(dimensions > 0),
  state TEXT NOT NULL CHECK(state IN ('BUILDING','ACTIVE','RETIRED','FAILED')),
  source_watermark INTEGER NOT NULL DEFAULT 0,
  document_count INTEGER NOT NULL DEFAULT 0,
  chunk_count INTEGER NOT NULL DEFAULT 0,
  build_report TEXT,
  error TEXT,
  created_at REAL NOT NULL DEFAULT (unixepoch('subsec')),
  activated_at REAL,
  retired_at REAL
);
CREATE UNIQUE INDEX IF NOT EXISTS idx_vector_one_active
  ON vector_generations(state) WHERE state='ACTIVE';
CREATE TABLE IF NOT EXISTS vector_documents (
  generation_id TEXT NOT NULL REFERENCES vector_generations(generation_id) ON DELETE CASCADE,
  source_type TEXT NOT NULL CHECK(source_type IN ('memory_claim','message')),
  source_id TEXT NOT NULL,
  source_version TEXT NOT NULL,
  chunk_index INTEGER NOT NULL,
  tenant_id TEXT NOT NULL DEFAULT 'default',
  user_id TEXT,
  session_id TEXT,
  subject TEXT,
  predicate TEXT,
  scope_hash TEXT,
  role TEXT,
  content TEXT NOT NULL,
  content_hash TEXT NOT NULL,
  vector_blob BLOB NOT NULL,
  dimensions INTEGER NOT NULL,
  vector_norm REAL NOT NULL,
  trust_score REAL,
  derived_from_untrusted INTEGER NOT NULL DEFAULT 0,
  valid_from REAL,
  valid_to REAL,
  system_from REAL,
  source_watermark INTEGER NOT NULL,
  indexed_at REAL NOT NULL DEFAULT (unixepoch('subsec')),
  PRIMARY KEY(generation_id, source_type, source_id, chunk_index)
);
CREATE INDEX IF NOT EXISTS idx_vector_docs_scope
  ON vector_documents(generation_id, source_type, tenant_id, user_id, source_id);
CREATE INDEX IF NOT EXISTS idx_vector_docs_session
  ON vector_documents(generation_id, source_type, session_id, source_id);
CREATE TABLE IF NOT EXISTS vector_event_receipts (
  generation_id TEXT NOT NULL REFERENCES vector_generations(generation_id) ON DELETE CASCADE,
  event_id TEXT NOT NULL,
  source_watermark INTEGER NOT NULL,
  processed_at REAL NOT NULL DEFAULT (unixepoch('subsec')),
  result TEXT,
  PRIMARY KEY(generation_id, event_id)
);
CREATE TABLE IF NOT EXISTS vector_dead_letters (
  generation_id TEXT NOT NULL,
  event_id TEXT NOT NULL,
  source_watermark INTEGER NOT NULL,
  topic TEXT NOT NULL,
  aggregate_id TEXT,
  attempts INTEGER NOT NULL DEFAULT 1,
  last_error TEXT NOT NULL,
  updated_at REAL NOT NULL DEFAULT (unixepoch('subsec')),
  PRIMARY KEY(generation_id, event_id)
);
"""


def ensure_vector_schema(conn: sqlite3.Connection) -> None:
    conn.executescript(VECTOR_SCHEMA_SQL)
    conn.execute(
        "INSERT OR REPLACE INTO vector_meta(key,value) VALUES('schema_version','0.2.8')"
    )
    conn.commit()
