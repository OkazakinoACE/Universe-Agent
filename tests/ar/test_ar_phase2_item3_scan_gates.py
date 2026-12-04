"""1.2.1 第 3 項：控制 R 用量（scan_floor／scan_min_interval_seconds）。

不連網、假 R。涵蓋規格最低要求：
- 用量低於 scan_floor×ctx 不排程背景掃描。
- 距上次排程 < scan_min_interval_seconds 不重排。
- 兩鍵設 0 停用（維持 1.1.x 行為）。
- emergency 前景壓縮在 compress() 內不經此閘（低用量照樣壓）。
"""
from __future__ import annotations

import copy
import time

import pytest

from agent.model_metadata import estimate_messages_tokens_rough
from plugins.context_engine.llm_ar import ARContextEngine


def _exchange(topic: str, n: int, pad: int = 0):
    body = "x" * pad
    return [
        {"role": "user", "content": f"{topic} user {n} {body}"},
        {"role": "assistant", "content": f"{topic} assistant {n} {body}"},
    ]


def _engine(ctx: int = 262_144, **overrides) -> ARContextEngine:
    settings = {
        "background_enabled": True,
        "scan_after_exchanges": 3,
        "scan_interval_exchanges": 1,
        "protect_last_exchanges": 1,
        "min_event_exchanges": 1,
        "plan_confidence": 0.5,
        "background_wait_seconds": 1.0,
        "background_failure_backoff_seconds": 0.0,
    }
    settings.update(overrides)
    engine = ARContextEngine(settings=settings)
    engine.update_model("A", ctx, provider="custom", base_url="http://a/v1")
    engine.on_session_start("p2-item3")
    return engine


def _thread(n: int = 4, pad: int = 0) -> list:
    return [m for i in range(1, n + 1) for m in _exchange("topic", i, pad)]


def _noop_r():
    calls: list = []

    def fake(prompt: str, *, max_tokens: int, schema_name: str = ""):
        calls.append(prompt)
        return {"action": "pass_through", "confidence": 0.9, "reason": "nothing closed"}

    return fake, calls


# ------------------------------------------------------- scan_floor 閘 ------

def test_below_scan_floor_does_not_schedule_background(monkeypatch):
    engine = _engine(scan_floor=0.20, scan_min_interval_seconds=0.0)
    messages = _thread(pad=100)  # 小對話：rough 遠低於 0.20×ctx
    rough = estimate_messages_tokens_rough(messages)
    assert rough < int(engine.context_length * engine.scan_floor), "測試前提：低於 scan_floor"
    fake, calls = _noop_r()
    monkeypatch.setattr(engine, "_call_b", fake)
    assert engine._schedule_background(copy.deepcopy(messages), emergency=False) is False
    assert calls == [], "低於 scan_floor 完全不打 R"
    assert engine._last_background_schedule_at == 0.0, "沒排程就不記時間戳"


def test_at_or_above_scan_floor_schedules(monkeypatch):
    engine = _engine(scan_floor=0.20, scan_min_interval_seconds=0.0)
    messages = _thread(pad=30_000)  # 每段約 7.5k tokens，4 段≈30k > 0.20×262144≈52k?
    rough = estimate_messages_tokens_rough(messages)
    assert rough >= int(engine.context_length * engine.scan_floor), "測試前提：過 scan_floor"
    fake, calls = _noop_r()
    monkeypatch.setattr(engine, "_call_b", fake)
    assert engine._schedule_background(copy.deepcopy(messages), emergency=False) is True
    assert engine._last_background_schedule_at > 0.0
    engine._background.invalidate()


def test_scan_floor_zero_disables_the_gate(monkeypatch):
    engine = _engine(scan_floor=0.0, scan_min_interval_seconds=0.0)
    messages = _thread(pad=100)
    fake, calls = _noop_r()
    monkeypatch.setattr(engine, "_call_b", fake)
    assert engine._schedule_background(copy.deepcopy(messages), emergency=False) is True


# -------------------------------------------- scan_min_interval_seconds ----

def test_reschedule_within_min_interval_is_blocked(monkeypatch):
    engine = _engine(scan_floor=0.0, scan_min_interval_seconds=120.0)
    messages = _thread(pad=30_000)
    fake, calls = _noop_r()
    monkeypatch.setattr(engine, "_call_b", fake)
    assert engine._schedule_background(copy.deepcopy(messages), emergency=False) is True
    # 排程成功後立刻再排（single-flight 也會擋，先把結果清掉只留時間戳閘）
    engine._background.invalidate()
    engine._background.consume()
    assert engine._schedule_background(copy.deepcopy(messages), emergency=False) is False, (
        "距上次排程 < scan_min_interval_seconds 不重排"
    )
    # 時間戳往前推超過間隔後可重排
    engine._last_background_schedule_at = time.time() - 121.0
    assert engine._schedule_background(copy.deepcopy(messages), emergency=False) is True


def test_min_interval_zero_disables_the_gate(monkeypatch):
    engine = _engine(scan_floor=0.0, scan_min_interval_seconds=0.0)
    messages = _thread(pad=30_000)
    fake, calls = _noop_r()
    monkeypatch.setattr(engine, "_call_b", fake)
    assert engine._schedule_background(copy.deepcopy(messages), emergency=False) is True
    engine._background.invalidate()
    engine._background.consume()
    assert engine._schedule_background(copy.deepcopy(messages), emergency=False) is True


# --------------------------------- observe_messages 同樣受兩道閘約束 ------

def test_observe_messages_below_scan_floor_never_touches_r(monkeypatch):
    engine = _engine(scan_floor=0.20, scan_min_interval_seconds=0.0)
    messages = _thread(pad=100)
    fake, calls = _noop_r()
    monkeypatch.setattr(engine, "_call_b", fake)
    for _ in range(3):
        engine.observe_messages(copy.deepcopy(messages))
    assert calls == []


# --------------------------- emergency 前景壓縮不經排程閘（低用量照樣壓）--

def test_emergency_foreground_compress_bypasses_scan_floor(monkeypatch):
    engine = _engine(scan_floor=0.90, scan_min_interval_seconds=120.0)
    messages = _thread(pad=100)  # rough 遠低於 scan_floor×ctx

    def fake(prompt: str, *, max_tokens: int, schema_name: str = ""):
        if "Stage 1" in prompt:
            return {
                "action": "compress", "start_exchange_id": "X1",
                "end_exchange_id": "X2", "confidence": 0.99, "reason": "closed",
            }
        return {
            "event_title": "E", "event_capsule": "capsule",
            "detailed_summary": "detail", "source_exchange_ids": ["X1", "X2"],
            "decisions": [],
            "active_state": {"constraints": [], "open_loops": [], "current_state": []},
        }

    monkeypatch.setattr(engine, "_call_b", fake)
    emergency = int(engine.context_length * engine.emergency_percent) + 1
    out = engine.compress(copy.deepcopy(messages), current_tokens=emergency)
    # 事件層 committed 以摘要取代選中段落，訊息數不一定變少（8->8），
    # 但 commit 必須真的發生：pending 被記下＝result 為 committed。
    assert engine._post_compress_usage_pending is not None, (
        "emergency 在 compress() 內直接進行（result=committed），不受排程閘影響"
    )
    assert len(out) == len(messages)


if __name__ == "__main__":
    pytest.main([__file__, "-q"])
