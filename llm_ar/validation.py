"""Deterministic tool-envelope validation and session-policy evidence.

This is the bounded Hermes tool-schema profile, not a general JSON Schema
implementation. Unsupported assertions fail closed. No schema can fetch URLs.
Destination approvals and plugin gates still run in the tool executor.
"""
from __future__ import annotations

import hashlib
import json
import math
import re
from typing import Any

VERSION = "ar.validation/1.0"
PROFILE = "hermes-tool-schema/1"
_ANNOTATIONS = {"title", "description", "default", "examples", "$schema", "$id",
                "$comment", "deprecated", "readOnly", "writeOnly", "$defs", "definitions"}
_ASSERTIONS = {"type", "enum", "const", "required", "properties", "additionalProperties",
               "items", "minItems", "maxItems", "uniqueItems", "minLength", "maxLength",
               "pattern", "minimum", "maximum", "exclusiveMinimum", "exclusiveMaximum",
               "multipleOf", "minProperties", "maxProperties", "anyOf", "oneOf", "allOf", "not", "$ref"}


class UnsupportedSchemaError(Exception):
    """The validator cannot prove this schema; never treat it as a mismatch."""


def canonical(value: Any) -> str:
    return json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(",", ":"), allow_nan=False)


def digest(value: Any) -> str:
    return hashlib.sha256(canonical(value).encode("utf-8")).hexdigest()


def _pairs(pairs):
    result = {}
    for key, value in pairs:
        if key in result:
            raise ValueError("duplicate JSON property")
        result[key] = value
    return result


def parse_arguments(raw: Any) -> dict:
    if not isinstance(raw, str):
        raise ValueError("tool arguments must be a JSON string")
    def reject_constant(value):
        raise ValueError("non-finite JSON number")
    value = json.loads(raw, object_pairs_hook=_pairs, parse_constant=reject_constant)
    if not isinstance(value, dict):
        raise ValueError("tool arguments must be an object")
    canonical(value)  # Also rejects floating-point overflow (1e999).
    return value


