#!/bin/zsh
# ua-tool-license: PolyForm-Noncommercial-1.2.0
# Copyright (c) 2026 Jimmy Yang。本工具由 Jimmy Yang 編寫，納入 Universe Agent。授權：PolyForm Noncommercial 1.2.0。
# BGE-M3 macOS Embedding Server — 單一 Command 選單
# Version 1.2.0
#
# 這個檔案同時是：安裝器、設定選單、啟停控制器與診斷工具。
# 第一次 Setup 時，才會在使用者的 Library 內建立必要的 Python runtime、設定與資料庫。
# Server 由 macOS launchd 管理；關閉 Terminal 不會停止，選單可隨時查看或停止。

set -u
set -o pipefail

APP_TITLE="BGE-M3 macOS Embedding Server"
APP_VERSION="1.2.0"
LABEL="com.local.bgem3.embedding"
DOMAIN="gui/$UID"
BASE_DIR="${BGE_M3_SERVER_HOME:-$HOME/Library/Application Support/BGE-M3-Embedding-Server}"
RUNTIME_DIR="$BASE_DIR/runtime"
CONFIG_FILE="$BASE_DIR/server.env"
DATA_DIR="$BASE_DIR/data"
VENV_DIR="$BASE_DIR/venv"
SERVER_FILE="$RUNTIME_DIR/server.py"
RUNNER_FILE="$RUNTIME_DIR/run-server"
PLIST_FILE="$RUNTIME_DIR/$LABEL.plist"
LOGIN_PLIST="$HOME/Library/LaunchAgents/$LABEL.plist"
LOG_DIR="$HOME/Library/Logs/BGE-M3-Embedding-Server"
CACHE_DIR="$HOME/Library/Caches/BGE-M3-Embedding-Server/huggingface"
MODEL_READY_FILE="$BASE_DIR/model-ready.json"
OUT_LOG="$LOG_DIR/server.out.log"
ERR_LOG="$LOG_DIR/server.err.log"

C_RESET=$'\033[0m'
C_BOLD=$'\033[1m'
C_GREEN=$'\033[32m'
C_YELLOW=$'\033[33m'
C_RED=$'\033[31m'
C_CYAN=$'\033[36m'

say()  { printf '%s\n' "$*"; }
ok()   { printf '%s✓%s %s\n' "$C_GREEN" "$C_RESET" "$*"; }
warn() { printf '%s!%s %s\n' "$C_YELLOW" "$C_RESET" "$*"; }
err()  { printf '%s✗%s %s\n' "$C_RED" "$C_RESET" "$*" >&2; }

header() {
  clear 2>/dev/null || true
  printf '%s%s%s\n' "$C_BOLD$C_CYAN" "$APP_TITLE" "$C_RESET"
  say "單一 Command｜Setup、Port、區網權限、launchd 背景服務、Hermes 連線"
  say "Version $APP_VERSION"
  say ""
}

pause_menu() {
  say ""
  printf '按 Enter 回到選單...'
  IFS= read -r _unused || true
}

lower() { printf '%s' "$1" | tr '[:upper:]' '[:lower:]'; }
shell_quote() { printf '%q' "$1"; }

xml_escape() {
  printf '%s' "$1" | sed \
    -e 's/&/\&amp;/g' \
    -e 's/</\&lt;/g' \
    -e 's/>/\&gt;/g' \
    -e 's/"/\&quot;/g' \
    -e "s/'/\\&apos;/g"
}

ensure_dirs() {
  mkdir -p "$RUNTIME_DIR" "$DATA_DIR" "$LOG_DIR" "$CACHE_DIR" "$HOME/Library/LaunchAgents"
  chmod 700 "$BASE_DIR" "$RUNTIME_DIR" "$DATA_DIR" 2>/dev/null || true
}

is_macos() { [ "$(uname -s 2>/dev/null || true)" = "Darwin" ]; }

find_python() {
  local candidate resolved
  for candidate in \
    /opt/homebrew/bin/python3.12 /usr/local/bin/python3.12 python3.12 \
    /opt/homebrew/bin/python3.13 /usr/local/bin/python3.13 python3.13 \
    /opt/homebrew/bin/python3.11 /usr/local/bin/python3.11 python3.11 \
    /opt/homebrew/bin/python3.10 /usr/local/bin/python3.10 python3.10 \
    python3; do
    if [ -x "$candidate" ]; then resolved="$candidate"; else resolved="$(command -v "$candidate" 2>/dev/null || true)"; fi
    [ -n "$resolved" ] || continue
    if "$resolved" -c 'import sys; raise SystemExit(0 if (3,10) <= sys.version_info[:2] <= (3,14) else 1)' >/dev/null 2>&1; then
      printf '%s\n' "$resolved"
      return 0
    fi
  done
  return 1
}

generate_api_key() {
  if command -v openssl >/dev/null 2>&1; then openssl rand -hex 24; return; fi
  local py
  py="$(find_python)" || return 1
  "$py" -c 'import secrets; print(secrets.token_hex(24))'
}

load_config() {
  [ -f "$CONFIG_FILE" ] || return 1
  set -a
  . "$CONFIG_FILE"
  set +a
}

config_or_default() {
  local key="$1" fallback="$2" value=""
  if load_config >/dev/null 2>&1; then eval "value=\${$key:-}"; fi
  if [ -n "$value" ]; then printf '%s\n' "$value"; else printf '%s\n' "$fallback"; fi
}

valid_port() {
  case "$1" in ''|*[!0-9]*) return 1 ;; esac
  [ "$1" -ge 1024 ] 2>/dev/null && [ "$1" -le 65535 ] 2>/dev/null
}

expand_user_path() {
  local value="$1"
  case "$value" in
    '~') value="$HOME" ;;
    '~/'*) value="$HOME/${value#\~/}" ;;
  esac
  printf '%s\n' "$value"
}

looks_like_local_model() {
  case "$1" in
    /*|./*|../*|'~'|'~/'*) return 0 ;;
  esac
  [ -e "$1" ]
}

validate_local_model_dir() {
  local model_dir="$1" py
  [ -d "$model_dir" ] || { err "本地模型資料夾不存在：$model_dir"; return 1; }
  [ -s "$model_dir/config.json" ] || {
    err "本地模型缺少 config.json：$model_dir/config.json"
    return 1
  }
  py="$(find_python)" || { err "無法使用 Python 驗證模型設定。"; return 1; }
  "$py" - "$model_dir/config.json" <<'__VALIDATE_MODEL_CONFIG_PY__'
import json, sys
path = sys.argv[1]
try:
    with open(path, encoding="utf-8") as f:
        data = json.load(f)
except Exception as exc:
    print(f"config.json 無法讀取：{exc}", file=sys.stderr)
    raise SystemExit(1)
model_type = data.get("model_type")
if not isinstance(model_type, str) or not model_type.strip():
    print("config.json 缺少有效的 model_type", file=sys.stderr)
    raise SystemExit(2)
print(model_type)
__VALIDATE_MODEL_CONFIG_PY__
}

validate_model_reference() {
  local value="$1" expanded model_type
  REPLY=""
  [ -n "$value" ] || { err "模型名稱不可空白。"; return 1; }
  if looks_like_local_model "$value"; then
    expanded="$(expand_user_path "$value")"
    model_type="$(validate_local_model_dir "$expanded")" || return 1
    REPLY="$expanded"
    ok "本地模型設定有效（model_type=${model_type}）。"
    return 0
  fi
  case "$value" in
    */*) REPLY="$value"; return 0 ;;
    *)
      err "模型必須是 Hugging Face Repo ID（例如 BAAI/bge-m3），或完整的本地模型路徑。"
      return 1
      ;;
  esac
}

set_config_value() {
  local key="$1" value="$2" tmp="$CONFIG_FILE.tmp.$$"
  [ -f "$CONFIG_FILE" ] || return 1
  awk -v key="$key" '$0 !~ ("^" key "=") { print }' "$CONFIG_FILE" > "$tmp" || return 1
  printf '%s=%s\n' "$key" "$(shell_quote "$value")" >> "$tmp"
  mv "$tmp" "$CONFIG_FILE"
  chmod 600 "$CONFIG_FILE"
}

port_pids() {
  local port="$1"
  command -v lsof >/dev/null 2>&1 || return 0
  lsof -nP -t -iTCP:"$port" -sTCP:LISTEN 2>/dev/null | sort -u
}

process_command() { ps -p "$1" -o command= 2>/dev/null || true; }

is_our_process() {
  local pid="$1" cmd
  cmd="$(process_command "$pid")"
  case "$cmd" in *"$SERVER_FILE"*|*"$RUNNER_FILE"*) return 0 ;; *) return 1 ;; esac
}

launchd_loaded() {
  command -v launchctl >/dev/null 2>&1 || return 1
  launchctl print "$DOMAIN/$LABEL" >/dev/null 2>&1
}

launchd_pid() {
  launchd_loaded || return 1
  launchctl print "$DOMAIN/$LABEL" 2>/dev/null | awk '/^[[:space:]]*pid = / {print $3; exit}'
}

