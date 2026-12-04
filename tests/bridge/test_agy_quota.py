"""U1-e supervisor rule 2/2b tests — counting口径 + quota log + injected
exhaustion. ALL mocked (injected runner, fake clocks); zero real quota.

口径 (rule 2): every dispatched _invoke counts against hourly/daily —
including rejected requests (503 model switch, quota, tos, other) — and
each dispatch appends one JSONL line {ts, acct, model, kind, rc} to the
quota log (cfg["quota_log"] injectable; never HOME paths, never PII).

rule 2b: accounts.list[i].exhausted_until (ISO local time or epoch)
injects a temporary exhausted mark at adapter load — failover testable
via bridge.json without burning quota.
"""
import json
import os
from datetime import datetime

import pytest

from universe_bridge.adapters import agy as agy_mod
from universe_bridge.adapters.agy import AgyAdapter
from universe_bridge.adapters.base import AdapterError


@pytest.fixture(autouse=True)
def clock(tmp_path, monkeypatch):
    """Fresh module state per test; fake clocks; quota log into tmp_path."""
    agy_mod._accounts.clear()
    agy_mod._disabled = None
    agy_mod._last_call_mono = 0.0
    agy_mod._state_file = str(tmp_path / "agy_state.json")
    agy_mod._quota_log = str(tmp_path / "agy_quota.jsonl")
    c = {"t": 1_800_000_000.0, "m": 1000.0}
    monkeypatch.setattr(agy_mod, "_now", lambda: c["t"])
    monkeypatch.setattr(agy_mod, "_mono", lambda: c["m"])
    yield c


HOME1 = "/Users/tester"
HOME2 = "/Users/tester/.agy-accounts/acct2"
PROMPT = "請輸出 JSON。" + "附件內容" * 10


def make_cfg(runner, **over):
    accounts = {
        "min_interval_s": 0,
        "hourly_cap": 30,
        "daily_cap": 200,
        "models": ["gemini-3.8-flash-low", "gemini-3.8-flash-medium"],
        "list": [{"name": "acct1", "home": HOME1},
                 {"name": "acct2", "home": HOME2}],
    }
    accounts.update(over.pop("accounts_over", {}))
    cfg = {
        "agy_path": "/opt/agy",
        "request_timeout_s": 60,
        "accounts": accounts,
        "runner": runner,
    }
    cfg.update(over)
    return cfg


def seq_runner(results):
    def run(argv, env, cwd, timeout):
        run.calls.append((argv, env))
        return results.pop(0)
    run.calls = []
    return run


def ok_runner():
    return seq_runner([(0, '{"result": "{\\"ok\\": 1}"}')] * 8)


def new_adapter(cfg):
    a = AgyAdapter(cfg)
    a.open_new_chat()
    a.select_model(None)
    return a


def quota_lines():
    p = agy_mod._quota_log
    if not os.path.exists(p):
        return []
    with open(p, encoding="utf-8") as f:
        return [json.loads(l) for l in f if l.strip()]


# ── rule 2: counting口径 — rejected requests count too ────────────────
def test_503_model_switch_counts_both_dispatches(clock):
    """503 on low -> medium on the SAME account: hourly +2, daily +2."""
    r = seq_runner([
        (1, "HTTP 503 No capacity available"),
        (0, '{"result": "{\\"ok\\": 1}"}'),
    ])
    a = new_adapter(make_cfg(r))
    a.send(PROMPT)
    st = agy_mod._accounts["acct1"]
    assert len(st["hourly"]) == 2
    assert st["daily"][1] == 2


def test_quota_rejection_counts_against_caps(clock):
    """acct1 quota-rejected request still counts; acct2's ok counts."""
    r = seq_runner([
        (1, "HTTP 429 quota reached, retry after 3600"),
        (0, '{"result": "{\\"ok\\": 1}"}'),
    ])
    a = new_adapter(make_cfg(r))
    a.send(PROMPT)
    assert len(agy_mod._accounts["acct1"]["hourly"]) == 1
    assert agy_mod._accounts["acct1"]["daily"][1] == 1
    assert len(agy_mod._accounts["acct2"]["hourly"]) == 1
    assert agy_mod._accounts["acct2"]["daily"][1] == 1


def test_all_exhausted_fallback_counts_rejected_requests(clock):
    """Both accounts quota-rejected -> AdapterError; both rejected
    dispatches were counted (cap sums include rejected requests)."""
    r = seq_runner([(1, "429 quota reached"), (1, "429 quota reached")])
    a = new_adapter(make_cfg(r))
    with pytest.raises(AdapterError):
        a.send(PROMPT)
    assert len(agy_mod._accounts["acct1"]["hourly"]) == 1
    assert len(agy_mod._accounts["acct2"]["hourly"]) == 1
    lines = quota_lines()
    assert [l["kind"] for l in lines] == ["quota", "quota"]


def test_hourly_cap_counts_rejected_toward_limit(clock):
    """29 rejected dispatches + gate: the 30th slot is the last one
    _candidates() offers on that account (rejected calls eat the cap)."""
    st = agy_mod._acct_state("acct1")
    for _ in range(29):
        st["hourly"].append(clock["t"])
    r = seq_runner([(1, "some other crash"), (0, '{"result": "ok"}')])
    a = new_adapter(make_cfg(r))
    a.send(PROMPT)  # acct1/low rejected -> hourly hits 30 -> acct2 takes over
    assert len(agy_mod._accounts["acct1"]["hourly"]) == 30
    assert r.calls[1][1]["HOME"] == HOME2


