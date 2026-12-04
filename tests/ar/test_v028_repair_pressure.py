from __future__ import annotations

from pathlib import Path
from types import SimpleNamespace
import sqlite3

import pytest
import yaml

from llm_ar.db import connect
from llm_ar.memory import BitemporalMemoryStore
from llm_ar.storage_pressure import (
    EMERGENCY_WATERMARK,
    HARD_WATERMARK,
    SOFT_WATERMARK,
    PressureSnapshot,
    StoragePressureDeferred,
    resolve_policy_into_config,
)
from llm_ar.embedding import EmbeddingProfile
from llm_ar.vector_index import VectorIndexManager

ROOT = Path(__file__).resolve().parents[2]


def pressure_snapshot(level=2, name="HARD"):
    return PressureSnapshot(
        policy_version="llm-ar.storage-pressure.v0.2.8",
        level=level,
        level_name=name,
        monitored_path="/tmp",
        volume_root="/",
        total_bytes=1000,
        available_bytes=100,
        used_bytes=900,
        used_ratio=0.90,
        total_inodes=10000,
        available_inodes=9000,
        soft_limit_bytes=700,
        hard_limit_bytes=850,
        emergency_limit_bytes=950,
        minimum_free_bytes=1,
        minimum_free_inodes=1,
        authoritative_reserve_bytes=8,
        reserve_present_bytes=8,
        checked_at=1.0,
    )


def test_watermark_defaults_resolve_to_live_volume_bytes(tmp_path, monkeypatch):
    class Stats:
        f_blocks = 1000
        f_frsize = 4096
        f_bavail = 200
        f_files = 10000
        f_favail = 9000
        f_ffree = 9000

    monkeypatch.setattr("llm_ar.storage_pressure.os.statvfs", lambda _path: Stats())
    config = tmp_path / "config.yaml"
    config.write_text("context:\n  llm_ar: {}\n", encoding="utf-8")
    resolved = resolve_policy_into_config(config, monitored_path=tmp_path, create_reserve=False)
    assert SOFT_WATERMARK == 0.70
    assert HARD_WATERMARK == 0.85
    assert EMERGENCY_WATERMARK == 0.95
    assert resolved["soft_limit_bytes"] == int(1000 * 4096 * 0.70)
    assert resolved["hard_limit_bytes"] == int(1000 * 4096 * 0.85)
    saved = yaml.safe_load(config.read_text(encoding="utf-8"))
    assert saved["storage_pressure"]["arbitration"]["hard"] == [
        "block_background_memory_promotion",
        "block_vector_rebuild",
        "block_vector_incremental_sync",
        "release_authoritative_reserve",
    ]
    assert "user_message_primary_sql" in saved["storage_pressure"]["arbitration"]["protected"]
    from llm_ar.storage_pressure import _arbitration_level
    assert _arbitration_level(1) == 6
    assert _arbitration_level(2) == 9
    assert _arbitration_level(3) == 10


def test_hard_pressure_defers_background_promotion_and_drains_later(tmp_path, monkeypatch):
    db = tmp_path / "state.db"
    conn = connect(db)
    store = BitemporalMemoryStore(conn=conn)

    def blocked(*_args, **_kwargs):
        snap = pressure_snapshot()
        raise StoragePressureDeferred("memory_promotion", snap)

    monkeypatch.setattr("llm_ar.memory.guard_background_work", blocked)
    result = store.promote(
        subject="profile", predicate="preference", value="traditional chinese", background=True
    )
    assert result.startswith("deferred:")
    assert conn.execute("SELECT COUNT(*) FROM memory_claims").fetchone()[0] == 0
    assert conn.execute("SELECT COUNT(*) FROM memory_promotion_queue WHERE state='PENDING'").fetchone()[0] == 1

    monkeypatch.setattr(
        "llm_ar.memory.guard_background_work",
        lambda *_args, **_kwargs: SimpleNamespace(level_name="NORMAL"),
    )
    drained = store.drain_deferred_promotions()
    assert drained["status"] == "DRAINED"
    assert drained["completed"] == 1
    assert conn.execute("SELECT COUNT(*) FROM memory_claims WHERE status='ACTIVE'").fetchone()[0] == 1
    assert conn.execute("SELECT COUNT(*) FROM memory_promotion_queue WHERE state='COMPLETED'").fetchone()[0] == 1


def test_foreground_promotion_remains_available_under_background_pressure(tmp_path, monkeypatch):
    conn = connect(tmp_path / "state.db")
    monkeypatch.setattr(
        "llm_ar.memory.guard_background_work",
        lambda *_args, **_kwargs: (_ for _ in ()).throw(
            StoragePressureDeferred("memory_promotion", pressure_snapshot())
        ),
    )
    claim = BitemporalMemoryStore(conn=conn).promote(
        subject="explicit", predicate="remember", value="authoritative", background=False
    )
    assert conn.execute("SELECT status FROM memory_claims WHERE claim_id=?", (claim,)).fetchone()[0] == "ACTIVE"