launchd_state() {
  launchd_loaded || { printf 'not-loaded\n'; return; }
  local state
  state="$(launchctl print "$DOMAIN/$LABEL" 2>/dev/null | awk -F'= ' '/^[[:space:]]*state = / {print $2; exit}')"
  [ -n "$state" ] && printf '%s\n' "$state" || printf 'loaded\n'
}


launchd_last_exit_code() {
  launchd_loaded || return 1
  launchctl print "$DOMAIN/$LABEL" 2>/dev/null | awk -F'= ' '/^[[:space:]]*last exit code = / {print $2; exit}'
}

health_ready() {
  load_config >/dev/null 2>&1 || return 1
  curl --max-time 1 -fsS "http://127.0.0.1:$PORT/health" >/dev/null 2>&1
}

write_server_payload() {
  ensure_dirs
  cat > "$SERVER_FILE" <<'__BGE_M3_SERVER_PY__'
from __future__ import annotations

import asyncio
import hashlib
import json
import logging
import os
import platform
import secrets
import sqlite3
import threading
import time
import uuid
from contextlib import asynccontextmanager
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Literal

import numpy as np
import psutil
import torch
import uvicorn
from fastapi import Depends, FastAPI, Header, HTTPException, Request, status
from fastapi.middleware.cors import CORSMiddleware
from pydantic import BaseModel, Field, field_validator

LOG = logging.getLogger("bge_m3_server")
logging.basicConfig(
    level=os.getenv("LOG_LEVEL", "INFO").upper(),
    format="%(asctime)s %(levelname)s %(name)s: %(message)s",
)


def env_bool(name: str, default: bool = False) -> bool:
    value = os.getenv(name)
    if value is None:
        return default
    return value.strip().lower() in {"1", "true", "yes", "on"}


def utc_now() -> str:
    return datetime.now(timezone.utc).isoformat()


def safe_json(value: Any) -> Any:
    if isinstance(value, np.ndarray):
        return value.tolist()
    if isinstance(value, np.generic):
        return value.item()
    if isinstance(value, dict):
        return {str(k): safe_json(v) for k, v in value.items()}
    if isinstance(value, (list, tuple)):
        return [safe_json(v) for v in value]
    return value


@dataclass(frozen=True)
class Settings:
    model_name: str = os.getenv("MODEL_NAME", "BAAI/bge-m3")
    model_resolved_path: str = os.getenv("MODEL_RESOLVED_PATH", "").strip()
    model_alias: str = os.getenv("MODEL_ALIAS", "bge-m3")
    backend: str = os.getenv("EMBEDDING_BACKEND", "sentence-transformers").strip().lower()
    device: str = os.getenv("DEVICE", "auto").strip().lower()
    host: str = os.getenv("HOST", "127.0.0.1")
    port: int = int(os.getenv("PORT", "8769"))
    api_key: str = os.getenv("API_KEY", "")
    max_length: int = int(os.getenv("MAX_LENGTH", "2048"))
    batch_size: int = int(os.getenv("BATCH_SIZE", "4"))
    max_batch_items: int = int(os.getenv("MAX_BATCH_ITEMS", "64"))
    max_input_chars: int = int(os.getenv("MAX_INPUT_CHARS", "200000"))
    max_request_mb: int = int(os.getenv("MAX_REQUEST_MB", "16"))
    inference_concurrency: int = int(os.getenv("INFERENCE_CONCURRENCY", "1"))
    normalize_embeddings: bool = env_bool("NORMALIZE_EMBEDDINGS", True)
    database_path: str = os.getenv(
        "DATABASE_PATH",
        str(Path.home() / "Library/Application Support/BGE-M3-Embedding-Server/data/vectors.sqlite3"),
    )
    model_cache_dir: str = os.getenv(
        "MODEL_CACHE_DIR",
        str(Path.home() / "Library/Caches/BGE-M3-Embedding-Server/huggingface"),
    )
    enable_docs: bool = env_bool("ENABLE_DOCS", True)
    allow_origins: str = os.getenv("ALLOW_ORIGINS", "")


SETTINGS = Settings()

if SETTINGS.backend not in {"sentence-transformers", "flagembedding"}:
    raise RuntimeError("EMBEDDING_BACKEND must be sentence-transformers or flagembedding")
if not 1 <= SETTINGS.port <= 65535:
    raise RuntimeError("PORT must be between 1 and 65535")
if SETTINGS.host not in {"127.0.0.1", "0.0.0.0", "::1", "::"}:
    LOG.warning("Custom HOST=%s is in use", SETTINGS.host)
if SETTINGS.host in {"0.0.0.0", "::"} and not SETTINGS.api_key:
    raise RuntimeError("LAN mode requires a non-empty API_KEY")

os.environ.setdefault("PYTORCH_ENABLE_MPS_FALLBACK", "1")
os.environ.setdefault("HF_HOME", SETTINGS.model_cache_dir)
os.environ.setdefault("TOKENIZERS_PARALLELISM", "false")


class EmbeddingsRequest(BaseModel):
    input: str | list[str]
    model: str | None = None
    encoding_format: Literal["float"] = "float"
    dimensions: int | None = None
    user: str | None = None


class HybridEmbeddingsRequest(BaseModel):
    input: str | list[str]
    return_sparse: bool = True
    return_colbert: bool = False
    max_length: int | None = None


class ChunkRequest(BaseModel):
    text: str
    chunk_tokens: int = Field(default=512, ge=32, le=8192)
    overlap_tokens: int = Field(default=64, ge=0, le=4096)
    min_chars: int = Field(default=1, ge=0)

    @field_validator("overlap_tokens")
    @classmethod
    def validate_overlap(cls, value: int, info: Any) -> int:
        chunk_tokens = info.data.get("chunk_tokens", 512)
        if value >= chunk_tokens:
            raise ValueError("overlap_tokens must be smaller than chunk_tokens")
        return value


class DocumentInput(BaseModel):
    id: str | None = None
    text: str
    metadata: dict[str, Any] = Field(default_factory=dict)


class IndexUpsertRequest(BaseModel):
    namespace: str = Field(default="default", min_length=1, max_length=128)
    documents: list[DocumentInput] = Field(min_length=1, max_length=128)
    chunk: bool = True
    chunk_tokens: int = Field(default=512, ge=32, le=8192)
    overlap_tokens: int = Field(default=64, ge=0, le=4096)

    @field_validator("namespace")
    @classmethod
    def validate_namespace(cls, value: str) -> str:
        allowed = set("abcdefghijklmnopqrstuvwxyzABCDEFGHIJKLMNOPQRSTUVWXYZ0123456789-_.")
        if any(ch not in allowed for ch in value):
            raise ValueError("namespace may only contain letters, numbers, -, _, and .")
        return value

    @field_validator("overlap_tokens")
    @classmethod
    def validate_overlap(cls, value: int, info: Any) -> int:
        chunk_tokens = info.data.get("chunk_tokens", 512)
        if value >= chunk_tokens:
            raise ValueError("overlap_tokens must be smaller than chunk_tokens")
        return value


class IndexSearchRequest(BaseModel):
    namespace: str = Field(default="default", min_length=1, max_length=128)
    query: str
    top_k: int = Field(default=5, ge=1, le=100)
    min_score: float = Field(default=-1.0, ge=-1.0, le=1.0)
    metadata_filter: dict[str, Any] | None = None


class AnalyzeRequest(BaseModel):
    texts: list[str] = Field(min_length=1, max_length=32)
    include_similarity_matrix: bool = True


class EmbeddingService:
    def __init__(self, settings: Settings):
        self.settings = settings
        self.model: Any = None
        self.tokenizer: Any = None
        self.device = "cpu"
        self.dimension: int | None = None
        self.loaded_at: str | None = None
        self.load_seconds: float | None = None
        self._inference_lock = threading.RLock()

    def resolve_device(self) -> str:
        requested = self.settings.device
        if requested != "auto":
            return requested
        if torch.backends.mps.is_available():
            return "mps"
        if torch.cuda.is_available():
            return "cuda"
        return "cpu"

    def load(self) -> None:
        start = time.perf_counter()
        Path(self.settings.model_cache_dir).mkdir(parents=True, exist_ok=True)
        self.device = self.resolve_device()
        model_source = self.settings.model_resolved_path or self.settings.model_name
        if self.settings.model_resolved_path and not Path(self.settings.model_resolved_path).is_dir():
            raise RuntimeError(
                f"MODEL_RESOLVED_PATH does not exist: {self.settings.model_resolved_path}. "
                "Run Setup / 更新 again."
            )
        LOG.info(
            "Loading model=%s resolved=%s backend=%s device=%s",
            self.settings.model_name,
            model_source,
            self.settings.backend,
            self.device,
        )

        if self.settings.backend == "sentence-transformers":
            from sentence_transformers import SentenceTransformer

            self.model = SentenceTransformer(
                model_source,
                device=self.device,
                cache_folder=self.settings.model_cache_dir,
                local_files_only=bool(self.settings.model_resolved_path),
            )
            self.model.max_seq_length = self.settings.max_length
            self.tokenizer = self.model.tokenizer
        else:
            try:
                from FlagEmbedding import BGEM3FlagModel
            except ImportError as exc:
                raise RuntimeError(
                    "FlagEmbedding backend selected but optional dependencies are not installed"
                ) from exc
            # FlagEmbedding's macOS/MPS path varies by release; CPU is the conservative route.
            if self.device == "mps":
                LOG.warning("FlagEmbedding backend uses CPU on macOS for compatibility")
                self.device = "cpu"
            self.model = BGEM3FlagModel(
                model_source,
                use_fp16=self.device == "cuda",
            )
            self.tokenizer = getattr(self.model, "tokenizer", None)

        probe = self.embed(["BGE-M3 server readiness probe"])
        self.dimension = int(probe.shape[1])
        self.loaded_at = utc_now()
        self.load_seconds = round(time.perf_counter() - start, 3)
        LOG.info("Model ready: dimension=%s load_seconds=%s", self.dimension, self.load_seconds)

    def _validate_texts(self, texts: list[str]) -> None:
        if not texts:
            raise ValueError("input must not be empty")
        if len(texts) > self.settings.max_batch_items:
            raise ValueError(f"too many inputs; max={self.settings.max_batch_items}")
        total_chars = sum(len(text) for text in texts)
        if total_chars > self.settings.max_input_chars:
            raise ValueError(f"input too large; max total characters={self.settings.max_input_chars}")
        if any(not isinstance(text, str) or not text.strip() for text in texts):
            raise ValueError("each input must be a non-empty string")

    def count_tokens(self, texts: list[str]) -> int:
        if self.tokenizer is None:
            return sum(max(1, len(text) // 4) for text in texts)
        total = 0
        for text in texts:
            try:
                ids = self.tokenizer(text, add_special_tokens=True, truncation=False)["input_ids"]
                total += len(ids)
            except Exception:
                total += max(1, len(text) // 4)
        return total

    def embed(self, texts: list[str]) -> np.ndarray:
        self._validate_texts(texts)
        with self._inference_lock:
            if self.settings.backend == "sentence-transformers":
                output = self.model.encode(
                    texts,
                    batch_size=min(self.settings.batch_size, len(texts)),
                    normalize_embeddings=self.settings.normalize_embeddings,
                    convert_to_numpy=True,
                    show_progress_bar=False,
                )
            else:
                result = self.model.encode(
                    texts,
                    batch_size=min(self.settings.batch_size, len(texts)),
                    max_length=self.settings.max_length,
                    return_dense=True,
                    return_sparse=False,
                    return_colbert_vecs=False,
                )
                output = result["dense_vecs"]

        vectors = np.asarray(output, dtype=np.float32)
        if vectors.ndim == 1:
            vectors = vectors.reshape(1, -1)
        if self.settings.normalize_embeddings:
            norms = np.linalg.norm(vectors, axis=1, keepdims=True)
            vectors = vectors / np.clip(norms, 1e-12, None)
        return vectors

    def embed_hybrid(
        self,
        texts: list[str],
        return_sparse: bool,
        return_colbert: bool,
        max_length: int | None,
    ) -> dict[str, Any]:
        if self.settings.backend != "flagembedding":
            raise RuntimeError("hybrid endpoint requires EMBEDDING_BACKEND=flagembedding")
        self._validate_texts(texts)
        with self._inference_lock:
            result = self.model.encode(
                texts,
                batch_size=min(self.settings.batch_size, len(texts)),
                max_length=max_length or self.settings.max_length,
                return_dense=True,
                return_sparse=return_sparse,
                return_colbert_vecs=return_colbert,
            )
        dense = np.asarray(result["dense_vecs"], dtype=np.float32)
        if self.settings.normalize_embeddings:
            dense /= np.clip(np.linalg.norm(dense, axis=1, keepdims=True), 1e-12, None)
        result["dense_vecs"] = dense
        if return_sparse and "lexical_weights" in result:
            try:
                result["lexical_weights_tokens"] = self.model.convert_id_to_token(
                    result["lexical_weights"]
                )
            except Exception:
                pass
        return safe_json(result)

    def chunk_text(
        self,
        text: str,
        chunk_tokens: int,
        overlap_tokens: int,
        min_chars: int = 1,
    ) -> list[dict[str, Any]]:
        if not text.strip():
            return []
        if overlap_tokens >= chunk_tokens:
            raise ValueError("overlap_tokens must be smaller than chunk_tokens")

        if self.tokenizer is not None:
            try:
                encoded = self.tokenizer(
                    text,
                    add_special_tokens=False,
                    return_offsets_mapping=True,
                    truncation=False,
                )
                offsets = encoded.get("offset_mapping")
                input_ids = encoded.get("input_ids", [])
                if offsets and len(offsets) == len(input_ids):
                    chunks: list[dict[str, Any]] = []
                    step = chunk_tokens - overlap_tokens
                    for idx, start_token in enumerate(range(0, len(input_ids), step)):
                        end_token = min(start_token + chunk_tokens, len(input_ids))
                        if start_token >= end_token:
                            break
                        char_start = int(offsets[start_token][0])
                        char_end = int(offsets[end_token - 1][1])
                        piece = text[char_start:char_end].strip()
                        if len(piece) >= min_chars:
                            chunks.append(
                                {
                                    "index": idx,
                                    "text": piece,
                                    "token_start": start_token,
                                    "token_end": end_token,
                                    "token_count": end_token - start_token,
                                    "char_start": char_start,
                                    "char_end": char_end,
                                }
                            )
                        if end_token >= len(input_ids):
                            break
                    if chunks:
                        return chunks
            except Exception as exc:
                LOG.warning("Tokenizer offset chunking failed; using character fallback: %s", exc)

        # Conservative fallback: roughly 3 CJK/4 Latin characters per token.
        chars_per_token = 3
        chunk_chars = max(96, chunk_tokens * chars_per_token)
        overlap_chars = overlap_tokens * chars_per_token
        step_chars = max(1, chunk_chars - overlap_chars)
        chunks = []
        for idx, start in enumerate(range(0, len(text), step_chars)):
            end = min(start + chunk_chars, len(text))
            piece = text[start:end].strip()
            if len(piece) >= min_chars:
                chunks.append(
                    {
                        "index": idx,
                        "text": piece,
                        "token_start": None,
                        "token_end": None,
                        "token_count": max(1, len(piece) // chars_per_token),
                        "char_start": start,
                        "char_end": end,
                    }
                )
            if end >= len(text):
                break
        return chunks


class VectorStore:
    def __init__(self, path: str):
        self.path = Path(path).expanduser()
        self._write_lock = threading.RLock()

    def connect(self) -> sqlite3.Connection:
        conn = sqlite3.connect(self.path, timeout=30, isolation_level=None)
        conn.row_factory = sqlite3.Row
        conn.execute("PRAGMA journal_mode=WAL")
        conn.execute("PRAGMA synchronous=NORMAL")
        conn.execute("PRAGMA busy_timeout=30000")
        return conn

    def initialize(self) -> None:
        self.path.parent.mkdir(parents=True, exist_ok=True)
        with self.connect() as conn:
            conn.execute(
                """
                CREATE TABLE IF NOT EXISTS embeddings (
                    namespace TEXT NOT NULL,
                    item_id TEXT NOT NULL,
                    document_id TEXT NOT NULL,
                    chunk_index INTEGER NOT NULL,
                    text TEXT NOT NULL,
                    metadata_json TEXT NOT NULL,
                    vector BLOB NOT NULL,
                    dimension INTEGER NOT NULL,
                    model TEXT NOT NULL,
                    created_at TEXT NOT NULL,
                    updated_at TEXT NOT NULL,
                    PRIMARY KEY (namespace, item_id)
                )
                """
            )
            conn.execute(
                "CREATE INDEX IF NOT EXISTS idx_embeddings_namespace ON embeddings(namespace)"
            )
            conn.execute(
                "CREATE INDEX IF NOT EXISTS idx_embeddings_document ON embeddings(namespace, document_id)"
            )

    def upsert(self, rows: list[dict[str, Any]]) -> int:
        if not rows:
            return 0
        with self._write_lock, self.connect() as conn:
            conn.execute("BEGIN IMMEDIATE")
            try:
                conn.executemany(
                    """
                    INSERT INTO embeddings (
                        namespace, item_id, document_id, chunk_index, text,
                        metadata_json, vector, dimension, model, created_at, updated_at
                    ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                    ON CONFLICT(namespace, item_id) DO UPDATE SET
                        document_id=excluded.document_id,
                        chunk_index=excluded.chunk_index,
                        text=excluded.text,
                        metadata_json=excluded.metadata_json,
                        vector=excluded.vector,
                        dimension=excluded.dimension,
                        model=excluded.model,
                        updated_at=excluded.updated_at
                    """,
                    [
                        (
                            row["namespace"],
                            row["item_id"],
                            row["document_id"],
                            row["chunk_index"],
                            row["text"],
                            json.dumps(row["metadata"], ensure_ascii=False, separators=(",", ":")),
                            np.asarray(row["vector"], dtype=np.float32).tobytes(),
                            int(len(row["vector"])),
                            row["model"],
                            row["created_at"],
                            row["updated_at"],
                        )
                        for row in rows
                    ],
                )
                conn.execute("COMMIT")
            except Exception:
                conn.execute("ROLLBACK")
                raise
        return len(rows)

    def search(
        self,
        namespace: str,
        query_vector: np.ndarray,
        top_k: int,
        min_score: float,
        metadata_filter: dict[str, Any] | None,
    ) -> list[dict[str, Any]]:
        with self.connect() as conn:
            rows = conn.execute(
                """
                SELECT item_id, document_id, chunk_index, text, metadata_json,
                       vector, dimension, model, created_at, updated_at
                FROM embeddings WHERE namespace=?
                """,
                (namespace,),
            ).fetchall()

        scored: list[dict[str, Any]] = []
        query = np.asarray(query_vector, dtype=np.float32)
        query /= max(float(np.linalg.norm(query)), 1e-12)
        for row in rows:
            metadata = json.loads(row["metadata_json"])
            if metadata_filter and any(metadata.get(k) != v for k, v in metadata_filter.items()):
                continue
            vector = np.frombuffer(row["vector"], dtype=np.float32)
            if vector.shape[0] != query.shape[0]:
                continue
            score = float(np.dot(query, vector) / max(float(np.linalg.norm(vector)), 1e-12))
            if score < min_score:
                continue
            scored.append(
                {
                    "score": score,
                    "item_id": row["item_id"],
                    "document_id": row["document_id"],
                    "chunk_index": row["chunk_index"],
                    "text": row["text"],
                    "metadata": metadata,
                    "model": row["model"],
                    "created_at": row["created_at"],
                    "updated_at": row["updated_at"],
                }
            )
        scored.sort(key=lambda item: item["score"], reverse=True)
        return scored[:top_k]

    def stats(self) -> dict[str, Any]:
        with self.connect() as conn:
            total = conn.execute("SELECT COUNT(*) FROM embeddings").fetchone()[0]
            namespaces = [
                {"namespace": row[0], "items": row[1]}
                for row in conn.execute(
                    "SELECT namespace, COUNT(*) FROM embeddings GROUP BY namespace ORDER BY namespace"
                ).fetchall()
            ]
            page_count = conn.execute("PRAGMA page_count").fetchone()[0]
            page_size = conn.execute("PRAGMA page_size").fetchone()[0]
        return {
            "database_path": str(self.path),
            "total_items": total,
            "namespaces": namespaces,
            "database_bytes": int(page_count * page_size),
        }

    def delete_namespace(self, namespace: str) -> int:
        with self._write_lock, self.connect() as conn:
            cursor = conn.execute("DELETE FROM embeddings WHERE namespace=?", (namespace,))
            return int(cursor.rowcount)


SERVICE = EmbeddingService(SETTINGS)
STORE = VectorStore(SETTINGS.database_path)
INFERENCE_SEMAPHORE = asyncio.Semaphore(max(1, SETTINGS.inference_concurrency))


@asynccontextmanager
async def lifespan(_: FastAPI):
    STORE.initialize()
    await asyncio.to_thread(SERVICE.load)
    yield


app = FastAPI(
    title="BGE-M3 macOS Embedding Server",
    version="1.1.0",
    docs_url="/docs" if SETTINGS.enable_docs else None,
    redoc_url="/redoc" if SETTINGS.enable_docs else None,
    lifespan=lifespan,
)

if SETTINGS.allow_origins.strip():
    origins = [item.strip() for item in SETTINGS.allow_origins.split(",") if item.strip()]
    app.add_middleware(
        CORSMiddleware,
        allow_origins=origins,
        allow_credentials=False,
        allow_methods=["GET", "POST", "DELETE"],
        allow_headers=["Authorization", "Content-Type", "X-API-Key"],
    )


@app.middleware("http")
async def request_size_limit(request: Request, call_next: Any):
    content_length = request.headers.get("content-length")
    if content_length:
        try:
            if int(content_length) > SETTINGS.max_request_mb * 1024 * 1024:
                raise HTTPException(status_code=413, detail="request body too large")
        except ValueError:
            raise HTTPException(status_code=400, detail="invalid Content-Length")
    return await call_next(request)


def require_api_key(
    authorization: str | None = Header(default=None),
    x_api_key: str | None = Header(default=None),
) -> None:
    if not SETTINGS.api_key:
        return
    candidate = x_api_key or ""
    if authorization and authorization.lower().startswith("bearer "):
        candidate = authorization[7:].strip()
    if not candidate or not secrets.compare_digest(candidate, SETTINGS.api_key):
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="invalid or missing API key",
        )


def normalize_input(value: str | list[str]) -> list[str]:
    return [value] if isinstance(value, str) else value


@app.get("/")
async def root() -> dict[str, Any]:
    return {
        "name": "BGE-M3 macOS Embedding Server",
        "status": "ok",
        "docs": "/docs" if SETTINGS.enable_docs else None,
        "openai_embeddings_endpoint": "/v1/embeddings",
    }


@app.get("/health")
async def health() -> dict[str, Any]:
    process = psutil.Process(os.getpid())
    database_stats = STORE.stats()
    # /health is intentionally unauthenticated, so do not expose the user's home path.
    database_stats.pop("database_path", None)
    return {
        "ok": SERVICE.model is not None,
        "status": "ready" if SERVICE.model is not None else "loading",
        "model": SETTINGS.model_name,
        "model_alias": SETTINGS.model_alias,
        "backend": SETTINGS.backend,
        "device": SERVICE.device,
        "dimension": SERVICE.dimension,
        "max_length": SETTINGS.max_length,
        "normalized": SETTINGS.normalize_embeddings,
        "loaded_at": SERVICE.loaded_at,
        "load_seconds": SERVICE.load_seconds,
        "pid": os.getpid(),
        "rss_bytes": process.memory_info().rss,
        "platform": platform.platform(),
        "torch": torch.__version__,
        "mps_available": bool(torch.backends.mps.is_available()),
        "database": database_stats,
    }


@app.get("/v1/models")
async def models() -> dict[str, Any]:
    return {
        "object": "list",
        "data": [
            {
                "id": SETTINGS.model_alias,
                "object": "model",
                "created": 0,
                "owned_by": "local",
                "source": SETTINGS.model_name,
                "dimension": SERVICE.dimension,
                "max_sequence_length": SETTINGS.max_length,
                "backend": SETTINGS.backend,
            }
        ],
    }


@app.post("/v1/embeddings", dependencies=[Depends(require_api_key)])
async def embeddings(payload: EmbeddingsRequest) -> dict[str, Any]:
    if payload.dimensions not in {None, SERVICE.dimension}:
        raise HTTPException(
            status_code=400,
            detail=f"dimensions override is not supported; model dimension={SERVICE.dimension}",
        )
    texts = normalize_input(payload.input)
    started = time.perf_counter()
    try:
        async with INFERENCE_SEMAPHORE:
            vectors = await asyncio.to_thread(SERVICE.embed, texts)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    prompt_tokens = SERVICE.count_tokens(texts)
    return {
        "object": "list",
        "data": [
            {"object": "embedding", "index": index, "embedding": vector.tolist()}
            for index, vector in enumerate(vectors)
        ],
        "model": SETTINGS.model_alias,
        "usage": {"prompt_tokens": prompt_tokens, "total_tokens": prompt_tokens},
        "server": {
            "backend": SETTINGS.backend,
            "device": SERVICE.device,
            "elapsed_ms": round((time.perf_counter() - started) * 1000, 2),
            "normalized": SETTINGS.normalize_embeddings,
        },
    }


@app.post("/v1/embeddings/hybrid", dependencies=[Depends(require_api_key)])
async def hybrid_embeddings(payload: HybridEmbeddingsRequest) -> dict[str, Any]:
    texts = normalize_input(payload.input)
    try:
        async with INFERENCE_SEMAPHORE:
            result = await asyncio.to_thread(
                SERVICE.embed_hybrid,
                texts,
                payload.return_sparse,
                payload.return_colbert,
                payload.max_length,
            )
    except (ValueError, RuntimeError) as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    return {"model": SETTINGS.model_alias, "backend": SETTINGS.backend, "data": result}


@app.post("/v1/chunk", dependencies=[Depends(require_api_key)])
async def chunk(payload: ChunkRequest) -> dict[str, Any]:
    chunks = await asyncio.to_thread(
        SERVICE.chunk_text,
        payload.text,
        payload.chunk_tokens,
        payload.overlap_tokens,
        payload.min_chars,
    )
    return {
        "model": SETTINGS.model_alias,
        "chunk_tokens": payload.chunk_tokens,
        "overlap_tokens": payload.overlap_tokens,
        "chunks": chunks,
        "count": len(chunks),
    }


@app.post("/v1/analyze", dependencies=[Depends(require_api_key)])
async def analyze(payload: AnalyzeRequest) -> dict[str, Any]:
    async with INFERENCE_SEMAPHORE:
        vectors = await asyncio.to_thread(SERVICE.embed, payload.texts)
    norms = np.linalg.norm(vectors, axis=1)
    response: dict[str, Any] = {
        "model": SETTINGS.model_alias,
        "dimension": int(vectors.shape[1]),
        "count": int(vectors.shape[0]),
        "norms": norms.astype(float).tolist(),
        "mean": vectors.mean(axis=0).astype(float).tolist(),
        "variance_mean": float(vectors.var(axis=0).mean()),
    }
    if payload.include_similarity_matrix:
        response["cosine_similarity"] = (vectors @ vectors.T).astype(float).tolist()
    return response


@app.post("/v1/index/upsert", dependencies=[Depends(require_api_key)])
async def index_upsert(payload: IndexUpsertRequest) -> dict[str, Any]:
    prepared: list[dict[str, Any]] = []
    for document_index, document in enumerate(payload.documents):
        document_id = document.id or hashlib.sha256(document.text.encode("utf-8")).hexdigest()[:24]
        chunks = (
            SERVICE.chunk_text(
                document.text,
                payload.chunk_tokens,
                payload.overlap_tokens,
            )
            if payload.chunk
            else [
                {
                    "index": 0,
                    "text": document.text,
                    "token_count": SERVICE.count_tokens([document.text]),
                    "char_start": 0,
                    "char_end": len(document.text),
                }
            ]
        )
        for chunk_info in chunks:
            text = chunk_info["text"]
            item_seed = f"{payload.namespace}\0{document_id}\0{chunk_info['index']}\0{text}"
            item_id = str(uuid.uuid5(uuid.NAMESPACE_URL, item_seed))
            metadata = dict(document.metadata)
            metadata.update(
                {
                    "source_document_index": document_index,
                    "token_count": chunk_info.get("token_count"),
                    "char_start": chunk_info.get("char_start"),
                    "char_end": chunk_info.get("char_end"),
                }
            )
            prepared.append(
                {
                    "namespace": payload.namespace,
                    "item_id": item_id,
                    "document_id": document_id,
                    "chunk_index": int(chunk_info["index"]),
                    "text": text,
                    "metadata": metadata,
                }
            )

    if len(prepared) > SETTINGS.max_batch_items * 32:
        raise HTTPException(
            status_code=400,
            detail=f"too many generated chunks; max={SETTINGS.max_batch_items * 32}",
        )

    # Embed in controlled batches to avoid excessive unified-memory spikes.
    vectors: list[np.ndarray] = []
    for start in range(0, len(prepared), SETTINGS.max_batch_items):
        batch = prepared[start : start + SETTINGS.max_batch_items]
        async with INFERENCE_SEMAPHORE:
            encoded = await asyncio.to_thread(SERVICE.embed, [item["text"] for item in batch])
        vectors.extend(encoded)

    now = utc_now()
    rows = []
    for item, vector in zip(prepared, vectors, strict=True):
        rows.append(
            {
                **item,
                "vector": vector,
                "model": SETTINGS.model_alias,
                "created_at": now,
                "updated_at": now,
            }
        )
    written = await asyncio.to_thread(STORE.upsert, rows)
    return {
        "ok": True,
        "namespace": payload.namespace,
        "documents": len(payload.documents),
        "chunks_upserted": written,
        "model": SETTINGS.model_alias,
        "dimension": SERVICE.dimension,
    }


@app.post("/v1/index/search", dependencies=[Depends(require_api_key)])
async def index_search(payload: IndexSearchRequest) -> dict[str, Any]:
    async with INFERENCE_SEMAPHORE:
        vector = (await asyncio.to_thread(SERVICE.embed, [payload.query]))[0]
    results = await asyncio.to_thread(
        STORE.search,
        payload.namespace,
        vector,
        payload.top_k,
        payload.min_score,
        payload.metadata_filter,
    )
    return {
        "namespace": payload.namespace,
        "query": payload.query,
        "top_k": payload.top_k,
        "count": len(results),
        "results": results,
    }


@app.get("/v1/index/stats", dependencies=[Depends(require_api_key)])
async def index_stats() -> dict[str, Any]:
    return STORE.stats()


@app.delete("/v1/index/{namespace}", dependencies=[Depends(require_api_key)])
async def index_delete(namespace: str, confirm: str = "") -> dict[str, Any]:
    if confirm != "DELETE":
        raise HTTPException(status_code=400, detail="query parameter confirm=DELETE is required")
    deleted = await asyncio.to_thread(STORE.delete_namespace, namespace)
    return {"ok": True, "namespace": namespace, "deleted": deleted}


if __name__ == "__main__":
    uvicorn.run(
        app,
        host=SETTINGS.host,
        port=SETTINGS.port,
        log_level=os.getenv("UVICORN_LOG_LEVEL", "info"),
        workers=1,
        access_log=env_bool("ACCESS_LOG", True),
        timeout_keep_alive=30,
    )
__BGE_M3_SERVER_PY__
  chmod 600 "$SERVER_FILE"
}

write_runner() {
  ensure_dirs
  cat > "$RUNNER_FILE" <<'__BGE_RUNNER__'
#!/bin/zsh
set -u
set -o pipefail
BASE_DIR="${BGE_M3_SERVER_HOME:-$HOME/Library/Application Support/BGE-M3-Embedding-Server}"
CONFIG_FILE="$BASE_DIR/server.env"
VENV_DIR="$BASE_DIR/venv"
SERVER_FILE="$BASE_DIR/runtime/server.py"
[ -f "$CONFIG_FILE" ] || { print -u2 "Missing config: $CONFIG_FILE"; exit 78; }
[ -x "$VENV_DIR/bin/python" ] || { print -u2 "Missing venv: $VENV_DIR"; exit 78; }
[ -f "$SERVER_FILE" ] || { print -u2 "Missing server: $SERVER_FILE"; exit 78; }
set -a
. "$CONFIG_FILE"
set +a
export PYTHONUNBUFFERED=1
export PYTORCH_ENABLE_MPS_FALLBACK=1
export TOKENIZERS_PARALLELISM=false
export HF_HUB_DISABLE_TELEMETRY=1
cd "$BASE_DIR/runtime"
exec "$VENV_DIR/bin/python" "$SERVER_FILE"
__BGE_RUNNER__
  chmod 700 "$RUNNER_FILE"
}

write_plist() {
  ensure_dirs
  local runner_xml runtime_xml out_xml err_xml
  runner_xml="$(xml_escape "$RUNNER_FILE")"
  runtime_xml="$(xml_escape "$RUNTIME_DIR")"
  out_xml="$(xml_escape "$OUT_LOG")"
  err_xml="$(xml_escape "$ERR_LOG")"
  cat > "$PLIST_FILE" <<EOF
<?xml version="1.0" encoding="UTF-8"?>
<!DOCTYPE plist PUBLIC "-//Apple//DTD PLIST 1.0//EN" "http://www.apple.com/DTDs/PropertyList-1.0.dtd">
<plist version="1.0">
<dict>
  <key>Label</key><string>$LABEL</string>
  <key>ProgramArguments</key><array><string>$runner_xml</string></array>
  <key>WorkingDirectory</key><string>$runtime_xml</string>
  <key>RunAtLoad</key><true/>
  <key>KeepAlive</key><false/>
  <key>ThrottleInterval</key><integer>15</integer>
  <key>ProcessType</key><string>Interactive</string>
  <key>StandardOutPath</key><string>$out_xml</string>
  <key>StandardErrorPath</key><string>$err_xml</string>
</dict>
</plist>
EOF
  chmod 600 "$PLIST_FILE"
  if command -v plutil >/dev/null 2>&1; then plutil -lint "$PLIST_FILE" >/dev/null || { err "launchd plist 格式錯誤。"; return 1; }; fi
  if [ -f "$LOGIN_PLIST" ]; then cp "$PLIST_FILE" "$LOGIN_PLIST"; chmod 644 "$LOGIN_PLIST"; fi
}

install_runtime_files() {
  write_server_payload || return 1
  write_runner || return 1
  write_plist || return 1
  ok "內部 Runtime 已更新：$RUNTIME_DIR"
}

configure_server() {
  ensure_dirs
  local old_model old_alias old_port old_host old_key old_device old_max old_batch old_db
  local model alias access host port device_choice device max_length batch_size api_key db_path
  local pids unrelated pid tmp answer

  old_model="$(config_or_default MODEL_NAME 'BAAI/bge-m3')"
  old_alias="$(config_or_default MODEL_ALIAS 'bge-m3')"
  old_port="$(config_or_default PORT '8769')"
  old_host="$(config_or_default HOST '127.0.0.1')"
  old_key="$(config_or_default API_KEY '')"
  old_device="$(config_or_default DEVICE 'auto')"
  old_max="$(config_or_default MAX_LENGTH '2048')"
  old_batch="$(config_or_default BATCH_SIZE '4')"
  old_db="$(config_or_default DATABASE_PATH "$DATA_DIR/vectors.sqlite3")"

  if ! validate_model_reference "$old_model" >/dev/null 2>&1; then
    warn "原設定的模型路徑無效：$old_model"
    warn "已改回官方模型 BAAI/bge-m3；Setup 會下載完整模型快照。"
    old_model="BAAI/bge-m3"
  fi

  say "${C_BOLD}Server Setup${C_RESET}"
  say "按 Enter 可使用括號內預設值。"
  say ""
  printf '模型 Repo ID 或完整本地路徑 [%s]: ' "$old_model"; IFS= read -r model || true; model="${model:-$old_model}"
  if validate_model_reference "$model"; then
    model="$REPLY"
  else
    warn "指定模型無效，將使用官方完整模型 BAAI/bge-m3。"
    model="BAAI/bge-m3"
  fi
  printf 'Hermes 使用的 Model ID [%s]: ' "$old_alias"; IFS= read -r alias || true; alias="${alias:-$old_alias}"

  say ""
  say "連線權限："
  say "  1) 僅本機 127.0.0.1（建議）"
  say "  2) 同一區網 0.0.0.0（需使用 API Key）"
  if [ "$old_host" = "0.0.0.0" ]; then access="2"; else access="1"; fi
  printf '選擇 [%s]: ' "$access"; IFS= read -r answer || true; access="${answer:-$access}"
  if [ "$access" = "2" ]; then host="0.0.0.0"; else host="127.0.0.1"; fi

  while true; do
    printf 'Port [%s]: ' "$old_port"; IFS= read -r port || true; port="${port:-$old_port}"
    if ! valid_port "$port"; then err "Port 必須是 1024–65535。"; port=""; continue; fi
    unrelated=0
    pids="$(port_pids "$port")"
    if [ -n "$pids" ]; then
      for pid in $pids; do
        if ! is_our_process "$pid"; then unrelated=1; warn "Port $port 已被 PID $pid 使用：$(process_command "$pid")"; fi
      done
    fi
    if [ "$unrelated" -eq 1 ]; then port=""; continue; fi
    break
  done

  say ""
  say "推論裝置：1) Auto  2) Apple Silicon MPS  3) CPU"
  case "$old_device" in mps) device_choice="2" ;; cpu) device_choice="3" ;; *) device_choice="1" ;; esac
  printf '選擇 [%s]: ' "$device_choice"; IFS= read -r answer || true; device_choice="${answer:-$device_choice}"
  case "$device_choice" in 2) device="mps" ;; 3) device="cpu" ;; *) device="auto" ;; esac

  printf '每段最大 token，BGE-M3 上限 8192 [%s]: ' "$old_max"; IFS= read -r max_length || true; max_length="${max_length:-$old_max}"
  case "$max_length" in ''|*[!0-9]*) max_length=2048 ;; esac
  if [ "$max_length" -lt 128 ] 2>/dev/null || [ "$max_length" -gt 8192 ] 2>/dev/null; then max_length=2048; fi

  printf '推論 Batch Size [%s]: ' "$old_batch"; IFS= read -r batch_size || true; batch_size="${batch_size:-$old_batch}"
  case "$batch_size" in ''|*[!0-9]*) batch_size=4 ;; esac
  if [ "$batch_size" -lt 1 ] 2>/dev/null || [ "$batch_size" -gt 64 ] 2>/dev/null; then batch_size=4; fi

  if [ -n "$old_key" ]; then
    api_key="$old_key"
    printf '保留現有 API Key？[Y/n]: '; IFS= read -r answer || true
    if [ "$(lower "${answer:-y}")" = "n" ]; then api_key="$(generate_api_key)" || { err "無法產生 API Key。"; return 1; }; fi
  else
    api_key="$(generate_api_key)" || { err "無法產生 API Key。"; return 1; }
  fi

  db_path="$old_db"
  mkdir -p "$(dirname "$db_path")"
  tmp="$CONFIG_FILE.tmp.$$"
  umask 077
  {
    printf '# Generated by BGE-M3_Embedding_Server.command v%s\n' "$APP_VERSION"
    printf 'MODEL_NAME=%s\n' "$(shell_quote "$model")"
    printf 'MODEL_ALIAS=%s\n' "$(shell_quote "$alias")"
    printf 'MODEL_RESOLVED_PATH=\n'
    printf 'EMBEDDING_BACKEND=sentence-transformers\n'
    printf 'HOST=%s\n' "$(shell_quote "$host")"
    printf 'PORT=%s\n' "$(shell_quote "$port")"
    printf 'API_KEY=%s\n' "$(shell_quote "$api_key")"
    printf 'DEVICE=%s\n' "$(shell_quote "$device")"
    printf 'MAX_LENGTH=%s\n' "$(shell_quote "$max_length")"
    printf 'BATCH_SIZE=%s\n' "$(shell_quote "$batch_size")"
    printf 'MAX_BATCH_ITEMS=64\nMAX_INPUT_CHARS=200000\nMAX_REQUEST_MB=16\nINFERENCE_CONCURRENCY=1\nNORMALIZE_EMBEDDINGS=1\n'
    printf 'DATABASE_PATH=%s\n' "$(shell_quote "$db_path")"
    printf 'MODEL_CACHE_DIR=%s\n' "$(shell_quote "$CACHE_DIR")"
    printf 'ENABLE_DOCS=1\nALLOW_ORIGINS=\nACCESS_LOG=1\nLOG_LEVEL=INFO\n'
  } > "$tmp"
  mv "$tmp" "$CONFIG_FILE"; chmod 600 "$CONFIG_FILE"

  ok "設定已儲存。"
  say "Port：$port"; say "監聽：$host"; say "API Key：$api_key"
  if [ "$host" = "0.0.0.0" ]; then warn "已開啟區網訪問。請只在可信任的 LAN 使用，並保護 API Key。"; fi
}

