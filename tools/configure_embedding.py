#!/usr/bin/env python3
# ua-tool-license: PolyForm-Noncommercial-1.2.0
# Copyright (c) 2026 Jimmy Yang。本工具由 Jimmy Yang 編寫，納入 Universe Agent。授權：PolyForm Noncommercial 1.2.0。
from __future__ import annotations

"""Configure embedding and atomically establish the optional Vector RAG index.

LLM A.R. does not require an embedding model.  When the user configures one,
this command performs a real endpoint probe, writes the profile, builds a
shadow local vector database from Primary SQL, validates it, and only then
leaves the new generation active.  Build failure restores the previous config
and keeps the previous active generation usable.
"""

import argparse
import getpass
import json
import os
from pathlib import Path
import shutil
import tempfile
import time
from typing import Any
import sys

import yaml

PROJECT_ROOT = Path(__file__).resolve().parents[1]
if str(PROJECT_ROOT) not in sys.path:
    sys.path.insert(0, str(PROJECT_ROOT))

from llm_ar.embedding import (
    EmbeddingError,
    EmbeddingProfile,
    OpenAICompatibleEmbedder,
    normalize_base_url,
)
from llm_ar.vector_index import VectorIndexManager, VECTOR_SCHEMA_VERSION
from llm_ar.storage_pressure import resolve_policy_into_config, snapshot as storage_pressure_snapshot


def _load(path: Path) -> dict[str, Any]:
    if not path.exists():
        return {}
    return yaml.safe_load(path.read_text(encoding="utf-8")) or {}


