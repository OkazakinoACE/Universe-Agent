from __future__ import annotations
import sqlite3

AR_SCHEMA_SQL = r"""
CREATE TABLE IF NOT EXISTS state_meta (key TEXT PRIMARY KEY, value TEXT);
CREATE TABLE IF NOT EXISTS requests (
  request_id TEXT PRIMARY KEY,
  session_id TEXT,
  message_id INTEGER,
  idempotency_key TEXT NOT NULL UNIQUE,
  state TEXT NOT NULL,
  version INTEGER NOT NULL DEFAULT 1,
  deadline REAL,
  cost_budget REAL,
  verifier_pass INTEGER NOT NULL DEFAULT 0,
  completion_evidence TEXT,
  created_at REAL NOT NULL DEFAULT (unixepoch('subsec')),
  updated_at REAL NOT NULL DEFAULT (unixepoch('subsec'))
);
CREATE TABLE IF NOT EXISTS outbox_events (
  event_id TEXT PRIMARY KEY,
  topic TEXT NOT NULL,
  aggregate_id TEXT NOT NULL,
  aggregate_version INTEGER NOT NULL DEFAULT 1,
  payload TEXT NOT NULL,
  schema_version TEXT NOT NULL,
  created_at REAL NOT NULL DEFAULT (unixepoch('subsec')),
  published_at REAL,
  lease_owner TEXT,
  lease_until REAL,
  publish_attempts INTEGER NOT NULL DEFAULT 0
);
CREATE INDEX IF NOT EXISTS idx_outbox_unpublished ON outbox_events(published_at, lease_until, created_at);
CREATE TABLE IF NOT EXISTS inbox_dedup (
  consumer TEXT NOT NULL,
  event_id TEXT NOT NULL,
  processed_at REAL NOT NULL DEFAULT (unixepoch('subsec')),
  result_hash TEXT,
  PRIMARY KEY(consumer, event_id)
);
CREATE TABLE IF NOT EXISTS model_attempts (
  attempt_id TEXT PRIMARY KEY,
  request_id TEXT,
  session_id TEXT,
  state TEXT NOT NULL,
  model_id TEXT,
  reservation_id TEXT,
  prompt_hash TEXT,
  response_hash TEXT,
  finish_reason TEXT,
  schema_valid INTEGER NOT NULL DEFAULT 0,
  policy_valid INTEGER NOT NULL DEFAULT 0,
  resource_phase TEXT,
  abort_reason TEXT,
  created_at REAL NOT NULL DEFAULT (unixepoch('subsec')),
  committed_at REAL
);
CREATE TABLE IF NOT EXISTS operations (
  operation_id TEXT PRIMARY KEY,
  request_id TEXT,
  job_id TEXT,
  model_attempt_id TEXT REFERENCES model_attempts(attempt_id),
  tool_name TEXT NOT NULL,
  idempotency_key TEXT NOT NULL UNIQUE,
  side_effect_guarantee TEXT NOT NULL CHECK(side_effect_guarantee IN (
    'CAS_SUPPORTED','IDEMPOTENCY_KEY','READBACK_IMMEDIATE','READBACK_DELAYED','READBACK_PASSIVE','NON_FENCED_EXTERNAL')),
  risk_class TEXT NOT NULL DEFAULT 'LOW',
  policy_decision TEXT,
  current_epoch INTEGER NOT NULL DEFAULT 1 CHECK(current_epoch > 0),
  status TEXT NOT NULL,
  created_at REAL NOT NULL DEFAULT (unixepoch('subsec')),
  updated_at REAL NOT NULL DEFAULT (unixepoch('subsec'))
);
CREATE TABLE IF NOT EXISTS attempt_validations (
  attempt_id TEXT PRIMARY KEY REFERENCES model_attempts(attempt_id),
  report_json TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS operation_dispatch (
  operation_id TEXT PRIMARY KEY REFERENCES operations(operation_id),
  input_hash TEXT NOT NULL,
  contract_hash TEXT NOT NULL,
  lease_owner TEXT,
  lease_until REAL,
  dispatch_epoch INTEGER NOT NULL DEFAULT 1,
  dispatched_at REAL,
  result_json TEXT,
  completed_at REAL
);
-- Phase 2: additive tables; existing rows and Phase 1 major remain intact.
CREATE TABLE IF NOT EXISTS reconciliation_runtime (
  reconciliation_id TEXT PRIMARY KEY REFERENCES reconciliations(reconciliation_id),
  lease_owner TEXT, lease_until REAL, epoch INTEGER NOT NULL DEFAULT 0,
  operation_epoch INTEGER NOT NULL
);
CREATE TABLE IF NOT EXISTS readback_bindings (
  operation_id TEXT PRIMARY KEY REFERENCES operations(operation_id),
  adapter_id TEXT NOT NULL, source_id TEXT NOT NULL,
  context_json TEXT NOT NULL, credential_ref TEXT,
  callback_ttl_seconds REAL NOT NULL DEFAULT 300
);
CREATE TABLE IF NOT EXISTS reconciliation_probes (
  probe_id TEXT PRIMARY KEY,
  reconciliation_id TEXT NOT NULL REFERENCES reconciliations(reconciliation_id),
  epoch INTEGER NOT NULL, observed_at REAL NOT NULL, evidence_json TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS reconciliation_callbacks (
  source_id TEXT NOT NULL, event_id TEXT NOT NULL, payload_hash TEXT NOT NULL,
  reconciliation_id TEXT NOT NULL REFERENCES reconciliations(reconciliation_id),
  received_at REAL NOT NULL, PRIMARY KEY(source_id,event_id)
);
CREATE TABLE IF NOT EXISTS resource_releases (
  resource_id TEXT PRIMARY KEY REFERENCES resource_ledgers(resource_id),
  checkpoint_id TEXT NOT NULL REFERENCES checkpoints(checkpoint_id),
  owner TEXT NOT NULL, epoch INTEGER NOT NULL DEFAULT 1,
  lease_until REAL NOT NULL, operation_id TEXT NOT NULL REFERENCES operations(operation_id)
);
CREATE TABLE IF NOT EXISTS capacity_evidence (
  attempt_id TEXT PRIMARY KEY REFERENCES model_attempts(attempt_id),
  evidence_json TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS tool_runs (
  tool_run_id TEXT PRIMARY KEY,
  operation_id TEXT NOT NULL REFERENCES operations(operation_id),
  attempt INTEGER NOT NULL,
  fence_epoch INTEGER NOT NULL,
  native_status TEXT NOT NULL,
  evidence_json TEXT,
  started_at REAL NOT NULL DEFAULT (unixepoch('subsec')),
  finished_at REAL,
  UNIQUE(operation_id, attempt)
);
CREATE TABLE IF NOT EXISTS jobs (
  job_id TEXT PRIMARY KEY,
  request_id TEXT,
  goal TEXT NOT NULL,
  state TEXT NOT NULL,
  version INTEGER NOT NULL DEFAULT 1,
  graph_epoch INTEGER NOT NULL DEFAULT 1,
  current_fencing_epoch INTEGER NOT NULL DEFAULT 1,
  current_step TEXT,
  deadline REAL,
  max_steps INTEGER,
  verifier_pass INTEGER NOT NULL DEFAULT 0,
  completion_evidence TEXT,
  created_at REAL NOT NULL DEFAULT (unixepoch('subsec')),
  updated_at REAL NOT NULL DEFAULT (unixepoch('subsec'))
);
CREATE TABLE IF NOT EXISTS job_leases (
  job_id TEXT NOT NULL REFERENCES jobs(job_id),
  epoch INTEGER NOT NULL CHECK(epoch > 0),
  owner TEXT NOT NULL,
  lease_until REAL NOT NULL,
  revoked_at REAL,
  PRIMARY KEY(job_id, epoch)
);
CREATE TABLE IF NOT EXISTS checkpoints (
  checkpoint_id TEXT PRIMARY KEY,
  job_id TEXT NOT NULL REFERENCES jobs(job_id),
  graph_epoch INTEGER NOT NULL,
  step TEXT,
  state_hash TEXT NOT NULL,
  payload TEXT NOT NULL,
  evidence_refs TEXT,
  credential_free INTEGER NOT NULL DEFAULT 1 CHECK(credential_free = 1),
  created_at REAL NOT NULL DEFAULT (unixepoch('subsec'))
);
CREATE TABLE IF NOT EXISTS resource_ledgers (
  resource_id TEXT PRIMARY KEY,
  job_id TEXT NOT NULL REFERENCES jobs(job_id),
  node_id TEXT,
  resource_type TEXT NOT NULL,
  handle TEXT NOT NULL,
  release_policy TEXT NOT NULL,
  owner TEXT NOT NULL,
  expires_at REAL,
  status TEXT NOT NULL DEFAULT 'HELD' CHECK(status IN ('HELD','RELEASING','RELEASED','RETAINED','FAILED_RELEASE')),
  release_evidence TEXT,
  updated_at REAL NOT NULL DEFAULT (unixepoch('subsec'))
);
CREATE INDEX IF NOT EXISTS idx_resource_job_status ON resource_ledgers(job_id, status);
CREATE TABLE IF NOT EXISTS reconciliations (
  reconciliation_id TEXT PRIMARY KEY,
  operation_id TEXT NOT NULL REFERENCES operations(operation_id),
  probe_type TEXT NOT NULL,
  state TEXT NOT NULL,
  probe_schedule TEXT,
  probe_count INTEGER NOT NULL DEFAULT 0,
  max_probes INTEGER NOT NULL DEFAULT 0,
  next_probe_at REAL,
  escalation_at REAL,
  callback_key TEXT,
  resolution TEXT,
  evidence TEXT,
  created_at REAL NOT NULL DEFAULT (unixepoch('subsec')),
  updated_at REAL NOT NULL DEFAULT (unixepoch('subsec'))
);
CREATE UNIQUE INDEX IF NOT EXISTS idx_reconciliation_callback ON reconciliations(callback_key) WHERE callback_key IS NOT NULL;
CREATE TABLE IF NOT EXISTS residual_effects (
  residual_id TEXT PRIMARY KEY,
  job_id TEXT NOT NULL REFERENCES jobs(job_id),
  operation_id TEXT NOT NULL REFERENCES operations(operation_id),
  effect_type TEXT NOT NULL CHECK(effect_type IN ('PARTIAL_WRITE','ORPHANED_RESOURCE','FAILED_COMPENSATION','INCONSISTENT_STATE')),
  external_resource_id TEXT,
  description TEXT NOT NULL,
  detected_at REAL NOT NULL DEFAULT (unixepoch('subsec')),
  resolution_state TEXT NOT NULL DEFAULT 'UNRESOLVED' CHECK(resolution_state IN ('UNRESOLVED','IN_PROGRESS','CLEARED','ACCEPTED_RISK')),
  owner TEXT NOT NULL,
  cleanup_deadline REAL,
  cleanup_evidence TEXT,
  resolved_at REAL,
  UNIQUE(job_id, operation_id, effect_type)
);
CREATE INDEX IF NOT EXISTS idx_residual_unresolved ON residual_effects(job_id, resolution_state);
CREATE TABLE IF NOT EXISTS memory_claims (
  claim_id TEXT PRIMARY KEY,
  tenant_id TEXT NOT NULL DEFAULT 'default',
  user_id TEXT,
  subject TEXT NOT NULL,
  predicate TEXT NOT NULL,
  value_json TEXT NOT NULL,
  scope_hash TEXT NOT NULL,
  valid_from REAL NOT NULL,
  valid_to REAL,
  system_from REAL NOT NULL DEFAULT (unixepoch('subsec')),
  system_to REAL,
  status TEXT NOT NULL CHECK(status IN ('ACTIVE','SUPERSEDED','CONFLICT','RETRACTED')),
  superseded_by TEXT REFERENCES memory_claims(claim_id),
  trust_level TEXT NOT NULL,
  trust_score REAL NOT NULL,
  derived_from_untrusted INTEGER NOT NULL DEFAULT 0,
  transformation_trust REAL,
  elevation_reason TEXT,
  lineage_chain TEXT NOT NULL DEFAULT '[]',
  source_ref TEXT,
  version INTEGER NOT NULL DEFAULT 1
);
CREATE INDEX IF NOT EXISTS idx_claim_current_gate ON memory_claims(tenant_id, subject, predicate, scope_hash, status, system_to, valid_to);
CREATE TABLE IF NOT EXISTS memory_current (
  tenant_id TEXT NOT NULL,
  subject TEXT NOT NULL,
  predicate TEXT NOT NULL,
  scope_hash TEXT NOT NULL,
  current_claim_id TEXT NOT NULL REFERENCES memory_claims(claim_id),
  version INTEGER NOT NULL,
  updated_at REAL NOT NULL DEFAULT (unixepoch('subsec')),
  PRIMARY KEY(tenant_id, subject, predicate, scope_hash)
);
CREATE TABLE IF NOT EXISTS memory_candidates (
  candidate_id TEXT PRIMARY KEY,
  tenant_id TEXT NOT NULL DEFAULT 'default',
  subject TEXT,
  predicate TEXT,
  raw_text TEXT NOT NULL,
  reason_codes TEXT NOT NULL,
  confidence REAL NOT NULL,
  source_ref TEXT,
  expires_at REAL NOT NULL,
  state TEXT NOT NULL DEFAULT 'PENDING',
  created_at REAL NOT NULL DEFAULT (unixepoch('subsec'))
);

CREATE TABLE IF NOT EXISTS memory_promotion_queue (
  queue_id TEXT PRIMARY KEY,
  idempotency_key TEXT NOT NULL UNIQUE,
  payload_json TEXT NOT NULL,
  state TEXT NOT NULL DEFAULT 'PENDING' CHECK(state IN ('PENDING','PROCESSING','COMPLETED','FAILED')),
  attempts INTEGER NOT NULL DEFAULT 0,
  last_error TEXT,
  created_at REAL NOT NULL DEFAULT (unixepoch('subsec')),
  updated_at REAL NOT NULL DEFAULT (unixepoch('subsec')),
  completed_at REAL
);
CREATE INDEX IF NOT EXISTS idx_memory_promotion_queue_pending
  ON memory_promotion_queue(state, created_at);

CREATE TABLE IF NOT EXISTS vector_index_state (
  index_name TEXT PRIMARY KEY,
  enabled INTEGER NOT NULL DEFAULT 0,
  backend TEXT NOT NULL DEFAULT 'sqlite_local',
  database_path TEXT,
  embedding_profile TEXT,
  profile_hash TEXT,
  model TEXT,
  dimensions INTEGER,
  active_generation TEXT,
  source_watermark INTEGER NOT NULL DEFAULT 0,
  status TEXT NOT NULL DEFAULT 'DISABLED',
  last_error TEXT,
  last_sync_at REAL,
  last_build_report TEXT,
  schema_version TEXT NOT NULL DEFAULT 'llm-ar.vector-rag.v0.2.8'
);
CREATE TABLE IF NOT EXISTS vector_index_jobs (
  job_id TEXT PRIMARY KEY,
  index_name TEXT NOT NULL DEFAULT 'default',
  job_type TEXT NOT NULL CHECK(job_type IN ('INITIAL_BUILD','REBUILD','INCREMENTAL_SYNC','VERIFY')),
  generation_id TEXT,
  status TEXT NOT NULL CHECK(status IN ('PENDING','RUNNING','COMPLETED','FAILED')),
  source_count INTEGER NOT NULL DEFAULT 0,
  chunk_count INTEGER NOT NULL DEFAULT 0,
  source_watermark INTEGER NOT NULL DEFAULT 0,
  report_json TEXT,
  error TEXT,
  started_at REAL NOT NULL,
  completed_at REAL
);
CREATE INDEX IF NOT EXISTS idx_vector_jobs_status ON vector_index_jobs(status, started_at);
CREATE TABLE IF NOT EXISTS retrieval_traces (
  trace_id TEXT PRIMARY KEY,
  query_hash TEXT NOT NULL,
  tenant_id TEXT NOT NULL DEFAULT 'default',
  user_id TEXT,
  retrieval_mode TEXT NOT NULL,
  index_generation TEXT,
  index_watermark INTEGER NOT NULL DEFAULT 0,
  current_watermark INTEGER NOT NULL DEFAULT 0,
  index_lag INTEGER NOT NULL DEFAULT 0,
  vector_candidates INTEGER NOT NULL DEFAULT 0,
  lexical_candidates INTEGER NOT NULL DEFAULT 0,
  selected_candidates INTEGER NOT NULL DEFAULT 0,
  status TEXT NOT NULL,
  error TEXT,
  created_at REAL NOT NULL DEFAULT (unixepoch('subsec'))
);
CREATE INDEX IF NOT EXISTS idx_retrieval_traces_created ON retrieval_traces(created_at DESC);
CREATE TABLE IF NOT EXISTS tool_registry_versions (
  tool_name TEXT NOT NULL,
  contract_version TEXT NOT NULL,
  registry_hash TEXT NOT NULL,
  contract_json TEXT NOT NULL,
  signature TEXT,
  active INTEGER NOT NULL DEFAULT 1,
  created_at REAL NOT NULL DEFAULT (unixepoch('subsec')),
  PRIMARY KEY(tool_name, contract_version)
);
CREATE TABLE IF NOT EXISTS model_capability_attestations (
  attestation_id TEXT PRIMARY KEY,
  instance_id TEXT NOT NULL,
  backend_type TEXT NOT NULL,
  model_revision TEXT,
  tokenizer_hash TEXT NOT NULL,
  max_total_tokens INTEGER NOT NULL,
  safe_input_tokens INTEGER NOT NULL,
  max_output_tokens INTEGER NOT NULL,
  concurrency_class TEXT,
  capabilities TEXT,
  issued_at REAL NOT NULL,
  expires_at REAL NOT NULL,
  signature TEXT
);
CREATE TABLE IF NOT EXISTS context_reservations (
  reservation_id TEXT PRIMARY KEY,
  request_id TEXT NOT NULL,
  attestation_id TEXT NOT NULL REFERENCES model_capability_attestations(attestation_id),
  token_quota INTEGER NOT NULL,
  slot INTEGER,
  issued_at REAL NOT NULL,
  expires_at REAL NOT NULL,
  state TEXT NOT NULL DEFAULT 'ACTIVE'
);
CREATE TABLE IF NOT EXISTS pressure_events (
  pressure_event_id TEXT PRIMARY KEY,
  trigger TEXT NOT NULL,
  arbitration_level INTEGER NOT NULL CHECK(arbitration_level BETWEEN 1 AND 10),
  shed_work TEXT,
  protected_work TEXT,
  policy_version TEXT NOT NULL,
  started_at REAL NOT NULL,
  recovered_at REAL
);
CREATE TRIGGER IF NOT EXISTS trg_job_no_unresolved_success
BEFORE UPDATE OF state ON jobs
WHEN NEW.state IN ('COMPLETED','FAILED_FINAL','CANCELLED') AND (
  EXISTS(SELECT 1 FROM operations WHERE job_id=NEW.job_id AND status NOT IN
    ('EXECUTED','RECONCILED','CONFIRMED_NOT_EXECUTED')) OR
  EXISTS(SELECT 1 FROM residual_effects WHERE job_id=NEW.job_id AND resolution_state <> 'CLEARED') OR
  EXISTS(SELECT 1 FROM resource_ledgers WHERE job_id=NEW.job_id AND status IN
    ('HELD','RELEASING','FAILED_RELEASE')))
BEGIN SELECT RAISE(ABORT, 'terminal state cannot hide unresolved work or resources'); END;
CREATE TRIGGER IF NOT EXISTS trg_operation_requires_committed_attempt
BEFORE INSERT ON operations
WHEN NEW.model_attempt_id IS NOT NULL AND COALESCE((SELECT state FROM model_attempts WHERE attempt_id=NEW.model_attempt_id),'') <> 'COMMITTED'
BEGIN SELECT RAISE(ABORT, 'operation requires COMMITTED model attempt'); END;
CREATE TRIGGER IF NOT EXISTS trg_completed_requires_verifier
BEFORE UPDATE OF state ON jobs
WHEN NEW.state='COMPLETED' AND (NEW.verifier_pass<>1 OR NEW.completion_evidence IS NULL)
BEGIN SELECT RAISE(ABORT, 'COMPLETED requires verifier evidence'); END;
CREATE TRIGGER IF NOT EXISTS trg_residual_terminal_requires_row
BEFORE UPDATE OF state ON jobs
WHEN NEW.state='FAILED_WITH_RESIDUAL_EFFECTS' AND NOT EXISTS(SELECT 1 FROM residual_effects r WHERE r.job_id=NEW.job_id AND r.resolution_state IN ('UNRESOLVED','IN_PROGRESS','ACCEPTED_RISK'))
BEGIN SELECT RAISE(ABORT, 'residual terminal requires residual_effects row'); END;
"""

