"""Unified ``hermes ar`` command surface for LLM A.R.

This module deliberately contains only orchestration. The existing guarded
install/configuration/verification scripts remain the single implementation of
privileged macOS behavior, while argparse provides one discoverable CLI entry.
"""
from __future__ import annotations

import argparse
import os
import plistlib
import shutil
import subprocess
import sys
from pathlib import Path
from typing import Sequence

_DEFAULT_MANIFEST = Path("/Library/Application Support/HermesAgent/LLM-AR-State/install.plist")
_PROJECT_ROOT = Path(__file__).resolve().parents[1]


def _manifest_path() -> Path:
    return Path(os.environ.get("LLM_AR_INSTALL_MANIFEST", str(_DEFAULT_MANIFEST))).expanduser()


def _installed_root() -> Path | None:
    manifest = _manifest_path()
    try:
        with manifest.open("rb") as handle:
            data = plistlib.load(handle)
        raw = data.get("InstallDir")
        if isinstance(raw, str) and raw.strip():
            root = Path(raw).expanduser()
            if root.exists():
                return root
    except (OSError, plistlib.InvalidFileException, ValueError, TypeError):
        pass

    fallback = Path("/Library/Application Support/HermesAgent/LLM-AR")
    return fallback if fallback.exists() else None


def _source_root() -> Path:
    override = os.environ.get("HERMES_AR_SOURCE_ROOT", "").strip()
    if override:
        return Path(override).expanduser().resolve()
    return _PROJECT_ROOT


def _root_for(relative: str, *, installed_first: bool = True) -> Path:
    roots: list[Path] = []
    installed = _installed_root()
    if installed_first and installed is not None:
        roots.append(installed)
    roots.append(_source_root())
    if not installed_first and installed is not None:
        roots.append(installed)
    for root in roots:
        candidate = root / relative
        if candidate.exists():
            return root
    searched = ", ".join(str(root / relative) for root in roots)
    raise FileNotFoundError(f"找不到 LLM A.R. 元件：{relative}（已搜尋：{searched}）")


def _run_script(relative: str, *args: str, installed_first: bool = True) -> int:
    try:
        root = _root_for(relative, installed_first=installed_first)
    except FileNotFoundError as exc:
        print(f"FAIL：{exc}", file=sys.stderr)
        return 2
    script = root / relative
    if script.suffix == ".py":
        cmd = [sys.executable, str(script), *args]
    else:
        bash = shutil.which("bash") or "/bin/bash"
        cmd = [bash, str(script), *args]
    env = os.environ.copy()
    env.setdefault("HERMES_AR_SOURCE_ROOT", str(root))
    try:
        return subprocess.call(cmd, cwd=str(root), env=env)
    except OSError as exc:
        print(f"FAIL：無法執行 {' '.join(cmd)}：{exc}", file=sys.stderr)
        return 2


def _require_installed() -> bool:
    if _installed_root() is not None:
        return True
    print("尚未安裝受保護 Runtime。可先執行：", file=sys.stderr)
    print("  hermes ar local-setup   # 本機 venv（免 sudo，先跑通）", file=sys.stderr)
    print("  hermes ar install       # 受保護安裝（需管理員密碼）", file=sys.stderr)
    return False


def _local_venv_python() -> Path | None:
    source = _source_root()
    for relative in ("venv/bin/python", ".venv/bin/python"):
        candidate = source / relative
        if candidate.is_file() and os.access(candidate, os.X_OK):
            return candidate
    return None


def _local_runtime_ready() -> bool:
    return _local_venv_python() is not None


def _print_first_run_status() -> None:
    protected = _installed_root()
    local_py = _local_venv_python()
    print("狀態：")
    if protected is not None:
        print(f"  受保護 Runtime：已安裝（{protected}）")
    else:
        print("  受保護 Runtime：未安裝")
    if local_py is not None:
        print(f"  本機 venv Runtime：就緒（{local_py.parent.parent}）")
    else:
        print("  本機 venv Runtime：尚未建立")
    print()
    if protected is None and local_py is None:
        print("首次使用建議：")
        print("  1) 先選「本機快速 Runtime」跑通選單與對話（免 sudo）")
        print("  2) 需要隔離／多帳號時再選「受保護安裝」")
        print()


