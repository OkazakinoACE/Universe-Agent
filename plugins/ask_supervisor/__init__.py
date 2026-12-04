"""ask_supervisor — generic supervisor-help tools (SPEC_CONFIRMED D).

Two model tools share one core:

* ``ask_supervisor(kind, text)`` — kind ∈ question / review_request /
  blocked / report. The backend is whatever ``backends`` entry the config
  names (default ``supervisor``).
* ``ask_claude(question, context)`` — compatibility name. It calls the
  same backend as ``ask_supervisor``: the one the user configured.
  It does not pick Claude.

Zero-config guarantee: if ``~/.hermes/ask_supervisor/config.json`` does not
exist (or names no usable backend), BOTH tools answer「目前沒有督導」and
perform ZERO network / subprocess calls. Nothing hangs, nothing is retried.

Privacy: the JSONL log records only kind, timestamp, text length, and the
backend *name* — never the payload and never a key/token.

Config shape (re-read on every call, no restart needed)::

    {
      "backends": {
        "supervisor": {"type": "openai_http",
                        "base_url": "http://127.0.0.1:9/v1",
                        "model": "the-model-the-user-chose",
                        "api_key_env": "SUPERVISOR_API_KEY"}
      },
      "default_backend": "supervisor",
      "timeout_seconds": 120
    }

    ``type`` is whatever the user set (``openai_http`` or ``claude_cli``).
    Nothing here defaults to Claude. ``ask_claude`` does not select a
    different backend from ``ask_supervisor``.

Secrets live only in the env var named by ``api_key_env`` — never in this
file, never in the log.
"""
from __future__ import annotations

import datetime as _dt
import json
import logging
import os
import subprocess  # noqa: F401  (patched by tests; used by claude_cli backend)
import time  # noqa: F401
import urllib.request  # noqa: F401  (used by openai_http backend; patched in tests)
from pathlib import Path
from typing import Any, Dict, Optional, Tuple

logger = logging.getLogger(__name__)

HOME = Path.home()
STATE_DIR = HOME / ".hermes" / "ask_supervisor"
CONFIG_FILE = STATE_DIR / "config.json"
LOG_FILE = STATE_DIR / "log.jsonl"

NO_SUPERVISOR = "目前沒有督導（未設定後端），請求未送出。"
VALID_KINDS = ("question", "review_request", "blocked", "report")
MAX_TEXT_CHARS = 20000

KIND_LABEL = {
    "question": "提問",
    "review_request": "請求審查",
    "blocked": "卡關回報",
    "report": "進度回報",
}

TOOL_SCHEMA_SUPERVISOR: Dict[str, Any] = {
    "name": "ask_supervisor",
    "description": (
        "向督導（較強的模型後端）求助或回報。kind ∈ question（提問）/"
        "review_request（請求審查）/ blocked（卡關）/ report（進度回報）。"
        "text 要自帶完整脈絡（督導看不到本機檔案與對話）。"
        "目前沒有設定督導後端時會直接回覆「目前沒有督導」，不會卡住。"
    ),
    "parameters": {
        "type": "object",
        "properties": {
            "kind": {
                "type": "string",
                "enum": list(VALID_KINDS),
                "description": "求助類型。",
            },
            "text": {
                "type": "string",
                "description": "要給督導看的完整內容（目標、現況、卡點、已試做法）。",
            },
        },
        "required": ["kind", "text"],
    },
}

TOOL_SCHEMA_CLAUDE: Dict[str, Any] = {
    "name": "ask_claude",
    "description": (
        "向使用者設定的較強模型求助（與 ask_supervisor 同一個後端）。"
        "不會另選 Claude。未設定後端時回「目前沒有督導」，不發請求。"
    ),
    "parameters": {
        "type": "object",
        "properties": {
            "question": {"type": "string", "description": "要問的問題與卡點。"},
            "context": {"type": "string", "description": "已試做法、錯誤訊息、相關片段。"},
        },
        "required": ["question"],
    },
}


def load_config() -> Optional[Dict[str, Any]]:
    """Return the config dict, or None when no config file exists / is broken."""
    try:
        with open(CONFIG_FILE, encoding="utf-8") as f:
            cfg = json.load(f)
        return cfg if isinstance(cfg, dict) else None
    except (OSError, ValueError):
        return None


def resolve_backend(cfg: Optional[Dict[str, Any]],
                    preferred: Optional[str] = None) -> Tuple[Optional[str], Optional[Dict[str, Any]]]:
    """Pick (name, backend-dict) or (None, None) when nothing is configured."""
    if not cfg:
        return None, None
    backends = cfg.get("backends") or {}
    if not isinstance(backends, dict):
        return None, None
    def _usable(name):
        if not name:
            return None
        entry = backends.get(name)
        return entry if isinstance(entry, dict) else None

    # An explicit name is used only when that entry exists. Otherwise the
    # user's default_backend wins. Never guess an entry named "claude".
    chosen = _usable(preferred)
    if chosen is not None:
        return str(preferred), chosen
    default_name = cfg.get("default_backend")
    if default_name:
        chosen = _usable(default_name)
        if chosen is not None:
            return str(default_name), chosen
        return None, None
    if len(backends) == 1:
        name, entry = next(iter(backends.items()))
        if isinstance(entry, dict):
            return str(name), entry
    return None, None


def _log_event(kind: str, backend: Optional[str], text_chars: int,
               outcome: str) -> None:
    """Append one privacy-safe line: kind/time/length/backend/outcome only."""
    try:
        STATE_DIR.mkdir(parents=True, exist_ok=True)
        rec = {
            "ts": _dt.datetime.now().isoformat(timespec="seconds"),
            "kind": kind,
            "backend": backend,
            "chars": text_chars,
            "outcome": outcome,
        }
        with open(LOG_FILE, "a", encoding="utf-8") as f:
            f.write(json.dumps(rec, ensure_ascii=False) + "\n")
    except OSError:
        logger.debug("ask_supervisor: log write failed", exc_info=True)


