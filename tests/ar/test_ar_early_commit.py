"""Phase 2 tests for SPEC_AR_COMPRESS_20261127 (C1 core observer, C2 early
commit, C4 observability).  No network: every R call is a fake ``_call_b``.

Covers SPEC items 1-6 and the C2 p95 latency budget.
"""
from __future__ import annotations

import copy
import logging
import threading
import time

import pytest

from agent.turn_context import observe_messages_for_compression
from agent.context_engine import ContextEngine
from plugins.context_engine.llm_ar import ARContextEngine


# ---------------------------------------------------------------- fixtures --

def _exchange(topic: str, n: int):
    return [
        {"role": "user", "content": f"{topic} user {n}"},
        {"role": "assistant", "content": f"{topic} assistant {n}"},
    ]


def _engine(**overrides) -> ARContextEngine:
    settings = {"background_wait_seconds": 5.0, "background_failure_backoff_seconds": 0.0,
                # 1.2.1 第 3 項：小對話測試明確停用 scan_floor／排程間隔新閘
                "scan_floor": 0.0, "scan_min_interval_seconds": 0.0}
    settings.update(overrides)
    engine = ARContextEngine(settings=settings)
    engine.plan_confidence = 0.5
    engine.update_model("A", 262144, provider="custom", base_url="http://a/v1")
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
        "decisions": [{"text": "Keep event one separate.", "source_exchange_ids": ["X2"]}],
        "active_state": {
            "constraints": [],
            "open_loops": [{"id": "O1", "text": "Check later", "status": "open", "source": "current_event"}],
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


def _wait_for_background(engine: ARContextEngine, timeout: float = 5.0):
    """Poll the single-flight worker until its job is no longer running."""
    deadline = time.time() + timeout
    while time.time() < deadline:
        if not engine._background.status().get("running"):
            return engine._background.poll()
        time.sleep(0.01)
    raise AssertionError("background job did not finish in time")


# ------------------------------------------------- 1. core observer contract --

class _LegacyEngine:
    """A context engine that has no observe_messages at all (built-in shape)."""

    context_compressor = None

    def __init__(self):
        self.context_compressor = self

    def should_compress(self, prompt_tokens=None):
        return False


class _RaisingEngine:
    def __init__(self):
        self.context_compressor = self
        self.observed = 0

    def observe_messages(self, messages):
        self.observed += 1
        raise RuntimeError("engine hook exploded")


class _RecordingEngine:
    def __init__(self):
        self.context_compressor = self
        self.observed = []

    def observe_messages(self, messages):
        self.observed.append(len(messages))


def test_base_context_engine_observe_messages_is_a_noop():
    class _Concrete(ContextEngine):
        @property
        def name(self):
            return "concrete"

        def should_compress(self, prompt_tokens=None):
            return False

        def compress(self, messages, current_tokens=None, focus_topic=None):
            return messages

        def update_from_response(self, usage):
            return None

    engine = _Concrete()
    assert engine.observe_messages([{"role": "user", "content": "x"}]) is None


def test_core_observer_tolerates_engine_without_observe_messages():
    agent = _LegacyEngine()
    agent.session_id = "s1"
    # Must not raise even though the attribute does not exist.
    observe_messages_for_compression(agent, [{"role": "user", "content": "hi"}])


def test_core_observer_swallows_exceptions_and_never_propagates():
    agent = _RaisingEngine()
    agent.session_id = "s1"
    for _ in range(3):
        observe_messages_for_compression(agent, [{"role": "user", "content": "hi"}])
    assert agent.observed == 3  # called every turn; only the failure is suppressed


def test_core_observer_passes_the_live_message_list():
    agent = _RecordingEngine()
    agent.session_id = "s1"
    observe_messages_for_compression(agent, [{"role": "user", "content": "a"}])
    observe_messages_for_compression(agent, [{"role": "user", "content": "a"}, {"role": "assistant", "content": "b"}])
    assert agent.observed == [1, 2]


# --------------------------------------- 2. observe_messages never blocks --

def test_observe_messages_returns_well_under_50ms_with_a_2s_fake_r(monkeypatch):
    engine = _engine()
    messages = _four_exchange_thread()
    gate = threading.Event()

    def slow_call(prompt: str, *, max_tokens: int, schema_name: str = ""):
        gate.wait(3.0)
        return _plan_and_summary(prompt, [])

    monkeypatch.setattr(engine, "_call_b", slow_call)

    samples = []
    for _ in range(20):
        engine._background.invalidate()
        engine._last_background_pass_raw_count = 0
        engine._last_background_failure_at = 0.0
        started = time.perf_counter()
        engine.observe_messages(copy.deepcopy(messages))
        samples.append((time.perf_counter() - started) * 1000.0)
    gate.set()
    _wait_for_background(engine)

    samples.sort()
    p95 = samples[int(len(samples) * 0.95) - 1]
    assert p95 < 50.0, f"observe_messages p95={p95:.1f}ms with a 2s fake R"


def test_observe_messages_on_300_message_transcript_p95_under_50ms(monkeypatch):
    engine = _engine()
    messages = [{"role": "system", "content": "sys"}]
    for i in range(150):
        messages += [
            {"role": "user", "content": f"turn {i} " + ("payload " * 40)},
            {"role": "assistant", "content": f"reply {i} " + ("text " * 40)},
        ]
    assert len(messages) == 301

    monkeypatch.setattr(engine, "_call_b", lambda *a, **k: {"action": "pass_through", "confidence": 0.1, "reason": "nothing closed"})

    samples = []
    for _ in range(40):
        engine._background.invalidate()
        engine._last_background_pass_raw_count = 0
        engine._last_background_failure_at = 0.0
        started = time.perf_counter()
        engine.observe_messages(messages)
        samples.append((time.perf_counter() - started) * 1000.0)
    _wait_for_background(engine)

    samples.sort()
    p95 = samples[int(len(samples) * 0.95) - 1]
    assert p95 < 50.0, f"observe_messages p95={p95:.1f}ms on 301 messages"


# ------------------------------------------------ 3. early commit semantics --

def _arm_early_ready(engine, messages, monkeypatch) -> list:
    calls: list = []
    monkeypatch.setattr(engine, "_call_b", lambda prompt, *, max_tokens, schema_name="": _plan_and_summary(prompt, calls))
    engine.observe_messages(copy.deepcopy(messages))
    _wait_for_background(engine)
    # Second observation sees the finished job and arms the flag.
    engine.observe_messages(copy.deepcopy(messages))
    return calls


def test_early_commit_requires_ready_result_and_floor(monkeypatch):
    engine = _engine()
    engine.protect_last_exchanges = 1
    engine.min_event_exchanges = 1
    messages = _four_exchange_thread()
    _arm_early_ready(engine, messages, monkeypatch)
    assert engine._early_ready is True

    floor = int(engine.context_length * engine.early_commit_floor)
    assert engine.should_compress(floor - 1) is False, "below the floor must not fire"
    assert engine.should_compress(floor) is True, "at the floor with a ready result must fire"
    assert engine._last_trigger_reason == "early"


def test_early_commit_disabled_never_fires_below_threshold(monkeypatch):
    engine = _engine(early_commit_enabled=False)
    engine.protect_last_exchanges = 1
    engine.min_event_exchanges = 1
    messages = _four_exchange_thread()
    calls = _arm_early_ready(engine, messages, monkeypatch)
    assert engine._early_ready is False
    floor = int(engine.context_length * engine.early_commit_floor)
    assert engine.should_compress(floor + 1000) is False


def test_one_ready_result_authorises_exactly_one_commit(monkeypatch):
    engine = _engine()
    engine.protect_last_exchanges = 1
    engine.min_event_exchanges = 1
    messages = _four_exchange_thread()
    calls = _arm_early_ready(engine, messages, monkeypatch)
    fired_after_arm = len(calls)
    assert fired_after_arm == 2, "one background job = stage 1 plan + stage 2 summary"

    floor = int(engine.context_length * engine.early_commit_floor)
    live = copy.deepcopy(messages)
    triggered = 0
    for _ in range(5):
        if engine.should_compress(floor + 1000):
            triggered += 1
            live = engine.compress(live, current_tokens=floor + 1000)
    assert triggered == 1, "the same ready result must not authorise more than one commit"
    assert len(calls) == fired_after_arm, "no extra R call beyond the single prepared job"
    assert engine._early_ready is False


def test_compress_clears_early_ready_even_when_it_commits_nothing(monkeypatch):
    engine = _engine()
    engine.protect_last_exchanges = 1
    engine.min_event_exchanges = 1
    messages = _four_exchange_thread()
    _arm_early_ready(engine, messages, monkeypatch)
    assert engine._early_ready is True
    # A manual compress below the floor still consumes the armed flag.
    engine.compress(copy.deepcopy(messages), current_tokens=1000)
    assert engine._early_ready is False


# ------------------------------------------------ 4. stale result handling --

def test_stale_background_result_is_discarded_without_rewriting(monkeypatch):
    engine = _engine()
    engine.protect_last_exchanges = 1
    engine.min_event_exchanges = 1
    messages = _four_exchange_thread()
    _arm_early_ready(engine, messages, monkeypatch)
    assert engine._early_ready is True
    # Isolate the discard path: no new job may be scheduled behind the peek.
    engine.background_enabled = False

    # Mutate the candidate prefix so the snapshot no longer matches.
    mutated = copy.deepcopy(messages)
    mutated[0]["content"] = "totally different opening"
    engine.observe_messages(mutated)
    assert engine._peek_valid_background_result(mutated) is None
    assert engine._early_ready is False, "a discarded result must not stay armed"
    floor = int(engine.context_length * engine.early_commit_floor)
    assert engine.should_compress(floor + 1000) is False, "a discarded result must not re-trigger"


def test_stale_result_does_not_rewrite_the_transcript(monkeypatch):
    engine = _engine()
    engine.protect_last_exchanges = 1
    engine.min_event_exchanges = 1
    messages = _four_exchange_thread()
    _arm_early_ready(engine, messages, monkeypatch)
    engine.background_enabled = False
    mutated = copy.deepcopy(messages)
    mutated[0]["content"] = "totally different opening"
    out = engine.compress(mutated, current_tokens=int(engine.context_length * 0.5))
    assert out == mutated, "a stale snapshot must never be applied to a changed prefix"


# --------------------------------------- 5. UA-shaped transcript (F3 fix) --

def _ua_shaped_transcript() -> list:
    messages = [{"role": "system", "content": "system prompt"}]
    messages.append({"role": "user", "content": "交接：繼續上一段任務"})
    for i in range(30):
        call_id = f"call_{i}"
        messages.append({
            "role": "assistant",
            "content": None,
            "tool_calls": [{"id": call_id, "type": "function", "function": {"name": "terminal", "arguments": "{}"}}],
        })
        messages.append({"role": "tool", "tool_call_id": call_id, "content": f"tool output {i} " + ("x" * 200)})
    messages.append({"role": "assistant", "content": "上一段做完了，這是結果摘要。"})
    messages.append({"role": "user", "content": "續行：接著做下一件事"})
    return messages


def test_ua_shaped_transcript_is_a_noop_under_the_old_config(monkeypatch):
    """protect_last_exchanges=2 + min_event_exchanges=2 (today's config)."""
    engine = _engine(protect_last_exchanges=2, min_event_exchanges=2)
    messages = _ua_shaped_transcript()
    calls: list = []
    monkeypatch.setattr(engine, "_call_b", lambda prompt, *, max_tokens, schema_name="": _plan_and_summary(prompt, calls))
    out = engine.compress(copy.deepcopy(messages), current_tokens=200000)
    assert out == messages, "F3: the single huge tool block must be untouchable at 2/2"
    assert calls == [], "no candidate means no R call at all"


def test_ua_shaped_transcript_commits_under_the_new_config(monkeypatch):
    """protect_last_exchanges=1 + min_event_exchanges=1 (what --with-config sets)."""
    engine = _engine(protect_last_exchanges=1, min_event_exchanges=1)
    messages = _ua_shaped_transcript()
    calls: list = []

    def fake(prompt: str, *, max_tokens: int, schema_name: str = ""):
        calls.append(prompt)
        if "Stage 1" in prompt:
            return {
                "action": "compress",
                "start_exchange_id": "X1",
                "end_exchange_id": "X1",
                "confidence": 0.99,
                "reason": "the handoff block is complete",
            }
        return {
            "event_title": "Handoff work",
            "event_capsule": "The handoff task was completed.",
            "detailed_summary": "30 tool rounds finished.",
            "source_exchange_ids": ["X1"],
            "decisions": [],
            "active_state": {"constraints": [], "open_loops": [], "current_state": []},
        }

    monkeypatch.setattr(engine, "_call_b", fake)
    out = engine.compress(copy.deepcopy(messages), current_tokens=200000)
    assert len(out) < len(messages), "F3 fixed: the huge tool block compacts at 1/1"
    visible = "\n".join(str(m.get("content", "")) for m in out)
    assert "續行：接著做下一件事" in visible, "the live tail must survive"
    assert "交接：繼續上一段任務" not in visible
    assert "LLM_AR_EVENT_CAPSULE_V1" in visible


# ------------------------------------- 6. C4 observability (F5 WARNING) --

def test_no_candidate_emits_a_warning_with_a_reason(monkeypatch, caplog):
    engine = _engine(protect_last_exchanges=2, min_event_exchanges=2)
    monkeypatch.setattr(engine, "_call_b", lambda *a, **k: pytest.fail("R must not be called"))
    messages = _exchange("only", 1) + _exchange("tail", 2)
    with caplog.at_level(logging.WARNING, logger="plugins.context_engine.llm_ar"):
        out = engine.compress(copy.deepcopy(messages), current_tokens=200000)
    assert out == messages
    lines = [r.getMessage() for r in caplog.records if "compress no candidate" in r.getMessage()]
    assert lines, "F5 must now leave a log line"
    assert "min_event_exchanges=2" in lines[0]
    summary = [r.getMessage() for r in caplog.records if "compress summary" in r.getMessage()]
    assert summary and "result=no_candidate" in summary[0]


def test_committed_compress_logs_an_info_summary(monkeypatch, caplog):
    engine = _engine(protect_last_exchanges=1, min_event_exchanges=1)
    messages = _four_exchange_thread()
    monkeypatch.setattr(engine, "_call_b", lambda prompt, *, max_tokens, schema_name="": _plan_and_summary(prompt, []))
    with caplog.at_level(logging.INFO, logger="plugins.context_engine.llm_ar"):
        engine.compress(copy.deepcopy(messages), current_tokens=200000)
    summary = [r.getMessage() for r in caplog.records if "compress summary" in r.getMessage()]
    assert summary, "every compress() must log exactly one summary line"
    line = summary[0]
    assert "result=committed" in line
    assert "trigger=threshold" in line
    for field in ("session=", "trigger=", "raw_exchanges=", "candidate=", "hierarchical_changed=", "result=", "wait_s=", "messages="):
        assert field in line, f"summary line missing {field}"


def test_emergency_without_a_committable_event_is_logged_as_a_warning(monkeypatch, caplog):
    engine = _engine(protect_last_exchanges=1, min_event_exchanges=1)
    messages = _four_exchange_thread()

    def pass_through(prompt: str, *, max_tokens: int, schema_name: str = ""):
        if "Stage 1" in prompt:
            return {"action": "pass_through", "confidence": 0.9, "reason": "nothing is complete"}
        return {}

    monkeypatch.setattr(engine, "_call_b", pass_through)
    emergency_tokens = int(engine.context_length * engine.emergency_percent) + 1
    with caplog.at_level(logging.WARNING, logger="plugins.context_engine.llm_ar"):
        out = engine.compress(copy.deepcopy(messages), current_tokens=emergency_tokens)
    assert out == messages
    summary = [r.getMessage() for r in caplog.records if "compress summary" in r.getMessage()]
    assert summary and "result=pass_through" in summary[0]
    assert any(r.levelno == logging.WARNING for r in caplog.records if "compress summary" in r.getMessage()), (
        "an emergency that preserved everything must be a WARNING, not an INFO"
    )


def test_early_trigger_is_reported_in_the_summary(monkeypatch, caplog):
    engine = _engine()
    engine.protect_last_exchanges = 1
    engine.min_event_exchanges = 1
    messages = _four_exchange_thread()
    _arm_early_ready(engine, messages, monkeypatch)
    floor = int(engine.context_length * engine.early_commit_floor)
    assert engine.should_compress(floor + 1000) is True
    with caplog.at_level(logging.INFO, logger="plugins.context_engine.llm_ar"):
        engine.compress(copy.deepcopy(messages), current_tokens=floor + 1000)
    summary = [r.getMessage() for r in caplog.records if "compress summary" in r.getMessage()]
    assert summary and "trigger=early" in summary[0], "the summary must say what fired the commit"
