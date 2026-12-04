#!/usr/bin/env python3
# ua-tool-license: PolyForm-Noncommercial-1.2.0
# Copyright (c) 2026 Jimmy Yang。本工具由 Jimmy Yang 編寫，納入 Universe Agent。授權：PolyForm Noncommercial 1.2.0。
"""Verify declarative packaging and the editable project section of uv.lock offline."""
from __future__ import annotations

import sys
import tomllib
from pathlib import Path
from packaging.requirements import Requirement
from packaging.utils import canonicalize_name

EXPECTED_EXTRAS = {
    "dev", "providers", "search", "media", "messaging", "messaging-cn",
    "cloud-sandbox", "memory", "runtime", "all",
}


def _req_key(text: str) -> tuple[str, tuple[str, ...]]:
    req = Requirement(text)
    return canonicalize_name(req.name), tuple(sorted(req.extras))


def main() -> int:
    root = Path(sys.argv[1] if len(sys.argv) > 1 else Path(__file__).resolve().parents[1])
    py = tomllib.loads((root / "pyproject.toml").read_text(encoding="utf-8"))
    lock = tomllib.loads((root / "uv.lock").read_text(encoding="utf-8"))
    assert not (root / "setup.py").exists(), "setup.py must be absent"

    packages = [p for p in lock.get("package", []) if p.get("name") == py["project"]["name"]]
    assert len(packages) == 1, "uv.lock must contain one editable hermes-agent package"
    pkg = packages[0]

    expected = py["project"]["optional-dependencies"]
    assert set(expected) == EXPECTED_EXTRAS, set(expected)
    actual = pkg.get("optional-dependencies", {})
    assert set(actual) == set(expected), (set(actual), set(expected))
    for extra, reqs in expected.items():
        expected_keys = {_req_key(req) for req in reqs}
        actual_keys = {
            (canonicalize_name(row["name"]), tuple(sorted(row.get("extras", []))))
            for row in actual[extra]
        }
        assert actual_keys == expected_keys, f"uv.lock extra mismatch: {extra}"

    data_files = py["tool"]["setuptools"]["data-files"]
    declared = {item for values in data_files.values() for item in values}
    for top in ("skills", "optional-skills"):
        missing = [
            p.relative_to(root).as_posix()
            for p in (root / top).rglob("*")
            if p.is_file() and "__pycache__" not in p.parts and p.suffix != ".pyc"
            and p.relative_to(root).as_posix() not in declared
        ]
        assert not missing, f"unpackaged {top} files: {missing[:10]}"

    print("PASS: pyproject-only metadata, 10 extras, uv.lock project metadata, and skill data-files")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
