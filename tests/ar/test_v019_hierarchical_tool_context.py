from __future__ import annotations

import copy
import json
import re
from pathlib import Path
from types import SimpleNamespace

import pytest

from agent.ar_bridge import memory_visible_messages
from plugins.context_engine.llm_ar import ARContextEngine
from plugins.context_engine.llm_ar.hierarchical import (
    TASK_CHECKPOINT_MARKER,
    TASK_CHECKPOINT_SCHEMA,
    TOOL_CAPSULE_MARKER,
    TOOL_SUMMARY_SCHEMA,
)


def _engine(tmp_path: Path) -> ARContextEngine:
    engine = ARContextEngine(settings={"store_root": str(tmp_path / "store")})
    engine.update_model("A", 20_000, provider="custom", base_url="http://a/v1")
    engine.on_session_start("session-v019", hermes_home=str(tmp_path / ".hermes"))
    h = engine.hierarchical
    h.tool_soft_tokens = 50
    h.tool_hard_tokens = 100
    h.tool_chunk_tokens = 200
    h.checkpoint_after_rounds = 4
    h.checkpoint_force_after_rounds = 8
    h.protect_last_tool_rounds = 2
    return engine


def _tool_messages(rounds: int, *, result_text: str = "ok") -> list[dict]:
    messages: list[dict] = [{"role": "user", "content": "完成一個多輪長任務，保持原始目標。"}]
    for index in range(rounds):
        call_id = f"call-{index}"
        messages.append({
            "role": "assistant",
            "content": f"round {index}",
            "tool_calls": [{
                "id": call_id,
                "type": "function",
                "function": {"name": "shell", "arguments": json.dumps({"round": index})},
            }],
        })
        messages.append({
            "role": "tool",
            "tool_call_id": call_id,
            "content": f"{result_text}\nround={index}",
        })
    return messages


def _valid_tool_summary(*, action: str = "compress", status: str = "success") -> dict:
    return {
        "schema_version": TOOL_SUMMARY_SCHEMA,
        "action": action,
        "summary_type": "tool_result",
        "stage": "single",
        "tool_name": "shell",
        "tool_call_id": "call-0",
        "status": status,
        "key_facts": ["tool result preserved faithfully"],
        "errors": [],
        "warnings": [],
        "counts": {"items": 1},
        "artifacts": [],
        "retrieval_hints": ["inspect raw evidence if needed"],
        "confidence": 0.99,
    }


def _checkpoint_from_prompt(prompt: str, *, action: str = "checkpoint", task_sha: str | None = None) -> dict:
    parsed_sha = re.search(r"TASK_SHA256=([0-9a-f]{64})", prompt)
    assert parsed_sha
    ids_match = re.search(r'"source_round_ids":\s*(\[[^\]]*\])', prompt)
    assert ids_match
    source_ids = json.loads(ids_match.group(1))
    return {
        "schema_version": TASK_CHECKPOINT_SCHEMA,
        "action": action,
        "summary_type": "task_checkpoint",
        "task_contract_sha256": task_sha or parsed_sha.group(1),
        "source_round_ids": source_ids,
        "status": "in_progress",
        "completed": [],
        "verified_facts": [],
        "failed_attempts": [],
        "current_state": {"phase": "continuing"},
        "next_actions": [{"type": "continue", "description": "continue latest rounds"}],
        "blockers": [],
        "raw_refs": [],
        "summary_refs": [],
        "confidence": 0.99,
    }


def test_long_tool_result_is_archived_summarized_and_retrievable(tmp_path):
    engine = _engine(tmp_path)
    raw = ("build line\n" * 500) + "UNIQUE_RAW_TAIL"
    messages = _tool_messages(1, result_text=raw)
    engine._call_b = lambda *args, **kwargs: _valid_tool_summary()

    compressed = engine.compress(copy.deepcopy(messages), current_tokens=5_000)
    tool = compressed[-1]

    assert tool["role"] == "tool"
    assert tool["tool_call_id"] == "call-0"
    assert TOOL_CAPSULE_MARKER in tool["content"]
    raw_ref = tool["_ar_raw_ref"]
    expanded = json.loads(engine.handle_tool_call(
        "ar_context_expand", {"ref": raw_ref, "offset": 0, "max_chars": 12000}
    ))
    assert expanded["content"].startswith("build line")
    # Page to the end and prove the unique tail is still present in the archive.
    full = engine.hierarchical.store._path_for_ref(raw_ref).read_text(encoding="utf-8")
    assert full == raw + "\nround=0"
    assert "UNIQUE_RAW_TAIL" in full


