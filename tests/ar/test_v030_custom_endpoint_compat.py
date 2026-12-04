from types import SimpleNamespace

from agent.error_classifier import FailoverReason, classify_api_error
from agent.model_metadata import parse_available_output_tokens_from_error, is_output_cap_error
from agent.transports.chat_completions import ChatCompletionsTransport
from providers import get_provider_profile


class FakeHTTPError(Exception):
    def __init__(self, status_code: int, detail: str):
        super().__init__(detail)
        self.status_code = status_code
        self.detail = detail


def _max_fn(value):
    return {"max_tokens": int(value)}


def test_custom_generic_does_not_force_65536():
    profile = get_provider_profile("custom")
    tx = ChatCompletionsTransport()
    kwargs = tx.build_kwargs(
        model="/local/DeepSeek V4 Flash",
        messages=[{"role": "user", "content": "hello"}],
        provider_profile=profile,
        provider_name="custom",
        base_url="http://127.0.0.1:8766/v1",
        max_tokens=None,
        ephemeral_max_output_tokens=None,
        max_tokens_param_fn=_max_fn,
        ollama_num_ctx=None,
    )
    assert "max_tokens" not in kwargs
    assert "max_completion_tokens" not in kwargs


def test_custom_ollama_preserves_65536_floor():
    profile = get_provider_profile("custom")
    tx = ChatCompletionsTransport()
    kwargs = tx.build_kwargs(
        model="qwen3",
        messages=[{"role": "user", "content": "hello"}],
        provider_profile=profile,
        provider_name="ollama",
        base_url="http://127.0.0.1:11434/v1",
        max_tokens=None,
        ephemeral_max_output_tokens=None,
        max_tokens_param_fn=_max_fn,
        ollama_num_ctx=32768,
    )
    assert kwargs["max_tokens"] == 65536


def test_explicit_custom_max_tokens_still_wins():
    profile = get_provider_profile("custom")
    tx = ChatCompletionsTransport()
    kwargs = tx.build_kwargs(
        model="/local/model",
        messages=[{"role": "user", "content": "hello"}],
        provider_profile=profile,
        provider_name="custom",
        base_url="http://127.0.0.1:8766/v1",
        max_tokens=4096,
        ephemeral_max_output_tokens=None,
        max_tokens_param_fn=_max_fn,
        ollama_num_ctx=None,
    )
    assert kwargs["max_tokens"] == 4096


def test_vmlx_413_is_output_budget_not_payload():
    detail = (
        "Requested max output tokens exceed projected safe Metal headroom; "
        "requested=65536, safe_cap=10063."
    )
    exc = FakeHTTPError(413, detail)
    classified = classify_api_error(
        exc, provider="custom", model="DeepSeek V4 Flash",
        approx_tokens=1000, context_length=131072, num_messages=2,
    )
    assert classified.reason == FailoverReason.output_cap_too_large
    assert classified.should_compress is False
    assert parse_available_output_tokens_from_error(detail) == 10063
    assert is_output_cap_error(detail) is True


def test_true_413_payload_still_compresses():
    exc = FakeHTTPError(413, "Request entity too large: body exceeds 8 MB")
    classified = classify_api_error(
        exc, provider="custom", model="m",
        approx_tokens=90000, context_length=131072, num_messages=80,
    )
    assert classified.reason == FailoverReason.payload_too_large
    assert classified.should_compress is True


def test_output_budget_413_retries_without_session_compression(monkeypatch):
    """End-to-end turn recovery: lower only output cap and keep messages intact."""
    from unittest.mock import MagicMock, patch
    import run_agent
    from run_agent import AIAgent

    def _tool_defs():
        return [{
            "type": "function",
            "function": {
                "name": "web_search",
                "description": "test tool",
                "parameters": {"type": "object", "properties": {}},
            },
        }]

    class _OutputBudget413(Exception):
        def __init__(self):
            detail = (
                "Requested max output tokens exceed projected safe Metal headroom; "
                "requested=65536, safe_cap=10063."
            )
            super().__init__(detail)
            self.status_code = 413
            self.detail = detail

    response_msg = SimpleNamespace(
        content="OK after lower cap",
        tool_calls=None,
        reasoning_content=None,
        reasoning=None,
    )
    response = SimpleNamespace(
        choices=[SimpleNamespace(message=response_msg, finish_reason="stop")],
        model="DeepSeek V4 Flash",
        usage=None,
    )

    monkeypatch.setattr(run_agent, "jittered_backoff", lambda *a, **k: 0.0)
    with (
        patch("run_agent.get_tool_definitions", return_value=_tool_defs()),
        patch("run_agent.check_toolset_requirements", return_value={}),
        patch("run_agent.OpenAI"),
    ):
        agent = AIAgent(
            api_key="x" * 20,
            base_url="http://127.0.0.1:8766/v1",
            provider="custom",
            model="/local/DeepSeek V4 Flash",
            quiet_mode=True,
            skip_context_files=True,
            skip_memory=True,
        )
        agent.client = MagicMock()
        agent._cached_system_prompt = "You are helpful."
        agent._use_prompt_caching = False
        agent.tool_delay = 0
        agent.compression_enabled = True
        agent.save_trajectories = False
        agent.client.chat.completions.create.side_effect = [_OutputBudget413(), response]

        with (
            patch.object(agent, "_compress_context") as compress,
            patch.object(agent, "_persist_session"),
            patch.object(agent, "_save_trajectory"),
            patch.object(agent, "_cleanup_task_resources"),
        ):
            result = agent.run_conversation("hello", conversation_history=[])

    assert result["completed"] is True
    assert result["final_response"] == "OK after lower cap"
    assert compress.call_count == 0
    calls = agent.client.chat.completions.create.call_args_list
    assert len(calls) == 2
    assert "max_tokens" not in calls[0].kwargs
    assert "max_completion_tokens" not in calls[0].kwargs
    # Keep a small reserve below the server-reported safe cap.
    assert calls[1].kwargs["max_tokens"] == 10063 - 64
