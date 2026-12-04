from pathlib import Path

import yaml

from agent.chat_completion_helpers import _tools_for_current_turn
from agent.image_routing import decide_image_input_mode
from plugins.context_engine.llm_ar import ARContextEngine
from tools.enable_llm_ar import ModelConfig, apply_configuration


def _ar_cfg(*, a_vision=None, vision=None, r=None, policy=None):
    cfg = {
        "context": {
            "engine": "llm_ar",
            "llm_ar": {
                "vision_policy": {
                    "owner": "A",
                    "allow_dedicated_fallback": True,
                    "allow_r_fallback": False,
                    "block_unverified_implicit_fallback": True,
                    **(policy or {}),
                }
            },
        },
        "model": {"provider": "custom", "default": "a-model"},
        "auxiliary": {"compression": r or {}},
    }
    if a_vision is not None:
        cfg["model"]["supports_vision"] = a_vision
    if vision is not None:
        cfg["auxiliary"]["vision"] = vision
    return cfg


def test_verified_a_wins_even_when_r_and_vision_exist():
    cfg = _ar_cfg(
        a_vision=True,
        r={"provider": "custom", "base_url": "http://r/v1", "model": "r-vlm"},
        vision={"provider": "custom", "base_url": "http://vision/v1", "model": "vision-vlm", "dedicated": True},
    )
    assert decide_image_input_mode("custom", "a-model", cfg) == "native"


def test_text_only_a_does_not_fall_through_to_r_even_if_r_is_multimodal():
    cfg = _ar_cfg(
        a_vision=False,
        r={"provider": "custom", "base_url": "http://r/v1", "model": "r-vlm", "supports_vision": True},
    )
    assert decide_image_input_mode("custom", "a-model", cfg) == "blocked"


def test_text_only_a_uses_distinct_dedicated_vision_once():
    cfg = _ar_cfg(
        a_vision=False,
        r={"provider": "custom", "base_url": "http://r/v1", "model": "r-vlm"},
        vision={"provider": "custom", "base_url": "http://vision/v1", "model": "vision-vlm", "dedicated": True},
    )
    assert decide_image_input_mode("custom", "a-model", cfg) == "text"


def test_same_backend_as_r_is_not_dedicated():
    r = {"provider": "custom", "base_url": "http://r/v1", "model": "same-vlm"}
    cfg = _ar_cfg(a_vision=False, r=r, vision={**r, "supports_vision": True})
    assert decide_image_input_mode("custom", "a-model", cfg) == "blocked"


def test_native_image_turn_hides_redundant_vision_tool():
    class Agent:
        tools = [
            {"type": "function", "function": {"name": "vision_analyze", "parameters": {}}},
            {"type": "function", "function": {"name": "read_file", "parameters": {}}},
        ]

    messages = [{
        "role": "user",
        "content": [
            {"type": "text", "text": "read this"},
            {"type": "image_url", "image_url": {"url": "data:image/png;base64,AA=="}},
        ],
    }]
    names = [tool["function"]["name"] for tool in _tools_for_current_turn(Agent(), messages)]
    assert names == ["read_file"]


def test_unresolved_native_image_exchange_is_not_compressible():
    engine = ARContextEngine(settings={"protect_last_exchanges": 1, "min_event_exchanges": 1})
    messages = [
        {"role": "user", "content": [{"type": "text", "text": "inspect"}, {"type": "image_url", "image_url": {"url": "data:image/png;base64,AA=="}}]},
        {"role": "assistant", "content": "", "tool_calls": [{"id": "t1", "type": "function", "function": {"name": "vision_analyze", "arguments": "{}"}}]},
        {"role": "tool", "tool_call_id": "t1", "content": "temporary"},
        {"role": "user", "content": "next turn"},
        {"role": "assistant", "content": "ok"},
    ]
    _, candidate = engine._safe_raw_and_candidate(messages)
    assert candidate == []


def test_resolved_native_image_exchange_can_be_compressed():
    engine = ARContextEngine(settings={"protect_last_exchanges": 1, "min_event_exchanges": 1})
    messages = [
        {"role": "user", "content": [{"type": "text", "text": "inspect"}, {"type": "image_url", "image_url": {"url": "data:image/png;base64,AA=="}}]},
        {"role": "assistant", "content": "The image contains a blue square."},
        {"role": "user", "content": "next turn"},
        {"role": "assistant", "content": "ok"},
    ]
    _, candidate = engine._safe_raw_and_candidate(messages)
    assert len(candidate) == 1
    serialized = engine._serialize_exchange(candidate[0])
    assert "pixels intentionally omitted" in serialized["vision_semantics"]


def test_model_configuration_writes_vision_contract_and_policy(tmp_path: Path):
    path = tmp_path / "config.yaml"
    apply_configuration(
        config_path=path,
        a=ModelConfig("http://a/v1", "a", "A", "custom", 262144, "", True, "verified", "probe accepted"),
        b=ModelConfig("http://r/v1", "r", "R", "custom", 1000000, "", True, "verified", "probe accepted"),
        backup=False,
    )
    data = yaml.safe_load(path.read_text(encoding="utf-8"))
    assert data["model"]["supports_vision"] is True
    assert data["auxiliary"]["compression"]["supports_vision"] is True
    assert data["context"]["llm_ar"]["vision_policy"]["owner"] == "A"
    assert data["context"]["llm_ar"]["vision_policy"]["allow_r_fallback"] is False
    assert data["agent"]["image_input_mode"] == "auto"


def test_only_one_root_command_entrypoint():
    root = Path(__file__).resolve().parents[2]
    assert [p.name for p in root.glob("*.command")] == ["LLM_AR.command"]