def _table_exists(conn: sqlite3.Connection, table: str) -> bool:
    return conn.execute(
        "SELECT 1 FROM sqlite_master WHERE type='table' AND name=?", (table,)
    ).fetchone() is not None


def _ensure_message_outbox_triggers(conn: sqlite3.Connection) -> None:
    """Attach message projection events only after Hermes created messages.

    The triggers participate in the same Primary SQL transaction as the message
    change, so the vector consumer can never observe a message mutation without
    an Outbox record.  Existing rows are covered by the initial shadow build.
    """
    if not _table_exists(conn, "messages"):
        return
    conn.executescript(r"""
    CREATE TRIGGER IF NOT EXISTS llm_ar_message_vector_insert
    AFTER INSERT ON messages
    BEGIN
      INSERT INTO outbox_events(event_id,topic,aggregate_id,payload,schema_version)
      VALUES(lower(hex(randomblob(16))),'message.index.upsert',CAST(NEW.id AS TEXT),
             printf('{"message_id":%d}',NEW.id),'llm-ar/0.2.8');
    END;
    CREATE TRIGGER IF NOT EXISTS llm_ar_message_vector_update
    AFTER UPDATE OF session_id,role,content,active,compacted ON messages
    BEGIN
      INSERT INTO outbox_events(event_id,topic,aggregate_id,payload,schema_version)
      VALUES(lower(hex(randomblob(16))),'message.index.upsert',CAST(NEW.id AS TEXT),
             printf('{"message_id":%d}',NEW.id),'llm-ar/0.2.8');
    END;
    CREATE TRIGGER IF NOT EXISTS llm_ar_message_vector_delete
    AFTER DELETE ON messages
    BEGIN
      INSERT INTO outbox_events(event_id,topic,aggregate_id,payload,schema_version)
      VALUES(lower(hex(randomblob(16))),'message.index.delete',CAST(OLD.id AS TEXT),
             printf('{"message_id":%d}',OLD.id),'llm-ar/0.2.8');
    END;
    """)


