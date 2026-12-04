"""1.2.1 第 2 項：提早壓縮加遲滯的單元測試。

不連網、假 R。涵蓋規格最低要求：
- 用量條件單獨擋（rearm floor 未過→不開）。
- 時間條件單獨擋（未過 early_min_interval_seconds→不開）。
- 兩條件都過才開。
- threshold／emergency 不受遲滯影響（走別的路徑）。
"""
from __future__ import annotations

import copy
import time

import pytest

from plugins.context_engine.llm_ar import ARContextEngine


def _exchange(topic: str, n: int):
    return [
        {"role": "user", "content": f"{topic} user {n}"},
        {"role": "assistant", "content": f"{topic} assistant {n}"},
    ]


def _engine(**overrides) -> ARContextEngine:
    settings = {
        "background_wait_seconds": 5.0,
        "background_failure_backoff_seconds": 0.0,
        "protect_last_exchanges": 1,
        "min_event_exchanges": 1,
        "plan_confidence": 0.5,
        "scan_floor": 0.0,
        "scan_min_interval_seconds": 0.0,
    }
    settings.update(overrides)
    engine = ARContextEngine(settings=settings)
    engine.plan_confidence = 0.5
    engine.update_model("A", 262_144, provider="custom", base_url="http://a/v1")
    return engine


def _plan_and_summary(prompt: str, calls: list) -> dict:
    calls.append(prompt)
    if "Stage 1" in prompt:
        return {
            "action": "compress",
            "start_exchange_id": "X1",
            "end_exchange_id": "X2",
            "confidence": 0.99,
            "reason": "first topic closes before X3",
        }
    return {
        "event_title": "Event One",
        "event_capsule": "The first topic was completed.",
        "detailed_summary": "Only event-one exchanges were summarized.",
        "source_exchange_ids": ["X1", "X2"],
        "decisions": [],
        "active_state": {
            "constraints": [],
            "open_loops": [],
            "current_state": [],
        },
    }


def _four_exchange_thread() -> list:
    messages = []
    messages += _exchange("event-one", 1)
    messages += _exchange("event-one", 2)
    messages += _exchange("event-two", 3)
    messages += _exchange("live-tail", 4)
    return messages


def _wait_for_background(engine, timeout: float = 5.0):
    deadline = time.time() + timeout
    while time.time() < deadline:
        if not engine._background.status().get("running"):
            return engine._background.poll()
        time.sleep(0.01)
    raise AssertionError("background job did not finish in time")


def _arm_early_ready(engine, messages, monkeypatch) -> None:
    calls: list = []
    monkeypatch.setattr(
        engine, "_call_b",
        lambda prompt, *, max_tokens, schema_name="": _plan_and_summary(prompt, calls),
    )
    engine.observe_messages(copy.deepcopy(messages))
    _wait_for_background(engine)
    engine.observe_messages(copy.deepcopy(messages))
    assert engine._early_ready is True


# ------------------------------------------------- 遲滯兩條件的閘門語意 ------

def test_no_prior_early_commit_passes_both_conditions_automatically(monkeypatch):
    """沒有 early 壓縮紀錄時，到 floor 就開（1.1.x 原行為）。"""
    engine = _engine()
    messages = _four_exchange_thread()
    _arm_early_ready(engine, messages, monkeypatch)
    floor = int(engine.context_length * engine.early_commit_floor)
    assert engine.should_compress(floor) is True
    assert engine._last_trigger_reason == "early"


def test_usage_condition_alone_blocks(monkeypatch):
    """時間已過但用量未達 rearm floor → 單獨被用量條件擋。"""
    engine = _engine(early_rearm_margin=0.10, early_min_interval_seconds=300.0)
    messages = _four_exchange_thread()
    _arm_early_ready(engine, messages, monkeypatch)
    floor = int(engine.context_length * engine.early_commit_floor)
    # 模擬一次 early 壓縮後的基準：壓縮後用量＝floor（重壓情境）
    engine._last_early_committed_at = time.time() - 3600.0  # 時間條件已過
    engine._last_early_post_compress_tokens = floor
    rearm_floor = floor + int(engine.context_length * engine.early_rearm_margin)
    assert engine.should_compress(rearm_floor - 1) is False, "用量條件未過→不開"
    assert engine._early_ready is True, "被遲滯擋住不消耗 ready 旗標"
    assert engine.should_compress(rearm_floor) is True, "兩條件都過→開"
    assert engine._last_trigger_reason == "early"