def test_soft_threshold_allows_b_pass_through_without_losing_real_tool_message(tmp_path):
    engine = _engine(tmp_path)
    engine.hierarchical.tool_hard_tokens = 10_000
    messages = _tool_messages(1, result_text="soft line\n" * 100)
    original_content = messages[-1]["content"]
    engine._call_b = lambda *args, **kwargs: _valid_tool_summary(action="pass_through")

    compressed = engine.compress(messages, current_tokens=2_000)
    assert compressed[-1]["content"] == original_content
    assert TOOL_CAPSULE_MARKER not in compressed[-1]["content"]
    assert engine.hierarchical.store.exists(compressed[-1]["_ar_raw_ref"])
    visible = memory_visible_messages(compressed)
    assert visible[-1]["content"] == original_content


def test_hard_threshold_b_failure_uses_deterministic_fallback_and_keeps_raw(tmp_path):
    engine = _engine(tmp_path)
    raw = "fatal output\n" * 1000
    messages = _tool_messages(1, result_text=raw)

    def fail(*args, **kwargs):
        raise ValueError("empty B response")

    engine._call_b = fail
    compressed = engine.compress(messages, current_tokens=8_000)
    tool = compressed[-1]
    assert TOOL_CAPSULE_MARKER in tool["content"]
    assert "B_COMPRESSION_FAILED" in tool["content"]
    ref = tool["_ar_raw_ref"]
    assert engine.hierarchical.store._path_for_ref(ref).read_text(encoding="utf-8") == raw + "\nround=0"
    assert engine.hierarchical.last_report["tool_results"]["fallbacks"] == 1


def test_call_b_repairs_empty_json_once(monkeypatch, tmp_path):
    engine = _engine(tmp_path)
    calls = []

    def fake_call_llm(**kwargs):
        calls.append(kwargs["messages"][0]["content"])
        content = "" if len(calls) == 1 else '{"ok": true}'
        return SimpleNamespace(choices=[SimpleNamespace(message=SimpleNamespace(content=content))])

    import agent.auxiliary_client as auxiliary_client
    monkeypatch.setattr(auxiliary_client, "call_llm", fake_call_llm)
    result = engine._call_b("return json", max_tokens=100, schema_name="repair_test")
    assert result == {"ok": True}
    assert len(calls) == 2
    assert "failed validation" in calls[1]


def test_giant_tool_result_uses_chunk_then_recursive_reduce(tmp_path):
    engine = _engine(tmp_path)
    engine.hierarchical.tool_chunk_tokens = 40
    raw = "0123456789abcdef\n" * 2000
    messages = _tool_messages(1, result_text=raw)
    calls: list[str] = []

    def fake_b(prompt: str, *, max_tokens: int, schema_name: str = ""):
        calls.append(schema_name)
        value = _valid_tool_summary()
        value["stage"] = "chunk" if schema_name == "tool_chunk" else "reduce"
        return value

    engine._call_b = fake_b
    compressed = engine.compress(messages, current_tokens=9_000)
    assert TOOL_CAPSULE_MARKER in compressed[-1]["content"]
    assert calls.count("tool_chunk") > 1
    assert "tool_reduce" in calls
    assert '"chunk_count"' in compressed[-1]["content"]


def test_single_user_long_task_creates_checkpoint_and_preserves_latest_rounds(tmp_path):
    engine = _engine(tmp_path)
    messages = _tool_messages(6, result_text="small result")

    def fake_b(prompt: str, *, max_tokens: int, schema_name: str = ""):
        assert schema_name == "task_checkpoint"
        return _checkpoint_from_prompt(prompt)

    engine._call_b = fake_b
    compressed = engine.compress(messages, current_tokens=12_000)

    assert len(compressed) == 1 + 2 * engine.hierarchical.protect_last_tool_rounds
    assert TASK_CHECKPOINT_MARKER in compressed[1]["content"]
    assert compressed[1]["tool_calls"][0]["id"] == "call-4"
    assert compressed[-1]["tool_call_id"] == "call-5"

    # No tool call was orphaned by the rewrite.
    call_ids = {
        call["id"]
        for message in compressed
        if message.get("role") == "assistant"
        for call in message.get("tool_calls", [])
    }
    result_ids = {message["tool_call_id"] for message in compressed if message.get("role") == "tool"}
    assert call_ids == result_ids == {"call-4", "call-5"}
    assert engine.hierarchical.store.latest_checkpoint_ref()


