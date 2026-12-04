from __future__ import annotations

import copy
import json
import threading
from types import SimpleNamespace

from plugins.context_engine.llm_ar import ARContextEngine


def _exchange(topic: str, n: int):
    return [
        {"role": "user", "content": f"{topic} user {n}"},
        {"role": "assistant", "content": f"{topic} assistant {n}"},
    ]


def _engine(**overrides) -> ARContextEngine:
    settings = {
        "background_enabled": True,
        "scan_after_exchanges": 3,
        "scan_interval_exchanges": 1,
        "protect_last_exchanges": 1,
        "min_event_exchanges": 2,
        "plan_confidence": 0.5,
        "background_wait_seconds": 1,
        "b_json_repair_attempts": 1,
        # 1.2.1 第 3 項：本檔測試用小對話（rough 遠低於 scan_floor×ctx），
        # 明確停用 scan_floor／排程間隔兩道新閘，維持排程機制契約原樣。
        "scan_floor": 0.0,
        "scan_min_interval_seconds": 0.0,
    }
    settings.update(overrides)
    engine = ARContextEngine(settings=settings)
    engine.update_model("A", 262_144, provider="custom", base_url="http://a/v1")
    engine.on_session_start("v020-test")
    return engine


def _ready_value():
    return {
        "action": "compress",
        "plan": {
            "action": "compress",
            "start_exchange_id": "X1",
            "end_exchange_id": "X2",
            "selected_exchange_ids": ["X1", "X2"],
            "confidence": 0.99,
            "reason": "topic boundary",
        },
        "event": {
            "event_title": "Background Event",
            "event_capsule": "The first event was completed.",
            "detailed_summary": "The first two exchanges form one completed event.",
            "source_exchange_ids": ["X1", "X2"],
            "decisions": [],
            "active_state": {"constraints": [], "open_loops": [], "current_state": []},
        },
        "selected_count": 2,
    }


def test_reasoning_content_json_is_accepted_when_content_is_empty(monkeypatch):
    engine = _engine()

    def fake_call_llm(**kwargs):
        message = SimpleNamespace(
            content="",
            reasoning_content='{"action":"pass_through","start_exchange_id":null,"end_exchange_id":null,"confidence":0.9,"reason":"open"}',
        )
        return SimpleNamespace(choices=[SimpleNamespace(message=message)])

    import agent.auxiliary_client as auxiliary_client
    monkeypatch.setattr(auxiliary_client, "call_llm", fake_call_llm)
    result = engine._call_b("return a plan", max_tokens=100, schema_name="event_plan")
    assert result["action"] == "pass_through"
    assert engine._last_b_response_source == "message.reasoning_content"


def test_structured_request_rejection_falls_back_to_plain_repair(monkeypatch):
    engine = _engine()
    calls = []

    def fake_call_llm(**kwargs):
        calls.append(kwargs)
        if len(calls) == 1:
            raise RuntimeError("response_format unsupported")
        return SimpleNamespace(choices=[SimpleNamespace(message=SimpleNamespace(
            content='{"action":"pass_through","start_exchange_id":null,"end_exchange_id":null,"confidence":0.9,"reason":"open"}'
        ))])

    import agent.auxiliary_client as auxiliary_client
    monkeypatch.setattr(auxiliary_client, "call_llm", fake_call_llm)
    result = engine._call_b("return a plan", max_tokens=100, schema_name="event_plan")
    assert result["action"] == "pass_through"
    assert calls[0]["extra_body"]["response_format"]["type"] == "json_schema"
    assert calls[1]["extra_body"] == {}


def test_background_result_commits_on_next_preflight_without_blocking_a(monkeypatch):
    engine = _engine()
    messages = []
    messages += _exchange("event", 1)
    messages += _exchange("event", 2)
    messages += _exchange("tail", 3)
    calls = []
    release = threading.Event()

    def fake_worker(snapshot):
        calls.append(snapshot.job_id)
        release.wait(2)
        return _ready_value()

    monkeypatch.setattr(engine, "_run_snapshot", fake_worker)
    assert engine.should_compress_preflight(copy.deepcopy(messages)) is False
    release.set()
    assert engine._background.wait(2) is not None
    assert engine.should_compress_preflight(copy.deepcopy(messages)) is True

    compressed = engine.compress(copy.deepcopy(messages), current_tokens=1000)
    visible = "\n".join(str(item.get("content", "")) for item in compressed)
    assert "LLM_AR_EVENT_CAPSULE_V1" in visible
    assert "tail user 3" in visible
    assert "event user 1" not in visible
    assert len(calls) == 1


def test_single_flight_coalesces_new_turns_instead_of_queueing(monkeypatch):
    engine = _engine()
    messages = []
    messages += _exchange("event", 1)
    messages += _exchange("event", 2)
    messages += _exchange("tail", 3)
    started = threading.Event()
    release = threading.Event()
    calls = []

    def slow_worker(snapshot):
        calls.append(snapshot.job_id)
        started.set()
        release.wait(2)
        return _ready_value()

    monkeypatch.setattr(engine, "_run_snapshot", slow_worker)
    assert engine.should_compress_preflight(copy.deepcopy(messages)) is False
    assert started.wait(1)
    for index in range(4, 8):
        messages += _exchange("newer", index)
        engine.should_compress_preflight(copy.deepcopy(messages))
    assert len(calls) == 1
    release.set()
    assert engine._background.wait(2) is not None


