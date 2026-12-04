from __future__ import annotations

"""Disk-volume pressure arbitration for LLM A.R. 0.3.4.

The Primary SQL user-message lane is authoritative and is never rejected by
this module.  Optional/background work is admitted according to the current
volume pressure.  A small physically allocated reserve file is released at
HARD/EMERGENCY pressure so the authoritative lane has recovery headroom.

No software can guarantee a successful write after the underlying filesystem
is physically full or read-only; this module provides deterministic priority,
backpressure, and best-effort reserve capacity rather than making that unsafe
claim.
"""

from dataclasses import asdict, dataclass
from enum import IntEnum
import json
import os
from pathlib import Path
import sqlite3
import tempfile
import time
import uuid
from typing import Any, Mapping

import yaml


SOFT_WATERMARK = 0.70
HARD_WATERMARK = 0.85
EMERGENCY_WATERMARK = 0.95
MINIMUM_FREE_BYTES = 256 * 1024 * 1024
MINIMUM_FREE_INODES = 4096
PRESSURE_POLICY_VERSION = "llm-ar.storage-pressure.v0.2.8"


class PressureLevel(IntEnum):
    NORMAL = 0
    SOFT = 1
    HARD = 2
    EMERGENCY = 3


class StoragePressureDeferred(RuntimeError):
    """Raised when optional/background work must be deferred."""

    def __init__(self, work_type: str, snapshot: "PressureSnapshot") -> None:
        self.work_type = work_type
        self.snapshot = snapshot
        super().__init__(
            f"{work_type} deferred by {snapshot.level_name} disk pressure "
            f"(used={snapshot.used_ratio:.3f}, free={snapshot.available_bytes})"
        )


@dataclass(frozen=True)
class PressurePolicy:
    enabled: bool
    monitored_path: str
    soft_watermark: float
    hard_watermark: float
    emergency_watermark: float
    minimum_free_bytes: int
    minimum_free_inodes: int
    authoritative_reserve_bytes: int
    authoritative_reserve_path: str


@dataclass(frozen=True)
class PressureSnapshot:
    policy_version: str
    level: int
    level_name: str
    monitored_path: str
    volume_root: str
    total_bytes: int
    available_bytes: int
    used_bytes: int
    used_ratio: float
    total_inodes: int
    available_inodes: int
    soft_limit_bytes: int
    hard_limit_bytes: int
    emergency_limit_bytes: int
    minimum_free_bytes: int
    minimum_free_inodes: int
    authoritative_reserve_bytes: int
    reserve_present_bytes: int
    checked_at: float

    def as_dict(self) -> dict[str, Any]:
        return asdict(self)


def _default_config_path() -> Path:
    home = Path(os.environ.get("HERMES_HOME") or (Path.home() / ".hermes"))
    return home.expanduser() / "config.yaml"


def _nearest_existing(path: Path) -> Path:
    probe = path.expanduser()
    while not probe.exists() and probe != probe.parent:
        probe = probe.parent
    return probe


def _volume_root(path: Path) -> Path:
    probe = _nearest_existing(path).resolve()
    try:
        dev = probe.stat().st_dev
    except OSError:
        return probe
    while probe.parent != probe:
        try:
            if probe.parent.stat().st_dev != dev:
                break
        except OSError:
            break
        probe = probe.parent
    return probe


def _auto_reserve_bytes(total_bytes: int) -> int:
    # Bounded by design: large enough to recover a few authoritative writes,
    # small enough not to create a material capacity tax on local Macs.
    if total_bytes < 64 * 1024**3:
        return 8 * 1024**2
    if total_bytes < 512 * 1024**3:
        return 32 * 1024**2
    return 64 * 1024**2


def _coerce_fraction(value: Any, default: float) -> float:
    try:
        result = float(value)
    except (TypeError, ValueError):
        result = default
    if result > 1.0:
        result /= 100.0
    return result


def _validate_watermarks(soft: float, hard: float, emergency: float) -> tuple[float, float, float]:
    if not (0.0 < soft < hard < emergency < 1.0):
        return SOFT_WATERMARK, HARD_WATERMARK, EMERGENCY_WATERMARK
    return soft, hard, emergency


