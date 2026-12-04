"""U1-d gemini_web adapter tests — ALL mocked (supervisor rule: this round
is zero real browser; every ego-browser call goes through cfg["runner"]).

The injected runner receives the Node script text + timeout and returns
(rc, combined_output) exactly like _run_node; it also writes the space-id
file the way the real script tail does, so spaceId continuation is tested.
Module state (paused flag, interval clock, state file path) is reset per
test, mirroring tests/bridge/test_agy_adapter.py.
"""
import json
import os

import pytest

from universe_bridge.adapters import gemini_web as gw
from universe_bridge.adapters.base import (AdapterError, ChallengeDetected,
                                           TimeoutDetected)


@pytest.fixture(autouse=True)
def clock(tmp_path, monkeypatch):
    """Fresh module state per test; fake clocks so the 20s gate never sleeps
    unless the test wants it."""
    gw._paused = None
    gw._last_call_mono = 0.0
    gw._state_file = str(tmp_path / "gemini_web_state.json")
    c = {"t": 1_800_000_000.0, "m": 1000.0}
    monkeypatch.setattr(gw, "_now", lambda: c["t"])
    monkeypatch.setattr(gw, "_mono", lambda: c["m"])
    monkeypatch.setattr(gw, "_jitter", lambda lo, hi: 0.0)  # jitter off
    yield c


# ── fake ego-browser runner ─────────────────────────────────────────────
DEFAULT_REPLIES = {
    "new_chat": {"url": "https://gemini.google.com/app", "label": "p1"},
    "model_probe": {"menu": None},
    "menu_items": {"items": ["Gemini 3.0 Flash 快速", "Gemini 3.0 Pro"]},
    "pick_model": {},
    "escape": {"kept": True},
    "upload": {"via": "input"},
    "send": {"sent": True, "via": "button"},
    "wait_done": {"done": True, "stopSeen": False, "len": 120},
    "read_reply": {"text": "這是模型回覆"},
    "signin": {"url": "https://gemini.google.com/app",
               "hasPasswd": False, "chooser": False},
    "challenge": {"captcha": False, "consent": False, "text": ""},
    "finish": {"finished": True},
}

_MENU_SEL = 'button[aria-label*="model"]'


def _tag(script):
    """Classify a Node script by its probe marker / distinctive body."""
    for line in script.splitlines():
        if line.startswith("//probe:"):
            return line[len("//probe:"):].strip()
    if "task.finish" in script:
        return "finish"
    if "hasPasswd" in script:
        return "signin"
    if "captcha" in script:
        return "challenge"
    if "const deadline" in script:
        return "wait_done"
    if "role=menuitem" in script:
        return "menu_items"
    if "pick model" in script:
        return "pick_model"
    if "Escape" in script:
        return "escape"
    if "setInputFiles" in script:
        return "upload"
    if "const text = await page.evaluate" in script:
        return "read_reply"
    return "unknown"


def make_runner(tmp_path, space_id=7, replies=None, rc=0):
    """Fake ego-browser: records every script, writes the space-id file
    like the real tail does, answers per tag. NEVER launches a browser."""
    idfile = tmp_path / "space_id"
    over = dict(DEFAULT_REPLIES)
    if replies:
        over.update(replies)

    def run(script, timeout):
        run.scripts.append(script)
        tag = _tag(script)
        assert tag != "unknown", "unclassified script: %r" % script[:200]
        idfile.write_text(str(space_id))
        payload = over[tag]
        return rc, (json.dumps(payload, ensure_ascii=False) if payload
                    is not None else "")
    run.scripts = []
    run.idfile = idfile
    return run


def make_cfg(tmp_path, runner, **over):
    cfg = {
        "state_file": str(tmp_path / "gemini_web_state.json"),
        "space_id_file": str(tmp_path / "space_id"),
        "min_interval_s": 0,     # tests that need the gate set it explicitly
        "jitter_s": 0,
        "request_timeout_s": 60,
        "runner": runner,
    }
    cfg.update(over)
    return cfg


def new_adapter(tmp_path, runner, **over):
    return gw.GeminiWebAdapter(make_cfg(tmp_path, runner, **over))


