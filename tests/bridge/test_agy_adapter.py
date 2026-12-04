"""U1-c agy adapter tests — ALL mocked (supervisor rule: rotation and quota
exhaustion must never be tested by burning real quota).

The subprocess runner is injected via cfg["runner"], so nothing here ever
executes the real agy binary. Module-level state (accounts, disable flag,
interval clock, state file) is reset per test.
"""
import json
import time

import pytest

from universe_bridge.adapters import agy as agy_mod
from universe_bridge.adapters.agy import AgyAdapter
from universe_bridge.adapters.base import AdapterError


@pytest.fixture(autouse=True)
def clock(tmp_path, monkeypatch):
    """Fresh module state per test; fake clocks so the 20s gate never sleeps."""
    agy_mod._accounts.clear()
    agy_mod._disabled = None
    agy_mod._last_call_mono = 0.0
    agy_mod._state_file = str(tmp_path / "agy_state.json")
    agy_mod._quota_log = str(tmp_path / "agy_quota.jsonl")  # keep tests off the real dev file
    c = {"t": 1_800_000_000.0, "m": 1000.0}
    monkeypatch.setattr(agy_mod, "_now", lambda: c["t"])
    monkeypatch.setattr(agy_mod, "_mono", lambda: c["m"])
    yield c


HOME1 = "/Users/tester"
HOME2 = "/Users/tester/.agy-accounts/acct2"