def load_policy(
    config_path: str | os.PathLike[str] | None = None,
    *,
    monitored_path: str | os.PathLike[str] | None = None,
) -> PressurePolicy:
    path = Path(config_path).expanduser() if config_path else _default_config_path()
    data: Mapping[str, Any] = {}
    if path.exists():
        try:
            loaded = yaml.safe_load(path.read_text(encoding="utf-8")) or {}
            if isinstance(loaded, dict):
                data = loaded
        except (OSError, yaml.YAMLError):
            data = {}
    raw = data.get("storage_pressure") if isinstance(data, dict) else {}
    raw = raw if isinstance(raw, dict) else {}
    runtime_root = path.parent
    chosen = Path(
        monitored_path
        or raw.get("monitored_path")
        or os.environ.get("HERMES_HOME")
        or runtime_root
    ).expanduser()
    probe = _nearest_existing(chosen)
    try:
        stats = os.statvfs(probe)
        total = int(stats.f_blocks * stats.f_frsize)
    except OSError:
        total = 0
    soft, hard, emergency = _validate_watermarks(
        _coerce_fraction(raw.get("soft_watermark"), SOFT_WATERMARK),
        _coerce_fraction(raw.get("hard_watermark"), HARD_WATERMARK),
        _coerce_fraction(raw.get("emergency_watermark"), EMERGENCY_WATERMARK),
    )
    reserve_bytes = int(raw.get("authoritative_reserve_bytes") or _auto_reserve_bytes(total))
    reserve_bytes = max(8 * 1024**2, min(reserve_bytes, 512 * 1024**2))
    reserve_path = Path(
        raw.get("authoritative_reserve_path")
        or runtime_root / "reserve" / "authoritative.reserve"
    ).expanduser()
    return PressurePolicy(
        enabled=bool(raw.get("enabled", True)),
        monitored_path=str(chosen),
        soft_watermark=soft,
        hard_watermark=hard,
        emergency_watermark=emergency,
        minimum_free_bytes=max(16 * 1024**2, int(raw.get("minimum_free_bytes") or MINIMUM_FREE_BYTES)),
        minimum_free_inodes=max(128, int(raw.get("minimum_free_inodes") or MINIMUM_FREE_INODES)),
        authoritative_reserve_bytes=reserve_bytes,
        authoritative_reserve_path=str(reserve_path),
    )


def snapshot(
    config_path: str | os.PathLike[str] | None = None,
    *,
    monitored_path: str | os.PathLike[str] | None = None,
) -> PressureSnapshot:
    policy = load_policy(config_path, monitored_path=monitored_path)
    probe = _nearest_existing(Path(policy.monitored_path))
    stats = os.statvfs(probe)
    total = int(stats.f_blocks * stats.f_frsize)
    available = int(stats.f_bavail * stats.f_frsize)
    used = max(0, total - available)
    ratio = (used / total) if total else 1.0
    total_inodes = int(stats.f_files or 0)
    available_inodes = int(stats.f_favail or stats.f_ffree or 0)
    reserve = Path(policy.authoritative_reserve_path)
    try:
        reserve_present = int(reserve.stat().st_size) if reserve.is_file() else 0
    except OSError:
        reserve_present = 0

    level = PressureLevel.NORMAL
    if policy.enabled:
        inode_emergency = total_inodes > 0 and available_inodes <= policy.minimum_free_inodes
        if (
            ratio >= policy.emergency_watermark
            or available <= policy.minimum_free_bytes
            or inode_emergency
        ):
            level = PressureLevel.EMERGENCY
        elif ratio >= policy.hard_watermark:
            level = PressureLevel.HARD
        elif ratio >= policy.soft_watermark:
            level = PressureLevel.SOFT

    return PressureSnapshot(
        policy_version=PRESSURE_POLICY_VERSION,
        level=int(level),
        level_name=level.name,
        monitored_path=str(probe),
        volume_root=str(_volume_root(probe)),
        total_bytes=total,
        available_bytes=available,
        used_bytes=used,
        used_ratio=ratio,
        total_inodes=total_inodes,
        available_inodes=available_inodes,
        soft_limit_bytes=int(total * policy.soft_watermark),
        hard_limit_bytes=int(total * policy.hard_watermark),
        emergency_limit_bytes=int(total * policy.emergency_watermark),
        minimum_free_bytes=policy.minimum_free_bytes,
        minimum_free_inodes=policy.minimum_free_inodes,
        authoritative_reserve_bytes=policy.authoritative_reserve_bytes,
        reserve_present_bytes=reserve_present,
        checked_at=time.time(),
    )


