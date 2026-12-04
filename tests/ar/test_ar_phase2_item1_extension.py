"""1.2.1 第 1 項：依目標選取事件（延伸選段）的單元測試。

不連網、假 R。涵蓋規格最低要求：
- 延伸上限：最多延伸到全部可壓段落（candidate 視窗），不會越界。
- 前綴驗證：延伸範圍仍是從 X1 起的連續有效字首。
- event_target_fraction=0 完全停用延伸（維持 1.1.0 行為）。
"""
from __future__ import annotations

import json
import logging
import re

import pytest

from plugins.context_engine.llm_ar import ARContextEngine
from plugins.context_engine.llm_ar.controller import EventSnapshot


def _exchange(topic: str, n: int, pad: int = 0):
    body = "x" * pad
    return [
        {"role": "user", "content": f"{topic} user {n} {body}"},
        {"role": "assistant", "content": f"{topic} assistant {n} {body}"},
    ]


def _engine(ctx: int = 262_144, **overrides) -> ARContextEngine:
    settings = {
        "background_wait_seconds": 5.0,
        "background_failure_backoff_seconds": 0.0,
        "protect_last_exchanges": 1,
        "min_event_exchanges": 1,
        "plan_confidence": 0.5,
        # 第 3 項的兩道排程閘與本檔無關，明確停用維持原契約。
        "scan_floor": 0.0,
        "scan_min_interval_seconds": 0.0,
    }
    settings.update(overrides)
    engine = ARContextEngine(settings=settings)
    engine.update_model("A", ctx, provider="custom", base_url="http://a/v1")
    return engine


def _fake_r(planned_end: str):
    """假 R：Stage 1 選 X1..planned_end；Stage 2 摘要吃 prompt 內 expected ids。

    Stage 2 的 source_exchange_ids 必須精確等於延伸後範圍的 expected ids，
    從 prompt 裡解析出來原樣回傳，順帶驗證 Stage 2 只收到延伸後的範圍。
    """
    seen: list = []

    def fake(prompt: str, *, max_tokens: int, schema_name: str = ""):
        seen.append(prompt)
        if "Stage 1" in prompt:
            return {
                "action": "compress",
                "start_exchange_id": "X1",
                "end_exchange_id": planned_end,
                "confidence": 0.99,
                "reason": "first topic closes",
            }
        match = re.search(r'"source_exchange_ids": (\[[^\]]*\])', prompt)
        expected = json.loads(match.group(1)) if match else []
        return {
            "event_title": "Event One",
            "event_capsule": "The first topic was completed.",
            "detailed_summary": "Summarized the extended range.",
            "source_exchange_ids": expected,
            "decisions": [],
            "active_state": {"constraints": [], "open_loops": [], "current_state": []},
        }

    return fake, seen


def _snapshot_with_live(engine: ARContextEngine, live_estimate: int) -> EventSnapshot:
    return EventSnapshot.create(
        session_id="ext-test",
        generation=0,
        candidate_hash="h",
        candidate_exchange_count=0,
        raw_exchange_count=0,
        source_token_estimate=live_estimate,
        payload={"live_token_estimate": live_estimate},
    )


# ------------------------------------------------ 直接測延伸演算法 ----------

def test_extension_never_exceeds_all_compressible_exchanges():
    """上限：目標遠低於可壓總量時，最多延伸到全部 candidate，不越界。"""
    engine = _engine(event_target_fraction=0.20)
    messages = (
        _exchange("a", 1) + _exchange("b", 2) + _exchange("c", 3) + _exchange("tail", 4)
    )
    candidate = engine._safe_raw_and_candidate(messages)[1]
    assert len(candidate) == 3, "protect_last_exchanges=1 → 前 3 段可壓"
    # live 總量遠高於 target（0.20×262144≈52428），逐段移除都降不到目標
    snapshot = _snapshot_with_live(engine, 400_000)
    count = engine._extend_selection_toward_target(snapshot, candidate, 1)
    assert count == len(candidate), "延伸上限＝全部可壓段落"
    # 延伸範圍仍是從 X1 起的連續有效字首
    assert [x.exchange_id for x in candidate[:count]] == ["X1", "X2", "X3"]


def test_extension_stops_once_removal_reaches_target():
    """用量一降到目標以下就停：不會多壓。"""
    engine = _engine(ctx=10_000, event_target_fraction=0.20)
    pad = 1600  # 每段約 800 tokens，target=0.20×10000=2000
    messages = (
        _exchange("a", 1, pad) + _exchange("b", 2, pad)
        + _exchange("c", 3, pad) + _exchange("tail", 4, pad)
    )
    candidate = engine._safe_raw_and_candidate(messages)[1]
    from agent.model_metadata import estimate_messages_tokens_rough

    live = estimate_messages_tokens_rough(messages)
    target = int(engine.context_length * engine.event_target_fraction)
    snapshot = _snapshot_with_live(engine, live)
    count = engine._extend_selection_toward_target(snapshot, candidate, 1)
    one = estimate_messages_tokens_rough(
        [m for x in candidate[:1] for m in x.messages])
    two = estimate_messages_tokens_rough(
        [m for x in candidate[:2] for m in x.messages])
    # 設計好的邊界：壓 1 段仍高於目標、壓 2 段降到目標以下 → 停在 2
    assert live - one > target, "前提：只壓 1 段還不夠"
    assert live - two <= target, "前提：壓 2 段已達目標"
    assert count == 2
    assert [x.exchange_id for x in candidate[:count]] == ["X1", "X2"]


