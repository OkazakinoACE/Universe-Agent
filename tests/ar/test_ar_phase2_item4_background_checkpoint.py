"""1.2.1 第 4 項：子代理背景檢查點（checkpoint_background_enabled）。

不連網、假 R。情境＝子代理型態：只有 1 則使用者訊息＋一長串工具回合
（事件層無可壓段落，只有檢查點層能壓）。涵蓋規格最低要求：
- 到 floor 提交成功（committed_checkpoint、checkpoint 注入、回合被移除）。
- 回合 hash 過期（前綴不符）→ 丟棄、不提交、不重寫任何訊息。
- checkpoint_background_enabled=False 不排程。
"""
from __future__ import annotations

import copy
import logging
import time

import pytest

from plugins.context_engine.llm_ar import ARContextEngine


def _engine(**overrides) -> ARContextEngine:
    settings = {
        "background_enabled": True,
        "background_wait_seconds": 1.0,
        "background_failure_backoff_seconds": 0.0,
        "protect_last_exchanges": 2,
        "min_event_exchanges": 2,
        "early_commit_floor": 0.30,
        "early_rearm_margin": 0.0,
        "early_min_interval_seconds": 0.0,
        "scan_floor": 0.0,
        "scan_min_interval_seconds": 0.0,
        "protect_last_tool_rounds": 2,
        "checkpoint_background_enabled": True,
    }
    settings.update(overrides)
    engine = ARContextEngine(settings=settings)
    engine.update_model("A", 262_144, provider="custom", base_url="http://a/v1")
    engine.on_session_start("p2-item4")
    return engine


def _subagent_thread(rounds: int = 6, pad: int = 200) -> list:
    """子代理對話：1 則 user 訊息 + N 輪完整工具回合（事件層無候選）。"""
    messages = [{"role": "user", "content": "把這個任務做完 " + "x" * pad}]
    for i in range(rounds):
        call_id = f"call-{i}"
        messages.append({
            "role": "assistant", "content": None,
            "tool_calls": [{"id": call_id, "type": "function",
                            "function": {"name": "terminal", "arguments": "{}"}}],
        })
        messages.append({"role": "tool", "tool_call_id": call_id,
                         "content": f"output {i} " + "y" * pad})
    return messages


def _checkpoint_value(request: dict) -> dict:
    return {
        "schema_version": "llm_ar.task_checkpoint.v0.1.9",
        "summary_type": "task_checkpoint",
        "action": "checkpoint",
        "task_contract_sha256": request["task_sha"],
        "source_round_ids": list(request["source_round_ids"]),
        "status": "in_progress",
        "completed": [{"text": "steps done", "evidence_ref": ""}],
        "verified_facts": [],
        "failed_attempts": [],
        "current_state": {},
        "next_actions": [],
        "blockers": [],
        "raw_refs": [],
        "summary_refs": [],
        "confidence": 0.99,
    }


def _arm_background_checkpoint(engine, messages) -> dict:
    """背景排程＋等待＋確認 ready（前綴仍相符）。回傳 prepared value。"""
    requests: list = []

    def fake_call_b(prompt: str, *, max_tokens: int, schema_name: str = ""):
        if schema_name != "task_checkpoint":
            return {"action": "pass_through", "confidence": 0.9, "reason": "n/a"}
        request = engine.hierarchical.checkpoint_snapshot_request(list(messages))
        assert request is not None
        requests.append(request)
        return _checkpoint_value(request)

    engine._call_b = fake_call_b
    assert engine._schedule_checkpoint_background(list(messages)) is True
    deadline = time.time() + 5.0
    result = None
    while time.time() < deadline:
        if not engine._checkpoint_background.status().get("running"):
            result = engine._checkpoint_background.poll()
            if result is not None:
                break
        time.sleep(0.01)
    assert result is not None, "背景檢查點工作沒跑完"
    assert result.status == "ready"
    assert result.value.get("prepared") is True
    return result.value


# --------------------------------------------------------- 到 floor 提交 ----