install_python_env() {
  local py
  py="$(find_python)" || { err "找不到 Python 3.10–3.14。"; say "建議先安裝 Python 3.12：brew install python@3.12"; return 1; }
  if [ ! -x "$VENV_DIR/bin/python" ]; then say "建立 Python 虛擬環境..."; "$py" -m venv "$VENV_DIR" || return 1; fi
  say "安裝／更新 Embedding Server 套件..."
  "$VENV_DIR/bin/python" -m pip install --upgrade pip setuptools wheel || return 1
  "$VENV_DIR/bin/python" -m pip install --upgrade \
    'sentence-transformers>=5,<6' 'transformers>=4.44,<6' 'huggingface-hub>=0.27,<2' 'fastapi>=0.115,<1' 'uvicorn>=0.30,<1' 'numpy>=1.26,<3' 'psutil>=6,<8' || return 1
  ok "Python Runtime 完成：$($VENV_DIR/bin/python --version 2>&1)"
}


prepare_model() {
  load_config || { err "找不到 Server 設定。"; return 1; }
  [ -x "$VENV_DIR/bin/python" ] || { err "Python Runtime 尚未完成。"; return 1; }
  say "驗證並準備模型：$MODEL_NAME"
  say "第一次使用官方 BGE-M3 時會下載完整模型；完成後可離線從快取啟動。"
  rm -f "$MODEL_READY_FILE"
  if ! "$VENV_DIR/bin/python" - "$MODEL_NAME" "$CACHE_DIR" "$MODEL_READY_FILE" <<'__PREPARE_MODEL_PY__'
import json
import os
import sys
from pathlib import Path

model_ref, cache_dir, output_file = sys.argv[1:4]
cache = Path(cache_dir).expanduser().resolve()
cache.mkdir(parents=True, exist_ok=True)


def validate_config(root: Path) -> str:
    config_path = root / "config.json"
    if not config_path.is_file():
        raise RuntimeError(f"模型缺少 config.json：{config_path}")
    try:
        data = json.loads(config_path.read_text(encoding="utf-8"))
    except Exception as exc:
        raise RuntimeError(f"config.json 無法解析：{exc}") from exc
    model_type = data.get("model_type")
    if not isinstance(model_type, str) or not model_type.strip():
        raise RuntimeError(f"config.json 缺少 model_type：{config_path}")
    return model_type

candidate = Path(os.path.expanduser(model_ref))
if candidate.is_absolute() or model_ref.startswith(("./", "../", "~/")):
    resolved = candidate.resolve()
    if not resolved.is_dir():
        raise RuntimeError(f"本地模型資料夾不存在：{resolved}")
else:
    from huggingface_hub import snapshot_download
    print(f"正在從 Hugging Face 下載／驗證 {model_ref} ...", flush=True)
    resolved = Path(
        snapshot_download(
            repo_id=model_ref,
            cache_dir=str(cache),
            ignore_patterns=[
                "onnx/*", "onnx/**/*", "*.onnx",
                "openvino/*", "openvino/**/*",
                "*.gguf", "*.h5", "*.msgpack",
            ],
        )
    ).resolve()

model_type = validate_config(resolved)

# AutoConfig is a lightweight compatibility check and catches incomplete snapshots
# before launchd starts the long-running service.
from transformers import AutoConfig
cfg = AutoConfig.from_pretrained(str(resolved), local_files_only=True)
resolved_type = getattr(cfg, "model_type", None)
if not resolved_type:
    raise RuntimeError("Transformers 無法辨識模型類型。")

payload = {
    "ok": True,
    "requested_model": model_ref,
    "resolved_path": str(resolved),
    "model_type": str(resolved_type or model_type),
}
Path(output_file).write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")
os.chmod(output_file, 0o600)
print(f"模型快照已準備：{resolved}")
print(f"model_type={payload['model_type']}")
__PREPARE_MODEL_PY__
  then
    err "模型準備失敗。未啟動 Server，也不會進入 launchd 重生迴圈。"
    return 1
  fi

  local resolved_path model_type
  resolved_path="$("$VENV_DIR/bin/python" - "$MODEL_READY_FILE" <<'__READ_MODEL_READY_PY__'
import json, sys
with open(sys.argv[1], encoding="utf-8") as f:
    print(json.load(f)["resolved_path"])
__READ_MODEL_READY_PY__
)" || return 1
  model_type="$("$VENV_DIR/bin/python" - "$MODEL_READY_FILE" <<'__READ_MODEL_TYPE_PY__'
