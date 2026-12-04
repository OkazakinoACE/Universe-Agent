from __future__ import annotations

import json
from pathlib import Path
import sqlite3
import sys

import yaml

from llm_ar.db import connect
from llm_ar.embedding import EmbeddingProfile
from llm_ar.memory import BitemporalMemoryStore
from llm_ar.vector_index import VectorIndexManager, vector_enabled


class SemanticFakeEmbedder:
    def __init__(self, profile: EmbeddingProfile, fail_on: str | None = None):
        self.profile = profile
        self.fail_on = fail_on

    def embed_texts(self, texts):
        vectors = []
        for raw in texts:
            text = str(raw).lower()
            if self.fail_on and self.fail_on in text:
                raise RuntimeError("synthetic embedding failure")
            vectors.append([
                3.0 if ("helmet" in text or "安全帽" in text) else 0.1,
                3.0 if ("database" in text or "資料庫" in text or "vector" in text) else 0.1,
                3.0 if ("telegram" in text or "bot" in text) else 0.1,
                3.0 if ("memory" in text or "記憶" in text or "claim" in text) else 0.1,
            ])
        return vectors


def profile(name="default", model="embed-v1"):
    return EmbeddingProfile(
        name=name,
        provider="openai_compatible",
        base_url="http://127.0.0.1:9999/v1",
        model=model,
        dimensions=4,
        api_key="secret-not-persisted-in-vector-db",
        batch_size=8,
    )


def make_primary(path: Path):
    raw = sqlite3.connect(path)
    raw.executescript(
        """
        CREATE TABLE sessions(
          id TEXT PRIMARY KEY,user_id TEXT,source TEXT,title TEXT,model TEXT,started_at REAL
        );
        CREATE TABLE messages(
          id INTEGER PRIMARY KEY AUTOINCREMENT,
          session_id TEXT NOT NULL,
          role TEXT NOT NULL,
          content TEXT,
          timestamp REAL NOT NULL,
          active INTEGER NOT NULL DEFAULT 1,
          compacted INTEGER NOT NULL DEFAULT 0
        );
        """
    )
    raw.commit()
    raw.close()
    conn = connect(path)
    return conn


def write_config(path: Path, p: EmbeddingProfile, vector_path: Path):
    data = {
        "embedding": {
            p.name: {
                "provider": p.provider,
                "base_url": p.base_url,
                "model": p.model,
                "dimensions": p.dimensions,
                "api_key": p.api_key,
                "verified": True,
                "batch_size": p.batch_size,
                "max_input_chars": p.max_input_chars,
                "schema": "llm-ar.embedding.v0.2.8",
            }
        },
        "context": {"llm_ar": {"embedding_profile": p.name}},
        "vector_rag": {
            "enabled": True,
            "backend": "sqlite_local",
            "database_path": str(vector_path),
            "embedding_profile": p.name,
            "schema": "llm-ar.vector-rag.v0.2.8",
        },
    }
    path.write_text(yaml.safe_dump(data, sort_keys=False), encoding="utf-8")


def test_embedding_is_optional_and_does_not_create_vector_db(tmp_path, monkeypatch):
    monkeypatch.setenv("HERMES_HOME", str(tmp_path / "home"))
    config = tmp_path / "home" / "config.yaml"
    config.parent.mkdir()
    config.write_text("context:\n  engine: llm_ar\n", encoding="utf-8")
    assert vector_enabled(config) is False
    assert not (tmp_path / "home" / "vector" / "llm_ar_vector.db").exists()


