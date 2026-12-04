"""Hermes adapter for the LLM-AR commit barrier, including deferred tools.

``handle_rejected_commit`` turns a rejected model attempt into feedback the
model can act on, instead of letting the exception reach the outer loop and
replay the identical API call (11/27: 320 rejections, 154 of them
``skill_manage`` missing ``name``, each burning a full API call).
"""
import json
import logging
import re

from llm_ar.runtime_guard import AttemptCommitError, stage_and_commit
from llm_ar.validation import field, parse_arguments

logger = logging.getLogger(__name__)

# How many times the *same* call may be rejected before the turn ends normally
# instead of asking the model to fix it one more time.
MAX_REJECTIONS_PER_CALL = 2

_MISSING_RE = re.compile(r"missing=\[([^\]]*)\]")
_TOOL_RE = re.compile(r"\(tool=([^,)]+)")


def _required_property_names(schema) -> list:
    """Top-level required keys of a tool parameter schema (defensive)."""
    if not isinstance(schema, dict):
        return []
    required = schema.get("required")
    if not isinstance(required, list):
        return []
    return [str(k) for k in required if isinstance(k, (str, int))]


def _tool_schema(agent, name: str):
    """Schema for a tool the model actually addressed in this response.

    Direct tools come from ``agent.tools``. A dispatcher-style call
    (``tool_call``) resolves its inner ``name`` argument against the
    session-scoped registry, mirroring the deferred-schema lookup in
    ``commit_model_response``.
    """
    for tool in getattr(agent, "tools", None) or []:
        if not isinstance(tool, dict):
            continue
        fn = tool.get("function", tool)
        if isinstance(fn, dict) and fn.get("name") == name:
            return fn.get("parameters") or {}
    if name == "tool_call":
        return None
    try:
        from tools.registry import registry
        entry = registry.get_entry(name)
        if entry and isinstance(entry.schema, dict):
            fn = entry.schema.get("function", entry.schema)
            if isinstance(fn, dict):
                return fn.get("parameters") or {}
    except Exception:
        pass
    return None


def _rejected_tool_names(message) -> list:
    names = []
    for tc in field(message, "tool_calls") or []:
        fn = field(tc, "function")
        name = field(fn, "name")
        if not name:
            continue
        if name == "tool_call":
            try:
                args = parse_arguments(field(fn, "arguments"))
                inner = str(args.get("name") or "").strip()
                if inner:
                    names.append(inner)
                    continue
            except Exception:
                pass
        names.append(str(name))
    return names


def _call_arguments_for_tool(message, tool: str) -> dict:
    """Parsed arguments of the first call addressed to ``tool`` (dispatcher-aware)."""
    for tc in field(message, "tool_calls") or []:
        fn = field(tc, "function")
        name = str(field(fn, "name") or "")
        raw = field(fn, "arguments")
        if name == "tool_call":
            try:
                outer = parse_arguments(raw)
            except Exception:
                continue
            if str(outer.get("name") or "").strip() != tool:
                continue
            inner = outer.get("arguments") or {}
            try:
                return parse_arguments(inner) if isinstance(inner, str) else (inner if isinstance(inner, dict) else {})
            except Exception:
                return {}
        if name == tool:
            try:
                return parse_arguments(raw)
            except Exception:
                return {}
    return {}


def _missing_fields_hint(agent, message, report) -> str:
    """Build the 'which fields are missing / what is required' part."""
    lines = []
    errors = list(report.get("schema_errors") or []) + list(report.get("policy_errors") or [])
    for error in errors:
        tool_match = _TOOL_RE.search(error)
        tool = tool_match.group(1).strip() if tool_match else ""
        missing_match = _MISSING_RE.search(error)
        missing = ([m.strip().strip("'\"") for m in missing_match.group(1).split(",") if m.strip()]
                   if missing_match else [])
        schema = _tool_schema(agent, tool) if tool else None
        required = _required_property_names(schema)
        if tool and isinstance(schema, dict):
            props = schema.get("properties") or {}
            required = [k for k in required if k not in props or "default" not in (props.get(k) or {})]
            if not missing:
                # The barrier enriches direct calls with missing=[...]; deferred
                # (dispatcher) calls only carry tool=. Recompute from the actual
                # arguments so the model always learns which fields to add.
                args = _call_arguments_for_tool(message, tool)
                if args:
                    missing = [k for k in required if k not in args]
        if not tool and not missing:
            continue
        parts = []
        if tool:
            parts.append(f"tool: {tool}")
        if missing:
            parts.append("missing required field(s): " + ", ".join(missing))
        if required:
            parts.append("required fields for this tool: " + ", ".join(required))
        if parts:
            lines.append("; ".join(parts))
    if not lines:
        # Rejection without a per-tool marker (e.g. INVALID_ASSISTANT_CONTENT,
        # INCOMPLETE_TOOL_ATTEMPT). Tell the model what was wrong verbatim.
        for error in errors:
            lines.append(f"rejected attempt: {error}")
        names = _rejected_tool_names(message)
        for name in names:
            required = _required_property_names(_tool_schema(agent, name))
            if required:
                lines.append(f"required fields for tool {name}: " + ", ".join(required))
    return "\n".join(lines)