def _cmd_local_setup(_args: argparse.Namespace) -> int:
    """Create a source-tree venv Runtime without sudo (setup-hermes.sh)."""
    source = _source_root()
    script = source / "setup-hermes.sh"
    if not script.is_file():
        print(f"FAIL：找不到 {script}", file=sys.stderr)
        return 2
    bash = shutil.which("bash") or "/bin/bash"
    env = os.environ.copy()
    env["HERMES_SETUP_NONINTERACTIVE"] = "1"
    env.setdefault("HERMES_AR_SOURCE_ROOT", str(source))
    print("=" * 60, flush=True)
    print("LLM A.R. 本機快速 Runtime（venv，免 sudo）", flush=True)
    print("=" * 60, flush=True)
    print(f"來源：{source}", flush=True)
    print("會建立 venv、安裝鎖定依賴，並把 hermes 連到 ~/.local/bin。", flush=True)
    print("不會寫入 /Library，也不需要管理員密碼。", flush=True)
    print(flush=True)
    code = subprocess.call([bash, str(script)], cwd=str(source), env=env)
    if code != 0:
        return int(code)
    print()
    print("本機 Runtime 已就緒。下一步：")
    print("  1. hermes setup                 # 設定雲端 provider / API keys")
    print("  2. hermes ar configure --role A # 或設定本機 LLM A 端點")
    print("  3. hermes                       # 開始對話")
    print("  4. hermes ar menu               # 回到管理選單")
    return 0


def _cmd_install(args: argparse.Namespace) -> int:
    extra: list[str] = []
    if getattr(args, "repair_update", False):
        extra.append("--repair-update")
    return _run_script("tools/install_protected_macos.sh", *extra, installed_first=False)


def _cmd_repair(_args: argparse.Namespace) -> int:
    return _run_script("tools/install_protected_macos.sh", "--repair-update", installed_first=False)


def _cmd_configure_local(role: str) -> int:
    """Configure A/R/vision against the local HERMES_HOME (no protected install)."""
    source = _source_root()
    python = _local_venv_python() or Path(sys.executable)
    if role in {"a", "r"}:
        script = source / "tools" / "configure_llm_ar.py"
        if not script.is_file():
            print(f"FAIL：找不到 {script}", file=sys.stderr)
            return 2
        mapped = "a" if role == "a" else "b"
        cmd = [str(python), str(script), "--advanced", "--role", mapped]
    elif role == "vision":
        script = source / "tools" / "configure_vision.py"
        if not script.is_file():
            print(f"FAIL：找不到 {script}", file=sys.stderr)
            return 2
        cmd = [str(python), str(script)]
    else:
        print(f"不支援的角色：{role}", file=sys.stderr)
        return 2
    print("使用本機 Runtime 設定模型（未偵測到受保護安裝）。")
    env = os.environ.copy()
    env.setdefault("HERMES_AR_SOURCE_ROOT", str(source))
    try:
        return subprocess.call(cmd, cwd=str(source), env=env)
    except OSError as exc:
        print(f"FAIL：無法執行 {' '.join(cmd)}：{exc}", file=sys.stderr)
        return 2


def _cmd_configure(args: argparse.Namespace) -> int:
    role = str(args.role).lower()
    if _installed_root() is not None:
        if role in {"a", "r"}:
            return _run_script("tools/admin_manage_llm_ar.sh", "--configure-role", role)
        if role == "vision":
            return _run_script("tools/admin_manage_llm_ar.sh", "--vision")
        print(f"不支援的角色：{args.role}", file=sys.stderr)
        return 2
    if role not in {"a", "r", "vision"}:
        print(f"不支援的角色：{args.role}", file=sys.stderr)
        return 2
    if not _local_runtime_ready():
        print("尚未安裝 Runtime。請先執行：hermes ar local-setup", file=sys.stderr)
        return 2
    return _cmd_configure_local(role)


def _cmd_vision_status(_args: argparse.Namespace) -> int:
    if not _require_installed():
        return 2
    return _run_script("tools/admin_manage_llm_ar.sh", "--vision-status")


def _cmd_embedding_setup(_args: argparse.Namespace) -> int:
    if not _require_installed():
        return 2
    return _run_script("tools/admin_manage_llm_ar.sh", "--embedding")


def _cmd_vector(args: argparse.Namespace) -> int:
    if not _require_installed():
        return 2
    flag = {
        "status": "--vector-status",
        "sync": "--vector-sync",
        "rebuild": "--vector-rebuild",
    }[str(args.vector_action)]
    return _run_script("tools/admin_manage_llm_ar.sh", flag)


def _cmd_verify(_args: argparse.Namespace) -> int:
    return _run_script("tools/verify_llm_ar.sh", installed_first=True)


def _cmd_uninstall(_args: argparse.Namespace) -> int:
    if not _require_installed():
        return 2
    return _run_script("tools/uninstall_llm_ar.sh")


def _pause() -> None:
    try:
        input("\n按 Enter 返回主選單...")
    except EOFError:
        pass