# ── happy path: call order + spaceId continuation + close ──────────────
def test_full_flow_call_order_and_spaceid_continuation(tmp_path):
    r = make_runner(tmp_path, space_id=7,
                    replies={"model_probe": {"menu": _MENU_SEL}})
    a = new_adapter(tmp_path, r)
    assert a.open_new_chat()["ok"] is True
    assert a.space_id == 7                       # read back from id file
    assert a.select_model(["快速"]) == "Gemini 3.0 Flash 快速"
    a.attach_file("/tmp/x.txt")
    assert a.send("hello")["ok"] is True
    assert a.wait_done(30) is True
    assert a.read_last_reply() == "這是模型回覆"
    tags = [_tag(s) for s in r.scripts]
    assert tags == ["new_chat", "model_probe", "menu_items", "pick_model",
                    "upload", "send", "wait_done", "read_reply"]
    # first script creates the space by name; every later one claims the id
    assert "taskSpace('webllm-gemini')" in r.scripts[0]
    assert "claimTaskSpace(7)" in r.scripts[1]
    assert all("claimTaskSpace(7)" in s for s in r.scripts[1:])
    a.close()
    assert _tag(r.scripts[-1]) == "finish"
    assert a.space_id is None
    assert not r.idfile.exists()                 # stale id dropped on close


def test_close_finishes_with_keep_empty_list(tmp_path):
    r = make_runner(tmp_path)
    a = new_adapter(tmp_path, r)
    a.open_new_chat()
    a.close()
    fin = r.scripts[-1]
    assert "finish({ keep: [] })" in fin         # never keep:false (TypeError)
    assert "keep: false" not in fin
    # close on a fresh adapter (no space) makes zero browser calls
    r2 = make_runner(tmp_path)
    a2 = new_adapter(tmp_path, r2)
    a2.close()
    assert r2.scripts == []


def test_close_survives_runner_failure(tmp_path):
    r = make_runner(tmp_path, rc=1)
    a = new_adapter(tmp_path, r)
    with pytest.raises(AdapterError):
        a.open_new_chat()                        # rc=1 surfaces as error
    a2 = new_adapter(tmp_path, make_runner(tmp_path, space_id=9))
    a2.open_new_chat()
    r3 = make_runner(tmp_path, rc=3)             # finish call itself fails
    r3.idfile.write_text("9")
    a2._runner = r3
    a2.close()                                   # must not raise
    assert a2.space_id is None


# ── model picker heuristics ─────────────────────────────────────────────
def test_select_model_no_menu_keeps_default_without_forcing(tmp_path):
    r = make_runner(tmp_path)                    # model_probe -> menu: null
    a = new_adapter(tmp_path, r)
    a.page_label = "p1"
    assert a.select_model(["快速"]) == "gemini-web-default"
    assert [_tag(s) for s in r.scripts] == ["model_probe"]  # one call only


def test_select_model_no_pref_match_escapes_and_keeps_default(tmp_path):
    r = make_runner(tmp_path, replies={
        "model_probe": {"menu": _MENU_SEL},
        "menu_items": {"items": ["某模型 A", "某模型 B"]},
    })
    a = new_adapter(tmp_path, r)
    assert a.select_model(["快速"]) == "gemini-web-default"
    assert [_tag(s) for s in r.scripts] == ["model_probe", "menu_items",
                                            "escape"]


def test_select_model_pref_matches_case_insensitively(tmp_path):
    r = make_runner(tmp_path, replies={
        "model_probe": {"menu": _MENU_SEL},
        "menu_items": {"items": ["Gemini 3.0 PRO", "Gemini 3.0 flash"]},
    })
    a = new_adapter(tmp_path, r)
    assert a.select_model(["fast", "flash"]) == "Gemini 3.0 flash"


# ── attach / send / wait edge cases ─────────────────────────────────────
def test_attach_file_chooser_fallback_and_missing_control(tmp_path):
    r = make_runner(tmp_path, replies={"upload": {"via": "chooser"}})
    a = new_adapter(tmp_path, r)
    assert a.attach_file("/tmp/x.txt")["via"] == "chooser"
    r2 = make_runner(tmp_path, replies={"upload": {"via": "none"}})
    a2 = new_adapter(tmp_path, r2)
    with pytest.raises(AdapterError):
        a2.attach_file("/tmp/x.txt")


def test_send_missing_input_raises(tmp_path):
    r = make_runner(tmp_path, replies={"send": {"err": "no input"}})
    a = new_adapter(tmp_path, r)
    with pytest.raises(AdapterError) as ei:
        a.send("hello")
    assert "prompt input not found" in str(ei.value)


def test_wait_done_not_finished_raises_timeout(tmp_path):
    r = make_runner(tmp_path,
                    replies={"wait_done": {"done": False, "len": 10}})
    a = new_adapter(tmp_path, r)
    with pytest.raises(TimeoutDetected):
        a.wait_done(30)