def check_schema(value: Any, schema: Any, *, root=None, depth=0) -> None:
    """Check the declared, local tool schema; raise on invalid/unsupported input."""
    if depth > 40:
        raise UnsupportedSchemaError("schema nesting limit")
    if schema is True:
        return
    if schema is False or not isinstance(schema, dict):
        raise ValueError("schema rejects value")
    root = schema if root is None else root
    unsupported = set(schema) - _ANNOTATIONS - _ASSERTIONS
    if unsupported:
        raise UnsupportedSchemaError("unsupported schema assertion: " + ",".join(sorted(unsupported)))
    def check(v, s):
        check_schema(v, s, root=root, depth=depth + 1)
    if "$ref" in schema:
        ref = schema["$ref"]
        if not isinstance(ref, str) or not ref.startswith("#/"):
            raise UnsupportedSchemaError("only local schema references are supported")
        node = root
        for part in ref[2:].split("/"):
            node = node[part.replace("~1", "/").replace("~0", "~")]
        check(value, node)
    types = schema.get("type", [])
    types = [types] if isinstance(types, str) else types
    matches = {
        "null": value is None, "boolean": type(value) is bool,
        "object": isinstance(value, dict), "array": isinstance(value, list),
        "string": isinstance(value, str),
        "integer": type(value) is int or (type(value) is float and math.isfinite(value) and value.is_integer()),
        "number": type(value) in (int, float) and (not isinstance(value, float) or math.isfinite(value)),
    }
    if any(t not in matches for t in types) or (types and not any(matches[t] for t in types)):
        raise ValueError("schema type mismatch")
    if "enum" in schema and not any(_equal(value, v) for v in schema["enum"]):
        raise ValueError("value is outside enum")
    if "const" in schema and not _equal(value, schema["const"]):
        raise ValueError("const mismatch")
    for combinator in ("anyOf", "oneOf", "allOf", "not"):
        if combinator not in schema:
            continue
        alternatives = [schema[combinator]] if combinator == "not" else schema[combinator]
        passed = 0
        for item in alternatives:
            try:
                check(value, item)
                passed += 1
            except ValueError:
                pass
        if ((combinator == "anyOf" and passed == 0) or
            (combinator == "oneOf" and passed != 1) or
            (combinator == "allOf" and passed != len(alternatives)) or
            (combinator == "not" and passed)):
            raise ValueError(combinator + " mismatch")
    if isinstance(value, dict):
        # Treat required keys that have a schema default as satisfied when omitted
        # (local models often drop fields that have defaults)
        props = schema.get("properties") or {}
        missing = [
            k for k in schema.get("required", [])
            if k not in value and "default" not in (props.get(k) or {})
        ]
        if missing:
            raise ValueError("required property missing")
        properties = schema.get("properties", {})
        for key, item in value.items():
            check(item, properties.get(key, schema.get("additionalProperties", True)))
        _bounds(len(value), schema, "minProperties", "maxProperties")
    if isinstance(value, list):
        if isinstance(schema.get("items"), list):
            raise UnsupportedSchemaError("tuple schemas are outside the tool-schema profile")
        for item in value:
            check(item, schema.get("items", True))
        _bounds(len(value), schema, "minItems", "maxItems")
        if schema.get("uniqueItems") and any(_equal(v, w) for i, v in enumerate(value) for w in value[:i]):
            raise ValueError("duplicate array item")
    if isinstance(value, str):
        _bounds(len(value), schema, "minLength", "maxLength")
        if "pattern" in schema and re.search(schema["pattern"], value) is None:
            raise ValueError("pattern mismatch")
    if type(value) in (int, float):
        _bounds(value, schema, "minimum", "maximum")
        if "exclusiveMinimum" in schema and value <= schema["exclusiveMinimum"]:
            raise ValueError("exclusiveMinimum mismatch")
        if "exclusiveMaximum" in schema and value >= schema["exclusiveMaximum"]:
            raise ValueError("exclusiveMaximum mismatch")
        if "multipleOf" in schema:
            from decimal import Decimal
            if Decimal(str(value)) % Decimal(str(schema["multipleOf"])):
                raise ValueError("multipleOf mismatch")


def _equal(a, b):
    if isinstance(a, bool) != isinstance(b, bool):
        return False
    if isinstance(a, dict) and isinstance(b, dict):
        return a.keys() == b.keys() and all(_equal(a[k], b[k]) for k in a)
    if isinstance(a, list) and isinstance(b, list):
        return len(a) == len(b) and all(_equal(x, y) for x, y in zip(a, b))
    return a == b


def _bounds(value, schema, lower, upper):
    if lower in schema and value < schema[lower]:
        raise ValueError(lower + " mismatch")
    if upper in schema and value > schema[upper]:
        raise ValueError(upper + " mismatch")


def field(obj, key, default=None):
    return obj.get(key, default) if isinstance(obj, dict) else getattr(obj, key, default)


def message_payload(message: Any, finish_reason: Any) -> dict:
    return {"content": field(message, "content"), "finish_reason": finish_reason,
            "tool_calls": [{"id": field(tc, "id"), "type": field(tc, "type", "function"),
                            "name": field(field(tc, "function"), "name"),
                            "arguments": field(field(tc, "function"), "arguments")}
                           for tc in (field(message, "tool_calls") or [])]}