def _rejection_signature(message, finish_reason) -> str:
    """Content-only fingerprint of a model attempt.

    API call ids are regenerated on every response, so the barrier's
    ``response_hash`` cannot tell "the model repeated the same bad call" from
    "a new bad call with a different id". This fingerprint keeps content,
    finish reason, and each call's (name, parsed arguments) — and drops ids.
    """
    from llm_ar.validation import canonical, digest
    calls = []
    for tc in field(message, "tool_calls") or []:
        fn = field(tc, "function")
        raw = field(fn, "arguments")
        try:
            args = canonical(parse_arguments(raw))
        except Exception:
            args = str(raw)
        calls.append([str(field(fn, "name") or ""), args])
    return digest({
        "content": field(message, "content"),
        "finish_reason": str(finish_reason or ""),
        "calls": calls,
    })


def handle_rejected_commit(agent, message, finish_reason, exc, rejection_counts, report=None):
    """Translate an ``AttemptCommitError`` from the commit barrier into feedback.

    Returns ``(feedback_messages, count, exhausted, reason)``.
    ``feedback_messages`` is one ``role="tool"`` error per tool call (or a
    synthetic user nudge when the rejected attempt had no tool calls), telling
    the model exactly which fields it left out and what the tool requires, so
    the next round can fix it. The caller appends the assistant turn itself
    (the tool-call branch already built it) before these messages.

    ``count`` is how many times this identical call has been rejected this
    turn, tracked in the caller-owned ``rejection_counts`` dict keyed by a
    content-only fingerprint — API call ids change on every response, so
    neither the attempt id nor ``response_hash`` can identify a repeated bad
    call. ``exhausted`` is True once the same call has been rejected more than
    ``MAX_REJECTIONS_PER_CALL`` times; the caller then ends the turn normally.

    Validation itself is unchanged — the barrier still refuses the same
    attempts; only what happens after a refusal differs.
    """
    if rejection_counts is None:
        rejection_counts = {}
    if report is None:
        report = getattr(agent, "_llm_ar_last_validation_report", None)
    if not isinstance(report, dict):
        report = {}
    try:
        signature = _rejection_signature(message, finish_reason)
    except Exception:
        signature = f"{type(exc).__name__}:{str(exc)[:120]}"
    count = rejection_counts.get(signature, 0) + 1
    rejection_counts[signature] = count

    reason = str(exc)
    hint = _missing_fields_hint(agent, message, report)
    tool_names = _rejected_tool_names(message)
    tool_calls = field(message, "tool_calls") or []

    feedback = (
        "Error: this tool call was rejected by the A.R. commit barrier "
        "(INVALID_TOOL_SCHEMA) and was NOT executed. "
    )
    if hint:
        feedback += hint + ". "
    feedback += "Please re-issue the tool call with every required field filled in."

    out = []
    if tool_calls:
        for i, tc in enumerate(tool_calls):
            fn = field(tc, "function")
            name = str(field(fn, "name") or "")
            display = name
            if name == "tool_call":
                try:
                    inner = str((parse_arguments(field(fn, "arguments")) or {}).get("name") or "").strip()
                    if inner:
                        display = inner
                except Exception:
                    pass
            out.append({
                "role": "tool",
                "name": display or "unknown",
                "tool_call_id": str(field(tc, "id") or f"ar-rejected-{i}"),
                "content": feedback,
            })
    else:
        # A rejected final response has no tool_call_id to answer. Keep role
        # alternation valid with a synthetic user nudge (never persisted).
        out.append({
            "role": "user",
            "content": (
                "[System: your previous answer was rejected by the A.R. commit "
                "barrier and was not accepted. " + (hint or reason)[:300] + "]"
            ),
            "_ar_rejection_synthetic": True,
        })

    exhausted = count > MAX_REJECTIONS_PER_CALL
    logger.warning(
        "LLM A.R. attempt rejected (session=%s count=%d tools=%s): %s",
        getattr(agent, "session_id", "") or "none", count, tool_names or ["none"], reason[:300],
    )
    if exhausted:
        logger.warning(
            "LLM A.R. attempt rejected %d times (> %d) — ending turn normally: %s",
            count, MAX_REJECTIONS_PER_CALL, reason[:300],
        )
    return out, count, exhausted, (hint or reason)


def commit_model_response(agent, message, finish_reason):
    deferred = {}
    for tc in field(message, 'tool_calls') or []:
        fn = field(tc, 'function')
        if field(fn, 'name') != 'tool_call':
            continue
        from agent.tool_executor import _tool_search_scoped_names
        from tools.registry import registry
        try:
            args = parse_arguments(field(fn, 'arguments'))
            name = str(args.get('name') or '').strip()
            if name in _tool_search_scoped_names(agent):
                schema = registry.get_schema(name)
                if schema:
                    deferred[name] = schema.get('parameters', {})
        except (ValueError, TypeError):
            pass  # The core records a validation rejection, never a guessed grant.
    return stage_and_commit(agent,message,finish_reason,deferred_schemas=deferred)