def test_runner_nonzero_rc_raises_adapter_error(tmp_path):
    r = make_runner(tmp_path, rc=2)
    a = new_adapter(tmp_path, r)
    with pytest.raises(AdapterError) as ei:
        a.open_new_chat()
    assert "exit 2" in str(ei.value)


# ── state machine: paused / needs_login / ok ────────────────────────────
def test_paused_flag_blocks_every_call_without_browser(tmp_path):
    state = tmp_path / "gemini_web_state.json"
    state.write_text(json.dumps({"paused": True, "needs_login": True,
                                 "reason": "sign-in wall", "at": "x"}),
                     encoding="utf-8")
    r = make_runner(tmp_path)
    a = new_adapter(tmp_path, r)
    for call in (a.open_new_chat, lambda: a.send("hi"),
                 lambda: a.read_last_reply()):
        with pytest.raises(AdapterError) as ei:
            call()
        assert "paused" in str(ei.value)
    assert r.scripts == []                       # ZERO browser calls


def test_signin_wall_persists_flag_and_raises_challenge(tmp_path):
    r = make_runner(tmp_path, replies={
        "signin": {"url": "https://accounts.google.com/ChooseAccount",
                   "hasPasswd": False, "chooser": True}})
    a = new_adapter(tmp_path, r)
    with pytest.raises(ChallengeDetected):
        a.detect_signin()
    with open(gw._state_file, encoding="utf-8") as f:
        state = json.load(f)
    assert state["paused"] is True and state["needs_login"] is True
    # later adapters refuse without touching the browser (manual clear only)
    r2 = make_runner(tmp_path)
    a2 = new_adapter(tmp_path, r2)
    with pytest.raises(AdapterError):
        a2.open_new_chat()
    assert r2.scripts == []


def test_challenge_wall_persists_flag_and_raises_challenge(tmp_path):
    r = make_runner(tmp_path, replies={
        "challenge": {"captcha": True, "consent": False, "text": "captcha"}})
    a = new_adapter(tmp_path, r)
    with pytest.raises(ChallengeDetected):
        a.detect_challenge()
    with open(gw._state_file, encoding="utf-8") as f:
        assert json.load(f)["paused"] is True


def test_manual_flag_clear_resumes_normal_operation(tmp_path):
    r = make_runner(tmp_path, replies={
        "signin": {"url": "https://accounts.google.com/SignIn",
                   "hasPasswd": True, "chooser": False}})
    a = new_adapter(tmp_path, r)
    with pytest.raises(ChallengeDetected):
        a.detect_signin()
    # human clears the flag after Jimmy logs in
    gw.reset_paused_flag_for_test()
    r2 = make_runner(tmp_path)
    a2 = new_adapter(tmp_path, r2)
    assert a2.open_new_chat()["ok"] is True      # state -> ok again
    assert len(r2.scripts) == 1


# ── min-interval gate (>=20s + jitter) ─────────────────────────────────
def test_min_interval_gate_delays_second_turn(clock, tmp_path, monkeypatch):
    slept = []

    def fake_sleep(s):
        slept.append(s)
        clock["m"] += s

    monkeypatch.setattr(gw.time, "sleep", fake_sleep)
    cfg = make_cfg(tmp_path, make_runner(tmp_path),
                   min_interval_s=20, jitter_s=0)
    a1 = gw.GeminiWebAdapter(cfg)
    a1.open_new_chat()
    a2 = gw.GeminiWebAdapter(cfg)                # fresh job, fresh adapter
    a2.open_new_chat()
    assert slept and slept[0] == pytest.approx(20.0, abs=0.01)


def test_jitter_adds_random_wait(clock, tmp_path, monkeypatch):
    slept = []

    def fake_sleep(s):
        slept.append(s)
        clock["m"] += s

    monkeypatch.setattr(gw.time, "sleep", fake_sleep)
    monkeypatch.setattr(gw, "_jitter", lambda lo, hi: 5.0)
    cfg = make_cfg(tmp_path, make_runner(tmp_path),
                   min_interval_s=20, jitter_s=5)
    gw.GeminiWebAdapter(cfg).open_new_chat()
    gw.GeminiWebAdapter(cfg).open_new_chat()
    assert slept and slept[0] == pytest.approx(25.0, abs=0.01)