# ── rule 2: quota log JSONL ────────────────────────────────────────────
def test_quota_log_one_line_per_dispatch_with_full_fields(clock):
    r = seq_runner([
        (1, "HTTP 503 No capacity available"),   # acct1/low
        (1, "HTTP 429 quota reached"),           # acct1/medium
        (0, '{"result": "{\\"ok\\": 1}"}'),      # acct2/low
    ])
    a = new_adapter(make_cfg(r))
    a.send(PROMPT)
    lines = quota_lines()
    assert len(lines) == 3
    for l in lines:
        assert set(l) == {"ts", "acct", "model", "kind", "rc"}
        assert l["acct"] in ("acct1", "acct2")
        assert l["kind"] in ("ok", "capacity", "quota", "tos", "other")
        assert isinstance(l["ts"], float) and isinstance(l["rc"], int)
    assert [(l["acct"], l["kind"]) for l in lines] == [
        ("acct1", "capacity"), ("acct1", "quota"), ("acct2", "ok")]


def test_quota_log_never_contains_home_paths(clock):
    r = seq_runner([(1, "429 quota reached"), (0, '{"result": "x"}')])
    a = new_adapter(make_cfg(r))
    a.send(PROMPT)
    with open(agy_mod._quota_log, encoding="utf-8") as f:
        raw = f.read()
    assert HOME1 not in raw and HOME2 not in raw
    assert os.path.expanduser("~") not in raw


def test_quota_log_path_injectable_via_cfg(clock, tmp_path):
    agy_mod._quota_log = None  # force cfg["quota_log"] resolution
    target = tmp_path / "custom" / "quota.jsonl"
    r = ok_runner()
    a = new_adapter(make_cfg(r, quota_log=str(target)))
    a.send(PROMPT)
    assert target.exists()
    with open(target, encoding="utf-8") as f:
        assert json.loads(f.readline())["kind"] == "ok"


def test_quota_log_write_failure_is_silent(clock):
    """Unwritable quota path must not break the main flow."""
    agy_mod._quota_log = "/nonexistent-dir-u1e/quota/agy_quota.jsonl"
    r = ok_runner()
    a = new_adapter(make_cfg(r))
    a.send(PROMPT)
    assert a.read_last_reply() == '{"ok": 1}'


# ── rule 2b: exhausted_until injection ─────────────────────────────────
def iso_at(epoch):
    """ISO local-time string that _parse_exhausted_until round-trips to."""
    return datetime.fromtimestamp(epoch).isoformat(timespec="seconds")


def test_exhausted_until_iso_skips_account_next_takes_over(clock):
    until = iso_at(clock["t"] + 3600)
    r = ok_runner()
    cfg = make_cfg(r, accounts_over={"list": [
        {"name": "acct1", "home": HOME1, "exhausted_until": until},
        {"name": "acct2", "home": HOME2},
    ]})
    a = new_adapter(cfg)
    a.send(PROMPT)
    assert r.calls[0][1]["HOME"] == HOME2      # acct1 skipped, acct2 handled
    assert agy_mod._accounts["acct1"]["exhausted_until"] == pytest.approx(
        clock["t"] + 3600, abs=2)


def test_exhausted_until_epoch_number_also_accepted(clock):
    r = ok_runner()
    cfg = make_cfg(r, accounts_over={"list": [
        {"name": "acct1", "home": HOME1, "exhausted_until": clock["t"] + 600},
        {"name": "acct2", "home": HOME2},
    ]})
    a = new_adapter(cfg)
    a.send(PROMPT)
    assert r.calls[0][1]["HOME"] == HOME2


def test_exhausted_until_recovers_after_expiry(clock):
    until = iso_at(clock["t"] + 60)
    r = ok_runner()
    cfg = make_cfg(r, accounts_over={"list": [
        {"name": "acct1", "home": HOME1, "exhausted_until": until},
        {"name": "acct2", "home": HOME2},
    ]})
    a = new_adapter(cfg)
    a.send(PROMPT)
    assert r.calls[0][1]["HOME"] == HOME2
    clock["t"] += 120                          # past the mark
    r2 = ok_runner()
    a2 = new_adapter(make_cfg(r2, accounts_over={"list": [
        {"name": "acct1", "home": HOME1, "exhausted_until": until},
        {"name": "acct2", "home": HOME2},
    ]}))
    a2.send(PROMPT)
    assert r2.calls[0][1]["HOME"] == HOME1     # acct1 usable again


def test_exhausted_until_only_raises_never_lowers(clock):
    """A later in-process mark survives an earlier injected value."""
    st = agy_mod._acct_state("acct1")
    st["exhausted_until"] = clock["t"] + 7200  # runtime mark (later)
    new_adapter(make_cfg(ok_runner(), accounts_over={"list": [
        {"name": "acct1", "home": HOME1, "exhausted_until": iso_at(clock["t"] + 60)},
        {"name": "acct2", "home": HOME2},
    ]}))
    assert st["exhausted_until"] == pytest.approx(clock["t"] + 7200, abs=2)


def test_exhausted_until_unparseable_ignored(clock):
    r = ok_runner()
    cfg = make_cfg(r, accounts_over={"list": [
        {"name": "acct1", "home": HOME1, "exhausted_until": "not-a-date"},
        {"name": "acct2", "home": HOME2},
    ]})
    a = new_adapter(cfg)
    a.send(PROMPT)
    assert r.calls[0][1]["HOME"] == HOME1      # bad value -> no skip
