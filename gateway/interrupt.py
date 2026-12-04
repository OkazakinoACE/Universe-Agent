"""Safe-stop checkpoint for supervisor-initiated interrupts (SPEC_CONFIRMED B).

The gateway ``interrupt`` command sets the agent's existing interrupt flag
(``agent.interrupt()``). This module adds the one missing checkpoint: the
moment between a model response that contains tool calls and the dispatch of
those tool calls. When the flag is set there, the turn ends cleanly:

* pending tool calls are NOT executed (their side effects never happen);
* side effects of tools that already ran earlier in the turn are kept
  (no rollback);
* the model process is not killed — only the turn loop returns;
* the transcript stays role-legal: assistant(tool_calls) is closed with a
  synthetic tool result per call, then one assistant turn explaining the stop.
"""
from __future__ import annotations

from typing import Any, Dict, List, Optional

INTERRUPT_NOTICE = (
    "本回合已被督導中止（interrupt）：模型要求的剩餘工具呼叫未執行，"
    "之前已完成的工具副作用不回滾，模型行程未終止。"
)

_SYNTHETIC_TOOL_RESULT = "（督導中止，此工具呼叫未執行）"


def safe_stop_at_checkpoint(
    agent: Any,
    messages: List[Dict[str, Any]],
    assistant_message: Any,
    api_call_count: int,
    conversation_history: Any = None,
) -> Optional[Dict[str, Any]]:
    """Return a turn-result dict when the interrupt flag is set, else None.

    Called after the assistant message (with tool_calls) has been appended to
    ``messages`` but before ``_execute_tool_calls`` dispatches anything.
    """
    if not getattr(agent, "_interrupt_requested", False):
        return None

    # Close the dangling tool-call sequence so the next user turn stays
    # role-legal on strict providers (mirrors close_interrupted_tool_sequence
    # but for the pre-dispatch position: no tool messages exist yet).
    tool_calls = getattr(assistant_message, "tool_calls", None) or []
    for tc in tool_calls:
        messages.append({
            "role": "tool",
            "tool_call_id": getattr(tc, "id", ""),
            "name": getattr(getattr(tc, "function", None), "name", ""),
            "content": _SYNTHETIC_TOOL_RESULT,
        })
    messages.append({"role": "assistant", "content": INTERRUPT_NOTICE})

    try:
        agent._persist_session(messages, conversation_history)
    except Exception:
        pass
    agent.clear_interrupt()

    return {
        "final_response": INTERRUPT_NOTICE,
        "messages": messages,
        "api_calls": api_call_count,
        "completed": False,
        "interrupted": True,
    }
