#!/usr/bin/env python3
# ua-tool-license: PolyForm-Noncommercial-1.2.0
# Copyright (c) 2026 Jimmy Yang。本工具由 Jimmy Yang 編寫，納入 Universe Agent。授權：PolyForm Noncommercial 1.2.0。
"""Generate deterministic offline review inventories and SHA256SUMS."""
from __future__ import annotations

import hashlib
import os
import sys
from collections import defaultdict
from dataclasses import dataclass
from pathlib import Path
from typing import Iterable

EXCLUDED_DIRS = {
    ".git", ".hg", ".svn", ".pytest_cache", ".mypy_cache", ".ruff_cache",
    "__pycache__", "build", "dist", "venv", ".venv", "node_modules",
    "hermes_agent.egg-info",
}
EXCLUDED_FILES = {".DS_Store", "SHA256SUMS.txt"}
EXCLUDED_SUFFIXES = {".pyc", ".pyo", ".swp", ".tmp"}
LANGUAGE_BY_SUFFIX = {
    ".py": "Python", ".pyi": "Python", ".sh": "Shell", ".bash": "Shell",
    ".zsh": "Shell", ".command": "Shell", ".js": "JavaScript",
    ".mjs": "JavaScript", ".cjs": "JavaScript", ".jsx": "JavaScript",
    ".ts": "TypeScript", ".tsx": "TypeScript", ".swift": "Swift",
    ".go": "Go", ".rs": "Rust", ".java": "Java", ".c": "C", ".h": "C/C++ Header",
    ".cc": "C++", ".cpp": "C++", ".css": "CSS", ".scss": "CSS",
    ".html": "HTML", ".htm": "HTML", ".sql": "SQL", ".yaml": "YAML",
    ".yml": "YAML", ".toml": "TOML", ".json": "JSON", ".md": "Markdown",
    ".txt": "Text", ".nix": "Nix", ".ps1": "PowerShell", ".plist": "XML/Plist",
    ".xml": "XML/Plist",
}
LINE_COMMENTS = {
    "Python": ("#",), "Shell": ("#",), "JavaScript": ("//",),
    "TypeScript": ("//",), "Swift": ("//",), "Go": ("//",), "Rust": ("//",),
    "Java": ("//",), "C": ("//",), "C/C++ Header": ("//",), "C++": ("//",),
    "SQL": ("--",), "YAML": ("#",), "TOML": ("#",), "Nix": ("#",),
    "PowerShell": ("#",),
}


@dataclass
class Counts:
    files: int = 0
    blank: int = 0
    comment: int = 0
    code: int = 0
    bytes: int = 0


def excluded(path: Path, root: Path) -> bool:
    rel = path.relative_to(root)
    return (
        any(part in EXCLUDED_DIRS for part in rel.parts)
        or path.name in EXCLUDED_FILES
        or path.suffix.lower() in EXCLUDED_SUFFIXES
    )


def iter_files(root: Path) -> Iterable[Path]:
    for current, dirs, names in os.walk(root):
        dirs[:] = sorted(d for d in dirs if d not in EXCLUDED_DIRS)
        base = Path(current)
        for name in sorted(names):
            path = base / name
            if path.is_file() and not path.is_symlink() and not excluded(path, root):
                yield path


def human_bytes(value: int) -> str:
    n = float(value)
    for unit in ("B", "KiB", "MiB", "GiB"):
        if n < 1024 or unit == "GiB":
            return f"{int(n)} B" if unit == "B" else f"{n:.1f} {unit}"
        n /= 1024
    return str(value)


def write_tree(root: Path, files: list[Path]) -> None:
    paths: set[tuple[str, ...]] = set()
    file_keys: set[tuple[str, ...]] = set()
    for path in files:
        parts = path.relative_to(root).parts
        file_keys.add(parts)
        for depth in range(1, min(3, len(parts)) + 1):
            paths.add(parts[:depth])
    lines = [f"{root.name}/", "# Depth-3 deterministic inventory; caches/build products excluded."]
    for parts in sorted(paths, key=lambda x: tuple(v.lower() for v in x)):
        is_file = parts in file_keys
        lines.append(f"{'  ' * len(parts)}{parts[-1]}{'' if is_file else '/'}")
    (root / "TREE_L3.txt").write_text("\n".join(lines) + "\n", encoding="utf-8")


def line_counts(path: Path, lang: str) -> tuple[int, int, int]:
    try:
        lines = path.read_text(encoding="utf-8").splitlines()
    except (UnicodeDecodeError, OSError):
        return 0, 0, 0
    blank = comment = code = 0
    block = None
    for raw in lines:
        s = raw.strip()
        if not s:
            blank += 1
            continue
        if block:
            comment += 1
            if block in s:
                block = None
            continue
        if lang in {"C", "C/C++ Header", "C++", "Java", "JavaScript", "TypeScript", "Swift", "Go", "Rust", "CSS"} and s.startswith("/*"):
            comment += 1
            if "*/" not in s[2:]:
                block = "*/"
            continue
        if lang in {"HTML", "XML/Plist", "Markdown"} and s.startswith("<!--"):
            comment += 1
            if "-->" not in s[4:]:
                block = "-->"
            continue
        if LINE_COMMENTS.get(lang) and s.startswith(LINE_COMMENTS[lang]):
            comment += 1
        else:
            code += 1
    return blank, comment, code


