"""Robust response extraction and conservative JSON parsing for LLM A.R..

Local OpenAI-compatible servers do not all place model output in the same
field.  Some reasoning models return the final JSON in ``reasoning_content``
while leaving ``content`` empty.  This module collects every known textual
surface without exposing chain-of-thought to A; the text is used only by the
controller's strict JSON validator.
"""
from __future__ import annotations

import ast
import json
import re
from typing import Any, Iterable, List, Tuple

_TEXT_KEYS = (
    "content",
    "text",
    "output_text",
    "reasoning_content",
    "reasoning",
    "analysis",
    "summary_text",
)


def _get(obj: Any, key: str, default: Any = None) -> Any:
    if isinstance(obj, dict):
        return obj.get(key, default)
    return getattr(obj, key, default)


def _flatten_text(value: Any) -> str:
    if value is None:
        return ""
    if isinstance(value, str):
        return value.strip()
    if isinstance(value, (bytes, bytearray)):
        return bytes(value).decode("utf-8", errors="replace").strip()
    if isinstance(value, (list, tuple)):
        parts: List[str] = []
        for item in value:
            if isinstance(item, str):
                if item.strip():
                    parts.append(item.strip())
                continue
            for key in _TEXT_KEYS:
                text = _flatten_text(_get(item, key))
                if text:
                    parts.append(text)
                    break
        return "\n".join(parts).strip()
    if isinstance(value, dict):
        parts = []
        for key in _TEXT_KEYS:
            text = _flatten_text(value.get(key))
            if text:
                parts.append(text)
        return "\n".join(parts).strip()
    return str(value).strip()


def extract_response_text_candidates(response: Any) -> List[Tuple[str, str]]:
    """Return unique non-empty ``(source, text)`` candidates in priority order."""
    candidates: List[Tuple[str, str]] = []

    def add(source: str, value: Any) -> None:
        text = _flatten_text(value)
        if not text:
            return
        if any(existing == text for _, existing in candidates):
            return
        candidates.append((source, text))

    choices = _get(response, "choices", []) or []
    if choices:
        choice = choices[0]
        message = _get(choice, "message")
        if message is not None:
            # Prefer final answer fields, then provider-specific reasoning fields.
            for key in ("content", "output_text", "text"):
                add(f"message.{key}", _get(message, key))
            model_extra = _get(message, "model_extra")
            if isinstance(model_extra, dict):
                for key in _TEXT_KEYS:
                    add(f"message.model_extra.{key}", model_extra.get(key))
            for key in ("reasoning_content", "reasoning", "analysis"):
                add(f"message.{key}", _get(message, key))
        add("choice.text", _get(choice, "text"))

    for key in ("output_text", "content", "text"):
        add(f"response.{key}", _get(response, key))
    model_extra = _get(response, "model_extra")
    if isinstance(model_extra, dict):
        for key in _TEXT_KEYS:
            add(f"response.model_extra.{key}", model_extra.get(key))

    # Last-resort SDK serialization.  Only inspect known textual fields.
    dump = None
    for method_name in ("model_dump", "dict", "to_dict"):
        method = _get(response, method_name)
        if callable(method):
            try:
                dump = method()
                break
            except Exception:
                continue
    if isinstance(dump, dict):
        dumped_choices = dump.get("choices") or []
        if dumped_choices and isinstance(dumped_choices[0], dict):
            msg = dumped_choices[0].get("message") or {}
            if isinstance(msg, dict):
                for key in _TEXT_KEYS:
                    add(f"dump.message.{key}", msg.get(key))
        for key in _TEXT_KEYS:
            add(f"dump.{key}", dump.get(key))

    return candidates


def _balanced_object_candidates(text: str) -> Iterable[str]:
    """Yield balanced ``{...}`` substrings while respecting JSON strings."""
    starts: List[int] = []
    in_string = False
    escaped = False
    for index, char in enumerate(text):
        if in_string:
            if escaped:
                escaped = False
            elif char == "\\":
                escaped = True
            elif char == '"':
                in_string = False
            continue
        if char == '"':
            in_string = True
        elif char == "{":
            starts.append(index)
        elif char == "}" and starts:
            start = starts.pop()
            if not starts:
                yield text[start:index + 1]


def _normalized_candidates(text: str) -> Iterable[str]:
    cleaned = (text or "").lstrip("\ufeff").strip()
    if not cleaned:
        return
    yield cleaned

    # Models sometimes include private thinking tags around the JSON.
    without_think = re.sub(r"<think>[\s\S]*?</think>", "", cleaned, flags=re.IGNORECASE).strip()
    if without_think and without_think != cleaned:
        yield without_think

    for match in re.findall(r"```(?:json)?\s*([\s\S]*?)```", cleaned, flags=re.IGNORECASE):
        if match.strip():
            yield match.strip()

    yield from _balanced_object_candidates(cleaned)
    if without_think != cleaned:
        yield from _balanced_object_candidates(without_think)


def parse_json_object(text: str) -> dict:
    """Parse one object conservatively; never invent missing fields/content."""
    last_error: Exception | None = None
    seen = set()
    for candidate in _normalized_candidates(text):
        candidate = candidate.strip()
        if not candidate or candidate in seen:
            continue
        seen.add(candidate)
        attempts = [candidate]
        # Safe syntax-only repair for a common model error.
        no_trailing_commas = re.sub(r",\s*([}\]])", r"\1", candidate)
        if no_trailing_commas != candidate:
            attempts.append(no_trailing_commas)
        for attempt in attempts:
            try:
                value = json.loads(attempt)
                if isinstance(value, dict):
                    return value
                last_error = ValueError("JSON value is not an object")
            except Exception as exc:
                last_error = exc
            # Accept Python-literal dictionaries (single quotes) without eval.
            try:
                value = ast.literal_eval(attempt)
                if isinstance(value, dict):
                    return value
            except Exception as exc:
                last_error = exc
    if not (text or "").strip():
        raise ValueError("B returned empty textual content across all known response fields")
    raise ValueError(f"B did not return a JSON object: {last_error}")