def _menu_dispatch(choice: str) -> int | None:
    ns = argparse.Namespace()
    if choice == "1":
        return _cmd_local_setup(ns)
    if choice == "2":
        return _cmd_install(argparse.Namespace(repair_update=False))
    if choice == "3":
        return _cmd_repair(ns)
    if choice == "4":
        print("\n1. LLM A（即時決策／工具規劃／優先原生視覺）")
        print("2. LLM R（語意整理／事件與記憶）")
        print("3. 專用視覺模型（只有 A 無視覺時才需要）")
        print("4. 查看視覺路由狀態")
        print("0. 返回")
        try:
            sub = input("請選擇: ").strip()
        except EOFError:
            return 0
        if sub in {"1", "2", "3"}:
            role = {"1": "A", "2": "R", "3": "vision"}[sub]
            return _cmd_configure(argparse.Namespace(role=role))
        if sub == "4":
            return _cmd_vision_status(ns)
        return 0
    if choice == "5":
        return _cmd_embedding_setup(ns)
    if choice == "6":
        print("\n1. status\n2. sync\n3. rebuild\n0. 返回")
        try:
            sub = input("請選擇: ").strip()
        except EOFError:
            return 0
        action = {"1": "status", "2": "sync", "3": "rebuild"}.get(sub)
        return _cmd_vector(argparse.Namespace(vector_action=action)) if action else 0
    if choice == "7":
        return _cmd_verify(ns)
    if choice == "8":
        return _cmd_uninstall(ns)
    if choice == "9":
        print("\n1. dry-run（只檢查，不改系統）")
        print("2. install LaunchAgent（免 sudo）")
        print("3. status")
        print("4. uninstall LaunchAgent")
        print("5. stage system LaunchDaemon（--write-only，稍後自行 sudo）")
        print("0. 返回")
        try:
            sub = input("請選擇: ").strip()
        except EOFError:
            return 0
        mapping = {
            "1": argparse.Namespace(
                reconcile_action="service", service_action="dry-run",
                scope="user", interval=5.0, write_only=False, no_apply=False,
            ),
            "2": argparse.Namespace(
                reconcile_action="service", service_action="install",
                scope="user", interval=5.0, write_only=False, no_apply=False,
            ),
            "3": argparse.Namespace(
                reconcile_action="service", service_action="status",
                scope="user", interval=None, write_only=False, no_apply=False,
            ),
            "4": argparse.Namespace(
                reconcile_action="service", service_action="uninstall",
                scope="user", interval=None, write_only=False, no_apply=False,
            ),
            "5": argparse.Namespace(
                reconcile_action="service", service_action="install",
                scope="system", interval=5.0, write_only=True, no_apply=False,
            ),
        }
        ns9 = mapping.get(sub)
        return _cmd_reconcile(ns9) if ns9 else 0
    if choice == "0":
        return None
    print("無效選項。")
    return 0


def _cmd_menu(_args: argparse.Namespace) -> int:
    while True:
        print("\n" + "=" * 60)
        from llm_ar.contracts import ARCHITECTURE_VERSION
        print(f"LLM A.R. {ARCHITECTURE_VERSION} — hermes ar 統一管理選單")
        print("=" * 60)
        _print_first_run_status()
        print("1. 本機快速 Runtime（venv，免 sudo）← 新手先選這個")
        print("2. 受保護安裝（需管理員密碼 + Standard User）")
        print("3. 修復／更新受保護 Runtime")
        print("4. 設定模型（LLM A／LLM R／vision）")
        print("5. 設定 embedding 模型")
        print("6. 向量 RAG 狀態／同步／重建")
        print("7. 驗證框架")
        print("8. 解除安裝受保護 Runtime")
        print("9. 常駐 reconcile worker（LaunchAgent，免 sudo）")
        print("0. 離開")
        try:
            choice = input("請選擇: ").strip()
        except (EOFError, KeyboardInterrupt):
            print()
            return 0
        result = _menu_dispatch(choice)
        if result is None:
            return 0
        _pause()


def _cmd_reconcile(args):
    if args.reconcile_action == 'service':
        extra = ['service', args.service_action]
        if getattr(args, 'scope', None):
            extra.extend(['--scope', args.scope])
        if getattr(args, 'interval', None) is not None and args.service_action in {'dry-run', 'install'}:
            extra.extend(['--interval', str(args.interval)])
        if getattr(args, 'write_only', False):
            extra.append('--write-only')
        if getattr(args, 'no_apply', False):
            extra.append('--no-apply')
        return _run_script('tools/ar_reconciliation.py', *extra)
    extra = [args.reconcile_action]
    for key in ('operation_id', 'spec', 'receipt', 'interval', 'limit'):
        value = getattr(args, key, None)
        if value is not None:
            extra.extend(['--' + key.replace('_', '-'), str(value)])
    if getattr(args, 'watch', False):
        extra.append('--watch')
    return _run_script('tools/ar_reconciliation.py', *extra)