def test_configured_embedding_builds_initial_shadow_generation_and_hybrid_retrieval(tmp_path):
    state_path = tmp_path / "state.db"
    vector_path = tmp_path / "vector" / "llm_ar_vector.db"
    config = tmp_path / "config.yaml"
    conn = make_primary(state_path)
    conn.execute(
        "INSERT INTO sessions(id,user_id,source,title,model,started_at) VALUES('s1','u1','cli','Helmet work','a',1)"
    )
    conn.execute(
        "INSERT INTO messages(session_id,role,content,timestamp) VALUES('s1','user','My motorcycle helmet is ZEUS',2)"
    )
    conn.commit()
    memory = BitemporalMemoryStore(conn=conn)
    claim = memory.promote(
        tenant_id="default",
        user_id="u1",
        subject="equipment",
        predicate="helmet",
        value="ZEUS helmet",
    )
    p = profile()
    write_config(config, p, vector_path)
    manager = VectorIndexManager(
        state_conn=conn,
        config_path=config,
        profile=p,
        embedder=SemanticFakeEmbedder(p),
        vector_db_path=vector_path,
    )
    report = manager.build_shadow_generation(reason="test")
    assert report.state == "ACTIVE"
    assert vector_path.exists()
    active = manager.active_generation()
    assert active["generation_id"] == report.generation_id
    assert active["profile_hash"] == p.fingerprint
    assert active["document_count"] >= 2
    result = manager.hybrid_search(
        "motorcycle helmet", user_id="u1", current_session_id="other", limit=5
    )
    assert result["status"] == "READY"
    assert any(row["claim_id"] == claim for row in result["memory_results"])
    assert any(row["session_id"] == "s1" for row in result["message_results"])
    assert result["index_generation"] == report.generation_id
    trace = conn.execute("SELECT * FROM retrieval_traces WHERE trace_id=?", (result["trace_id"],)).fetchone()
    assert trace is not None
    manager.close()


def test_memory_supersede_and_retract_close_vector_projection(tmp_path):
    state_path = tmp_path / "state.db"
    vector_path = tmp_path / "vectors.db"
    config = tmp_path / "config.yaml"
    conn = make_primary(state_path)
    p = profile()
    write_config(config, p, vector_path)
    memory = BitemporalMemoryStore(conn=conn)
    old = memory.promote(subject="db", predicate="engine", value="old database")
    manager = VectorIndexManager(
        state_conn=conn,
        config_path=config,
        profile=p,
        embedder=SemanticFakeEmbedder(p),
        vector_db_path=vector_path,
    )
    manager.build_shadow_generation()
    new = memory.promote(subject="db", predicate="engine", value="new vector database")
    sync = manager.sync_once(max_events=100)
    assert sync["status"] in {"READY", "SYNCED", "CATCHING_UP"}
    active = manager.active_generation()["generation_id"]
    ids = {
        row[0]
        for row in manager.vector.execute(
            "SELECT DISTINCT source_id FROM vector_documents WHERE generation_id=? AND source_type='memory_claim'",
            (active,),
        )
    }
    assert new in ids
    assert old not in ids
    memory.retract_matching(text="new vector database")
    manager.sync_once(max_events=100)
    ids = {
        row[0]
        for row in manager.vector.execute(
            "SELECT DISTINCT source_id FROM vector_documents WHERE generation_id=? AND source_type='memory_claim'",
            (active,),
        )
    }
    assert new not in ids
    manager.close()


def test_message_outbox_trigger_drives_incremental_upsert_and_delete(tmp_path):
    state_path = tmp_path / "state.db"
    vector_path = tmp_path / "vectors.db"
    config = tmp_path / "config.yaml"
    conn = make_primary(state_path)
    p = profile()
    write_config(config, p, vector_path)
    manager = VectorIndexManager(
        state_conn=conn,
        config_path=config,
        profile=p,
        embedder=SemanticFakeEmbedder(p),
        vector_db_path=vector_path,
    )
    manager.build_shadow_generation()
    conn.execute(
        "INSERT INTO sessions(id,user_id,source,title,model,started_at) VALUES('s2','u2','telegram','Telegram setup','a',10)"
    )
    cur = conn.execute(
        "INSERT INTO messages(session_id,role,content,timestamp) VALUES('s2','user','telegram bot configuration',11)"
    )
    message_id = cur.lastrowid
    conn.commit()
    topic = conn.execute(
        "SELECT topic FROM outbox_events WHERE aggregate_id=? ORDER BY rowid DESC LIMIT 1",
        (str(message_id),),
    ).fetchone()[0]
    assert topic == "message.index.upsert"
    manager.sync_once(max_events=100)
    active = manager.active_generation()["generation_id"]
    assert manager.vector.execute(
        "SELECT 1 FROM vector_documents WHERE generation_id=? AND source_type='message' AND source_id=?",
        (active, str(message_id)),
    ).fetchone()
    conn.execute("UPDATE messages SET active=0 WHERE id=?", (message_id,))
    conn.commit()
    manager.sync_once(max_events=100)
    assert manager.vector.execute(
        "SELECT 1 FROM vector_documents WHERE generation_id=? AND source_type='message' AND source_id=?",
        (active, str(message_id)),
    ).fetchone() is None
    manager.close()


