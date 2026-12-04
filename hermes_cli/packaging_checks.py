"""Read-only packaging/source-tree checks used by ``hermes doctor``."""
from __future__ import annotations

import os
from pathlib import Path
from typing import Any

_PROTECTED_PREFIXES = (
    Path("/Library/Application Support/HermesAgent"),
    Path("/opt/hermes"),
)


def packaging_source_tree_status(project_root: Path) -> dict[str, Any]:
    """Return declarative packaging and protected-source writeability status.

    A development checkout may be writable.  A protected installation must not
    be writable by the Runtime account; that distinction belongs in Doctor,
    not in dynamic build metadata such as the retired ``setup.py``.
    """
    root = project_root.expanduser().resolve()
    required = [root / "pyproject.toml", root / "uv.lock"]
    protected = any(root == prefix or prefix in root.parents for prefix in _PROTECTED_PREFIXES)
    critical = [
        root / "pyproject.toml",
        root / "uv.lock",
        root / "hermes_cli" / "main.py",
        root / "llm_ar" / "control_plane.py",
    ]
    writable = [str(path.relative_to(root)) for path in critical if path.exists() and os.access(path, os.W_OK)]
    return {
        "root": str(root),
        "metadata_present": all(path.is_file() for path in required),
        "setup_py_absent": not (root / "setup.py").exists(),
        "protected_install": protected,
        "writable_critical_files": writable,
        "protected_read_only_ok": (not protected) or not writable,
    }