def write_cloc(root: Path, files: list[Path]) -> None:
    rows: dict[str, Counts] = defaultdict(Counts)
    for path in files:
        lang = LANGUAGE_BY_SUFFIX.get(path.suffix.lower())
        if not lang and path.name in {"Dockerfile", "Makefile"}:
            lang = path.name
        if not lang:
            continue
        blank, comment, code = line_counts(path, lang)
        row = rows[lang]
        row.files += 1; row.blank += blank; row.comment += comment; row.code += code; row.bytes += path.stat().st_size
    out = [
        "CLOC-compatible internal source counter",
        "=======================================",
        "Deterministic approximation; no external cloc dependency. Caches/build products excluded.",
        "",
        f"{'Language':<22} {'files':>8} {'blank':>10} {'comment':>10} {'code':>12} {'bytes':>14}",
        "-" * 80,
    ]
    total = Counts()
    for lang, row in sorted(rows.items(), key=lambda x: (-x[1].code, x[0])):
        out.append(f"{lang:<22} {row.files:>8} {row.blank:>10} {row.comment:>10} {row.code:>12} {row.bytes:>14}")
        total.files += row.files; total.blank += row.blank; total.comment += row.comment; total.code += row.code; total.bytes += row.bytes
    out.extend(["-" * 80, f"{'SUM':<22} {total.files:>8} {total.blank:>10} {total.comment:>10} {total.code:>12} {total.bytes:>14}", f"Classified size: {human_bytes(total.bytes)}"])
    (root / "CLOC.txt").write_text("\n".join(out) + "\n", encoding="utf-8")


def write_module_summary(root: Path, files: list[Path]) -> None:
    top: dict[str, Counts] = defaultdict(Counts)
    largest: list[tuple[int, str]] = []
    for path in files:
        rel = path.relative_to(root)
        key = rel.parts[0] if len(rel.parts) > 1 else "[root files]"
        row = top[key]; row.files += 1; row.bytes += path.stat().st_size
        if path.suffix.lower() in LANGUAGE_BY_SUFFIX:
            largest.append((path.stat().st_size, rel.as_posix()))
    out = [
        "Universe Agent / LLM A.R. offline module summary",
        "================================================",
        "Release: LLM A.R. 0.3.4 — CLI Unified / Vision Closure / Packaging Convergence",
        "Public management entry: hermes ar ...",
        "Finder compatibility: LLM_AR.command -> hermes ar menu",
        "Packaging authority: pyproject.toml + uv.lock (setup.py absent)",
        "",
        "Review order: core agent -> state -> LLM A.R. control plane -> CLI -> interfaces -> extensions -> packaging",
        "",
        f"{'Module/path':<34} {'files':>8} {'size':>14}",
        "-" * 60,
    ]
    for name, row in sorted(top.items(), key=lambda x: (-x[1].bytes, x[0].lower())):
        out.append(f"{name:<34} {row.files:>8} {human_bytes(row.bytes):>14}")
    out.extend(["", "Largest classified source/text files", "------------------------------------"])
    for size, name in sorted(largest, reverse=True)[:30]:
        out.append(f"{human_bytes(size):>12}  {name}")
    out.extend([
        "", "Boundary/decomposition status", "-----------------------------",
        "- Strict checker covers llm_ar/ and hermes_state_core/.",
        "- Legacy agent/ interface imports remain a measured backlog.",
        "- cli.py remains a compatibility facade; formatting helpers moved to hermes_cli/chat/formatting.py.",
        "- hermes_state.py remains a compatibility facade; schema constants moved to hermes_state_core/schema.py.",
        "- Web/TUI repo split is deferred until API, WebSocket, image-build, and integration-test gates exist.",
    ])
    (root / "MODULE_SUMMARY.txt").write_text("\n".join(out) + "\n", encoding="utf-8")


def write_checksums(root: Path) -> None:
    lines = []
    for path in sorted(iter_files(root), key=lambda p: p.relative_to(root).as_posix()):
        digest = hashlib.sha256(path.read_bytes()).hexdigest()
        lines.append(f"{digest}  {path.relative_to(root).as_posix()}")
    (root / "SHA256SUMS.txt").write_text("\n".join(lines) + "\n", encoding="utf-8")


def main() -> int:
    root = Path(sys.argv[1] if len(sys.argv) > 1 else Path(__file__).resolve().parents[1]).resolve()
    if not (root / "pyproject.toml").is_file():
        print(f"FAIL: not a Hermes repository: {root}", file=sys.stderr)
        return 2
    files = sorted(iter_files(root), key=lambda p: p.relative_to(root).as_posix())
    write_tree(root, files)
    write_cloc(root, files)
    write_module_summary(root, files)
    write_checksums(root)
    print("PASS: generated TREE_L3.txt, CLOC.txt, MODULE_SUMMARY.txt, SHA256SUMS.txt")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