import json, sys
with open(sys.argv[1], encoding="utf-8") as f:
    print(json.load(f)["model_type"])
__READ_MODEL_TYPE_PY__
)" || return 1
  [ -d "$resolved_path" ] || { err "模型快照路徑不存在：$resolved_path"; return 1; }
  set_config_value MODEL_RESOLVED_PATH "$resolved_path" || return 1
  load_config || return 1
  ok "模型已準備完成（model_type=${model_type}）。"
  say "實際載入路徑：$MODEL_RESOLVED_PATH"
}

model_preflight_ready() {
  load_config >/dev/null 2>&1 || return 1
  [ -n "${MODEL_RESOLVED_PATH:-}" ] || return 1
  [ -d "$MODEL_RESOLVED_PATH" ] || return 1
  [ -s "$MODEL_RESOLVED_PATH/config.json" ] || return 1
  "$VENV_DIR/bin/python" - "$MODEL_RESOLVED_PATH/config.json" >/dev/null 2>&1 <<'__MODEL_PREFLIGHT_PY__'
import json, sys
with open(sys.argv[1], encoding="utf-8") as f:
    data = json.load(f)
raise SystemExit(0 if isinstance(data.get("model_type"), str) and data["model_type"].strip() else 1)
__MODEL_PREFLIGHT_PY__
}