# Phase 3 additive tables. Existing Phase 1/2 rows stay intact; majors remain 1.
AR_PHASE3_SCHEMA_SQL = r"""
CREATE TABLE IF NOT EXISTS task_steps (
  step_id TEXT PRIMARY KEY,
  session_id TEXT NOT NULL,
  scope TEXT NOT NULL,
  tool_name TEXT NOT NULL,
  semantic_key TEXT NOT NULL UNIQUE,
  input_hash TEXT NOT NULL,
  operation_id TEXT NOT NULL REFERENCES operations(operation_id),
  request_id TEXT,
  created_at REAL NOT NULL DEFAULT (unixepoch('subsec')),
  updated_at REAL NOT NULL DEFAULT (unixepoch('subsec'))
);
CREATE INDEX IF NOT EXISTS idx_task_steps_session_scope
  ON task_steps(session_id, scope, tool_name);
CREATE TABLE IF NOT EXISTS operation_call_aliases (
  session_id TEXT NOT NULL,
  scope TEXT NOT NULL,
  tool_call_id TEXT NOT NULL,
  operation_id TEXT NOT NULL REFERENCES operations(operation_id),
  input_hash TEXT NOT NULL,
  created_at REAL NOT NULL DEFAULT (unixepoch('subsec')),
  PRIMARY KEY(session_id, scope, tool_call_id)
);
CREATE TABLE IF NOT EXISTS policy_grants (
  grant_id TEXT PRIMARY KEY,
  principal TEXT NOT NULL,
  tool_name TEXT NOT NULL,
  approved_input_hash TEXT NOT NULL,
  scope TEXT NOT NULL,
  attempt_id TEXT NOT NULL,
  evidence_json TEXT NOT NULL,
  status TEXT NOT NULL DEFAULT 'ACTIVE' CHECK(status IN ('ACTIVE','REVOKED','CONSUMED')),
  created_at REAL NOT NULL DEFAULT (unixepoch('subsec')),
  expires_at REAL
);
CREATE UNIQUE INDEX IF NOT EXISTS idx_policy_grant_active
  ON policy_grants(principal, tool_name, approved_input_hash, scope)
  WHERE status='ACTIVE';
CREATE TABLE IF NOT EXISTS operation_children (
  child_operation_id TEXT PRIMARY KEY REFERENCES operations(operation_id),
  parent_operation_id TEXT NOT NULL REFERENCES operations(operation_id),
  nest_index INTEGER NOT NULL DEFAULT 0,
  created_at REAL NOT NULL DEFAULT (unixepoch('subsec'))
);
CREATE INDEX IF NOT EXISTS idx_operation_children_parent
  ON operation_children(parent_operation_id, nest_index);
CREATE TABLE IF NOT EXISTS memory_writer_leases (
  writer_id TEXT PRIMARY KEY CHECK(writer_id='authoritative'),
  lease_owner TEXT,
  lease_until REAL,
  epoch INTEGER NOT NULL DEFAULT 1
);
CREATE TABLE IF NOT EXISTS memory_backfill_runs (
  run_id TEXT PRIMARY KEY,
  source TEXT NOT NULL,
  status TEXT NOT NULL,
  backup_path TEXT,
  compared INTEGER NOT NULL DEFAULT 0,
  migrated INTEGER NOT NULL DEFAULT 0,
  skipped INTEGER NOT NULL DEFAULT 0,
  report_json TEXT,
  created_at REAL NOT NULL DEFAULT (unixepoch('subsec')),
  completed_at REAL
);
"""


