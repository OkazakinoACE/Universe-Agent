"""Automatic supervisor watchdog (SPEC_CONFIRMED C).

Default OFF. With ``supervisor.enabled`` False — or ``supervisor.model`` an
empty string — this module fires NOTHING: no polling sender call, no model
call, no network. That is the load-bearing guarantee the tests assert.

When a model IS configured, the gateway's periodic tick may call ``tick()``.
The watchdog reads a task status file (STATUS.md-style, first line
``STATE: <word>``) and only sends a review request while the state is
WAITING_REVIEW or blocked, respecting three rate limits:

* at most one check per ``interval_minutes`` (default 30),
* at most ``max_per_hour`` sends per rolling hour (default 1),
* at most ``max_per_day`` sends per rolling day (default 8).

State (last check / send timestamps) is passed in and returned by the caller
so it can live wherever the host wants (gateway process dict, JSON file...).
Timestamps are epoch seconds; ``now`` is injectable for tests.
"""
from __future__ import annotations

import os
import re
from typing import Any, Callable, Dict, Optional

FIRE_STATES = {"WAITING_REVIEW", "blocked"}

_STATE_RE = re.compile(r"^\s*STATE:\s*([A-Z_]+)\s*$")


def read_state(status_file: str) -> Optional[str]:
    """Return the STATE word from the first matching line, or None."""
    if not status_file:
        return None
    try:
        with open(status_file, encoding="utf-8") as f:
            for line in f:
                m = _STATE_RE.match(line)
                if m:
                    return m.group(1)
                # STATUS.md convention: STATE is the first line; stop early
                # if the file clearly doesn't follow it.
                if line.strip() and not line.lstrip().startswith("#"):
                    break
    except OSError:
        return None
    return None


def should_fire(
    cfg: Dict[str, Any],
    now: float,
    state: Dict[str, Any],
    status_state: Optional[str] = None,
) -> bool:
    """Pure gate: would a send be allowed right now?

    ``cfg``    — the ``supervisor`` config block.
    ``now``    — epoch seconds.
    ``state``  — mutable watchdog state keys: ``last_check_ts``,
                 ``send_ts`` (list of epoch seconds of past sends).
    ``status_state`` — the STATE word already read (None = re-read from
                 cfg['status_file'] here).
    """
    if not cfg.get("enabled", False):
        return False
    if not str(cfg.get("model", "")).strip():
        return False

    status_state = status_state or read_state(str(cfg.get("status_file", "")))
    if status_state not in FIRE_STATES:
        return False

    interval = float(cfg.get("interval_minutes", 30)) * 60.0
    last_check = float(state.get("last_check_ts", 0.0))
    if now - last_check < interval:
        return False

    sends = list(state.get("send_ts", ()))
    max_hour = int(cfg.get("max_per_hour", 1))
    max_day = int(cfg.get("max_per_day", 8))
    if max_hour <= 0 or max_day <= 0:
        return False
    if sum(1 for t in sends if now - t < 3600.0) >= max_hour:
        return False
    if sum(1 for t in sends if now - t < 86400.0) >= max_day:
        return False
    return True


def tick(
    cfg: Dict[str, Any],
    state: Dict[str, Any],
    status_reader: Optional[Callable[[], Optional[str]]] = None,
    sender: Optional[Callable[[str], Any]] = None,
    now: Optional[float] = None,
) -> Optional[str]:
    """One watchdog tick. Returns the sent message text, or None (zero calls).

    ``status_reader()`` returns the current STATE word (defaults to reading
    cfg['status_file']). ``sender(message)`` performs the actual outbound
    review request. When the gate says no, NEITHER is called — that is the
    default-off guarantee.
    """
    import time as _time

    if now is None:
        now = _time.time()

    status_state = status_reader() if status_reader else read_state(
        str(cfg.get("status_file", ""))
    )
    if not should_fire(cfg, now, state, status_state=status_state):
        return None

    message = (
        f"自動督導提醒：任務狀態已為 {status_state}，"
        f"已超過 {cfg.get('interval_minutes', 30)} 分鐘節奏，請督導查看。"
    )
    if sender is None:
        return None

    sender(message)
    state["last_check_ts"] = now
    sends = list(state.get("send_ts", ()))
    sends.append(now)
    # keep only the rolling-day window
    state["send_ts"] = [t for t in sends if now - t < 86400.0]
    return message
