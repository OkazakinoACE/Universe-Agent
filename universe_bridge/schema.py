"""Minimal JSON Schema validator (subset per SPEC): type, required,
properties, enum, items, additionalProperties.

Works on Python dicts/lists loaded from json.loads. Returns a list of
human-readable error strings (empty list == valid). Nested objects/arrays
are checked recursively; error paths use JSON-pointer-ish notation.
"""

TYPES = {
    "object": dict,
    "array": list,
    "string": str,
    "number": (int, float),
    "integer": int,
    "boolean": bool,
    "null": type(None),
}


def _type_ok(value, tname):
    if tname == "number":
        return isinstance(value, (int, float)) and not isinstance(value, bool)
    if tname == "integer":
        return isinstance(value, int) and not isinstance(value, bool)
    if tname == "boolean":
        return isinstance(value, bool)
    return isinstance(value, TYPES[tname])


def validate(instance, schema, path="$"):
    """Validate `instance` against `schema`; return list of error strings."""
    errors = []
    if not isinstance(schema, dict):
        return errors

    t = schema.get("type")
    if t is not None:
        names = t if isinstance(t, list) else [t]
        if not any(_type_ok(instance, n) for n in names):
            errors.append(f"{path}: expected type {'|'.join(names)}, got {type(instance).__name__}")
            return errors  # shape wrong, deeper checks meaningless

    if "enum" in schema:
        if instance not in schema["enum"]:
            errors.append(f"{path}: value {instance!r} not in enum {schema['enum']!r}")

    if isinstance(instance, dict):
        props = schema.get("properties") or {}
        for req in schema.get("required") or []:
            if req not in instance:
                errors.append(f"{path}: missing required property '{req}'")
        for key, sub in props.items():
            if key in instance:
                errors.extend(validate(instance[key], sub, f"{path}.{key}"))
        addl = schema.get("additionalProperties")
        if addl is not None:
            extra = [k for k in instance if k not in props]
            if addl is False:
                if extra:
                    errors.append(f"{path}: additional properties not allowed: {sorted(extra)}")
            elif isinstance(addl, dict):
                for key in extra:
                    errors.extend(validate(instance[key], addl, f"{path}.{key}"))

    if isinstance(instance, list):
        items = schema.get("items")
        if items is not None:
            if isinstance(items, list):  # tuple form
                for i, (item, sub) in enumerate(zip(instance, items)):
                    errors.extend(validate(item, sub, f"{path}[{i}]"))
            else:
                for i, item in enumerate(instance):
                    errors.extend(validate(item, items, f"{path}[{i}]"))

    return errors


def is_valid(instance, schema):
    return not validate(instance, schema)
