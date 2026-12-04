#!/usr/bin/env python3
# ua-tool-license: PolyForm-Noncommercial-1.2.0
# Copyright (c) 2026 Jimmy Yang。本工具由 Jimmy Yang 編寫，納入 Universe Agent。授權：PolyForm Noncommercial 1.2.0。
"""Static boundary check for the strict LLM A.R. core.

The legacy ``agent`` package still contains known interface coupling. This
checker reports that backlog but only fails strict-core violations so the
boundary can be introduced without pretending the historical tree is clean.
"""
from __future__ import annotations

import ast
from pathlib import Path

INTERFACE_ROOTS = {"hermes_cli", "gateway", "tui_gateway", "web", "apps"}
STRICT_CORE_ROOTS = ("llm_ar", "hermes_state_core")
LEGACY_CORE_ROOT = "agent"


def imports(path: Path):
    try:
        tree = ast.parse(path.read_text(encoding="utf-8"), filename=str(path))
    except (OSError, SyntaxError, UnicodeDecodeError):
        return
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            names = [alias.name for alias in node.names]
        elif isinstance(node, ast.ImportFrom):
            names = [node.module or ""]
        else:
            continue
        for name in names:
            root = name.split(".", 1)[0]
            if root in INTERFACE_ROOTS:
                yield node.lineno, name


def scan(repo: Path) -> tuple[list[tuple[str, int, str]], list[tuple[str, int, str]]]:
    strict: list[tuple[str, int, str]] = []
    legacy: list[tuple[str, int, str]] = []
    for root_name in STRICT_CORE_ROOTS:
        for path in (repo / root_name).rglob("*.py"):
            strict.extend((str(path.relative_to(repo)), line, name) for line, name in imports(path))
    for path in (repo / LEGACY_CORE_ROOT).rglob("*.py"):
        legacy.extend((str(path.relative_to(repo)), line, name) for line, name in imports(path))
    return strict, legacy


def main() -> int:
    repo = Path(__file__).resolve().parents[1]
    strict, legacy = scan(repo)
    if strict:
        print("FAIL: strict core imports interface implementations")
        for path, line, name in strict:
            print(f"  {path}:{line}: {name}")
    else:
        print("PASS: llm_ar/hermes_state_core have no interface imports")
    print(f"INFO: legacy agent→interface coupling backlog: {len(legacy)} import(s)")
    return 1 if strict else 0


if __name__ == "__main__":
    raise SystemExit(main())