def _allocate_real_bytes(path: Path, size: int) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, temp_name = tempfile.mkstemp(prefix=path.name + ".tmp-", dir=str(path.parent))
    try:
        os.fchmod(fd, 0o600)
        if hasattr(os, "posix_fallocate"):
            os.posix_fallocate(fd, 0, size)
            os.fsync(fd)
        else:
            remaining = size
            block = b"\0" * (1024 * 1024)
            with os.fdopen(fd, "wb", closefd=False) as handle:
                while remaining > 0:
                    chunk = block if remaining >= len(block) else block[:remaining]
                    handle.write(chunk)
                    remaining -= len(chunk)
                handle.flush()
                os.fsync(handle.fileno())
        os.close(fd)
        fd = -1
        os.replace(temp_name, path)
        os.chmod(path, 0o600)
    finally:
        if fd >= 0:
            os.close(fd)
        try:
            os.unlink(temp_name)
        except FileNotFoundError:
            pass


def ensure_authoritative_reserve(
    config_path: str | os.PathLike[str] | None = None,
    *,
    force: bool = False,
) -> int:
    policy = load_policy(config_path)
    if not policy.enabled:
        return 0
    current = snapshot(config_path)
    if not force and current.level >= int(PressureLevel.HARD):
        return current.reserve_present_bytes
    path = Path(policy.authoritative_reserve_path)
    try:
        if path.is_file() and path.stat().st_size >= policy.authoritative_reserve_bytes:
            return int(path.stat().st_size)
        _allocate_real_bytes(path, policy.authoritative_reserve_bytes)
        return policy.authoritative_reserve_bytes
    except OSError:
        # Reserve creation is protective, not authoritative. The caller still
        # retains SQL/FTS operation even when the reserve cannot be established.
        return 0


def release_authoritative_reserve(
    config_path: str | os.PathLike[str] | None = None,
) -> int:
    policy = load_policy(config_path)
    path = Path(policy.authoritative_reserve_path)
    try:
        size = int(path.stat().st_size)
    except OSError:
        size = 0
    try:
        path.unlink(missing_ok=True)
    except OSError:
        return 0
    return size


def _arbitration_level(level: int) -> int:
    """Map storage pressure into the v1.5 ten-level global arbiter."""
    return {
        int(PressureLevel.NORMAL): 1,
        int(PressureLevel.SOFT): 6,
        int(PressureLevel.HARD): 9,
        int(PressureLevel.EMERGENCY): 10,
    }.get(int(level), 10)


def _record_pressure_event(
    state_db_path: str | os.PathLike[str] | None,
    current: PressureSnapshot,
    *,
    trigger: str,
    shed_work: list[str],
    protected_work: list[str],
) -> None:
    if state_db_path is None:
        return
    try:
        conn = sqlite3.connect(str(Path(state_db_path).expanduser()), timeout=0.2)
        try:
            if conn.execute(
                "SELECT 1 FROM sqlite_master WHERE type='table' AND name='pressure_events'"
            ).fetchone() is None:
                return
            active = conn.execute(
                "SELECT pressure_event_id FROM pressure_events WHERE recovered_at IS NULL "
                "AND trigger=? AND arbitration_level=? ORDER BY started_at DESC LIMIT 1",
                (trigger, _arbitration_level(current.level)),
            ).fetchone()
            if active is None:
                conn.execute(
                    "INSERT INTO pressure_events(pressure_event_id,trigger,arbitration_level,shed_work,protected_work,policy_version,started_at) "
                    "VALUES(?,?,?,?,?,?,?)",
                    (
                        str(uuid.uuid4()),
                        trigger,
                        _arbitration_level(current.level),
                        json.dumps(shed_work, sort_keys=True),
                        json.dumps(protected_work, sort_keys=True),
                        PRESSURE_POLICY_VERSION,
                        time.time(),
                    ),
                )
            if current.level == int(PressureLevel.NORMAL):
                conn.execute(
                    "UPDATE pressure_events SET recovered_at=? WHERE recovered_at IS NULL",
                    (time.time(),),
                )
            conn.commit()
        finally:
            conn.close()
    except (OSError, sqlite3.Error):
        return


def prepare_authoritative_write(
    *,
    config_path: str | os.PathLike[str] | None = None,
    state_db_path: str | os.PathLike[str] | None = None,
) -> PressureSnapshot:
    current = snapshot(config_path, monitored_path=(Path(state_db_path).parent if state_db_path else None))
    if current.level >= int(PressureLevel.HARD):
        release_authoritative_reserve(config_path)
        _record_pressure_event(
            state_db_path,
            current,
            trigger="disk_volume",
            shed_work=["background_memory_promotion", "vector_index_rebuild", "vector_incremental_sync"],
            protected_work=["user_message_primary_sql", "request_outbox"],
        )
    elif current.level == int(PressureLevel.NORMAL):
        ensure_authoritative_reserve(config_path)
        _record_pressure_event(
            state_db_path,
            current,
            trigger="disk_volume",
            shed_work=[],
            protected_work=["user_message_primary_sql", "request_outbox"],
        )
    return current