stop_service_quiet() { if launchd_loaded; then launchctl bootout "$DOMAIN/$LABEL" >/dev/null 2>&1 || true; fi; }

clean_owned_orphans() {
  load_config >/dev/null 2>&1 || return 0
  local pids pid waited
  pids="$(port_pids "$PORT")"; [ -n "$pids" ] || return 0
  for pid in $pids; do
    if is_our_process "$pid"; then
      warn "清理由舊版本留下的受控程序 PID ${pid}。"
      kill -TERM "$pid" 2>/dev/null || true; waited=0
      while kill -0 "$pid" 2>/dev/null && [ "$waited" -lt 20 ]; do sleep 0.25; waited=$((waited + 1)); done
      if kill -0 "$pid" 2>/dev/null; then kill -KILL "$pid" 2>/dev/null || true; fi
    fi
  done
}

start_service() {
  [ -f "$CONFIG_FILE" ] && [ -x "$VENV_DIR/bin/python" ] && [ -f "$SERVER_FILE" ] && [ -f "$PLIST_FILE" ] || { err "尚未完成 Setup。請先選擇 1。"; return 1; }
  if ! is_macos; then err "launchd 背景服務只能在 macOS 執行。"; return 1; fi
  load_config || return 1
  if ! model_preflight_ready; then
    warn "模型尚未完整準備，先執行模型下載／驗證。"
    prepare_model || return 1
  fi
  printf '
===== start %s =====
' "$(date '+%Y-%m-%d %H:%M:%S')" >> "$ERR_LOG"
  if launchd_loaded; then
    launchctl kickstart -k "$DOMAIN/$LABEL" >/dev/null || return 1
  else
    launchctl bootstrap "$DOMAIN" "$PLIST_FILE" >/dev/null || { err "launchctl bootstrap 失敗。"; return 1; }
  fi
  launchctl enable "$DOMAIN/$LABEL" >/dev/null 2>&1 || true
  ok "Server 已交給 launchd 啟動。關閉 Terminal 不會停止。"
  sleep 1
  local pid state
  pid="$(launchd_pid 2>/dev/null || true)"; state="$(launchd_state)"
  say "launchd state：$state${pid:+，PID $pid}"
  if curl --max-time 2 -fsS "http://127.0.0.1:$PORT/health" >/dev/null 2>&1; then
    ok "Health API 已就緒。"
  elif [ -n "$pid" ]; then
    warn "模型正在載入；可稍後用「狀態」查看。"
  else
    err "Server 沒有保持運作。請查看「狀態」或「日誌」。"
    return 1
  fi
}

