"""agy (Antigravity CLI) adapter — U1-c.

Runs the official, unmodified CLI at an absolute path (default
``~/.local/bin/agy``) as a one-shot subprocess per call. Multi-account
support is HOME-based: one account per HOME directory (acct1 = the real
login HOME, acct2 = a dedicated ~/.agy-accounts/<name> HOME Jimmy logged
into himself). The adapter NEVER reads, prints, copies or moves any token
file; credentials live in the account HOME and are only referenced by the
subprocess env, never logged.

Supervisor hard rules (GROK_SUPERVISOR §3.9 / SPEC_UA1 U1-c):
- failover, not load-sharing: one account, one agy process at a time;
- 503 "No capacity"  -> switch MODEL on the SAME account (low -> medium);
- 429 / quota reached / weekly limit -> mark the account exhausted until
  the displayed reset time, move to the next account;
- 403 or "disabled for violation of Terms of Service" -> disable agy for
  ALL accounts (persistent flag, survives restarts; manual clear only),
  loud log, engine falls back to A;
- >= min_interval_s between calls; per account <= hourly_cap/h and
  daily_cap/d (all configurable via bridge.json "accounts");
- used for R compression only.

All rotation/quota logic is testable with an injected runner (cfg
["runner"] or monkeypatching _run_agy) — never by burning real quota.
"""
import json
import os
import re
import subprocess
import tempfile
import threading
import time
from collections import deque
from datetime import date

from .base import BaseAdapter, AdapterError

AGY_PATH_DEFAULT = os.path.join(os.path.expanduser("~"), ".local", "bin", "agy")

# Defaults; every value is overridable via bridge.json "accounts".
DEFAULT_MIN_INTERVAL_S = 20.0
DEFAULT_HOURLY_CAP = 30
DEFAULT_DAILY_CAP = 200
DEFAULT_MODELS = ["gemini-3.8-flash-low", "gemini-3.8-flash-medium"]
DEFAULT_EXHAUSTED_S = 3600.0  # used when the error shows no reset time

# ── module-level shared state (engine builds a fresh adapter per job) ──
_lock = threading.Lock()
_last_call_mono = 0.0
_disabled = None            # None | dict(reason=..., at=...)
_accounts = {}              # name -> {"hourly": deque, "daily": (day, n), "exhausted_until": float}
_state_file = None          # persistent 403/ToS flag (set by _get_state_file)
_quota_log = None           # quota-count JSONL path (set by _get_quota_log)

_now = time.time            # monkeypatchable for tests
_mono = time.monotonic      # monkeypatchable for tests


def _get_state_file(cfg):
    """Persistent disable-flag path. Never contains secrets itself."""
    global _state_file
    if _state_file is not None:
        return _state_file
    p = (cfg or {}).get("state_file")
    if not p:
        try:
            from hermes_constants import get_hermes_home
            p = str(get_hermes_home() / "bridge" / "agy_state.json")
        except Exception:
            p = os.path.join(os.path.expanduser("~"), ".hermes", "bridge", "agy_state.json")
    _state_file = p
    return p


def _load_disabled_flag(cfg):
    global _disabled
    if _disabled is not None:
        return _disabled
    try:
        with open(_get_state_file(cfg), encoding="utf-8") as f:
            data = json.load(f)
        if data.get("disabled"):
            _disabled = {"reason": str(data.get("reason", ""))[:200],
                         "at": str(data.get("at", ""))}
    except (OSError, ValueError):
        pass
    return _disabled


def _persist_disabled(reason):
    path = _get_state_file(None)
    payload = {"disabled": True, "reason": str(reason)[:200],
               "at": time.strftime("%Y-%m-%dT%H:%M:%S")}
    try:
        os.makedirs(os.path.dirname(path), exist_ok=True)
        with open(path, "w", encoding="utf-8") as f:
            json.dump(payload, f, ensure_ascii=False)
    except OSError:
        pass