def validate_attempt(agent, message, finish_reason, *, deferred_schemas=None) -> dict:
    payload = message_payload(message, finish_reason)
    schemas = {}
    for tool in getattr(agent, "tools", None) or []:
        if isinstance(tool, dict):
            fn = tool.get("function", tool)
            if isinstance(fn, dict) and isinstance(fn.get("name"), str):
                schemas[fn["name"]] = fn.get("parameters", {})
    allowed = set(getattr(agent, "valid_tool_names", None) or [])
    deferred_schemas = deferred_schemas or {}
    schema_errors, policy_errors, calls = [], [], []
    seen = set()
    if payload["content"] is not None and not isinstance(payload["content"], str):
        schema_errors.append("INVALID_ASSISTANT_CONTENT")
    if payload["tool_calls"] and finish_reason not in {"tool_calls", "stop", "end_turn", "function_call"}:
        schema_errors.append("INCOMPLETE_TOOL_ATTEMPT")
    if not payload["tool_calls"] and finish_reason in {"error", "content_filter"}:
        schema_errors.append("INVALID_FINISH_REASON")
    for tc in payload["tool_calls"]:
        name, call_id = tc["name"], tc["id"]
        requested_name = name
        args = None
        try:
            if not isinstance(call_id, str) or not call_id or call_id in seen:
                raise ValueError("missing or duplicate tool call ID")
            seen.add(call_id)
            if tc["type"] != "function" or not isinstance(name, str):
                raise ValueError("invalid function envelope")
            args = parse_arguments(tc["arguments"])
            if name not in schemas:
                raise ValueError("tool schema unavailable")
            schema = schemas[name]
            check_schema(args, schema)
            requested_name = name
            if name == "tool_call":
                name = args.get("name", "").strip()
                underlying = args.get("arguments") or {}
                args = parse_arguments(underlying) if isinstance(underlying, str) else underlying
                if name not in deferred_schemas or not isinstance(args, dict):
                    raise ValueError("deferred tool outside verified session scope")
                schema = deferred_schemas[name]
                check_schema(args, schema)
            calls.append({"tool_call_id": call_id, "tool_name": name, "input_hash": digest(args),
                          "requested_tool": requested_name, "schema_hash": digest(schema)})
        except Exception as exc:
            # Enrich error with tool name and missing keys for debugging
            # 1.2.1 第6項：dispatcher 型呼叫（tool_call 派遣）改用內層工具名與
            # 其 schema 計算缺欄位，否則 missing 恆為空、模型學不到要補什麼。
            # 僅動錯誤文字，驗證判定不放寬。
            enrich_name = name
            enrich_schema = schemas.get(name, {})
            if requested_name == "tool_call" and name:
                enrich_schema = deferred_schemas.get(name, enrich_schema)
            missing = []
            if isinstance(exc, ValueError) and "required property missing" in str(exc):
                try:
                    missing = [k for k in enrich_schema.get("required", []) if k not in (args if isinstance(args, dict) else {})]
                except Exception:
                    pass
            detail = f"{exc}"
            if missing:
                detail += f" (tool={enrich_name}, missing={missing})"
            elif enrich_name:
                detail += f" (tool={enrich_name})"
            schema_errors.append(f"INVALID_TOOL_SCHEMA:{call_id}:{detail}")
            continue
        if requested_name not in allowed:
            policy_errors.append(f"TOOL_NOT_ALLOWED:{call_id}")
        guard = getattr(agent, "_tool_guardrails", None)
        if guard is not None:
            try:
                decision = guard.before_call(name, args)
                if decision.allows_execution is not True:
                    policy_errors.append(f"GUARDRAIL_DENIED:{call_id}:{decision.code}")
            except Exception:
                policy_errors.append(f"GUARDRAIL_UNAVAILABLE:{call_id}")
    return {"schema_version": VERSION, "validator": PROFILE,
            "response_hash": digest(payload), "schema_valid": not schema_errors,
            "policy_valid": not policy_errors, "schema_errors": schema_errors,
            "policy_errors": policy_errors, "calls": calls,
            "policy_source": "session.valid_tool_names+tool_guardrails.before_call",
            "policy_scope": "session admission; destination approvals remain in executor",
            "operation_scope": str(getattr(agent, "_llm_ar_request_id", "") or
                                   getattr(agent, "_current_turn_id", "") or
                                   getattr(agent, "_llm_ar_attempt_id", "")),
            "allowed_tools_hash": digest(sorted(allowed)),
            "partial": not payload["tool_calls"] and finish_reason in {"length", "max_tokens"}}