stop_service() {
  local did=0 pids pid
  if launchd_loaded; then launchctl bootout "$DOMAIN/$LABEL" >/dev/null 2>&1 || true; did=1; fi
  clean_owned_orphans
  if [ "$did" -eq 1 ]; then ok "Server 已停止並從目前 launchd 工作階段卸載。"; else warn "launchd 中沒有正在運作的 Server。"; fi
  if load_config >/dev/null 2>&1; then
    pids="$(port_pids "$PORT")"
    for pid in $pids; do if ! is_our_process "$pid"; then warn "Port $PORT 仍由其他程式使用，未予停止：PID $pid $(process_command "$pid")"; fi; done
  fi
}

restart_service() { stop_service; sleep 1; start_service; }

local_ip() {
  local iface ip
  for iface in en0 en1 en2; do ip="$(ipconfig getifaddr "$iface" 2>/dev/null || true)"; if [ -n "$ip" ]; then printf '%s\n' "$ip"; return; fi; done
  printf '<這台 Mac 的區網 IP>\n'
}

show_status() {
  if ! load_config; then warn "尚未 Setup。"; say "安裝位置：$BASE_DIR"; return 1; fi
  say "模型：${MODEL_NAME}（Model ID: ${MODEL_ALIAS}）"
  say "模型快照：${MODEL_RESOLVED_PATH:-尚未準備}"
  say "模型設定：$([ -n "${MODEL_RESOLVED_PATH:-}" ] && [ -s "${MODEL_RESOLVED_PATH:-}/config.json" ] && printf '完整' || printf '需修復')"
  say "監聽：$HOST:$PORT"
  say "資料庫：$DATABASE_PATH"
  say "登入自動啟動：$([ -f "$LOGIN_PLIST" ] && printf '啟用' || printf '停用')"
  say "launchd：$(launchd_state)"
  local pid pids owner health
  pid="$(launchd_pid 2>/dev/null || true)"; [ -n "$pid" ] && say "launchd PID：$pid"
  local last_exit
  last_exit="$(launchd_last_exit_code 2>/dev/null || true)"
  [ -n "$last_exit" ] && say "launchd 上次退出碼：$last_exit"
  say ""
  pids="$(port_pids "$PORT")"
  if [ -n "$pids" ]; then for owner in $pids; do say "Port listener PID ${owner}：$(process_command "$owner")"; done; else warn "Port $PORT 尚未監聽。"; fi
  say ""
  health="$BASE_DIR/health.json"
  if curl --max-time 5 -fsS "http://127.0.0.1:$PORT/health" > "$health" 2>/dev/null; then
    ok "Health API 正常。"
    if [ -x "$VENV_DIR/bin/python" ]; then
      "$VENV_DIR/bin/python" - "$health" <<'__HEALTH_PY__'
import json, sys
with open(sys.argv[1], encoding='utf-8') as f:
    d=json.load(f)
print('status:', d.get('status'))
print('model:', d.get('model'))
print('device:', d.get('device'))
print('dimension:', d.get('dimension'))
print('max_length:', d.get('max_length'))
print('rss_bytes:', d.get('rss_bytes'))
print('database:', d.get('database'))
__HEALTH_PY__
    else cat "$health"; fi
  else
    warn "Health 尚未回應。若 launchd 正在 running，通常代表模型仍在下載／載入，或啟動失敗。"
    [ -f "$ERR_LOG" ] && { say ""; say "最近錯誤日誌："; tail -n 25 "$ERR_LOG"; }
  fi
}