def _atomic_write(path: Path, data: dict[str, Any]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    mode = path.stat().st_mode & 0o777 if path.exists() else 0o600
    fd, temp_name = tempfile.mkstemp(prefix=path.name + ".tmp-", dir=str(path.parent))
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as handle:
            yaml.safe_dump(data, handle, allow_unicode=True, sort_keys=False)
            handle.flush()
            os.fsync(handle.fileno())
        os.chmod(temp_name, mode)
        os.replace(temp_name, path)
    finally:
        try:
            os.unlink(temp_name)
        except FileNotFoundError:
            pass


def _status_path(config_path: Path) -> Path:
    return config_path.parent / ".vector_rag_status.json"


def _write_status(config_path: Path, payload: dict[str, Any]) -> None:
    path = _status_path(config_path)
    temp = path.with_name(path.name + f".tmp-{os.getpid()}")
    temp.write_text(json.dumps(payload, ensure_ascii=False, indent=2, sort_keys=True), encoding="utf-8")
    os.chmod(temp, 0o600)
    os.replace(temp, path)


def _profile_from_args(args: argparse.Namespace, data: dict[str, Any]) -> EmbeddingProfile:
    profile_name = args.profile or "default"
    old = ((data.get("embedding") or {}).get(profile_name) or {})
    default_url = old.get("base_url") or "http://127.0.0.1:8769/v1"
    if args.non_interactive:
        base_value = args.base_url or old.get("base_url")
        model_value = args.model or old.get("model")
        if args.api_key is not None:
            key_value = args.api_key
        else:
            key_value = old.get("api_key") or ""
    else:
        base_value = args.base_url or (
            input(f"Embedding Base URL [{default_url}]: ").strip() or default_url
        )
        model_default = old.get("model") or ""
        model_value = args.model or (
            input(f"Embedding API model ID [{model_default}]: ").strip() or model_default
        )
        if args.api_key is not None:
            key_value = args.api_key
        else:
            key_prompt = "API key（本機無需可留空；直接 Enter 沿用既有值）: "
            entered = getpass.getpass(key_prompt)
            key_value = entered if entered else str(old.get("api_key") or "")
    if not base_value:
        raise SystemExit("必須輸入 embedding Base URL")
    if not model_value:
        raise SystemExit("必須輸入 embedding model ID")

    provisional_dimensions = int(args.dimensions or old.get("dimensions") or 1)
    provisional = EmbeddingProfile(
        name=profile_name,
        provider="openai_compatible",
        base_url=normalize_base_url(str(base_value)),
        model=str(model_value),
        dimensions=provisional_dimensions,
        api_key=str(key_value or ""),
        timeout_seconds=float(args.timeout),
        batch_size=int(args.batch_size or old.get("batch_size") or 32),
        max_input_chars=int(args.max_input_chars or old.get("max_input_chars") or 24000),
    )
    # Probe once without trusting a previously stored dimension.  The probe
    # client needs a dimension contract, so request with a permissive temporary
    # client and parse the raw endpoint through the legacy-compatible path.
    import urllib.request
    payload = json.dumps({"model": provisional.model, "input": "LLM A.R. 0.3.4 embedding validation"}).encode("utf-8")
    headers = {"Content-Type": "application/json"}
    if provisional.api_key:
        headers["Authorization"] = "Bearer " + provisional.api_key
    request = urllib.request.Request(
        provisional.base_url.rstrip("/") + "/embeddings",
        data=payload,
        headers=headers,
        method="POST",
    )
    try:
        with urllib.request.urlopen(request, timeout=provisional.timeout_seconds) as response:
            result = json.load(response)
    except Exception as exc:
        raise EmbeddingError(f"embedding probe failed: {type(exc).__name__}: {exc}") from exc
    vector = ((result.get("data") or [{}])[0].get("embedding") or []) if isinstance(result, dict) else []
    if not isinstance(vector, list) or not vector:
        raise EmbeddingError("embedding probe response has no vector")
    actual_dimensions = len(vector)
    if args.dimensions and int(args.dimensions) != actual_dimensions:
        raise EmbeddingError(
            f"維度不符：指定 {args.dimensions}，實測 {actual_dimensions}"
        )
    return EmbeddingProfile(
        name=profile_name,
        provider="openai_compatible",
        base_url=provisional.base_url,
        model=provisional.model,
        dimensions=actual_dimensions,
        api_key=provisional.api_key,
        timeout_seconds=provisional.timeout_seconds,
        batch_size=provisional.batch_size,
        max_input_chars=provisional.max_input_chars,
    )


def _apply_profile_config(
    data: dict[str, Any],
    profile: EmbeddingProfile,
    *,
    vector_path: Path,
) -> dict[str, Any]:
    data = dict(data)
    embedding = dict(data.get("embedding") or {})
    embedding[profile.name] = {
        "provider": profile.provider,
        "base_url": profile.base_url,
        "model": profile.model,
        "dimensions": profile.dimensions,
        "api_key": profile.api_key,
        "verified": True,
        "timeout_seconds": profile.timeout_seconds,
        "batch_size": profile.batch_size,
        "max_input_chars": profile.max_input_chars,
        "profile_hash": profile.fingerprint,
        "schema": "llm-ar.embedding.v0.2.8",
    }
    data["embedding"] = embedding
    context = dict(data.get("context") or {})
    llm_ar = dict(context.get("llm_ar") or {})
    llm_ar["embedding_profile"] = profile.name
    llm_ar["event_controller_version"] = "0.2.8"
    context["llm_ar"] = llm_ar
    data["context"] = context
    data["vector_rag"] = {
        "enabled": True,
        "backend": "sqlite_local",
        "database_path": str(vector_path),
        "embedding_profile": profile.name,
        "index_memory_claims": True,
        "index_messages": True,
        "hybrid_retrieval": True,
        "hard_scope_sql_revalidation": True,
        "read_your_writes_overlay": True,
        "shadow_generation_rebuild": True,
        "background_sync_seconds": 30,
        "schema": VECTOR_SCHEMA_VERSION,
    }
    return data


def command_status(config_path: Path) -> int:
    data = _load(config_path)
    profile_name = (((data.get("context") or {}).get("llm_ar") or {}).get("embedding_profile")) or "default"
    row = ((data.get("embedding") or {}).get(profile_name) or {})
    print("LLM A.R. 0.3.4 Vector RAG 狀態")
    print(f"Config: {config_path}")
    print(f"Embedding profile: {profile_name}")
    print(f"Embedding configured: {bool(row and row.get('verified'))}")
    if not row or not row.get("verified"):
        print("Vector RAG: DISABLED（尚未設定 embedding；這是允許的狀態）")
        return 0
    try:
        profile = EmbeddingProfile.from_mapping(profile_name, row)
        with VectorIndexManager(
            state_db_path=config_path.parent / "state.db",
            config_path=config_path,
            profile=profile,
        ) as manager:
            print(json.dumps(manager.status(), ensure_ascii=False, indent=2, sort_keys=True))
        return 0
    except Exception as exc:
        print(f"Vector RAG status failed: {type(exc).__name__}: {exc}")
        return 2


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--config", type=Path, default=Path.home() / ".hermes/config.yaml")
    parser.add_argument("--profile", default="default")
    parser.add_argument("--base-url")
    parser.add_argument("--model")
    parser.add_argument("--api-key")
    parser.add_argument("--dimensions", type=int)
    parser.add_argument("--timeout", type=float, default=30.0)
    parser.add_argument("--batch-size", type=int, default=32)
    parser.add_argument("--max-input-chars", type=int, default=24000)
    parser.add_argument("--vector-db", type=Path)
    parser.add_argument("--non-interactive", action="store_true")
    parser.add_argument("--status", action="store_true")
    parser.add_argument("--rebuild", action="store_true")
    parser.add_argument("--sync", action="store_true")
    args = parser.parse_args()

    config_path = args.config.expanduser()
    if args.status:
        return command_status(config_path)

    if args.sync:
        data = _load(config_path)
        profile_name = (((data.get("context") or {}).get("llm_ar") or {}).get("embedding_profile")) or args.profile
        row = ((data.get("embedding") or {}).get(profile_name) or {})
        if not row or not row.get("verified"):
            print("SKIPPED: 尚未設定 embedding，Vector RAG 未啟用。")
            return 0
        profile = EmbeddingProfile.from_mapping(profile_name, row)
        with VectorIndexManager(
            state_db_path=config_path.parent / "state.db",
            config_path=config_path,
            profile=profile,
        ) as manager:
            print(json.dumps(manager.sync_once(max_events=500), ensure_ascii=False, indent=2, sort_keys=True))
        return 0

    old_data = _load(config_path)
    old_bytes = config_path.read_bytes() if config_path.exists() else None
    profile = _profile_from_args(args, old_data)
    vector_path = (args.vector_db or (config_path.parent / "vector" / "llm_ar_vector.db")).expanduser()
    new_data = _apply_profile_config(old_data, profile, vector_path=vector_path)

    backup = None
    if old_bytes is not None:
        backup = config_path.with_name(
            config_path.name + f".before_embedding_028_{time.strftime('%Y%m%d_%H%M%S')}.bak"
        )
        backup.write_bytes(old_bytes)
        os.chmod(backup, 0o600)

    _atomic_write(config_path, new_data)
    report_payload: dict[str, Any]
    try:
        resolve_policy_into_config(
            config_path, monitored_path=config_path.parent, create_reserve=True
        )
        pressure = storage_pressure_snapshot(config_path)
        print(
            f"Storage Pressure: SOFT=70% HARD=85% "
            f"level={pressure.level_name} hard_limit_bytes={pressure.hard_limit_bytes}"
        )
        with VectorIndexManager(
            state_db_path=config_path.parent / "state.db",
            config_path=config_path,
            profile=profile,
            vector_db_path=vector_path,
        ) as manager:
            current = manager.status()
            if (
                not args.rebuild
                and current.get("status") == "READY"
                and current.get("profile_hash") == profile.fingerprint
            ):
                sync = manager.sync_once(max_events=1000)
                report_payload = {"build": "REUSED_ACTIVE_GENERATION", "status": current, "sync": sync}
            else:
                report_payload = manager.build_shadow_generation(
                    reason="manual_rebuild" if args.rebuild else "embedding_configured"
                ).as_dict()
    except Exception as exc:
        # Restore the previous configuration. The vector manager never retires
        # the old active generation until the shadow generation passes verify.
        if old_bytes is None:
            try:
                config_path.unlink()
            except FileNotFoundError:
                pass
        else:
            restore = config_path.with_name(config_path.name + f".restore-{os.getpid()}")
            restore.write_bytes(old_bytes)
            os.chmod(restore, 0o600)
            os.replace(restore, config_path)
        failure = {
            "schema": VECTOR_SCHEMA_VERSION,
            "status": "FAILED_CONFIG_RESTORED",
            "error": f"{type(exc).__name__}: {exc}",
            "profile": profile.safe_metadata(),
            "backup": str(backup) if backup else None,
            "time": time.time(),
        }
        _write_status(config_path, failure)
        print(json.dumps(failure, ensure_ascii=False, indent=2, sort_keys=True))
        return 2

    success = {
        "schema": VECTOR_SCHEMA_VERSION,
        "status": "READY",
        "embedding": profile.safe_metadata(),
        "vector_index": report_payload,
        "config": str(config_path),
        "backup": str(backup) if backup else None,
        "time": time.time(),
    }
    _write_status(config_path, success)
    print("PASS: embedding 模型已驗證；初始向量資料庫已建立並完成原子切換。")
    print(f"模型：{profile.model}")
    print(f"維度：{profile.dimensions}")
    print(f"Endpoint：{profile.base_url}")
    print(f"Vector DB：{vector_path}")
    print(json.dumps(report_payload, ensure_ascii=False, indent=2, sort_keys=True))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