def test_soft_checkpoint_validation_failure_keeps_all_rounds(tmp_path):
    engine = _engine(tmp_path)
    engine.hierarchical.checkpoint_force_after_rounds = 100
    messages = _tool_messages(5, result_text="small")
    original = copy.deepcopy(messages)

    def fake_b(prompt: str, *, max_tokens: int, schema_name: str = ""):
        return _checkpoint_from_prompt(prompt, task_sha="0" * 64)

    engine._call_b = fake_b
    compressed = engine.compress(messages, current_tokens=1_000)
    assert compressed == original
    report = engine.hierarchical.last_report["task_checkpoint"]
    assert report["reason"] == "B_checkpoint_failed_soft"


def test_forced_checkpoint_validation_failure_falls_back_but_preserves_refs(tmp_path):
    engine = _engine(tmp_path)
    messages = _tool_messages(5, result_text="evidence")
    engine._call_b = lambda *args, **kwargs: (_ for _ in ()).throw(ValueError("invalid checkpoint JSON"))

    compressed = engine.compress(messages, current_tokens=19_000, force=True)
    assert TASK_CHECKPOINT_MARKER in compressed[1]["content"]
    assert "compression_failed_preserve_history" in compressed[1]["content"]
    checkpoint_ref = engine.hierarchical.store.latest_checkpoint_ref()
    checkpoint = engine.hierarchical.store.load_json(checkpoint_ref)
    assert checkpoint["raw_refs"]
    assert all(engine.hierarchical.store.exists(ref) for ref in checkpoint["raw_refs"])


def test_context_search_expand_and_path_traversal_guard(tmp_path):
    engine = _engine(tmp_path)
    ref = engine.hierarchical.store.save_raw("needle evidence", {
        "kind": "tool_result", "tool_name": "shell", "tool_call_id": "x"
    })
    result = json.loads(engine.handle_tool_call(
        "ar_context_search", {"query": "needle", "kind": "raw", "limit": 5}
    ))
    assert result["results"][0]["ref"] == ref
    expanded = json.loads(engine.handle_tool_call(
        "ar_context_expand", {"ref": ref, "offset": 0, "max_chars": 256}
    ))
    assert expanded["content"] == "needle evidence"
    rejected = json.loads(engine.handle_tool_call(
        "ar_context_expand", {"ref": "llm_ar://raw/../../etc/passwd"}
    ))
    assert "error" in rejected


def test_context_engine_exposes_search_and_expand_tools(tmp_path):
    engine = _engine(tmp_path)
    names = {schema["name"] for schema in engine.get_tool_schemas()}
    assert names == {"ar_context_search", "ar_context_expand"}


def test_preflight_detects_long_result_and_many_rounds_inside_one_user_turn(tmp_path):
    engine = _engine(tmp_path)
    long_messages = _tool_messages(1, result_text="x\n" * 1000)
    assert engine.should_compress_preflight(long_messages) is True

    engine.hierarchical.tool_soft_tokens = 1_000_000
    engine.hierarchical.tool_hard_tokens = 2_000_000
    many_rounds = _tool_messages(4, result_text="small")
    assert engine.should_compress_preflight(many_rounds) is True


def test_memory_bridge_removes_synthetic_tool_capsule_and_checkpoint_overlay(tmp_path):
    engine = _engine(tmp_path)
    messages = _tool_messages(6, result_text="small")
    engine._call_b = lambda prompt, **kwargs: _checkpoint_from_prompt(prompt)
    compressed = engine.compress(messages, current_tokens=12_000)
    visible = memory_visible_messages(compressed)
    assert all(TASK_CHECKPOINT_MARKER not in str(message.get("content", "")) for message in visible)

    synthetic_tool = {
        "role": "tool",
        "tool_call_id": "x",
        "content": f"[{TOOL_CAPSULE_MARKER}] synthetic",
        "_ar_tool_result_capsule": True,
    }
    assert synthetic_tool not in memory_visible_messages([synthetic_tool])


def test_legacy_private_call_alias_routes_to_official_b(tmp_path):
    engine = _engine(tmp_path)
    engine._call_b = lambda *args, **kwargs: {"official": "B"}
    assert engine._call_v("legacy", max_tokens=10) == {"official": "B"}

def test_expand_non_ascii_uses_text_offsets_without_false_truncation(tmp_path):
    engine = _engine(tmp_path)
    ref = engine.hierarchical.store.save_raw(
        "繁體中文工具結果" * 50,
        {"kind": "tool_result", "tool_name": "shell", "tool_call_id": "utf8"},
    )
    first = engine.hierarchical.store.expand(ref, offset=0, max_chars=256)
    assert first["content"]
    assert first["truncated"] is True
    second = engine.hierarchical.store.expand(ref, offset=first["next_offset"], max_chars=12000)
    assert second["content"]
    assert second["truncated"] is False

