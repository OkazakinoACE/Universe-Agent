"""Assemble an OpenAI-style request into (input-box text, attachment paths).

- system message + format rules -> input box text (the web "system prompt")
- remaining messages (user/assistant/tool) -> serialized .txt attachments, in order
- if system exceeds input_max_chars, the overflow goes to the head of the
  first attachment
"""
import os
import tempfile


def format_rules_text(response_format, markers=("<<<JSON", "JSON>>>")):
    """Instruction block appended to the system text when JSON output is required."""
    if not response_format:
        return ""
    ftype = response_format.get("type")
    if ftype not in ("json_schema", "json_object"):
        return ""
    lines = [
        "",
        "[輸出格式規則]",
        f"只輸出夾在 {markers[0]} 與 {markers[1]} 之間的 JSON，前後不要其他文字。",
    ]
    if ftype == "json_schema":
        schema = (response_format.get("json_schema") or {}).get("schema")
        if schema:
            import json as _json
            lines.append("JSON 必須符合此 schema：")
            lines.append(_json.dumps(schema, ensure_ascii=False))
    return "\n".join(lines)


def _serialize_message(msg):
    role = msg.get("role", "user")
    content = msg.get("content", "")
    if isinstance(content, list):
        content = "\n".join(
            p.get("text", "") for p in content if isinstance(p, dict) and p.get("type") == "text"
        )
    parts = [f"[{role}]"]
    if msg.get("tool_calls"):
        import json as _json
        parts.append("[assistant tool_calls] " + _json.dumps(msg["tool_calls"], ensure_ascii=False))
    if msg.get("role") == "tool" and msg.get("tool_call_id"):
        parts.append(f"[tool result for {msg['tool_call_id']}]")
    parts.append(str(content))
    return "\n".join(parts) + "\n"


def assemble(messages, response_format=None, input_max_chars=6000, markers=("<<<JSON", "JSON>>>"),
             tmpdir=None):
    """Return (input_text, [attachment paths]). Caller owns tmpdir cleanup."""
    system_parts = []
    rest = []
    for m in messages:
        if m.get("role") == "system":
            c = m.get("content", "")
            if isinstance(c, list):
                c = "\n".join(p.get("text", "") for p in c if isinstance(p, dict) and p.get("type") == "text")
            system_parts.append(str(c))
        else:
            rest.append(m)

    system_text = "\n\n".join(p for p in system_parts if p)
    rules = format_rules_text(response_format, markers)

    # budget: input box holds system + rules; overflow -> head of first attachment
    overflow = ""
    budget = input_max_chars - len(rules)
    if budget < 0:
        budget = 0
    if len(system_text) > budget:
        overflow = system_text[budget:]
        system_text = system_text[:budget]

    input_text = (system_text + rules).strip()

    d = tmpdir or tempfile.mkdtemp(prefix="bridge-attach-")
    paths = []
    if overflow:
        p = os.path.join(d, "00_system_overflow.txt")
        with open(p, "w", encoding="utf-8") as f:
            f.write(overflow)
        paths.append(p)
    for i, m in enumerate(rest, 1):
        p = os.path.join(d, f"{i:02d}_{m.get('role', 'user')}.txt")
        with open(p, "w", encoding="utf-8") as f:
            f.write(_serialize_message(m))
        paths.append(p)
    return input_text, paths