def test_gate_fires_once_per_turn_not_per_call(tmp_path):
    """open+send in the SAME turn must not double-gate (send is not a new
    generation turn against the module clock)."""
    r = make_runner(tmp_path)
    a = gw.GeminiWebAdapter(make_cfg(tmp_path, r, min_interval_s=20))
    a.open_new_chat()
    assert a.send("hi")["ok"] is True            # no sleep, no AdapterError


def test_gate_unreachable_before_timeout_raises(tmp_path):
    r = make_runner(tmp_path)
    a = gw.GeminiWebAdapter(make_cfg(tmp_path, r, min_interval_s=20,
                                     request_timeout_s=10))
    a.open_new_chat()
    b = gw.GeminiWebAdapter(make_cfg(tmp_path, make_runner(tmp_path),
                                     min_interval_s=20, request_timeout_s=10))
    with pytest.raises(AdapterError) as ei:
        b.open_new_chat()
    assert "not reachable before timeout" in str(ei.value)


# ── safety: no profile clearing / chat deletion in any emitted JS ──────
def test_scripts_never_clear_profile_or_delete_conversations(tmp_path):
    r = make_runner(tmp_path, replies={"model_probe": {"menu": _MENU_SEL}})
    a = new_adapter(tmp_path, r)
    a.open_new_chat()
    a.select_model(["快速"])
    a.attach_file("/tmp/x.txt")
    a.send("hello")
    a.wait_done(30)
    a.read_last_reply()
    a.detect_signin()
    a.detect_challenge()
    a.close()
    joined = "\n".join(r.scripts)
    for banned in ("clearData", "clearStorage", "Storage.delete",
                   "deleteProfile", "clear profile", "Delete", "刪除",
                   "删除", "cookies", "localStorage.clear", "profile"):
        assert banned not in joined, "banned action %r in scripts" % banned
    assert "keep: []" in joined                  # only our own pages close


def test_error_messages_carry_no_account_pii(tmp_path):
    r = make_runner(tmp_path, replies={
        "signin": {"url": "https://accounts.google.com/ChooseAccount",
                   "hasPasswd": False, "chooser": True}})
    a = new_adapter(tmp_path, r)
    with pytest.raises(ChallengeDetected) as ei:
        a.detect_signin()
    msg = str(ei.value)
    assert "@" not in msg and "gmail" not in msg.lower()
    assert "webllm-gemini" in msg               # space name allowed
    # paused message (flag set) likewise carries no email
    b = new_adapter(tmp_path, make_runner(tmp_path))
    with pytest.raises(AdapterError) as ei2:
        b.open_new_chat()
    assert "@" not in str(ei2.value)


# ── config: gemini.json defaults + bridge.json overrides ───────────────
def test_gemini_json_defaults_apply_with_empty_cfg():
    a = gw.GeminiWebAdapter({})                  # engine passes empty cfg
    assert a.url == "https://gemini.google.com/app"
    assert a.space_name == "webllm-gemini"
    assert a.min_interval_s == 20.0 and a.jitter_s == 5.0
    assert a.model_prefs == ["快速", "Fast", "Flash"]
    assert 'rich-textarea [contenteditable="true"]' in a.selectors["input"]
    assert a.selectors["reply"][0] == ".model-response-text"


def test_bridge_cfg_overrides_gemini_json(tmp_path):
    r = make_runner(tmp_path)
    a = gw.GeminiWebAdapter(make_cfg(
        tmp_path, r, url="https://gemini.example/app",
        min_interval_s=1, jitter_s=0.5,
        model_prefs=["Pro"], selectors={"send": ["#my-send"]}))
    assert a.url == "https://gemini.example/app"
    assert a.min_interval_s == 1 and a.jitter_s == 0.5
    a.open_new_chat()
    a.send("hi")
    assert "gemini.example/app" in r.scripts[0]
    assert "#my-send" in r.scripts[1]            # overridden selector used
    assert "rich-textarea" in r.scripts[1]       # other selectors kept


def test_default_state_file_under_hermes_home():
    saved = gw._state_file
    gw._state_file = None
    try:
        p = gw._get_state_file({})
    finally:
        gw._state_file = saved
    assert p.endswith(os.path.join("bridge", "gemini_web_state.json"))


def test_registry_contains_gemini_web():
    from universe_bridge.adapters import REGISTRY, make_adapter
    assert REGISTRY["gemini_web"] is gw.GeminiWebAdapter
    a = make_adapter("gemini_web", {})
    assert a.name == "gemini_web"