def test_time_condition_alone_blocks(monkeypatch):
    """用量已達 rearm floor 但時間未過 → 單獨被時間條件擋。"""
    engine = _engine(early_rearm_margin=0.10, early_min_interval_seconds=300.0)
    messages = _four_exchange_thread()
    _arm_early_ready(engine, messages, monkeypatch)
    floor = int(engine.context_length * engine.early_commit_floor)
    engine._last_early_committed_at = time.time() - 10.0  # 時間條件未過
    engine._last_early_post_compress_tokens = 1  # 用量條件已過（遠低於 rearm）
    probe = engine.threshold_tokens - 1  # 低於 threshold，只走 early 路徑
    assert engine.should_compress(probe) is False, (
        "時間條件未過→即使用量過 rearm 也不開"
    )
    assert engine._early_ready is True
    # 時間條件一過（把時間戳往前推）就開
    engine._last_early_committed_at = time.time() - 301.0
    assert engine.should_compress(probe) is True
    assert engine._last_trigger_reason == "early"


def test_margin_zero_still_requires_the_time_condition():
    """early_rearm_margin=0 只停用用量增量條件，時間條件仍單獨生效。"""
    engine = _engine(early_rearm_margin=0.0, early_min_interval_seconds=300.0)
    floor = int(engine.context_length * engine.early_commit_floor)
    engine._early_ready = True
    engine._last_early_committed_at = time.time() - 1.0
    engine._last_early_post_compress_tokens = 0
    assert engine.should_compress(floor) is False
    engine._last_early_committed_at = time.time() - 301.0
    assert engine.should_compress(floor) is True


def test_interval_zero_still_requires_the_usage_condition():
    """early_min_interval_seconds=0 只停用時間條件，用量增量仍生效。"""
    engine = _engine(early_rearm_margin=0.10, early_min_interval_seconds=0.0)
    floor = int(engine.context_length * engine.early_commit_floor)
    engine._early_ready = True
    engine._last_early_committed_at = time.time()  # 剛壓過，時間條件停用
    engine._last_early_post_compress_tokens = floor
    rearm_floor = floor + int(engine.context_length * engine.early_rearm_margin)
    assert engine.should_compress(rearm_floor - 1) is False
    assert engine.should_compress(rearm_floor) is True


# ------------------------------------------ threshold 不受遲滯影響 ---------

def test_threshold_trigger_bypasses_the_hysteresis(monkeypatch):
    """threshold 走自己的路徑：遲滯兩條件都擰緊照樣觸發。"""
    engine = _engine(early_rearm_margin=0.90, early_min_interval_seconds=86400.0)
    messages = _four_exchange_thread()
    _arm_early_ready(engine, messages, monkeypatch)
    threshold = engine.threshold_tokens  # 0.55×ctx
    # 最壞情況：剛 early 過、壓縮後用量幾乎沒降
    engine._last_early_committed_at = time.time()
    engine._last_early_post_compress_tokens = engine.context_length
    assert engine.should_compress(threshold) is True, "threshold 不受遲滯"
    assert engine._last_trigger_reason == "threshold"


def test_early_commit_records_hysteresis_baseline_only_for_early(monkeypatch):
    """只有 early 觸發且真的 committed 才更新遲滯基準；threshold 壓縮不更新。"""
    engine = _engine()
    messages = _four_exchange_thread()
    _arm_early_ready(engine, messages, monkeypatch)
    floor = int(engine.context_length * engine.early_commit_floor)
    assert engine.should_compress(floor + 1000) is True
    engine.compress(copy.deepcopy(messages), current_tokens=floor + 1000)
    assert engine._last_early_committed_at > 0, "early committed 要記時間"
    assert engine._last_early_post_compress_tokens > 0, "early committed 要記壓縮後用量"

    # threshold 壓縮不更新遲滯基準
    engine2 = _engine()
    monkeypatch.setattr(
        engine2, "_call_b",
        lambda prompt, *, max_tokens, schema_name="": _plan_and_summary(prompt, []),
    )
    engine2.compress(copy.deepcopy(messages), current_tokens=engine2.threshold_tokens)
    assert engine2._last_early_committed_at == 0.0
    assert engine2._last_early_post_compress_tokens == 0


if __name__ == "__main__":
    pytest.main([__file__, "-q"])