def _get_quota_log(cfg):
    """Quota-count JSONL path (U1-e supervisor rule 2). Injectable via
    cfg["quota_log"]; default $HERMES_HOME/bridge/agy_quota.jsonl — same
    hermes_constants pattern as _get_state_file. Never contains secrets."""
    global _quota_log
    if _quota_log is not None:
        return _quota_log
    p = (cfg or {}).get("quota_log")
    if not p:
        try:
            from hermes_constants import get_hermes_home
            p = str(get_hermes_home() / "bridge" / "agy_quota.jsonl")
        except Exception:
            p = os.path.join(os.path.expanduser("~"), ".hermes", "bridge",
                             "agy_quota.jsonl")
    _quota_log = p
    return p


def _append_quota_log(acct, model, kind, rc):
    """One JSONL line per dispatched agy call: ts/acct/model/kind/rc.
    Account CODE + model + kind + rc only — never HOME paths, never
    personal data. Write failures are silent (must not affect the main
    flow). Called under _lock from _do_call, so no lock here; small
    single-line appends are effectively atomic."""
    path = _get_quota_log(None)
    line = json.dumps({"ts": _now(), "acct": acct, "model": model,
                       "kind": kind, "rc": rc}, ensure_ascii=False)
    try:
        d = os.path.dirname(path)
        if d:
            os.makedirs(d, exist_ok=True)
        with open(path, "a", encoding="utf-8") as f:
            f.write(line + "\n")
    except OSError:
        pass


def _parse_exhausted_until(v):
    """accounts.list[i].exhausted_until -> epoch float or None.
    Accepts epoch numbers or ISO local-time strings ("2026-11-25T04:00").
    Unparseable values are ignored (None) rather than crashing the adapter."""
    if v is None or isinstance(v, bool):
        return None
    if isinstance(v, (int, float)):
        return float(v)
    s = str(v).strip()
    if not s:
        return None
    try:
        return float(s)
    except ValueError:
        pass
    try:
        from datetime import datetime
        return datetime.fromisoformat(s).timestamp()  # naive = local time
    except ValueError:
        return None


def reset_disabled_flag_for_test():
    """Manual-clear path (supervisor: only a human clears the 403 flag)."""
    global _disabled
    _disabled = None
    try:
        os.unlink(_get_state_file(None))
    except OSError:
        pass


def _acct_state(name):
    st = _accounts.get(name)
    if st is None:
        st = {"hourly": deque(), "daily": (date.today().isoformat(), 0),
              "exhausted_until": 0.0}
        _accounts[name] = st
    today = date.today().isoformat()
    if st["daily"][0] != today:
        st["daily"] = (today, 0)
    cutoff = _now() - 3600.0
    while st["hourly"] and st["hourly"][0] <= cutoff:
        st["hourly"].popleft()
    return st


def _mark_exhausted(st, text, exhausted_s):
    """Mark account exhausted until the displayed reset time (best effort)."""
    until = _now() + exhausted_s
    m = re.search(r"retry after (\d+)", text, re.I)
    if m:
        until = _now() + int(m.group(1))
    else:
        m = re.search(r"in (\d+)\s*(hours?|h)\b", text, re.I)
        if m:
            until = _now() + int(m.group(1)) * 3600
        else:
            m = re.search(r"in (\d+)\s*(minutes?|m)\b", text, re.I)
            if m:
                until = _now() + int(m.group(1)) * 60
            else:
                m = re.search(r"resets? at (\d{1,2}):(\d{2})", text, re.I)
                if m:
                    lt = time.localtime(_now())
                    until = (_now() - (lt.tm_hour * 3600 + lt.tm_min * 60)
                             + int(m.group(1)) * 3600 + int(m.group(2)) * 60)
                    if until <= _now():
                        until += 86400
    st["exhausted_until"] = max(st.get("exhausted_until", 0.0), until)
    return until


# Error classification over combined stdout+stderr of a failed agy run.
_RE_TOS = re.compile(
    r"\b403\b|forbidden|disabled for violation of terms of service|違反服務條款", re.I)
