"""1.2.1 第 6 項：被拒工具呼叫轉 tool error 回饋（由 /tmp/smoke_item6.py 轉正）。

情境＝11/27 生產：模型經 tool_call 派遣 skill_manage 但 arguments 缺 name。
驗證：
- 第 1、2 次被拒→轉 tool error 回饋（含 missing 欄位＋required 清單），不結束。
- 第 3 次（同一內容指紋被拒 > 2 次）→ exhausted，正常結束該輪並記錄原因。
- runtime_guard 驗證判定不放寬：每一輪 commit_model_response 照樣拒。
- 內容不同的合法呼叫不共用計數、可正常 commit。
- 無 tool_calls 的被拒→合成 user nudge（帶 _ar_rejection_synthetic，不落盤）。

runtime_guard 走 sqlite：tests/conftest.py 的 autouse fixture 已把 HERMES_HOME
指向 per-test tmpdir（state.db 隔離），不需另設環境變數。
"""
from __future__ import annotations

import json
from types import SimpleNamespace

import pytest

from agent.ar_validation import (
    MAX_REJECTIONS_PER_CALL,
    commit_model_response,
    handle_rejected_commit,
)
from llm_ar.runtime_guard import AttemptCommitError

PROBE_SCHEMA = {
    "type": "object",
    "properties": {
        "action": {"type": "string"},
        "name": {"type": "string"},
        "content": {"type": "string"},
    },
    "required": ["action", "name"],
    "additionalProperties": False,
}


@pytest.fixture()
def probe_tool(monkeypatch):
    """把派遣目標工具註冊進 registry（唯一名，避免與正式 skill_manage 相撞）。"""
    import agent.tool_executor as tool_executor
    from tools.registry import registry

    name = "ar_p2_probe_tool"
    if not registry.get_entry(name):
        registry.register(
            name, "core",
            {"name": name, "parameters": PROBE_SCHEMA},
            lambda **kw: {}, check_fn=lambda: True,
        )
    monkeypatch.setattr(
        tool_executor, "_tool_search_scoped_names", lambda agent: frozenset({name}))
    return name


def _agent():
    return SimpleNamespace(
        session_id="p2-item6", model="fake-local",
        _llm_ar_attempt_id="attempt-init", _current_turn_id="turn-1",
        valid_tool_names={"tool_call"},
        tools=[{"type": "function", "function": {
            "name": "tool_call",
            "parameters": {"type": "object", "properties": {
                "name": {"type": "string"}, "arguments": {"type": "object"}},
                "required": ["name"], "additionalProperties": False}}}],
    )


def _dispatch_message(call_id: str, inner_arguments: dict, tool_name: str):
    """tool_call 派遣型呼叫（與 11/27 生產同形：外層 arguments 為 object）。"""
    outer = json.dumps({"name": tool_name, "arguments": inner_arguments})
    return SimpleNamespace(content=None, tool_calls=[SimpleNamespace(
        id=call_id, type="function",
        function=SimpleNamespace(name="tool_call", arguments=outer))])


def test_first_two_rejections_become_tool_error_feedback(probe_tool):
    """第 1、2 次：轉 tool error（含 missing＋required），exhausted=False。"""
    agent = _agent()
    counts: dict = {}
    for i in (1, 2):
        agent._llm_ar_attempt_id = f"attempt-{i}"  # 每次重試＝新 API 呼叫＝新 attempt
        msg = _dispatch_message(f"call-{i}", {"action": "patch"}, probe_tool)
        with pytest.raises(AttemptCommitError):
            commit_model_response(agent, msg, "tool_calls")
        feedback, count, exhausted, reason = handle_rejected_commit(
            agent, msg, "tool_calls", AttemptCommitError("INVALID_TOOL_SCHEMA"), counts)
        assert count == i
        assert exhausted is False, "第 2 次仍在回饋範圍（>2 才結束）"
        assert feedback[0]["role"] == "tool", "回饋必須是 tool error"
        assert feedback[0]["tool_call_id"] == f"call-{i}"
        assert "missing required field(s): name" in feedback[0]["content"]
        assert "required fields for this tool: action, name" in feedback[0]["content"]
        # 派遣型呼叫：顯示名解析成內層工具
        assert feedback[0]["name"] == probe_tool


def test_third_identical_rejection_exhausts_the_turn(probe_tool):
    """第 3 次（同一內容指紋、不同 call id）→ exhausted，結束原因含工具與缺欄位。"""
    agent = _agent()
    counts: dict = {}
    events = []
    for i in (1, 2, 3):
        agent._llm_ar_attempt_id = f"attempt-{i}"
        msg = _dispatch_message(f"call-{i}", {"action": "patch"}, probe_tool)
        with pytest.raises(AttemptCommitError):
            commit_model_response(agent, msg, "tool_calls")
        feedback, count, exhausted, reason = handle_rejected_commit(
            agent, msg, "tool_calls", AttemptCommitError("INVALID_TOOL_SCHEMA"), counts)
        events.append((count, exhausted, reason))
    assert [e[0] for e in events] == [1, 2, 3]
    assert [e[1] for e in events] == [False, False, True]
    assert MAX_REJECTIONS_PER_CALL == 2, "契約：被拒超過 2 次才結束"
    reason = events[2][2]
    assert probe_tool in reason and "name" in reason, "結束原因含工具與缺欄位"


def test_runtime_guard_still_rejects_every_time(probe_tool):
    """不放寬：同一被拒內容每一輪都照樣 AttemptCommitError（驗證判定不動）。"""
    agent = _agent()
    counts: dict = {}
    for i in range(1, 5):
        agent._llm_ar_attempt_id = f"attempt-{i}"
        msg = _dispatch_message(f"call-{i}", {"action": "patch"}, probe_tool)
        with pytest.raises(AttemptCommitError):
            commit_model_response(agent, msg, "tool_calls")
        handle_rejected_commit(
            agent, msg, "tool_calls", AttemptCommitError("INVALID_TOOL_SCHEMA"), counts)


def test_different_content_does_not_share_the_counter(probe_tool):
    """內容指紋不同→計數獨立；合法呼叫照常 commit 成功。"""
    agent = _agent()
    counts: dict = {}
    msg_bad = _dispatch_message("call-a", {"action": "patch"}, probe_tool)
    with pytest.raises(AttemptCommitError):
        commit_model_response(agent, msg_bad, "tool_calls")
    handle_rejected_commit(
        agent, msg_bad, "tool_calls", AttemptCommitError("INVALID_TOOL_SCHEMA"), counts)
    assert len(counts) == 1

    agent._llm_ar_attempt_id = "attempt-b"
    msg_ok = _dispatch_message(
        "call-b", {"name": "x", "action": "patch"}, probe_tool)
    attempt = commit_model_response(agent, msg_ok, "tool_calls")
    assert attempt == "attempt-b", "合法呼叫不受被拒計數影響，照常 commit"


def test_rejection_without_tool_calls_uses_synthetic_user_nudge(probe_tool):
    """無 tool_calls 的被拒→合成 user nudge（帶 _ar_rejection_synthetic 標記）。"""
    agent = _agent()
    counts: dict = {}
    msg = SimpleNamespace(content=None, tool_calls=[])
    exc = AttemptCommitError("INVALID_ASSISTANT_CONTENT")
    feedback, count, exhausted, reason = handle_rejected_commit(
        agent, msg, "stop", exc, counts)
    assert count == 1 and exhausted is False
    assert feedback[0]["role"] == "user"
    assert feedback[0].get("_ar_rejection_synthetic") is True, "合成 nudge 不落盤"


if __name__ == "__main__":
    pytest.main([__file__, "-q"])