show_connection_info() {
  load_config || { err "尚未 Setup。"; return 1; }
  local base_url
  base_url="http://127.0.0.1:$PORT/v1"
  say "${C_BOLD}Universe Agent 連線設定${C_RESET}"
  say "Base URL（本機）：$base_url"
  if [ "$HOST" = "0.0.0.0" ]; then say "Base URL（同區網）：http://$(local_ip):$PORT/v1"; fi
  say "Endpoint：POST /v1/embeddings"
  say "Model：$MODEL_ALIAS"
  say "API Key：$API_KEY"
  say ""
  cat <<EOF
{
  "embedding_provider": "openai_compatible",
  "base_url": "$base_url",
  "api_key": "$API_KEY",
  "model": "$MODEL_ALIAS",
  "embedding_dimension": 1024
}
EOF
  say ""
  say "額外 API：/v1/chunk、/v1/analyze、/v1/index/upsert、/v1/index/search、/v1/index/stats"
}

test_api() {
  load_config || { err "尚未 Setup。"; return 1; }
  local response="$BASE_DIR/test-embedding.json"
  if curl --max-time 180 -fsS "http://127.0.0.1:$PORT/v1/embeddings" \
      -H "Authorization: Bearer $API_KEY" -H 'Content-Type: application/json' \
      -d "{\"model\":\"$MODEL_ALIAS\",\"input\":[\"繁體中文向量測試\",\"Universe Agent embedding connection\"]}" > "$response"; then
    ok "Embedding API 測試成功。"
    "$VENV_DIR/bin/python" - "$response" <<'__TEST_PY__'
import json, sys
with open(sys.argv[1], encoding='utf-8') as f:
    d=json.load(f)
print('model:', d.get('model'))
print('items:', len(d.get('data', [])))
for item in d.get('data', []):
    print('index', item.get('index'), 'dimension', len(item.get('embedding', [])))
print('usage:', d.get('usage'))
print('server:', d.get('server'))
__TEST_PY__
  else err "Embedding API 測試失敗。請先查看狀態與日誌。"; fi
}

