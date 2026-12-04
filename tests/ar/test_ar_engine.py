from __future__ import annotations

import copy

from plugins.context_engine.llm_ar import ARContextEngine


def _exchange(topic: str, n: int):
    return [
        {"role": "user", "content": f"{topic} user {n}"},
        {"role": "assistant", "content": f"{topic} assistant {n}"},
    ]


def _engine() -> ARContextEngine:
    engine = ARContextEngine()
    engine.protect_last_exchanges = 1
    engine.min_event_exchanges = 2
    engine.plan_confidence = 0.5
    engine.update_model("A", 262144, provider="custom", base_url="http://a/v1")
    return engine


def test_controller_sends_only_approved_raw_event_to_stage_two(monkeypatch):
    engine = _engine()
    messages = []
    messages += _exchange("event-one", 1)
    messages += _exchange("event-one", 2)
    messages += _exchange("event-two", 3)
    messages += _exchange("live-tail", 4)

    prompts = []

    def fake_call(prompt: str, *, max_tokens: int, schema_name: str = ""):
        prompts.append(prompt)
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
            "decisions": [
                {"text": "Keep event one separate.", "source_exchange_ids": ["X2"]}
            ],
            "active_state": {
                "constraints": [],
                "open_loops": [{"id": "O1", "text": "Check later", "status": "open", "source": "current_event"}],
                "current_state": [],
            },
        }

    monkeypatch.setattr(engine, "_call_b", fake_call)
    compressed = engine.compress(copy.deepcopy(messages), current_tokens=150000)

    assert len(prompts) == 2
    stage_two = prompts[1]
    assert "event-one user 1" in stage_two
    assert "event-one assistant 2" in stage_two
    assert "event-two user 3" not in stage_two
    assert "live-tail user 4" not in stage_two

    visible = "\n".join(str(m.get("content", "")) for m in compressed)
    assert "event-two user 3" in visible
    assert "live-tail user 4" in visible
    assert "event-one user 1" not in visible
    assert "LLM_AR_EVENT_CAPSULE_V1" in visible
    assert "Check later" in visible


def test_no_summary_of_summary_chain(monkeypatch):
    engine = _engine()
    first = []
    first += _exchange("first-event", 1)
    first += _exchange("first-event", 2)
    first += _exchange("second-event", 3)
    first += _exchange("tail", 4)

    call_round = {"value": 0}
    stage_two_prompts = []

    def fake_call(prompt: str, *, max_tokens: int, schema_name: str = ""):
        if "Stage 1" in prompt:
            return {
                "action": "compress",
                "start_exchange_id": "X1",
                "end_exchange_id": "X2",
                "confidence": 0.99,
                "reason": "closed",
            }
        call_round["value"] += 1
        stage_two_prompts.append(prompt)
        label = "FIRST-CAPSULE-UNIQUE" if call_round["value"] == 1 else "SECOND-CAPSULE-UNIQUE"
        return {
            "event_title": f"Event {call_round['value']}",
            "event_capsule": label,
            "detailed_summary": label + " details",
            "source_exchange_ids": ["X1", "X2"],
            "decisions": [],
            "active_state": {"constraints": [], "open_loops": [], "current_state": []},
        }

    monkeypatch.setattr(engine, "_call_b", fake_call)
    once = engine.compress(copy.deepcopy(first), current_tokens=150000)

    # Add enough new raw exchanges for another event while retaining the old capsule.
    twice_input = copy.deepcopy(once)
    twice_input += _exchange("third-event", 5)
    twice_input += _exchange("tail-two", 6)
    twice = engine.compress(twice_input, current_tokens=150000)

    assert len(stage_two_prompts) == 2
    assert "FIRST-CAPSULE-UNIQUE" not in stage_two_prompts[1]
    visible = "\n".join(str(m.get("content", "")) for m in twice)
    assert "FIRST-CAPSULE-UNIQUE" in visible
    assert "SECOND-CAPSULE-UNIQUE" in visible


def test_invalid_b_output_is_fail_open(monkeypatch):
    engine = _engine()
    messages = []
    messages += _exchange("topic", 1)
    messages += _exchange("topic", 2)
    messages += _exchange("tail", 3)

    monkeypatch.setattr(engine, "_call_b", lambda *a, **k: {"action": "compress", "start_exchange_id": "X2", "end_exchange_id": "X2", "confidence": 1.0})
    original = copy.deepcopy(messages)
    result = engine.compress(messages, current_tokens=150000)
    assert result == original
    assert engine._last_compress_aborted is True
    assert "must start at X1" in engine._last_summary_error


def test_warm_high_water_promotes_old_capsules_but_keeps_latest():
    engine = _engine()
    engine.warm_token_high_water = 100
    engine.warm_token_low_water = 50
    engine.retain_latest_warm_events = 1

    pairs = []
    for i in range(4):
        user = {
            "role": "user",
            "content": f"event {i}",
            "_ar_event_capsule": True,
            "_ar_event_id": f"e{i}",
            "_ar_event_token_estimate": 40,
        }
        ack = {"role": "assistant", "content": "ack", "_ar_event_ack": True, "_ar_event_id": f"e{i}"}
        pairs.append((user, ack))

    retained = engine._prune_warm_pairs(pairs)
    assert len(retained) == 1
    assert retained[0][0]["_ar_event_id"] == "e3"


def test_five_small_events_are_only_a_soft_review_point():
    engine = _engine()
    engine.warm_event_soft_limit = 5
    engine.warm_token_high_water = 1000
    pairs = []
    for i in range(5):
        pairs.append((
            {"role": "user", "content": "e", "_ar_event_capsule": True, "_ar_event_token_estimate": 10},
            {"role": "assistant", "content": "a", "_ar_event_ack": True},
        ))
    retained = engine._prune_warm_pairs(pairs)
    assert len(retained) == 5
    assert engine._soft_limit_review_due is True


def test_stage_two_receives_full_large_raw_message_without_16k_truncation(monkeypatch):
    engine = _engine()
    unique_tail = "UNIQUE_END_OF_LARGE_MESSAGE_9f74c1"
    large = "A" * 20000 + unique_tail
    messages = [
        {"role": "user", "content": large},
        {"role": "assistant", "content": "large response"},
        {"role": "user", "content": "same event continuation"},
        {"role": "assistant", "content": "event complete"},
        {"role": "user", "content": "live tail"},
        {"role": "assistant", "content": "tail response"},
    ]
    prompts = []

    def fake_call(prompt: str, *, max_tokens: int, schema_name: str = ""):
        prompts.append(prompt)
        if "Stage 1" in prompt:
            return {
                "action": "compress",
                "start_exchange_id": "X1",
                "end_exchange_id": "X2",
                "confidence": 0.99,
                "reason": "closed",
            }
        return {
            "event_title": "Large event",
            "event_capsule": "Large raw event retained before summary.",
            "detailed_summary": "The full source reached B.",
            "source_exchange_ids": ["X1", "X2"],
            "decisions": [],
            "active_state": {"constraints": [], "open_loops": [], "current_state": []},
        }

    monkeypatch.setattr(engine, "_call_b", fake_call)
    engine.compress(messages, current_tokens=150000)
    assert unique_tail in prompts[1]