def test_stale_background_result_never_rewrites_changed_prefix(monkeypatch):
    engine = _engine()
    messages = []
    messages += _exchange("event", 1)
    messages += _exchange("event", 2)
    messages += _exchange("tail", 3)
    monkeypatch.setattr(engine, "_run_snapshot", lambda snapshot: _ready_value())
    engine.should_compress_preflight(copy.deepcopy(messages))
    assert engine._background.wait(2) is not None

    changed = copy.deepcopy(messages)
    changed[0]["content"] = "prefix changed after snapshot"
    assert engine._peek_valid_background_result(changed) is None
    assert engine.compress(changed, current_tokens=1000) == changed


def test_incomplete_tool_round_is_never_offered_as_event_candidate():
    engine = _engine()
    messages = [
        {"role": "user", "content": "start tool task"},
        {"role": "assistant", "content": "calling", "tool_calls": [
            {"id": "call-1", "type": "function", "function": {"name": "shell", "arguments": "{}"}}
        ]},
    ]
    messages += _exchange("next", 2)
    messages += _exchange("tail", 3)
    raw, candidate = engine._safe_raw_and_candidate(messages)
    assert len(raw) == 3
    assert candidate == []
    assert engine.has_content_to_compress(messages) is False


def test_active_state_omission_cannot_delete_prior_constraint(monkeypatch):
    engine = _engine()
    selected = engine._build_raw_exchanges(
        _exchange("event", 1) + _exchange("event", 2)
    )
    prior = {
        "constraints": [{"id": "C1", "text": "Never modify the protected tree", "status": "active", "source": "prior_state"}],
        "open_loops": [{"id": "O1", "text": "Verify Telegram", "status": "open", "source": "prior_state"}],
        "current_state": [],
    }

    monkeypatch.setattr(engine, "_call_b", lambda *a, **k: {
        "event_title": "Event",
        "event_capsule": "Completed event.",
        "detailed_summary": "Completed event details.",
        "source_exchange_ids": ["X1", "X2"],
        "decisions": [],
        "active_state": {"constraints": [], "open_loops": [], "current_state": []},
    })
    event = engine._summarize_event(selected, prior)
    assert event["active_state"]["constraints"][0]["id"] == "C1"
    assert event["active_state"]["open_loops"][0]["id"] == "O1"


def test_active_state_requires_explicit_resolution_id(monkeypatch):
    engine = _engine()
    selected = engine._build_raw_exchanges(
        _exchange("event", 1) + _exchange("event", 2)
    )
    prior = {
        "constraints": [{"id": "C1", "text": "Temporary restriction", "status": "active", "source": "prior_state"}],
        "open_loops": [],
        "current_state": [],
    }
    monkeypatch.setattr(engine, "_call_b", lambda *a, **k: {
        "event_title": "Event",
        "event_capsule": "Restriction was explicitly lifted.",
        "detailed_summary": "The selected event explicitly resolves C1.",
        "source_exchange_ids": ["X1", "X2"],
        "decisions": [],
        "resolved_item_ids": ["C1"],
        "active_state": {"constraints": [], "open_loops": [], "current_state": []},
    })
    event = engine._summarize_event(selected, prior)
    assert event["active_state"]["constraints"] == []
    assert event["resolved_item_ids"] == ["C1"]


def test_v020_enable_migrates_only_shipped_v019_event_defaults(tmp_path):
    import yaml
    from tools.enable_llm_ar import ModelConfig, apply_configuration

    config = tmp_path / "config.yaml"
    config.write_text(yaml.safe_dump({
        "context": {"llm_ar": {
            "scan_after_exchanges": 8,
            "scan_interval_exchanges": 3,
            "plan_max_tokens": 900,
            "summary_max_tokens": 4096,
            "plan_confidence": 0.77,
        }}
    }), encoding="utf-8")
    apply_configuration(
        config_path=config,
        a=ModelConfig(),
        b=ModelConfig(context_length=1_000_000),
        backup=False,
    )
    data = yaml.safe_load(config.read_text(encoding="utf-8"))
    settings = data["context"]["llm_ar"]
    assert settings["event_controller_version"] == "0.2.8"
    assert settings["scan_after_exchanges"] == 4
    assert settings["scan_interval_exchanges"] == 1
    assert settings["plan_max_tokens"] == 2048
    assert settings["summary_max_tokens"] == 8192
    assert settings["plan_confidence"] == 0.77


def test_v020_enable_preserves_intentional_nondefault_event_tuning(tmp_path):
    import yaml
    from tools.enable_llm_ar import ModelConfig, apply_configuration

    config = tmp_path / "config.yaml"
    config.write_text(yaml.safe_dump({
        "context": {"llm_ar": {
            "scan_after_exchanges": 12,
            "scan_interval_exchanges": 2,
            "plan_max_tokens": 3072,
            "summary_max_tokens": 12000,
        }}
    }), encoding="utf-8")
    apply_configuration(
        config_path=config,
        a=ModelConfig(),
        b=ModelConfig(context_length=1_000_000),
        backup=False,
    )
    settings = yaml.safe_load(config.read_text(encoding="utf-8"))["context"]["llm_ar"]
    assert settings["scan_after_exchanges"] == 12
    assert settings["scan_interval_exchanges"] == 2
    assert settings["plan_max_tokens"] == 3072
    assert settings["summary_max_tokens"] == 12000