show_logs() {
  say "日誌目錄：$LOG_DIR"; say ""
  if [ -f "$OUT_LOG" ]; then say "== server.out.log =="; tail -n 50 "$OUT_LOG"; fi
  say ""
  if [ -f "$ERR_LOG" ]; then
    say "== server.err.log =="; tail -n 80 "$ERR_LOG"
    if grep -E -q 'Should have a `model_type` key|缺少 model_type|Unrecognized model in' "$ERR_LOG" 2>/dev/null; then
      say ""
      err "診斷：目前模型資料夾不完整或不是可載入的 Hugging Face 模型。"
      say "請使用新版選單的「1) 完整 Setup / 更新」；它會自動改用並下載官方 BAAI/bge-m3。"
    fi
  fi
  if [ ! -f "$OUT_LOG" ] && [ ! -f "$ERR_LOG" ]; then warn "目前沒有日誌。"; fi
}

enable_login_start() { [ -f "$PLIST_FILE" ] || { err "請先 Setup。"; return 1; }; mkdir -p "$HOME/Library/LaunchAgents"; cp "$PLIST_FILE" "$LOGIN_PLIST"; chmod 644 "$LOGIN_PLIST"; ok "已啟用登入後自動啟動。"; }
disable_login_start() { rm -f "$LOGIN_PLIST"; ok "已停用登入後自動啟動；目前正在運作的 Server 不受影響。"; }

toggle_login_start() {
  local answer
  if [ -f "$LOGIN_PLIST" ]; then
    printf '目前已啟用。要停用登入自動啟動嗎？[y/N]: '; IFS= read -r answer || true
    [ "$(lower "${answer:-n}")" = "y" ] && disable_login_start || say "已取消。"
  else
    printf '目前已停用。要啟用登入自動啟動嗎？[y/N]: '; IFS= read -r answer || true
    [ "$(lower "${answer:-n}")" = "y" ] && enable_login_start || say "已取消。"
  fi
}

setup_all() {
  header; say "${C_BOLD}完整 Setup / 更新${C_RESET}"
  if ! is_macos; then err "此套件設計給 macOS。"; return 1; fi
  stop_service_quiet; clean_owned_orphans
  install_runtime_files || return 1
  configure_server || return 1
  install_python_env || return 1
  prepare_model || return 1
  write_plist || return 1
  local answer
  say ""
  if [ -f "$LOGIN_PLIST" ]; then say "登入自動啟動目前：啟用"; else
    printf '要在每次登入 macOS 後自動啟動嗎？[y/N]: '; IFS= read -r answer || true
    if [ "$(lower "${answer:-n}")" = "y" ]; then enable_login_start; fi
  fi
  say ""
  printf 'Setup 完成。現在啟動 Server 嗎？[Y/n]: '; IFS= read -r answer || true
  if [ "$(lower "${answer:-y}")" != "n" ]; then start_service; fi
}

reconfigure() {
  [ -f "$CONFIG_FILE" ] || { err "尚未 Setup。"; return 1; }
  stop_service_quiet; clean_owned_orphans
  configure_server || return 1
  prepare_model || return 1
  write_plist || return 1
  local answer
  printf '設定完成。重新啟動 Server 嗎？[Y/n]: '; IFS= read -r answer || true
  if [ "$(lower "${answer:-y}")" != "n" ]; then start_service; fi
}

uninstall_all() {
  local answer
  warn "將停止 Server 並移除內部 Runtime、虛擬環境與 launchd 設定。"
  say "這個 .command 檔本身不會被刪除。"
  printf '輸入 DELETE 確認：'; IFS= read -r answer || true
  [ "$answer" = "DELETE" ] || { say "已取消。"; return; }
  stop_service_quiet; clean_owned_orphans; rm -f "$LOGIN_PLIST"; rm -rf "$RUNTIME_DIR" "$VENV_DIR"
  ok "Server Runtime 已移除。"
  printf '也刪除設定與 SQLite 向量資料庫嗎？[y/N]: '; IFS= read -r answer || true
  if [ "$(lower "${answer:-n}")" = "y" ]; then rm -f "$CONFIG_FILE" "$MODEL_READY_FILE" "$BASE_DIR/health.json" "$BASE_DIR/test-embedding.json"; rm -rf "$DATA_DIR"; fi
  printf '也刪除下載的模型快取嗎？[y/N]: '; IFS= read -r answer || true
  if [ "$(lower "${answer:-n}")" = "y" ]; then rm -rf "$CACHE_DIR"; fi
  printf '也刪除日誌嗎？[y/N]: '; IFS= read -r answer || true
  if [ "$(lower "${answer:-n}")" = "y" ]; then rm -rf "$LOG_DIR"; fi
}

quick_state() {
  if [ ! -f "$CONFIG_FILE" ]; then printf '未 Setup'; return; fi
  if health_ready; then
    local healthy_pid
    healthy_pid="$(launchd_pid 2>/dev/null || true)"
    printf '健康運作%s' "${healthy_pid:+ / PID $healthy_pid}"
    return
  fi
  if launchd_loaded; then
    local state pid last_exit
    state="$(launchd_state)"; pid="$(launchd_pid 2>/dev/null || true)"
    last_exit="$(launchd_last_exit_code 2>/dev/null || true)"
    if [ -n "$pid" ]; then
      printf '啟動中 / %s / PID %s' "$state" "$pid"
    elif [ -n "$last_exit" ]; then
      printf '啟動失敗 / 退出碼 %s' "$last_exit"
    else
      printf '已載入但未運作'
    fi
  else
    printf '已安裝但停止'
  fi
}

menu() {
  local choice
  while true; do
    header
    say "目前狀態：$(quick_state)"
    say ""
    say "  1) 完整 Setup / 更新 / 修復模型"
    say "  2) 啟動 Server"
    say "  3) 停止 Server"
    say "  4) 重新啟動 Server"
    say "  5) 查看狀態 / Health / Port / PID"
    say "  6) 顯示 Universe Agent 連線設定"
    say "  7) 測試 Embedding API"
    say "  8) 修改 Port / 本機或區網 / 模型設定"
    say "  9) 查看日誌"
    say " 10) 切換登入後自動啟動"
    say " 11) 解除安裝"
    say "  0) 離開選單（不會停止 Server）"
    say ""
    printf '請選擇：'; IFS= read -r choice || choice="0"
    case "$choice" in
      1) setup_all; pause_menu ;; 2) start_service; pause_menu ;; 3) stop_service; pause_menu ;;
      4) restart_service; pause_menu ;; 5) show_status; pause_menu ;; 6) show_connection_info; pause_menu ;;
      7) test_api; pause_menu ;; 8) reconfigure; pause_menu ;; 9) show_logs; pause_menu ;;
      10) toggle_login_start; pause_menu ;; 11) uninstall_all; pause_menu ;; 0) break ;;
      *) warn "無效選項。"; sleep 1 ;;
    esac
  done
}

usage() {
  cat <<EOF
$APP_TITLE $APP_VERSION

雙擊本檔或不帶參數執行：開啟終端機選單

命令列：
  $0 setup       完整 Setup / 更新 / 修復模型
  $0 start       啟動 launchd Server
  $0 stop        停止 Server
  $0 restart     重新啟動
  $0 status      狀態與 Health
  $0 info        Universe Agent 連線資料
  $0 test        測試 Embedding API
  $0 logs        查看日誌
  $0 autostart   切換登入自動啟動
  $0 uninstall   解除安裝
EOF
}

case "${1:-menu}" in
  menu) menu ;; setup) setup_all ;; start) start_service ;; stop) stop_service ;; restart) restart_service ;;
  status) show_status ;; info) show_connection_info ;; test) test_api ;; logs) show_logs ;;
  autostart) toggle_login_start ;; uninstall) uninstall_all ;; help|-h|--help) usage ;;
  *) err "未知命令：$1"; usage; exit 2 ;;
esac