def test_background_checkpoint_arms_and_commits_at_floor(monkeypatch, caplog):
    engine = _engine()
    messages = _subagent_thread()
    # 事件層無可壓段落（單則 user 訊息）→ 檢查點層接手
    assert engine._safe_raw_and_candidate(messages)[1] == []

    # 事件層一律 pass_through；檢查點 prepare（schema_name=task_checkpoint）回真值才會 armed
    def fake_call_b(prompt: str, *, max_tokens: int, schema_name: str = ""):
        if schema_name != "task_checkpoint":
            return {"action": "pass_through", "confidence": 0.9, "reason": "n/a"}
        request = engine.hierarchical.checkpoint_snapshot_request(list(messages))
        assert request is not None
        return _checkpoint_value(request)

    engine._call_b = fake_call_b
    # observe_messages 內的檢查點層觀察會自行排程背景工作（同一選段不重排）
    engine.observe_messages(copy.deepcopy(messages))
    # 等背景跑完，下一次 observe 武裝 ready
    deadline = time.time() + 5.0
    while time.time() < deadline and engine._checkpoint_background.status().get("running"):
        time.sleep(0.01)
    engine.observe_messages(copy.deepcopy(messages))
    assert engine._checkpoint_ready is True

    floor = int(engine.context_length * engine.early_commit_floor)
    assert engine.should_compress(floor - 1) is False, "未到 floor 不提交"
    assert engine.should_compress(floor) is True
    assert engine._last_trigger_reason == "early_checkpoint"

    live = copy.deepcopy(messages)
    with caplog.at_level(logging.INFO, logger="plugins.context_engine.llm_ar"):
        out = engine.compress(live, current_tokens=floor)
    summary = [r.getMessage() for r in caplog.records if "compress summary" in r.getMessage()]
    assert summary and "result=committed_checkpoint" in summary[0]
    assert len(out) < len(messages), "選中回合被 checkpoint 取代"
    visible = "\n".join(str(m.get("content", "")) for m in out)
    assert "LLM_AR_TASK_CHECKPOINT_V1" in visible, "checkpoint 已注入保留回合"
    assert "output 5" in visible, "受保護的最後回合原文存活"
    assert engine._last_early_committed_at > 0, "checkpoint 提交更新遲滯基準（同一把尺）"


# ------------------------------------------------- hash 過期→丟棄不提交 ----

def test_expired_round_hash_discards_without_rewriting(monkeypatch):
    engine = _engine()
    messages = _subagent_thread()
    prepared = _arm_background_checkpoint(engine, messages)
    assert prepared.get("prepared") is True

    # 前綴改變（選中回合內容被改）→ rounds hash 不符 → peek 丟棄
    mutated = copy.deepcopy(messages)
    mutated[3]["content"] = "MUTATED tool result after the snapshot"
    assert engine._peek_valid_checkpoint_result(mutated) is None
    assert engine._checkpoint_background.poll() is None, "過期結果必須被 consume"

    # 經 compress() 的完整路徑：ready 武裝後前綴過期 → 不重寫任何訊息
    engine2 = _engine()
    _arm_background_checkpoint(engine2, messages)
    engine2._checkpoint_ready = True
    mutated2 = copy.deepcopy(messages)
    mutated2[3]["content"] = "MUTATED tool result after the snapshot"
    floor = int(engine2.context_length * engine2.early_commit_floor)
    out = engine2.compress(mutated2, current_tokens=floor)
    assert out == mutated2, "hash 過期不得重寫任何訊息"
    assert engine2._checkpoint_ready is False, "ready 只授權一次嘗試"


# ------------------------------------------------------ 開關 False 不排程 --

def test_disabled_flag_never_schedules_background_checkpoint():
    engine = _engine(checkpoint_background_enabled=False)
    messages = _subagent_thread()
    calls: list = []
    engine._call_b = lambda prompt, *, max_tokens, schema_name="": calls.append(prompt) or {}
    assert engine._schedule_checkpoint_background(list(messages)) is False
    engine.observe_messages(copy.deepcopy(messages))
    assert engine._checkpoint_ready is False
    assert calls == [], "開關關閉時檢查點層完全不碰 R"


def test_event_layer_busy_checkpoint_layer_stays_out(monkeypatch):
    """事件層有可壓段落時，檢查點層不搶場（不排程）。"""
    engine = _engine(min_event_exchanges=1, protect_last_exchanges=1)
    messages = [
        {"role": "user", "content": "u1"}, {"role": "assistant", "content": "a1"},
        {"role": "user", "content": "u2"}, {"role": "assistant", "content": "a2"},
        {"role": "user", "content": "u3"}, {"role": "assistant", "content": "a3"},
    ]
    assert len(engine._safe_raw_and_candidate(messages)[1]) >= 1
    calls: list = []
    engine._call_b = lambda prompt, *, max_tokens, schema_name="": calls.append(prompt) or {}
    engine.observe_messages(copy.deepcopy(messages))
    assert engine._checkpoint_ready is False
    assert all("checkpoint" not in p.lower() or "NEW_COMPLETED_TOOL_ROUNDS" not in p for p in calls)


if __name__ == "__main__":
    pytest.main([__file__, "-q"])
