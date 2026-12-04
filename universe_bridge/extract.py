"""Extract the JSON payload from a model reply.

Order of attempts (SPEC: we instruct the model to wrap JSON in <<<JSON ... JSON>>>):
1. text between the markers (tolerates noise before/after, and markers sitting
   inside a ``` code fence);
2. a ```json (or bare ```) fenced block that parses;
3. the whole reply parsed as JSON directly.

Returns (obj, error). On failure obj is None and error explains why.
"""
import json
import re


def extract_json(text, markers=("<<<JSON", "JSON>>>")):
    if text is None or not str(text).strip():
        return None, "empty reply"
    open_m, close_m = markers
    s = str(text)

    # 1) markers (allow optional fence chars directly around them)
    start = s.find(open_m)
    if start != -1:
        body = s[start + len(open_m):]
        end = body.find(close_m)
        if end != -1:
            candidate = body[:end].strip()
            candidate = re.sub(r"^```[a-zA-Z0-9_-]*\s*", "", candidate)
            candidate = re.sub(r"\s*```$", "", candidate).strip()
            try:
                return json.loads(candidate), None
            except json.JSONDecodeError as e:
                return None, f"JSON between markers is invalid: {e}"
        return None, "found opening marker but no closing marker"

    # 2) fenced code block (prefer ```json, then any fence)
    fences = re.findall(r"```(?:json)?\s*\n(.*?)```", s, flags=re.S | re.I)
    for block in fences:
        block = block.strip()
        try:
            return json.loads(block), None
        except json.JSONDecodeError:
            continue

    # 3) whole reply
    try:
        return json.loads(s.strip()), None
    except json.JSONDecodeError as e:
        return None, f"no markers/fences found and whole reply is not JSON: {e}"