_RE_QUOTA = re.compile(
    r"\b429\b|quota (?:reached|exhausted)|rate limit|weekly limit|額度", re.I)
_RE_CAPACITY = re.compile(
    r"\b503\b|no capacity|capacity exceeded|server overloaded|unavailable", re.I)


def classify_error(rc, output):
    """Return 'tos' | 'quota' | 'capacity' | 'other' from a failed run."""
    text = output or ""
    if _RE_TOS.search(text):
        return "tos"
    if _RE_QUOTA.search(text):
        return "quota"
    if _RE_CAPACITY.search(text):
        return "capacity"
    return "other"


def _run_agy(argv, env, cwd, timeout):
    """Execute agy. Returns (rc, combined_output). Injectable for tests."""
    try:
        p = subprocess.run(argv, env=env, cwd=cwd, timeout=timeout,
                           capture_output=True, text=True)
    except subprocess.TimeoutExpired:
        return 124, "agy print timeout"
    except OSError as e:
        # missing/bad binary (FileNotFoundError etc.) must surface as a
        # failed run so the engine falls through the chain to A instead of
        # an HTTP 500 internal error (U1-e failover scenario B).
        return 127, f"agy spawn failed: {e}"
    return p.returncode, (p.stdout or "") + "\n" + (p.stderr or "")


def _sanitize_schema(node):
    """Google function_declarations reject bare {"type":"array"} (missing
    items field -> HTTP 400 INVALID_ARGUMENT, rc=3). Fill items/properties
    defaults recursively so any B schema passes agy's stricter validator."""
    if isinstance(node, dict):
        out = {k: _sanitize_schema(v) for k, v in node.items()}
        if out.get("type") == "array" and "items" not in out:
            out["items"] = {"type": "string"}
        if out.get("type") == "object":
            out.setdefault("properties", {})
        return out
    if isinstance(node, list):
        return [_sanitize_schema(x) for x in node]
    return node


def _extract_schema(text):
    """Pull the schema JSON the assembler embedded in the rules block."""
    marker = "JSON 必須符合此 schema："
    i = text.find(marker)
    if i == -1:
        return None
    j = text.find("{", i)
    if j == -1:
        return None
    depth = 0
    for k in range(j, len(text)):
        if text[k] == "{":
            depth += 1
        elif text[k] == "}":
            depth -= 1
            if depth == 0:
                try:
                    return json.loads(text[j:k + 1])
                except ValueError:
                    return None
    return None


def _reply_from_output(rc, output):
    """agy --output-format json wraps the turn; dig out the assistant text.

    Field names are validated by the U1-c smoke run; keep this defensive:
    any recognizable text field is accepted, raw stdout is the last resort
    (extract.py also parses bare JSON)."""
    text = (output or "").strip()
    try:
        data = json.loads(text)
    except ValueError:
        return text
    if isinstance(data, dict):
        for key in ("result", "response", "text", "content", "output", "message"):
            v = data.get(key)
            if isinstance(v, str) and v.strip():
                return v
        msgs = data.get("messages")
        if isinstance(msgs, list):
            for m in reversed(msgs):
                if isinstance(m, dict) and m.get("role") == "assistant":
                    c = m.get("content")
                    if isinstance(c, str) and c.strip():
                        return c
    return text


