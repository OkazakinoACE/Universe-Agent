"""Durable Mac reconcile worker service (LaunchAgent; optional LaunchDaemon draft).

User-level LaunchAgent install needs no sudo and is the supported first-run path.
System LaunchDaemon install is generated + dry-run verified here; applying it is
one documented ``sudo launchctl`` step the operator runs themselves.
"""
from __future__ import annotations

import os
import pwd
import shutil
import subprocess
import sys
from dataclasses import asdict, dataclass
from pathlib import Path
from typing import Any

from hermes_constants import display_hermes_home, get_hermes_home

SERVICE_LABEL_BASE = "ai.hermes.llm-ar.reconcile"
DEFAULT_INTERVAL = 5.0


@dataclass(frozen=True)
class ServicePlan:
    label: str
    scope: str  # user | system
    plist_path: Path
    program: list[str]
    working_directory: Path
    hermes_home: Path
    log_dir: Path
    stdout_path: Path
    stderr_path: Path
    interval: float
    requires_sudo: bool
    apply_command: list[str]
    remove_command: list[str]

    def as_dict(self) -> dict[str, Any]:
        data = asdict(self)
        for key in ("plist_path", "working_directory", "hermes_home", "log_dir",
                    "stdout_path", "stderr_path"):
            data[key] = str(data[key])
        return data


def _real_home() -> Path:
    return Path(pwd.getpwuid(os.getuid()).pw_dir)


def _profile_suffix() -> str:
    home = get_hermes_home().resolve()
    default = (Path.home() / ".hermes").resolve()
    try:
        rel = home.relative_to(default / "profiles")
        return str(rel.parts[0]) if rel.parts else ""
    except ValueError:
        return ""


def service_label(*, scope: str = "user") -> str:
    suffix = _profile_suffix()
    base = f"{SERVICE_LABEL_BASE}-{suffix}" if suffix else SERVICE_LABEL_BASE
    return f"{base}.system" if scope == "system" else base


def _project_root() -> Path:
    return Path(__file__).resolve().parents[1]


def _python_executable() -> Path:
    for relative in ("venv/bin/python", ".venv/bin/python"):
        candidate = _project_root() / relative
        if candidate.is_file() and os.access(candidate, os.X_OK):
            return candidate
    return Path(sys.executable)


def _worker_script() -> Path:
    return _project_root() / "tools" / "ar_reconciliation.py"


def build_service_plan(*, scope: str = "user", interval: float = DEFAULT_INTERVAL) -> ServicePlan:
    if scope not in {"user", "system"}:
        raise ValueError("scope must be user or system")
    if not 0.1 <= float(interval) <= 60:
        raise ValueError("interval must be between 0.1 and 60 seconds")
    hermes_home = get_hermes_home()
    log_dir = hermes_home / "logs"
    label = service_label(scope=scope)
    program = [
        str(_python_executable()),
        str(_worker_script()),
        "run",
        "--watch",
        "--interval",
        str(interval),
        "--limit",
        "100",
    ]
    if scope == "user":
        plist_path = _real_home() / "Library" / "LaunchAgents" / f"{label}.plist"
        uid = os.getuid()
        apply = ["launchctl", "bootstrap", f"gui/{uid}", str(plist_path)]
        remove = ["launchctl", "bootout", f"gui/{uid}/{label}"]
        requires_sudo = False
    else:
        plist_path = Path("/Library/LaunchDaemons") / f"{label}.plist"
        apply = ["sudo", "launchctl", "bootstrap", "system", str(plist_path)]
        remove = ["sudo", "launchctl", "bootout", f"system/{label}"]
        requires_sudo = True
    return ServicePlan(
        label=label,
        scope=scope,
        plist_path=plist_path,
        program=program,
        working_directory=_project_root(),
        hermes_home=hermes_home,
        log_dir=log_dir,
        stdout_path=log_dir / "reconcile.log",
        stderr_path=log_dir / "reconcile.error.log",
        interval=float(interval),
        requires_sudo=requires_sudo,
        apply_command=apply,
        remove_command=remove,
    )


def render_plist(plan: ServicePlan) -> str:
    args_xml = "\n".join(f"        <string>{arg}</string>" for arg in plan.program)
    # KeepAlive + RunAtLoad: durable watch loop. Throttle avoids crash storms.
    return f"""<?xml version="1.0" encoding="UTF-8"?>
<!DOCTYPE plist PUBLIC "-//Apple//DTD PLIST 1.0//EN" "http://www.apple.com/DTDs/PropertyList-1.0.dtd">
<plist version="1.0">
<dict>
    <key>Label</key>
    <string>{plan.label}</string>
    <key>ProgramArguments</key>
    <array>
{args_xml}
    </array>
    <key>WorkingDirectory</key>
    <string>{plan.working_directory}</string>
    <key>EnvironmentVariables</key>
    <dict>
        <key>HERMES_HOME</key>
        <string>{plan.hermes_home}</string>
        <key>PATH</key>
        <string>/usr/bin:/bin:/usr/sbin:/sbin:/usr/local/bin</string>
    </dict>
    <key>RunAtLoad</key>
    <true/>
    <key>KeepAlive</key>
    <true/>
    <key>ThrottleInterval</key>
    <integer>10</integer>
    <key>StandardOutPath</key>
    <string>{plan.stdout_path}</string>
    <key>StandardErrorPath</key>
    <string>{plan.stderr_path}</string>
</dict>
</plist>
"""


