"""Mask secrets (sk-..., Bearer ..., token=..., password=...) -> ***.

Rules come from config (list of {name, pattern, replace}); extendable.
Built-in defaults below cover the SPEC's four families.
"""
import re

# Order matters: Bearer first (consumes the whole credential), then sk-, then k=v.
DEFAULT_RULES = [
    {"name": "bearer", "pattern": r"(?i)\bBearer\s+[A-Za-z0-9._~+/-]+={0,}", "replace": "Bearer ***"},
    {"name": "api_key", "pattern": r"\bsk-[A-Za-z0-9_-]{4,}", "replace": "sk-***"},
    {"name": "kv_token",
     "pattern": r"(?i)\b(token|password|passwd|pwd|secret|api[_-]?key|access[_-]?token|authorization)\b\s*[=:]\s*(?!Bearer\b)[^\s,;'\"&]+",
     "replace": "***"},
]


class Masker:
    def __init__(self, rules=None):
        self.rules = []
        for r in (rules or DEFAULT_RULES):
            self.rules.append((r.get("name", "rule"), re.compile(r["pattern"]), r.get("replace", "***")))

    def mask(self, text):
        if not text:
            return text
        out = text
        hits = 0
        for _name, rx, repl in self.rules:
            out, n = rx.subn(repl, out)
            hits += n
        return out, hits

    def mask_messages(self, messages):
        """Return a masked copy of OpenAI-style messages (content as str)."""
        out = []
        total = 0
        for m in messages:
            content = m.get("content", "")
            if isinstance(content, list):  # multimodal parts -> flatten text
                content = "\n".join(
                    p.get("text", "") for p in content if isinstance(p, dict) and p.get("type") == "text"
                )
            masked, n = self.mask(content if isinstance(content, str) else str(content))
            total += n
            mm = dict(m)
            mm["content"] = masked
            out.append(mm)
        return out, total