class AgyAdapter(BaseAdapter):
    name = "agy"

    def __init__(self, cfg=None):
        super().__init__(cfg)
        accts = self.cfg.get("accounts") or {}
        self.acgy_path = self.cfg.get("agy_path") or AGY_PATH_DEFAULT
        self.min_interval_s = float(accts.get("min_interval_s", DEFAULT_MIN_INTERVAL_S))
        self.hourly_cap = int(accts.get("hourly_cap", DEFAULT_HOURLY_CAP))
        self.daily_cap = int(accts.get("daily_cap", DEFAULT_DAILY_CAP))
        self.models = list(accts.get("models") or DEFAULT_MODELS)
        self.exhausted_s = float(accts.get("exhausted_s", DEFAULT_EXHAUSTED_S))
        self.timeout_s = float(self.cfg.get("request_timeout_s", 120))
        self.list = accts.get("list") or []
        if not self.list:
            # engine instantiates us with adapter_cfg["agy"] only; fall back
            # to the top-level "accounts" block of bridge.json
            try:
                from ..config import load_config
                top = load_config().get("accounts") or {}
                if top:
                    accts = {**top, **{k: v for k, v in accts.items() if v}}
                    self.min_interval_s = float(accts.get("min_interval_s", self.min_interval_s))
                    self.hourly_cap = int(accts.get("hourly_cap", self.hourly_cap))
                    self.daily_cap = int(accts.get("daily_cap", self.daily_cap))
                    self.models = list(accts.get("models") or self.models)
                    self.list = accts.get("list") or []
            except Exception:
                pass
        self._runner = self.cfg.get("runner")  # test injection: (argv, env, cwd, timeout)
        _get_quota_log(self.cfg)  # resolve quota-log path once (cfg["quota_log"] injectable)
        # U1-e rule 2b: "exhausted_until" in accounts.list injects a
        # temporary exhausted mark (ISO local time or epoch) so failover
        # can be tested via bridge.json without burning quota. Only ever
        # raises the mark; a later in-process mark keeps the later value.
        for a in self.list:
            until = _parse_exhausted_until(a.get("exhausted_until"))
            if until is not None:
                with _lock:
                    st = _acct_state(a.get("name") or "?")
                    st["exhausted_until"] = max(st.get("exhausted_until", 0.0),
                                                until)
        self._last_prompt = None
        self._pending_fix = None
        self._reply = None
        self._tmp = None
        # U1-e smoke bugfix: attach_file() appends unconditionally; without
        # init the first real job with assembler temp files crashed with
        # AttributeError (mock tests never hit attach_file).
        self._attachments = []

    # --- lifecycle -----------------------------------------------------
    def open_new_chat(self):
        self._last_prompt = None
        self._pending_fix = None
        self._reply = None
        self._attachments = []

    def select_model(self, prefs):
        # agy models come from the accounts config (low -> medium order),
        # not the web model_prefs; prefs ignored by design (U1-c rule 5).
        self.model_label = self.models[0] if self.models else "agy"
        return self.model_label

    def attach_file(self, path):
        try:
            with open(path, encoding="utf-8") as f:
                self._attachments.append(f.read())
        except OSError:
            self._attachments.append("")

    def send(self, text):
        if self._last_prompt is None:
            self._last_prompt = text
            self._attachments = getattr(self, "_attachments", [])
            prompt = text + "\n\n" + "\n\n".join(getattr(self, "_attachments", []))
        else:
            # repair round: agy print mode is stateless, so resend the
            # original payload plus the engine's fix instruction
            prompt = self._last_prompt + "\n\n" + text
        self._do_call(prompt)

    def wait_done(self, timeout):
        return True

    def read_last_reply(self):
        return self._reply or ""

    def note_repair(self, text):
        self._pending_fix = text

    def close(self):
        if self._tmp:
            try:
                os.rmdir(self._tmp)
            except OSError:
                pass
            self._tmp = None

    # --- core: account rotation + rate gates ---------------------------
    def _candidates(self):
        """(account, st) pairs in configured priority order, usable now."""
        now = _now()
        out = []
        for a in self.list:
            name = a.get("name") or "?"
            st = _acct_state(name)
            if st["exhausted_until"] > now:
                continue
            if len(st["hourly"]) >= self.hourly_cap:
                continue
            if st["daily"][1] >= self.daily_cap:
                continue
            out.append((a, st))
        return out

    def _do_call(self, prompt):
        global _last_call_mono, _disabled
        with _lock:
            flag = _load_disabled_flag(self.cfg)
            if flag:
                raise AdapterError(
                    f"agy disabled for ALL accounts (403/ToS at {flag['at']}: "
                    f"{flag['reason']}); needs manual confirmation")
            cands = self._candidates()
            if not cands:
                raise AdapterError("all agy accounts unavailable "
                                   "(exhausted or rate-capped); falling back to A")
            # global min-interval gate (bounded by request timeout)
            wait = _last_call_mono + self.min_interval_s - _mono()
            if 0 < wait <= self.timeout_s:
                time.sleep(wait)
            elif wait > self.timeout_s:
                raise AdapterError(f"agy min interval {self.min_interval_s}s "
                                   "not reachable before timeout")

            last_err = None
            for acct, st in cands:
                name = acct.get("name") or "?"
                # per model ladder on THIS account (503 -> next model)
                for model in self.models:
                    rc, out = self._invoke(acct, model, prompt)
                    kind = classify_error(rc, out) if rc != 0 else "ok"
                    # U1-e supervisor rule 2: EVERY dispatched call counts
                    # against the hourly/daily caps — rejected requests
                    # (503 model switch, quota, tos, other) included — and
                    # gets one JSONL line in the quota log. _candidates()
                    # gates on the same counters, so caps sum naturally
                    # before the limit. Still under _lock (thread-safe).
                    st["hourly"].append(_now())
                    st["daily"] = (st["daily"][0], st["daily"][1] + 1)
                    _append_quota_log(name, model, kind, rc)
                    if kind == "ok":
                        _last_call_mono = _mono()
                        self.model_label = model
                        self._reply = _reply_from_output(rc, out)
                        return
                    if kind == "capacity":
                        last_err = f"{name}/{model}: 503 no capacity"
                        continue  # same account, next model
                    if kind == "quota":
                        until = _mark_exhausted(st, out, self.exhausted_s)
                        last_err = (f"{name}: quota exhausted until "
                                    f"{time.strftime('%H:%M', time.localtime(until))}")
                        break  # next account
                    if kind == "tos":
                        _disabled = {"reason": out[:200],
                                     "at": time.strftime("%Y-%m-%dT%H:%M:%S")}
                        _persist_disabled(out[:200])
                        raise AdapterError(
                            "agy DISABLED for all accounts: 403/Terms of "
                            "Service violation detected; falling back to A, "
                            "manual confirmation required")
                    last_err = f"{name}/{model}: agy failed rc={rc}"
                    break  # unknown error: don't burn more calls
            _last_call_mono = _mono()
            # account names only in messages — never leak HOME paths (rule 7)
            if not self._candidates():
                raise AdapterError("all agy accounts unavailable "
                                   "(exhausted or rate-capped); falling back to A")
            raise AdapterError(last_err or "agy call failed")

    def _invoke(self, acct, model, prompt):
        if self._tmp is None:
            self._tmp = tempfile.mkdtemp(prefix="agy-cwd-")
        argv = [self.acgy_path, "--print", prompt,
                "--model", model,
                "--effort", self.cfg.get("effort", "low"),
                "--disable-slash-commands",
                "--output-format", "json",
                "--print-timeout", f"{int(self.timeout_s)}s"]
        schema = _extract_schema(prompt)
        if schema is not None:
            schema = _sanitize_schema(schema)
            sf = os.path.join(self._tmp, "schema.json")
            with open(sf, "w", encoding="utf-8") as f:
                json.dump(schema, f, ensure_ascii=False)
            argv += ["--json-schema", sf]
        home = os.path.expanduser(acct.get("home") or "~")
        env = {
            "HOME": home,
            "PATH": "/usr/bin:/bin:/usr/sbin:/sbin"
                    + os.pathsep + os.path.dirname(self.acgy_path),
            "USER": os.environ.get("USER", ""),
            "LOGNAME": os.environ.get("LOGNAME", ""),
            "TMPDIR": os.environ.get("TMPDIR", "/tmp"),
            "LANG": "en_US.UTF-8",
        }
        env.update({k: v for k, v in (acct.get("env_extra") or {}).items()})
        runner = self._runner or _run_agy
        return runner(argv, env, self._tmp, self.timeout_s)