def make_cfg(runner, **over):
    accounts = {
        "min_interval_s": 0,          # tests that need it set it explicitly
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


def ok_runner(payload='{"result": "{\\"ok\\": true}"}'):
    def run(argv, env, cwd, timeout):
        run.calls.append((argv, env))
        return 0, payload
    run.calls = []
    return run


def seq_runner(results):
    """results: list of (rc, output) consumed per invocation."""
    def run(argv, env, cwd, timeout):
        run.calls.append((argv, env))
        return results.pop(0)
    run.calls = []
    return run


def new_adapter(cfg):
    a = AgyAdapter(cfg)
    a.open_new_chat()
    a.select_model(None)
    return a


PROMPT = "請輸出 JSON。" + "附件內容" * 10


# ── argv / env construction ─────────────────────────────────────────────
def test_argv_and_home_env():
    r = ok_runner()
    a = new_adapter(make_cfg(r))
    a.send(PROMPT)
    assert a.read_last_reply() == '{"ok": true}'
    argv, env = r.calls[0]
    assert argv[0] == "/opt/agy"
    assert "--print" in argv and "--disable-slash-commands" in argv
    assert "--output-format" in argv and "json" in argv
    i = argv.index("--model"); assert argv[i + 1] == "gemini-3.8-flash-low"
    i = argv.index("--effort"); assert argv[i + 1] == "low"
    assert env["HOME"] == HOME1
    # prompt travels in argv, attachments inlined
    assert PROMPT in argv[2]


def test_schema_flag_extracted_from_rules_block():
    schema = {"type": "object", "required": ["action"]}
    text = ("系統提示\n[輸出格式規則]\nJSON 必須符合此 schema：\n"
            + json.dumps(schema) + "\n其他說明")
    r = ok_runner()
    a = new_adapter(make_cfg(r))
    a.send(text)
    argv, env = r.calls[0]
    assert "--json-schema" in argv
    with open(argv[argv.index("--json-schema") + 1], encoding="utf-8") as f:
        got = json.load(f)
    # sanitized copy: same contract, agy-required defaults filled in
    assert got["type"] == "object" and got["required"] == ["action"]
    assert got["properties"] == {}


def test_repair_resends_original_prompt_with_fix():
    calls = []

    def run(argv, env, cwd, timeout):
        calls.append(argv[2])
        if len(calls) == 1:
            return 0, '{"result": "not json at all"}'
        return 0, '{"result": "{\\"ok\\": 1}"}'

    a = new_adapter(make_cfg(run))
    a.send(PROMPT)
    a.note_repair("格式不合格，請重新輸出。")
    a.send("格式不合格，請重新輸出。")
    assert PROMPT in calls[1] and "格式不合格" in calls[1]


# ── failover ladder ─────────────────────────────────────────────────────
def test_503_switches_model_on_same_account_not_account():
    r = seq_runner([
        (1, "HTTP 503 No capacity available"),          # acct1/low
        (0, '{"result": "{\\"ok\\": 1}"}'),              # acct1/medium
    ])
    a = new_adapter(make_cfg(r))
    a.send(PROMPT)
    assert a.model_label == "gemini-3.8-flash-medium"
    assert [env["HOME"] for _, env in r.calls] == [HOME1, HOME1]


def test_429_marks_exhausted_and_rotates_to_next_account():
    r = seq_runner([
        (1, "HTTP 429 quota reached, retry after 3600"),
        (0, '{"result": "{\\"ok\\": 1}"}'),
    ])
    a = new_adapter(make_cfg(r))
    a.send(PROMPT)
    assert r.calls[1][1]["HOME"] == HOME2          # rotated to acct2
    st = agy_mod._accounts["acct1"]
    assert st["exhausted_until"] > agy_mod._now()  # acct1 marked exhausted
    assert st["exhausted_until"] <= agy_mod._now() + 3700  # honored reset hint


def test_quota_without_reset_hint_uses_default_window():
    r = seq_runner([(1, "rate limit exceeded"),
                    (0, '{"result": "{}"}')])
    a = new_adapter(make_cfg(r, accounts_over={"exhausted_s": 120}))
    a.send(PROMPT)
    st = agy_mod._accounts["acct1"]
    assert 0 < st["exhausted_until"] - agy_mod._now() <= 130


def test_all_accounts_exhausted_raises_for_engine_fallback():
    r = seq_runner([
        (1, "429 quota reached"),   # acct1
        (1, "429 quota reached"),   # acct2
    ])
    a = new_adapter(make_cfg(r))
    with pytest.raises(AdapterError) as ei:
        a.send(PROMPT)
    assert "all agy accounts unavailable" in str(ei.value)
    # a second adapter (new job) must also refuse without calling agy again
    r2 = seq_runner([])
    a2 = new_adapter(make_cfg(r2))
    with pytest.raises(AdapterError):
        a2.send(PROMPT)
    assert r2.calls == []


# ── 403 / Terms of Service kill switch ──────────────────────────────────
def test_403_disables_all_accounts_persistently():
    r = seq_runner([(1, "HTTP 403 disabled for violation of Terms of Service")])
    a = new_adapter(make_cfg(r))
    with pytest.raises(AdapterError) as ei:
        a.send(PROMPT)
    assert "DISABLED for all accounts" in str(ei.value)
    # persisted to the state file (survives restart)
    with open(agy_mod._state_file, encoding="utf-8") as f:
        data = json.load(f)
    assert data["disabled"] is True
    # any later adapter instance refuses immediately, zero agy calls
    r2 = seq_runner([])
    a2 = new_adapter(make_cfg(r2))
    with pytest.raises(AdapterError) as ei2:
        a2.send(PROMPT)
    assert "agy disabled for ALL accounts" in str(ei2.value)
    assert r2.calls == []
    # manual clear (Jimmy confirms) re-enables
    agy_mod.reset_disabled_flag_for_test()
    agy_mod._state_file = "/nonexistent/agy_state.json"
    r3 = ok_runner()
    a3 = new_adapter(make_cfg(r3))
    a3.send(PROMPT)
    assert len(r3.calls) == 1


def test_error_messages_never_leak_account_homes():
    r = seq_runner([(1, "429 quota reached"), (1, "429 quota reached")])
    a = new_adapter(make_cfg(r))
    with pytest.raises(AdapterError) as ei:
        a.send(PROMPT)
    msg = str(ei.value)
    assert HOME1 not in msg and HOME2 not in msg
    assert "acct1" in msg or "acct2" in msg or "unavailable" in msg


# ── rate gates ──────────────────────────────────────────────────────────
def test_hourly_cap_skips_account(clock):
    st = agy_mod._acct_state("acct1")
    for _ in range(30):
        st["hourly"].append(clock["t"])
    r = ok_runner()
    a = new_adapter(make_cfg(r))
    a.send(PROMPT)
    assert r.calls[0][1]["HOME"] == HOME2   # acct1 rate-capped -> acct2


def test_daily_cap_blocks_all_accounts(clock):
    for name in ("acct1", "acct2"):
        st = agy_mod._acct_state(name)
        st["daily"] = (st["daily"][0], 200)
    r = ok_runner()
    a = new_adapter(make_cfg(r))
    with pytest.raises(AdapterError):
        a.send(PROMPT)
    assert r.calls == []


def test_min_interval_gates_second_call(clock, monkeypatch):
    slept = []

    def fake_sleep(s):
        slept.append(s)
        clock["m"] += s

    monkeypatch.setattr(agy_mod.time, "sleep", fake_sleep)
    r = ok_runner()
    cfg = make_cfg(r, accounts_over={"min_interval_s": 20})
    a1 = new_adapter(cfg)
    a1.send(PROMPT)
    a2 = new_adapter(cfg)
    a2.send(PROMPT)
    assert slept and slept[0] == pytest.approx(20.0, abs=0.5)


# ── reply extraction robustness ─────────────────────────────────────────
def test_reply_field_variants():
    for payload, expect in [
        ('{"result": "A"}', "A"),
        ('{"response": {"x": 1}}', None),   # dict value -> falls to raw text
        ('{"messages": [{"role": "user", "content": "q"},'
         '{"role": "assistant", "content": "B"}]}', "B"),
        ('plain text reply', "plain text reply"),
    ]:
        r = ok_runner(payload)
        a = new_adapter(make_cfg(r))
        a.send(PROMPT)
        got = a.read_last_reply()
        if expect is not None:
            assert got == expect
        else:
            assert "x" in got  # raw text fallback, extract.py can still parse


def test_classify_error_table():
    assert agy_mod.classify_error(1, "HTTP 503 No capacity") == "capacity"
    assert agy_mod.classify_error(1, "429 quota reached") == "quota"
    assert agy_mod.classify_error(1, "weekly limit hit") == "quota"
    assert agy_mod.classify_error(1, "403 Forbidden") == "tos"
    assert agy_mod.classify_error(1, "違反服務條款而停用") == "tos"
    assert agy_mod.classify_error(1, "some other crash") == "other"


def test_sanitize_schema_fills_array_items():
    """Google function_declarations reject bare {"type":"array"} (400)."""
    src = {"type": "object", "properties": {
        "decisions": {"type": "array"},
        "nested": {"type": "object"},
        "ids": {"type": "array", "items": {"type": "string"}},
    }}
    out = agy_mod._sanitize_schema(src)
    assert out["properties"]["decisions"]["items"] == {"type": "string"}
    assert out["properties"]["nested"]["properties"] == {}
    assert out["properties"]["ids"]["items"] == {"type": "string"}  # untouched
    assert src["properties"]["decisions"] == {"type": "array"}  # no mutation


def test_print_timeout_carries_unit():
    """agy parses --print-timeout as a Go duration; bare seconds = rc=2."""
    r = ok_runner()
    a = new_adapter(make_cfg(r, request_timeout_s=60))
    a.send(PROMPT)
    argv, _ = r.calls[0]
    assert argv[argv.index("--print-timeout") + 1] == "60s"