def dry_run(scope: str = "user", interval: float = DEFAULT_INTERVAL) -> dict[str, Any]:
    plan = build_service_plan(scope=scope, interval=interval)
    worker = _worker_script()
    python = _python_executable()
    parent = plan.plist_path.parent
    if plan.requires_sudo:
        parent_ok = True
    elif parent.exists():
        parent_ok = os.access(parent, os.W_OK)
    else:
        parent_ok = os.access(parent.parent, os.W_OK)
    checks = {
        "python_exists": python.is_file(),
        "worker_script_exists": worker.is_file(),
        "plist_parent_writable_or_sudo": parent_ok,
        "darwin": sys.platform == "darwin",
        "launchctl_present": shutil.which("launchctl") is not None,
    }
    return {
        "status": "DRY_RUN",
        "ok": all(checks.values()) if scope == "user" else all(
            v for k, v in checks.items() if k != "plist_parent_writable_or_sudo"
        ),
        "display_hermes_home": display_hermes_home(),
        "checks": checks,
        "plan": plan.as_dict(),
        "plist_preview": render_plist(plan),
        "user_step_if_system": (
            None if scope == "user"
            else "Write the plist with: hermes ar reconcile service install --scope system --write-only; "
                 "then run the printed sudo launchctl bootstrap command once."
        ),
    }


def status(scope: str = "user") -> dict[str, Any]:
    plan = build_service_plan(scope=scope)
    loaded = False
    detail = ""
    if shutil.which("launchctl"):
        domain = f"gui/{os.getuid()}" if scope == "user" else "system"
        target = f"{domain}/{plan.label}"
        proc = subprocess.run(
            ["launchctl", "print", target],
            capture_output=True,
            text=True,
        )
        loaded = proc.returncode == 0
        detail = (proc.stdout or proc.stderr or "")[:2000]
    return {
        "status": "LOADED" if loaded else "NOT_LOADED",
        "loaded": loaded,
        "plist_exists": plan.plist_path.is_file(),
        "plist_path": str(plan.plist_path),
        "label": plan.label,
        "scope": scope,
        "requires_sudo": plan.requires_sudo,
        "detail": detail,
        "display_hermes_home": display_hermes_home(),
    }


def install(*, scope: str = "user", interval: float = DEFAULT_INTERVAL,
            write_only: bool = False, apply: bool = True) -> dict[str, Any]:
    plan = build_service_plan(scope=scope, interval=interval)
    report = dry_run(scope=scope, interval=interval)
    if not report["ok"] and scope == "user":
        return {"status": "ERROR", "error": "DRY_RUN_FAILED", **report}
    plan.log_dir.mkdir(parents=True, exist_ok=True)
    if scope == "system" and write_only:
        # Operator copies into /Library/LaunchDaemons with sudo; we stage under HERMES_HOME.
        staged = plan.hermes_home / "ops" / f"{plan.label}.plist"
        staged.parent.mkdir(parents=True, exist_ok=True)
        staged.write_text(render_plist(plan), encoding="utf-8")
        return {
            "status": "STAGED",
            "staged_plist": str(staged),
            "copy_command": ["sudo", "cp", str(staged), str(plan.plist_path)],
            "apply_command": plan.apply_command,
            "plan": plan.as_dict(),
            "note": "No interactive sudo performed. Run copy_command then apply_command once.",
        }
    if scope == "system" and not write_only:
        return {
            "status": "NEEDS_USER_SUDO",
            "plan": plan.as_dict(),
            "apply_command": plan.apply_command,
            "hint": "Re-run with --write-only to stage the plist, then execute the printed sudo commands.",
        }
    plan.plist_path.parent.mkdir(parents=True, exist_ok=True)
    plan.plist_path.write_text(render_plist(plan), encoding="utf-8")
    if not apply:
        return {"status": "WRITTEN", "plist_path": str(plan.plist_path), "plan": plan.as_dict()}
    # Replace any previous load of the same label.
    subprocess.run(plan.remove_command, capture_output=True, text=True)
    boot = subprocess.run(plan.apply_command, capture_output=True, text=True)
    return {
        "status": "INSTALLED" if boot.returncode == 0 else "APPLY_FAILED",
        "returncode": boot.returncode,
        "stdout": (boot.stdout or "")[:1000],
        "stderr": (boot.stderr or "")[:1000],
        "plist_path": str(plan.plist_path),
        "plan": plan.as_dict(),
        "verify": status(scope=scope),
    }


def uninstall(*, scope: str = "user") -> dict[str, Any]:
    plan = build_service_plan(scope=scope)
    if scope == "system":
        return {
            "status": "NEEDS_USER_SUDO",
            "remove_command": plan.remove_command,
            "plist_path": str(plan.plist_path),
            "hint": "Run remove_command yourself; this process will not invoke interactive sudo.",
        }
    boot = subprocess.run(plan.remove_command, capture_output=True, text=True)
    removed_plist = False
    if plan.plist_path.is_file():
        plan.plist_path.unlink()
        removed_plist = True
    return {
        "status": "UNINSTALLED" if boot.returncode in {0, 3, 5} else "REMOVE_FAILED",
        "returncode": boot.returncode,
        "stderr": (boot.stderr or "")[:1000],
        "plist_removed": removed_plist,
        "verify": status(scope=scope),
    }