def test_query_time_sql_revalidation_blocks_stale_vector(tmp_path):
    state_path = tmp_path / "state.db"
    vector_path = tmp_path / "vectors.db"
    config = tmp_path / "config.yaml"
    conn = make_primary(state_path)
    p = profile()
    write_config(config, p, vector_path)
    memory = BitemporalMemoryStore(conn=conn)
    claim = memory.promote(subject="memory", predicate="note", value="helmet memory")
    manager = VectorIndexManager(
        state_conn=conn,
        config_path=config,
        profile=p,
        embedder=SemanticFakeEmbedder(p),
        vector_db_path=vector_path,
    )
    manager.build_shadow_generation()
    # Simulate an index lag/corrupt external writer: SQL truth changes without
    # consuming the projection event. Retrieval must still reject the vector.
    conn.execute("UPDATE memory_claims SET status='RETRACTED',system_to=99 WHERE claim_id=?", (claim,))
    conn.execute("DELETE FROM memory_current WHERE current_claim_id=?", (claim,))
    conn.commit()
    result = manager.hybrid_search("helmet memory", limit=5)
    assert all(row["claim_id"] != claim for row in result["memory_results"])
    manager.close()


def test_failed_incremental_embedding_keeps_previous_projection_and_watermark(tmp_path):
    state_path = tmp_path / "state.db"
    vector_path = tmp_path / "vectors.db"
    config = tmp_path / "config.yaml"
    conn = make_primary(state_path)
    conn.execute(
        "INSERT INTO sessions(id,user_id,source,title,model,started_at) VALUES('s3','u3','cli','Atomic update','a',1)"
    )
    cur = conn.execute(
        "INSERT INTO messages(session_id,role,content,timestamp) VALUES('s3','user','safe helmet memory',2)"
    )
    message_id = cur.lastrowid
    conn.commit()
    p = profile()
    write_config(config, p, vector_path)
    manager = VectorIndexManager(
        state_conn=conn,
        config_path=config,
        profile=p,
        embedder=SemanticFakeEmbedder(p),
        vector_db_path=vector_path,
    )
    manager.build_shadow_generation()
    manager.sync_once(max_events=100)  # consume the index-activated audit event
    active = manager.active_generation()
    generation = active["generation_id"]
    before_watermark = int(active["source_watermark"])
    before_content = manager.vector.execute(
        "SELECT content FROM vector_documents WHERE generation_id=? AND source_type='message' AND source_id=?",
        (generation, str(message_id)),
    ).fetchone()[0]
    conn.execute("UPDATE messages SET content='FAIL_EMBED replacement' WHERE id=?", (message_id,))
    conn.commit()
    manager.embedder = SemanticFakeEmbedder(p, fail_on="fail_embed")
    result = manager.sync_once(max_events=100)
    assert result["status"] == "DEGRADED_RETRYING"
    after = manager.active_generation()
    assert int(after["source_watermark"]) == before_watermark
    # Atomic reconcile: the old projection remains until the replacement
    # embedding is ready and can be committed in one derived-index transaction.
    after_content = manager.vector.execute(
        "SELECT content FROM vector_documents WHERE generation_id=? AND source_type='message' AND source_id=?",
        (generation, str(message_id)),
    ).fetchone()[0]
    assert after_content == before_content
    manager.close()


