"""Bridge helpers between Hermes core and LLM A.R. synthetic context messages.

Hermes memory providers must see the real transcript, not synthetic event/state
controller messages. The hierarchical layer also strips task-checkpoint overlays from genuine
assistant tool-call messages and omits archived tool-result capsules: the raw
messages were already offered to memory hooks before in-place compaction.
"""
from __future__ import annotations

import copy
import re
from typing import Any, Dict, Iterable, List

_MARKERS = (
    "LLM_AR_EVENT_CAPSULE_V1",
    "LLM_AR_EVENT_ACK_V1",
    "LLM_AR_ACTIVE_STATE_V1",
    "LLM_AR_ACTIVE_STATE_ACK_V1",
)
_TOOL_CAPSULE_MARKER = "LLM_AR_TOOL_RESULT_CAPSULE_V1"
_TASK_CHECKPOINT_MARKER = "LLM_AR_TASK_CHECKPOINT_V1"
_TASK_CHECKPOINT_BLOCK_RE = re.compile(
    rf"\n?\[{re.escape(_TASK_CHECKPOINT_MARKER)}\][\s\S]*?</task-checkpoint-json>\n?",
    re.MULTILINE,
)


def _content_text(content: Any) -> str:
    if isinstance(content, str):
        return content
    if isinstance(content, list):
        parts = []
        for item in content:
            if isinstance(item, str):
                parts.append(item)
            elif isinstance(item, dict):
                value = item.get("text") or item.get("content")
                if value:
                    parts.append(str(value))
        return "\n".join(parts)
    return "" if content is None else str(content)


def is_ar_controller_message(message: Any) -> bool:
    if not isinstance(message, dict):
        return False
    if any(
        message.get(flag)
        for flag in (
            "_ar_event_capsule",
            "_ar_event_ack",
            "_ar_active_state",
            "_ar_active_state_ack",
        )
    ):
        return True
    text = _content_text(message.get("content"))
    return any(marker in text for marker in _MARKERS)


def _strip_task_checkpoint(message: Dict[str, Any]) -> Dict[str, Any] | None:
    text = _content_text(message.get("content"))
    if not message.get("_ar_task_checkpoint") and _TASK_CHECKPOINT_MARKER not in text:
        return copy.deepcopy(message)
    cleaned = _TASK_CHECKPOINT_BLOCK_RE.sub("", text).strip()
    clone = copy.deepcopy(message)
    clone.pop("_ar_task_checkpoint", None)
    clone.pop("_ar_checkpoint_ref", None)
    clone["content"] = cleaned
    # Keep assistant messages that still carry real tool calls even if their
    # textual content becomes empty. Otherwise memory extraction sees an
    # orphaned result without its call metadata.
    if not cleaned and not clone.get("tool_calls"):
        return None
    return clone


def memory_visible_messages(messages: Iterable[Dict[str, Any]]) -> List[Dict[str, Any]]:
    """Return the genuine transcript visible to Hermes memory providers."""
    visible: List[Dict[str, Any]] = []
    for message in messages:
        if not isinstance(message, dict):
            continue
        if is_ar_controller_message(message):
            continue
        text = _content_text(message.get("content"))
        if message.get("_ar_tool_result_capsule") or _TOOL_CAPSULE_MARKER in text:
            # Original raw tool output was processed by on_pre_compress before
            # the engine rewrote context, so do not re-ingest its synthetic B
            # summary on future turns.
            continue
        cleaned = _strip_task_checkpoint(message)
        if cleaned is not None:
            visible.append(cleaned)
    return visible
