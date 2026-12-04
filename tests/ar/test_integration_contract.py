from __future__ import annotations

from pathlib import Path

from plugins.context_engine import load_context_engine


def test_repo_context_engine_loader_finds_llm_ar():
    engine = load_context_engine("llm_ar")
    assert engine is not None
    assert engine.name == "llm_ar"
    assert engine.requires_in_place is True


def test_hermes_memory_hooks_remain_before_controller_rewrite():
    root = Path(__file__).resolve().parents[2]
    source = (root / "agent" / "conversation_compression.py").read_text()
    pre = source.index("agent._memory_manager.on_pre_compress(_memory_messages)")
    engine = source.index("agent.context_compressor.compress(messages")
    commit = source.index("agent.commit_memory_session(_memory_messages)")
    assert pre < engine < commit
    # commit_memory_session receives the original `messages`, while the
    # engine result is held separately in `compressed` until after this hook.
    assert "compressed = agent.context_compressor.compress" in source


def test_private_controller_metadata_is_removed_from_api_payload():
    root = Path(__file__).resolve().parents[2]
    source = (root / "agent" / "conversation_loop.py").read_text()
    assert 'startswith("_ar_")' in source
    assert "api_msg.pop(_internal_key, None)" in source


def test_ar_forces_in_place_without_disabling_hermes_memory():
    root = Path(__file__).resolve().parents[2]
    source = (root / "agent" / "agent_init.py").read_text()
    assert 'getattr(agent.context_compressor, "requires_in_place", False)' in source
    assert "compression_in_place = True" in source


def test_memory_bridge_excludes_synthetic_capsules_but_keeps_real_messages():
    from agent.ar_bridge import memory_visible_messages

    messages = [
        {"role": "user", "content": "real user"},
        {"role": "assistant", "content": "real assistant"},
        {"role": "user", "content": "[LLM_AR_EVENT_CAPSULE_V1] synthetic"},
        {"role": "assistant", "content": "[LLM_AR_EVENT_ACK_V1] synthetic"},
        {"role": "user", "content": "new real user"},
    ]
    visible = memory_visible_messages(messages)
    assert [m["content"] for m in visible] == ["real user", "real assistant", "new real user"]


def test_compression_and_turn_sync_use_memory_visible_transcript():
    root = Path(__file__).resolve().parents[2]
    compression = (root / "agent" / "conversation_compression.py").read_text()
    runner = (root / "run_agent.py").read_text()
    assert "_memory_messages = memory_visible_messages(messages)" in compression
    assert "agent.commit_memory_session(_memory_messages)" in compression
    assert 'sync_kwargs["messages"] = memory_visible_messages(messages)' in runner

def test_v019_hierarchical_retrieval_tools_are_exposed():
    engine = load_context_engine("llm_ar")
    names = {item["name"] for item in engine.get_tool_schemas()}
    assert {"ar_context_search", "ar_context_expand"}.issubset(names)


def test_v020_hierarchical_layer_and_event_commit_order_are_safe():
    root = Path(__file__).resolve().parents[2]
    source = (root / "plugins" / "context_engine" / "llm_ar" / "__init__.py").read_text()
    hierarchy = source.index("hierarchical_report = self.hierarchical.compress(")
    foreground = source.index("if controller_value is None and foreground_required", hierarchy)
    commit = source.index("selected_indexes = {", foreground)
    assert hierarchy < foreground < commit
    config = (root / "LLM_AR_CONFIG_EXAMPLE.yaml").read_text()
    assert "protect_last_exchanges" in config
    assert "tool_result_soft_tokens" in config
    assert "background_enabled" in config

def test_v019_enable_defaults_cover_every_hierarchical_guard(tmp_path):
    import yaml
    from tools.enable_llm_ar import DEFAULTS, ModelConfig, apply_configuration

    required = {
        "tool_result_soft_tokens", "tool_result_hard_tokens",
        "tool_chunk_tokens", "tool_summary_max_tokens",
        "tool_decision_confidence", "tool_line_trigger",
        "tool_repetition_trigger", "checkpoint_after_tool_rounds",
        "checkpoint_force_after_tool_rounds", "protect_last_tool_rounds",
        "checkpoint_max_tokens", "checkpoint_confidence",
        "fallback_excerpt_chars", "max_reduce_group",
        "max_tool_chunk_count", "expand_default_chars",
        "b_json_repair_attempts",
    }
    assert required.issubset(DEFAULTS)

    config = tmp_path / "config.yaml"
    apply_configuration(
        config_path=config,
        a=ModelConfig(),
        b=ModelConfig(context_length=1_000_000),
        backup=False,
    )
    data = yaml.safe_load(config.read_text())
    settings = data["context"]["llm_ar"]
    assert required.issubset(settings)
    assert settings["model_roles"] == "A/R"
    assert "v_context_length" not in settings