def test_fraction_zero_disables_extension_entirely():
    engine = _engine(event_target_fraction=0.0)
    messages = (
        _exchange("a", 1) + _exchange("b", 2) + _exchange("c", 3) + _exchange("tail", 4)
    )
    candidate = engine._safe_raw_and_candidate(messages)[1]
    snapshot = _snapshot_with_live(engine, 400_000)
    assert engine._extend_selection_toward_target(snapshot, candidate, 1) == 1


def test_missing_live_estimate_is_a_noop():
    """背景快照帶不到 live 用量時不延伸（fail-safe）。"""
    engine = _engine(event_target_fraction=0.20)
    messages = (
        _exchange("a", 1) + _exchange("b", 2) + _exchange("c", 3) + _exchange("tail", 4)
    )
    candidate = engine._safe_raw_and_candidate(messages)[1]
    snapshot = _snapshot_with_live(engine, 0)
    assert engine._extend_selection_toward_target(snapshot, candidate, 1) == 1


# ------------------------------------------ 經 compress() 的端到端延伸 ------

def _big_thread(n: int = 6, pad: int = 60_000) -> list:
    """6 段、每段約 15k tokens（60k chars）的對話。"""
    messages = []
    for i in range(1, n + 1):
        messages += _exchange(f"topic{i}", i, pad)
    return messages


def test_compress_commits_extended_prefix_and_logs_extended(monkeypatch, caplog):
    """R 只選 X1，目標用量要求往後延伸；summary 行記 extended=1->M（M>1）。

    延伸點 M 由同一估算函式在測試內算出（不寫死），並驗證：延伸範圍是
    從 X1 起的連續有效字首、Stage 2 只吃延伸後的範圍、被壓段落消失。
    """
    from agent.model_metadata import estimate_messages_tokens_rough

    engine = _engine(event_target_fraction=0.40)
    messages = _big_thread()
    candidate = engine._safe_raw_and_candidate(messages)[1]
    live = estimate_messages_tokens_rough(messages)
    target = int(engine.context_length * engine.event_target_fraction)
    # 預期延伸點：第一個讓 live−removed ≤ target 的 count（上限 candidate 全長）
    expected = 1
    for count in range(1, len(candidate) + 1):
        removed = estimate_messages_tokens_rough(
            [m for x in candidate[:count] for m in x.messages])
        expected = count
        if live - removed <= target:
            break
    assert 1 < expected <= len(candidate), "測試前提：必須真的發生延伸"

    fake, seen = _fake_r("X1")
    monkeypatch.setattr(engine, "_call_b", fake)
    with caplog.at_level(logging.INFO, logger="plugins.context_engine.llm_ar"):
        out = engine.compress(messages, current_tokens=200_000, force=True)
    summary = [r.getMessage() for r in caplog.records if "compress summary" in r.getMessage()]
    assert summary and "result=committed" in summary[0]
    assert f"extended=1->{expected}" in summary[0]
    # 延伸範圍是有效字首：Stage 2 只收到 X1..M（prompt 內 expected ids）
    stage2 = [p for p in seen if "Stage 2" in p]
    assert stage2, "Stage 2 必須以延伸後的範圍重做摘要"
    match = re.search(r'"source_exchange_ids": (\[[^\]]*\])', stage2[0])
    assert match is not None
    assert json.loads(match.group(1)) == [f"X{i}" for i in range(1, expected + 1)]
    # 被壓段落消失、延伸範圍外的段落存活
    visible = "\n".join(str(m.get("content", "")) for m in out)
    for i in range(1, expected + 1):
        assert f"topic{i} user {i}" not in visible
    for i in range(expected + 1, 7):
        assert f"topic{i} user {i}" in visible


def test_compress_fraction_zero_commits_only_planned_range(monkeypatch, caplog):
    engine = _engine(event_target_fraction=0.0)
    messages = _big_thread()
    fake, seen = _fake_r("X1")
    monkeypatch.setattr(engine, "_call_b", fake)
    with caplog.at_level(logging.INFO, logger="plugins.context_engine.llm_ar"):
        out = engine.compress(messages, current_tokens=200_000, force=True)
    summary = [r.getMessage() for r in caplog.records if "compress summary" in r.getMessage()]
    assert summary and "result=committed" in summary[0]
    assert "extended=" not in summary[0], "停用延伸時不該出現 extended 欄位"
    stage2 = [p for p in seen if "Stage 2" in p]
    ids = json.loads(re.search(r'"source_exchange_ids": (\[[^\]]*\])', stage2[0]).group(1))
    assert ids == ["X1"]
    visible = "\n".join(str(m.get("content", "")) for m in out)
    assert "topic1 user 1" not in visible
    assert "topic2 user 2" in visible


if __name__ == "__main__":
    pytest.main([__file__, "-q"])