class FakeEmbedder:
    def __init__(self, p):
        self.profile = p

    def embed_texts(self, texts):
        return [[1.0, 0.5] for _ in texts]


def test_pressure_blocks_vector_initial_build_before_database_creation(tmp_path, monkeypatch):
    state = connect(tmp_path / "state.db")
    profile = EmbeddingProfile(
        name="default", provider="openai_compatible", base_url="http://127.0.0.1:9/v1",
        model="embed", dimensions=2, api_key="", batch_size=8,
    )
    config = tmp_path / "config.yaml"
    config.write_text("{}\n", encoding="utf-8")
    vector = tmp_path / "vector" / "llm_ar_vector.db"
    manager = VectorIndexManager(
        state_conn=state, config_path=config, profile=profile,
        embedder=FakeEmbedder(profile), vector_db_path=vector,
    )
    monkeypatch.setattr(
        "llm_ar.vector_index.guard_background_work",
        lambda *_args, **_kwargs: (_ for _ in ()).throw(
            StoragePressureDeferred("vector_initial_build", pressure_snapshot(1, "SOFT"))
        ),
    )
    with pytest.raises(StoragePressureDeferred):
        manager.build_shadow_generation()
    assert not vector.exists()
    manager.close()


def test_hard_pressure_returns_deferred_vector_sync(tmp_path, monkeypatch):
    state = connect(tmp_path / "state.db")
    profile = EmbeddingProfile(
        name="default", provider="openai_compatible", base_url="http://127.0.0.1:9/v1",
        model="embed", dimensions=2, api_key="", batch_size=8,
    )
    manager = VectorIndexManager(
        state_conn=state, config_path=tmp_path / "config.yaml", profile=profile,
        embedder=FakeEmbedder(profile), vector_db_path=tmp_path / "vectors.db",
    )
    monkeypatch.setattr(
        "llm_ar.vector_index.guard_background_work",
        lambda *_args, **_kwargs: (_ for _ in ()).throw(
            StoragePressureDeferred("vector_sync", pressure_snapshot())
        ),
    )
    result = manager.sync_once()
    assert result["status"] == "DEFERRED_PRESSURE"
    assert result["pressure_level"] == "HARD"
    manager.close()


def test_repair_update_recovers_quarantined_manifest_or_gateway_topology():
    installer = (ROOT / "tools/install_protected_macos.sh").read_text(encoding="utf-8")
    layout = (ROOT / "tools/protected_layout_lib.sh").read_text(encoding="utf-8")
    assert "/Library/Application Support/HermesAgent/LLM-AR-State" in layout
    assert "recover_from_manifest_candidates" in installer
    assert "recover_from_gateway_plist" in installer
    assert "programs/HermesLLMAR/install.plist" in installer
    assert "ai.hermes.gateway.plist" in installer
    assert "修復／更新無法驗證既有拓撲" in installer


def test_authoritative_message_path_invokes_pressure_reserve_guard():
    text = (ROOT / "hermes_state.py").read_text(encoding="utf-8")
    assert "prepare_authoritative_write" in text
    assert "release_authoritative_reserve" in text
    assert "agent.request.persisted" in text
    assert "user_message_primary_sql" in (ROOT / "llm_ar/storage_pressure.py").read_text(encoding="utf-8")


def test_llm_ar_top_level_package_is_in_setuptools_distribution():
    import tomllib

    data = tomllib.loads((ROOT / "pyproject.toml").read_text(encoding="utf-8"))
    include = data["tool"]["setuptools"]["packages"]["find"]["include"]
    assert "llm_ar" in include
    assert "llm_ar.*" in include
    assert (ROOT / "llm_ar/__init__.py").is_file()
    assert (ROOT / "llm_ar/storage_pressure.py").is_file()


def test_protected_installer_uses_venv_python_and_direct_llm_ar_import_smoke():
    installer = (ROOT / "tools/install_protected_macos.sh").read_text(encoding="utf-8")
    assert 'VENV_PY="$INSTALL_DIR/venv/bin/python"' in installer
    assert 'runtime_cmd "$VENV_PY" - "$RUNTIME_ROOT/config.yaml"' in installer
    assert "from llm_ar.storage_pressure import SOFT_WATERMARK, HARD_WATERMARK, snapshot" in installer
    assert "/usr/bin/env -u PYTHONPATH -u PYTHONHOME" in installer
    assert "PYTHONNOUSERSITE=1" in installer

