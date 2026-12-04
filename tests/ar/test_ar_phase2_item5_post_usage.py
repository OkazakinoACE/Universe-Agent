"""1.2.1 第 5 項：統一 token 量尺＋post-compress real usage 行。

不連網、假 R。涵蓋規格最低要求：
- post-compress 行格式：
  ``LLM A.R. post-compress real usage: session=… prompt_tokens=… rough_before=… rough_after=…``
- rough_before／rough_after 與 summary 行同函式估算（estimate_messages_tokens_rough，
  只算 messages）：commit 後 pending 的前後值必須等於 summary 行的前後值。
- 只有 commit 成功（committed／committed_checkpoint／hierarchical_changed）才記
  pending；no_candidate 不記。
- prompt_tokens 必須來自真實 response usage（第一次 update_from_response 用完即清）。
"""
from __future__ import annotations

import copy
import logging
import re

import pytest

from agent.model_metadata import estimate_messages_tokens_rough
from plugins.context_engine.llm_ar import ARContextEngine

POST_USAGE_RE = re.compile(
    r"LLM A\.R\. post-compress real usage: session=(\S+) "
    r"prompt_tokens=(\d+) rough_before=(\d+) rough_after=(\d+)"
)


_PAD = "x" * 3000  # 讓原文明顯比摘要長，壓縮才真的會變小


def _exchange(topic: str, n: int):
    return [
        {"role": "user", "content": f"{topic} user {n} " + _PAD},
        {"role": "assistant", "content": f"{topic} assistant {n} " + _PAD},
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
    engine.update_model("A", 262_144, provider="custom", base_url="http://a/v1")
    engine.on_session_start("p2-item5")
    return engine


def _four_exchange_thread() -> list:
    messages = []
    messages += _exchange("event-one", 1)
    messages += _exchange("event-one", 2)
    messages += _exchange("event-two", 3)
    messages += _exchange("live-tail", 4)
    return messages


def _fake_committed_r(monkeypatch, engine) -> None:
    def fake(prompt: str, *, max_tokens: int, schema_name: str = ""):
        if "Stage 1" in prompt:
            return {
                "action": "compress", "start_exchange_id": "X1",
                "end_exchange_id": "X2", "confidence": 0.99, "reason": "closed",
            }
        return {
            "event_title": "Event One", "event_capsule": "capsule",
            "detailed_summary": "detail", "source_exchange_ids": ["X1", "X2"],
            "decisions": [],
            "active_state": {"constraints": [], "open_loops": [], "current_state": []},
        }

    monkeypatch.setattr(engine, "_call_b", fake)


def test_post_compress_real_usage_line_format_and_values(monkeypatch, caplog):
    engine = _engine()
    messages = _four_exchange_thread()
    rough_before_expected = estimate_messages_tokens_rough(messages)
    _fake_committed_r(monkeypatch, engine)

    with caplog.at_level(logging.INFO, logger="plugins.context_engine.llm_ar"):
        out = engine.compress(copy.deepcopy(messages), current_tokens=200_000, force=True)
    assert engine._post_compress_usage_pending is not None, "commit 成功要記 pending"
    # 尚未拿到真實 usage 前不記 post-compress 行
    assert not [r for r in caplog.records if "post-compress real usage" in r.getMessage()]

    with caplog.at_level(logging.INFO, logger="plugins.context_engine.llm_ar"):
        engine.update_from_response({"prompt_tokens": 4321, "completion_tokens": 10})
    lines = [r.getMessage() for r in caplog.records if "post-compress real usage" in r.getMessage()]
    assert len(lines) == 1, "必須恰好一行"
    match = POST_USAGE_RE.fullmatch(lines[0])
    assert match is not None, f"行格式不符：{lines[0]!r}"
    session, prompt_tokens, rough_before, rough_after = match.groups()
    assert session == "p2-item5"
    assert int(prompt_tokens) == 4321, "prompt_tokens 用真實 response usage"
    # 與 summary 行同函式、同口徑：前後值直接可比
    assert int(rough_before) == rough_before_expected
    assert int(rough_after) == estimate_messages_tokens_rough(out)
    assert int(rough_after) < int(rough_before), "真的壓掉了才會變小"

    # pending 用完即清：下一次 usage 不再記行
    caplog.clear()
    with caplog.at_level(logging.INFO, logger="plugins.context_engine.llm_ar"):
        engine.update_from_response({"prompt_tokens": 5000, "completion_tokens": 10})
    assert not [r for r in caplog.records if "post-compress real usage" in r.getMessage()]


def test_zero_prompt_tokens_does_not_emit_the_line(monkeypatch, caplog):
    """usage 缺 prompt_tokens（=0）時不記行、pending 保留等下一次。"""
    engine = _engine()
    messages = _four_exchange_thread()
    _fake_committed_r(monkeypatch, engine)
    engine.compress(copy.deepcopy(messages), current_tokens=200_000, force=True)
    with caplog.at_level(logging.INFO, logger="plugins.context_engine.llm_ar"):
        engine.update_from_response({"prompt_tokens": 0})
    assert not [r for r in caplog.records if "post-compress real usage" in r.getMessage()]
    assert engine._post_compress_usage_pending is not None
    engine.update_from_response({"prompt_tokens": 100})
    assert engine._post_compress_usage_pending is None


def test_summary_line_rough_fields_use_the_same_estimator(monkeypatch, caplog):
    """summary 行的 rough_before／rough_after 一律 estimate_messages_tokens_rough。

    呼叫端傳入的 current_tokens 是 request 級估計（含 tools／系統提示），
    統一後不得混入 summary 行的前後值。
    """
    engine = _engine()
    messages = _four_exchange_thread()
    _fake_committed_r(monkeypatch, engine)
    inflated_request_tokens = 999_999  # 遠高於 messages 級估計
    with caplog.at_level(logging.INFO, logger="plugins.context_engine.llm_ar"):
        out = engine.compress(
            copy.deepcopy(messages), current_tokens=inflated_request_tokens, force=True)
    summary = [r.getMessage() for r in caplog.records if "compress summary" in r.getMessage()]
    assert summary and "result=committed" in summary[0]
    match = re.search(r"rough_before=(\d+) rough_after=(\d+)", summary[0])
    assert match is not None
    assert int(match.group(1)) == estimate_messages_tokens_rough(messages), (
        "rough_before 必須是進入 compress() 時的 messages 級估計，"
        "不受呼叫端 request 級 current_tokens 影響"
    )
    assert int(match.group(2)) == estimate_messages_tokens_rough(out)


def test_no_candidate_commit_does_not_arm_pending(monkeypatch, caplog):
    """沒壓掉任何东西（no_candidate）→ 不記 pending、不記 post-compress 行。"""
    engine = _engine(protect_last_exchanges=2, min_event_exchanges=2)
    monkeypatch.setattr(
        engine, "_call_b",
        lambda *a, **k: pytest.fail("R must not be called"),
    )
    messages = _exchange("only", 1) + _exchange("tail", 2)
    engine.compress(copy.deepcopy(messages), current_tokens=200_000)
    assert engine._post_compress_usage_pending is None
    engine.update_from_response({"prompt_tokens": 100})
    # 沒有 pending 就不該有 post-compress 行
    # （caplog 未開，直接查 pending 狀態即可）


if __name__ == "__main__":
    pytest.main([__file__, "-q"])