def register_ar_parser(subparsers: argparse._SubParsersAction) -> argparse.ArgumentParser:
    """Register the ``hermes ar`` parser tree and return its parser."""
    parser = subparsers.add_parser(
        "ar",
        help="Manage the LLM A.R. protected runtime",
        description="Install, configure, verify, repair, and uninstall LLM A.R. from one CLI entry.",
    )
    actions = parser.add_subparsers(dest="ar_action")

    menu = actions.add_parser("menu", help="Open the interactive LLM A.R. menu")
    menu.set_defaults(func=_cmd_menu)

    local_setup = actions.add_parser(
        "local-setup",
        help="Create a local venv Runtime (no sudo; uses setup-hermes.sh)",
    )
    local_setup.set_defaults(func=_cmd_local_setup)

    install = actions.add_parser("install", help="Install the protected LLM A.R. runtime")
    install.add_argument("--repair-update", action="store_true", help="Run guarded repair/update instead")
    install.set_defaults(func=_cmd_install)

    repair = actions.add_parser("repair", help="Repair/update the installed protected runtime")
    repair.set_defaults(func=_cmd_repair)

    configure = actions.add_parser("configure", help="Configure LLM A, LLM R, or dedicated vision fallback")
    configure.add_argument("--role", required=True, choices=["A", "R", "vision", "a", "r"])
    configure.set_defaults(func=_cmd_configure)

    vision_status = actions.add_parser("vision-status", help="Show effective vision owner and fallback state")
    vision_status.set_defaults(func=_cmd_vision_status)

    embedding = actions.add_parser("embedding", help="Manage the embedding model")
    embedding_sub = embedding.add_subparsers(dest="embedding_action", required=True)
    embedding_setup = embedding_sub.add_parser("setup", help="Configure embedding and initialize vector storage")
    embedding_setup.set_defaults(func=_cmd_embedding_setup)

    vector = actions.add_parser("vector", help="Manage vector RAG state")
    vector_sub = vector.add_subparsers(dest="vector_action", required=True)
    for name, help_text in (
        ("status", "Show vector RAG status"),
        ("sync", "Synchronize pending vector records"),
        ("rebuild", "Build and atomically promote a new vector generation"),
    ):
        item = vector_sub.add_parser(name, help=help_text)
        item.set_defaults(func=_cmd_vector)

    reconcile = actions.add_parser('reconcile', help='Inspect or run bounded result reconciliation')
    reconcile_sub = reconcile.add_subparsers(dest='reconcile_action', required=True)
    for action in ('status', 'run', 'bind', 'callback'):
        item = reconcile_sub.add_parser(action)
        item.set_defaults(func=_cmd_reconcile)
        if action == 'run':
            item.add_argument('--watch', action='store_true')
            item.add_argument('--interval', type=float, default=5)
            item.add_argument('--limit', type=int, default=100)
        elif action == 'bind':
            item.add_argument('--operation-id', required=True)
            item.add_argument('--spec', required=True)
        elif action == 'callback':
            item.add_argument('--receipt', required=True)
    service = reconcile_sub.add_parser(
        'service',
        help='Install/verify durable Mac LaunchAgent reconcile worker (no sudo for --scope user)',
    )
    service_sub = service.add_subparsers(dest='service_action', required=True)
    for svc_action, help_text in (
        ('dry-run', 'Validate paths/plist without changing the system'),
        ('install', 'Install user LaunchAgent, or stage system LaunchDaemon with --write-only'),
        ('uninstall', 'Remove user LaunchAgent (system scope prints sudo command only)'),
        ('status', 'Show whether the reconcile service is loaded'),
    ):
        svc_item = service_sub.add_parser(svc_action, help=help_text)
        svc_item.set_defaults(func=_cmd_reconcile, reconcile_action='service')
        svc_item.add_argument('--scope', choices=['user', 'system'], default='user')
        if svc_action in {'dry-run', 'install'}:
            svc_item.add_argument('--interval', type=float, default=5)
        if svc_action == 'install':
            svc_item.add_argument(
                '--write-only',
                action='store_true',
                help='Stage system plist under HERMES_HOME/ops without sudo',
            )
            svc_item.add_argument(
                '--no-apply',
                action='store_true',
                help='Write user plist without launchctl bootstrap',
            )

    verify = actions.add_parser("verify", help="Verify package/runtime contracts and integrity")
    verify.set_defaults(func=_cmd_verify)

    uninstall = actions.add_parser("uninstall", help="Export memory optionally, then fully uninstall LLM A.R.")
    uninstall.set_defaults(func=_cmd_uninstall)

    parser.set_defaults(func=_cmd_menu)
    return parser


def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="hermes")
    subs = parser.add_subparsers(dest="root")
    ar = register_ar_parser(subs)
    args = parser.parse_args(["ar", *(argv or sys.argv[1:])])
    func = getattr(args, "func", None)
    if func is None:
        ar.print_help()
        return 2
    return int(func(args) or 0)


if __name__ == "__main__":
    raise SystemExit(main())