def test_profile_change_builds_new_generation_and_keeps_rollback_generation(tmp_path):
    state_path = tmp_path / "state.db"
    vector_path = tmp_path / "vectors.db"
    config = tmp_path / "config.yaml"
    conn = make_primary(state_path)
    BitemporalMemoryStore(conn=conn).promote(subject="db", predicate="kind", value="vector database")
    p1 = profile(model="embed-v1")
    write_config(config, p1, vector_path)
    manager1 = VectorIndexManager(
        state_conn=conn,
        config_path=config,
        profile=p1,
        embedder=SemanticFakeEmbedder(p1),
        vector_db_path=vector_path,
    )
    first = manager1.build_shadow_generation()
    manager1.close()
    p2 = profile(model="embed-v2")
    write_config(config, p2, vector_path)
    manager2 = VectorIndexManager(
        state_conn=conn,
        config_path=config,
        profile=p2,
        embedder=SemanticFakeEmbedder(p2),
        vector_db_path=vector_path,
    )
    second = manager2.build_shadow_generation(reason="model_changed")
    assert second.generation_id != first.generation_id
    states = {
        row["generation_id"]: row["state"]
        for row in manager2.vector.execute("SELECT generation_id,state FROM vector_generations")
    }
    assert states[second.generation_id] == "ACTIVE"
    assert states[first.generation_id] == "RETIRED"
    assert len(states) <= 2
    manager2.close()


def test_configure_embedding_cli_probes_and_creates_initial_vector_database(tmp_path):
    import http.server
    import subprocess
    import threading

    state_path = tmp_path / "state.db"
    vector_path = tmp_path / "vector" / "llm_ar_vector.db"
    config = tmp_path / "config.yaml"
    conn = make_primary(state_path)
    BitemporalMemoryStore(conn=conn).promote(
        tenant_id="default",
        user_id="u-cli",
        subject="memory",
        predicate="database",
        value="initial vector database",
    )
    conn.close()
    config.write_text("context:\n  llm_ar:\n    event_controller_version: 0.2.8\n", encoding="utf-8")

    class Handler(http.server.BaseHTTPRequestHandler):
        def do_POST(self):
            length = int(self.headers.get("Content-Length", "0"))
            payload = json.loads(self.rfile.read(length) or b"{}")
            values = payload.get("input", [])
            if isinstance(values, str):
                values = [values]
            data = []
            for index, value in enumerate(values):
                text = str(value).lower()
                data.append({
                    "index": index,
                    "embedding": [
                        2.0 if "vector" in text else 0.2,
                        2.0 if "database" in text else 0.2,
                        2.0 if "memory" in text else 0.2,
                        1.0,
                    ],
                })
            body = json.dumps({"object": "list", "data": data}).encode("utf-8")
            self.send_response(200)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

        def log_message(self, *_args):
            return

    server = http.server.ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        result = subprocess.run(
            [
                sys.executable,
                str(Path(__file__).resolve().parents[2] / "tools" / "configure_embedding.py"),
                "--non-interactive",
                "--config", str(config),
                "--base-url", f"http://127.0.0.1:{server.server_port}/v1",
                "--model", "embed-cli-test",
                "--dimensions", "4",
                "--vector-db", str(vector_path),
            ],
            text=True,
            capture_output=True,
            timeout=30,
        )
    finally:
        server.shutdown()
        thread.join(timeout=5)
        server.server_close()

    assert result.returncode == 0, result.stdout + result.stderr
    assert "初始向量資料庫已建立" in result.stdout
    assert vector_path.exists()
    configured = yaml.safe_load(config.read_text(encoding="utf-8"))
    assert configured["embedding"]["default"]["dimensions"] == 4
    assert configured["vector_rag"]["enabled"] is True
    db = sqlite3.connect(vector_path)
    try:
        active = db.execute(
            "SELECT state,model,dimensions,document_count FROM vector_generations WHERE state='ACTIVE'"
        ).fetchone()
        assert active is not None
        assert active[0] == "ACTIVE"
        assert active[1] == "embed-cli-test"
        assert active[2] == 4
        assert active[3] >= 1
    finally:
        db.close()
