"""Trusted release adapters for resource_ledger (I/O outside SQL transactions).

Adapters cleanup only what their contract can observe. Unknown vendor GPU /
cloud APIs are not invented here — missing adapters leave residual evidence.
"""
from __future__ import annotations

import json
import os
import time
from pathlib import Path
from typing import Any, Callable, Mapping, Protocol


class ReleaseAdapter(Protocol):
    def release(self, resource: Mapping[str, Any]) -> tuple[bool, dict[str, Any]]: ...


class FileHandleReleaseAdapter:
    """Release a local file handle recorded as an absolute path.

    Deletes only regular files under an optional allowlisted root. Symlinks and
    directories are refused so a bad handle cannot wipe a tree.
    """

    ADAPTER_ID = "file_handle_v1"

    def __init__(self, *, allow_root: str | Path | None = None):
        self.allow_root = Path(allow_root).resolve() if allow_root else None

    def release(self, resource: Mapping[str, Any]) -> tuple[bool, dict[str, Any]]:
        handle = resource.get("handle")
        if not isinstance(handle, str) or not os.path.isabs(handle):
            return False, {"reason": "ABSOLUTE_FILE_HANDLE_REQUIRED", "adapter": self.ADAPTER_ID}
        path = Path(handle)
        try:
            resolved = path.resolve(strict=False)
        except OSError as exc:
            return False, {"reason": "HANDLE_RESOLVE_FAILED", "error_type": type(exc).__name__,
                           "adapter": self.ADAPTER_ID}
        if self.allow_root is not None:
            try:
                resolved.relative_to(self.allow_root)
            except ValueError:
                return False, {"reason": "HANDLE_OUTSIDE_ALLOW_ROOT", "adapter": self.ADAPTER_ID}
        if resolved.exists() and resolved.is_symlink():
            return False, {"reason": "SYMLINK_HANDLE_REFUSED", "adapter": self.ADAPTER_ID}
        if resolved.exists() and not resolved.is_file():
            return False, {"reason": "NON_FILE_HANDLE_REFUSED", "adapter": self.ADAPTER_ID}
        if resolved.exists():
            resolved.unlink()
        return True, {
            "adapter": self.ADAPTER_ID,
            "released_path": str(resolved),
            "observed_at": time.time(),
            "already_absent": not path.exists(),
        }


class MarkerFileReleaseAdapter:
    """Write a sibling ``.released`` marker instead of deleting the handle."""

    ADAPTER_ID = "marker_file_v1"

    def release(self, resource: Mapping[str, Any]) -> tuple[bool, dict[str, Any]]:
        handle = resource.get("handle")
        if not isinstance(handle, str) or not os.path.isabs(handle):
            return False, {"reason": "ABSOLUTE_FILE_HANDLE_REQUIRED", "adapter": self.ADAPTER_ID}
        marker = Path(handle + ".released")
        marker.write_text(
            json.dumps({"released_at": time.time(), "resource_id": resource.get("resource_id")},
                       sort_keys=True),
            encoding="utf-8",
        )
        return True, {"adapter": self.ADAPTER_ID, "marker": str(marker), "observed_at": time.time()}


class CallableReleaseAdapter:
    """Wrap a trusted in-process callable already owned by the operator."""

    ADAPTER_ID = "callable_v1"

    def __init__(self, fn: Callable[[Mapping[str, Any]], tuple[bool, dict[str, Any]]]):
        self.fn = fn

    def release(self, resource: Mapping[str, Any]) -> tuple[bool, dict[str, Any]]:
        ok, evidence = self.fn(resource)
        evidence = dict(evidence or {})
        evidence.setdefault("adapter", self.ADAPTER_ID)
        return ok is True, evidence


_REGISTRY: dict[str, ReleaseAdapter] = {
    "file": FileHandleReleaseAdapter(),
    "file_handle": FileHandleReleaseAdapter(),
    "marker": MarkerFileReleaseAdapter(),
}


def register_release_adapter(resource_type: str, adapter: ReleaseAdapter) -> None:
    if not resource_type:
        raise ValueError("resource_type required")
    _REGISTRY[resource_type] = adapter


def release_adapter_for(resource_type: str) -> ReleaseAdapter | None:
    return _REGISTRY.get(str(resource_type or ""))


def default_release_fn(resource: Mapping[str, Any]) -> tuple[bool, dict[str, Any]]:
    """Lookup by resource_type; missing adapter is an explicit residual, not success."""
    adapter = release_adapter_for(str(resource.get("resource_type") or ""))
    if adapter is None:
        return False, {
            "reason": "RELEASE_ADAPTER_REQUIRED",
            "resource_type": resource.get("resource_type"),
            "automatic_retry_allowed": False,
        }
    return adapter.release(resource)