def guard_background_work(
    work_type: str,
    *,
    config_path: str | os.PathLike[str] | None = None,
    state_db_path: str | os.PathLike[str] | None = None,
) -> PressureSnapshot:
    current = snapshot(config_path, monitored_path=(Path(state_db_path).parent if state_db_path else None))
    normalized = str(work_type or "background").strip().lower()
    block = False
    if normalized in {"vector_rebuild", "vector_initial_build"}:
        block = current.level >= int(PressureLevel.SOFT)
    elif normalized in {"memory_promotion", "vector_sync", "index_rebuild"}:
        block = current.level >= int(PressureLevel.HARD)
    elif normalized.startswith("background"):
        block = current.level >= int(PressureLevel.HARD)
    if block:
        release_authoritative_reserve(config_path)
        _record_pressure_event(
            state_db_path,
            current,
            trigger="disk_volume",
            shed_work=[normalized],
            protected_work=["user_message_primary_sql", "request_outbox"],
        )
        raise StoragePressureDeferred(normalized, current)
    return current


def recommended_sync_batch(
    requested: int,
    *,
    config_path: str | os.PathLike[str] | None = None,
) -> int:
    current = snapshot(config_path)
    value = max(1, int(requested))
    if current.level == int(PressureLevel.SOFT):
        return min(value, 25)
    if current.level >= int(PressureLevel.HARD):
        return 0
    return value


def resolve_policy_into_config(
    config_path: str | os.PathLike[str],
    *,
    monitored_path: str | os.PathLike[str] | None = None,
    create_reserve: bool = True,
) -> dict[str, Any]:
    """Write validated defaults and byte thresholds derived from the live volume."""
    path = Path(config_path).expanduser()
    path.parent.mkdir(parents=True, exist_ok=True)
    try:
        data = yaml.safe_load(path.read_text(encoding="utf-8")) or {} if path.exists() else {}
    except (OSError, yaml.YAMLError):
        data = {}
    if not isinstance(data, dict):
        raise ValueError("config.yaml root must be a mapping")
    existing = data.get("storage_pressure")
    existing = existing if isinstance(existing, dict) else {}
    policy = load_policy(path, monitored_path=monitored_path)
    current = snapshot(path, monitored_path=monitored_path)
    merged = dict(existing)
    merged.update(
        {
            "enabled": bool(existing.get("enabled", True)),
            "monitored_path": policy.monitored_path,
            "soft_watermark": policy.soft_watermark,
            "hard_watermark": policy.hard_watermark,
            "emergency_watermark": policy.emergency_watermark,
            "minimum_free_bytes": policy.minimum_free_bytes,
            "minimum_free_inodes": policy.minimum_free_inodes,
            "authoritative_reserve_bytes": policy.authoritative_reserve_bytes,
            "authoritative_reserve_path": policy.authoritative_reserve_path,
            "resolved_volume_total_bytes": current.total_bytes,
            "soft_limit_bytes": current.soft_limit_bytes,
            "hard_limit_bytes": current.hard_limit_bytes,
            "emergency_limit_bytes": current.emergency_limit_bytes,
            "policy_version": PRESSURE_POLICY_VERSION,
            "arbitration": {
                "soft": ["defer_vector_rebuild", "reduce_vector_sync_batch"],
                "hard": [
                    "block_background_memory_promotion",
                    "block_vector_rebuild",
                    "block_vector_incremental_sync",
                    "release_authoritative_reserve",
                ],
                "protected": ["user_message_primary_sql", "request_outbox"],
            },
            "resolved_at": time.time(),
        }
    )
    data["storage_pressure"] = merged
    mode = path.stat().st_mode & 0o777 if path.exists() else 0o600
    fd, temp_name = tempfile.mkstemp(prefix=path.name + ".tmp-", dir=str(path.parent))
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as handle:
            yaml.safe_dump(data, handle, allow_unicode=True, sort_keys=False)
            handle.flush()
            os.fsync(handle.fileno())
        os.chmod(temp_name, mode)
        os.replace(temp_name, path)
    finally:
        try:
            os.unlink(temp_name)
        except FileNotFoundError:
            pass
    if create_reserve:
        ensure_authoritative_reserve(path)
    return merged