# Ops hardening (AA-6): external idempotency ledger. Additive; major=1.
AR_OPS_SCHEMA_SQL = r"""
CREATE TABLE IF NOT EXISTS external_idempotency_keys (
  idempotency_key TEXT PRIMARY KEY,
  payload_hash TEXT NOT NULL,
  status TEXT NOT NULL CHECK(status IN ('IN_FLIGHT','COMPLETED','FAILED','UNKNOWN')),
  result_json TEXT,
  adapter_id TEXT NOT NULL,
  meta_json TEXT NOT NULL DEFAULT '{}',
  created_at REAL NOT NULL DEFAULT (unixepoch('subsec')),
  updated_at REAL NOT NULL DEFAULT (unixepoch('subsec'))
);
CREATE INDEX IF NOT EXISTS idx_external_idempotency_status
  ON external_idempotency_keys(status, updated_at);
"""


def ensure_ar_schema(conn: sqlite3.Connection) -> None:
    if _table_exists(conn, "state_meta"):
        row = conn.execute("SELECT value FROM state_meta WHERE key='llm_ar_reliability_schema_version'").fetchone()
        if row is not None and str(row[0]) != "1":
            raise sqlite3.DatabaseError("unsupported LLM-AR reliability schema major")
    if _table_exists(conn, "state_meta"):
        row = conn.execute("SELECT value FROM state_meta WHERE key='llm_ar_phase2_schema_version'").fetchone()
        if row is not None and str(row[0]) != "1":
            raise sqlite3.DatabaseError("unsupported LLM-AR Phase 2 schema major")
    if _table_exists(conn, "state_meta"):
        row = conn.execute("SELECT value FROM state_meta WHERE key='llm_ar_phase3_schema_version'").fetchone()
        if row is not None and str(row[0]) != "1":
            raise sqlite3.DatabaseError("unsupported LLM-AR Phase 3 schema major")
    if _table_exists(conn, "state_meta"):
        row = conn.execute("SELECT value FROM state_meta WHERE key='llm_ar_ops_schema_version'").fetchone()
        if row is not None and str(row[0]) != "1":
            raise sqlite3.DatabaseError("unsupported LLM-AR ops schema major")
    conn.executescript(AR_SCHEMA_SQL)
    conn.executescript(AR_PHASE3_SCHEMA_SQL)
    conn.executescript(AR_OPS_SCHEMA_SQL)
    conn.execute("INSERT OR REPLACE INTO state_meta(key,value) VALUES('llm_ar_phase2_schema_version','1')")
    conn.execute("INSERT OR REPLACE INTO state_meta(key,value) VALUES('llm_ar_phase3_schema_version','1')")
    conn.execute("INSERT OR REPLACE INTO state_meta(key,value) VALUES('llm_ar_ops_schema_version','1')")
    conn.execute("INSERT OR IGNORE INTO state_meta(key,value) VALUES('llm_ar_reliability_schema_version','1')")
    _ensure_message_outbox_triggers(conn)
    conn.execute("INSERT OR REPLACE INTO state_meta(key,value) VALUES('llm_ar_schema_version','0.3.4')")
    conn.commit()