def _call_claude_cli(backend: Dict[str, Any], prompt: str,
                     timeout: float) -> str:
    """Ask the Claude Code CLI (user's own subscription). No local tools."""
    import shutil
    import tempfile

    claude = shutil.which("claude")
    if not claude:
        return "督導後端（claude CLI）找不到執行檔，請求未送出。"
    cmd = [claude, "-p", prompt, "--safe-mode", "--strict-mcp-config",
           "--output-format", "text"]
    model = str(backend.get("model", "")).strip()
    if model:
        cmd += ["--model", model]
    with tempfile.TemporaryDirectory(prefix="ask_supervisor_") as cwd:
        proc = subprocess.run(
            cmd, cwd=cwd, capture_output=True, text=True, timeout=timeout,
            env={**os.environ, "CLAUDE_CODE_OAUTH_TOKEN": os.environ.get(
                "CLAUDE_CODE_OAUTH_TOKEN", "")},
        )
    if proc.returncode != 0:
        return f"督導後端回非零狀態（{proc.returncode}），請自行判斷是否重試。"
    return (proc.stdout or "").strip() or "督導回覆了空內容。"


def _call_openai_http(backend: Dict[str, Any], prompt: str,
                      timeout: float) -> str:
    """POST an OpenAI-compatible /chat/completions request."""
    base_url = str(backend.get("base_url", "")).rstrip("/")
    model = str(backend.get("model", "")).strip()
    if not base_url or not model:
        return "督導後端設定不完整（缺 base_url 或 model），請求未送出。"
    body = json.dumps({
        "model": model,
        "messages": [{"role": "user", "content": prompt}],
    }).encode("utf-8")
    req = urllib.request.Request(
        f"{base_url}/chat/completions", data=body,
        headers={"Content-Type": "application/json",
                 **({"Authorization": f"Bearer {os.environ.get(backend['api_key_env'], '')}"}
                    if backend.get("api_key_env") else {})},
        method="POST",
    )
    with urllib.request.urlopen(req, timeout=timeout) as resp:
        data = json.loads(resp.read().decode("utf-8"))
    try:
        return data["choices"][0]["message"]["content"].strip()
    except (KeyError, IndexError, TypeError):
        return "督導回覆格式無法解析。"


def _ask_core(kind: str, text: str, backend_name: Optional[str] = None) -> str:
    """Shared core for both tools. Never raises; never hangs without timeout."""
    if kind not in VALID_KINDS:
        return f"kind 不合法（{kind}）：僅接受 {'/'.join(VALID_KINDS)}，請求未送出。"
    text = (text or "").strip()
    if not text:
        return "text 為空，請求未送出。"
    if len(text) > MAX_TEXT_CHARS:
        text = text[:MAX_TEXT_CHARS] + "…（已截斷）"

    cfg = load_config()
    name, backend = resolve_backend(cfg, preferred=backend_name)
    if backend is None:
        _log_event(kind, None, len(text), "no_backend")
        return NO_SUPERVISOR

    timeout = float((cfg or {}).get("timeout_seconds", 120))
    prompt = f"[{KIND_LABEL[kind]}] {text}"
    btype = str(backend.get("type", "")).strip()
    if not btype:
        _log_event(kind, name, len(text), "incomplete")
        return "督導後端設定不完整（缺 type），請求未送出。"
    try:
        if btype == "claude_cli":
            reply = _call_claude_cli(backend, prompt, timeout)
        elif btype == "openai_http":
            reply = _call_openai_http(backend, prompt, timeout)
        else:
            _log_event(kind, name, len(text), "incomplete")
            return f"未知的督導後端類型（{btype}），請求未送出。"
        _log_event(kind, name, len(text), "ok")
        return reply
    except subprocess.TimeoutExpired:
        _log_event(kind, name, len(text), "timeout")
        return "督導逾時未回覆，請求已結束，不會一直等。"
    except Exception as e:  # network/JSON/etc — degrade, never hang
        logger.debug("ask_supervisor backend %s failed", name, exc_info=True)
        _log_event(kind, name, len(text), "error")
        return f"督導後端呼叫失敗（{type(e).__name__}），請求未成功送出。"


def handle_ask_supervisor(params: Dict[str, Any]) -> str:
    return _ask_core(str(params.get("kind", "")), str(params.get("text", "")))


def handle_ask_claude(params: Dict[str, Any]) -> str:
    question = str(params.get("question", "")).strip()
    context = str(params.get("context", "")).strip()
    text = question if not context else f"{question}\n\n---\n{context}"
    return _ask_core("question", text)


def check_requirements() -> bool:
    """Tool is always available: with no backend it answers, it never blocks."""
    return True


def register(ctx) -> None:
    ctx.register_tool(
        name="ask_supervisor",
        toolset="ask_supervisor",
        schema=TOOL_SCHEMA_SUPERVISOR,
        handler=handle_ask_supervisor,
        check_fn=check_requirements,
        description="向督導求助／回報（question/review_request/blocked/report）",
        emoji="🛰️",
    )
    ctx.register_tool(
        name="ask_claude",
        toolset="ask_supervisor",
        schema=TOOL_SCHEMA_CLAUDE,
        handler=handle_ask_claude,
        check_fn=check_requirements,
        description="向使用者設定的較強模型求助（與 ask_supervisor 同一後端）",
        emoji="🆘",
    )
