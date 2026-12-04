from __future__ import annotations

import os
import plistlib
import subprocess
import shlex
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
LIB = ROOT / "tools" / "protected_layout_lib.sh"
INSTALLER = ROOT / "tools" / "install_protected_macos.sh"
MANAGER = ROOT / "tools" / "admin_manage_llm_ar.sh"
ACL = ROOT / "tools" / "configure_path_policy_macos.sh"


def run_bash(script: str, *, env: dict[str, str] | None = None) -> subprocess.CompletedProcess[str]:
    merged = os.environ.copy()
    merged.update(
        {
            "HERMES_LLM_AR_ALLOW_NON_DARWIN_TEST": "1",
            "HERMES_LLM_AR_TEST_RUNTIME_USER": "hermes_agent",
            "HERMES_LLM_AR_TEST_USER_HOME": "/Users/hermes_agent",
            "HERMES_LLM_AR_TEST_UID": "502",
            "HERMES_LLM_AR_TEST_GROUP": "staff",
            "HERMES_LLM_AR_TEST_USER_IS_ADMIN": "0",
        }
    )
    if env:
        merged.update(env)
    return subprocess.run(
        ["bash", "-lc", script],
        text=True,
        capture_output=True,
        env=merged,
        check=False,
    )


def test_custom_shell_variables_are_braced_before_non_ascii_text() -> None:
    """macOS ships Bash 3.2, which can misparse $VAR immediately before CJK text."""
    import re

    scripts = list((ROOT / "tools").glob("*.sh")) + list(ROOT.glob("*.command"))
    offenders: list[str] = []
    pattern = re.compile(r"\$([A-Za-z_][A-Za-z0-9_]*)([^\x00-\x7f])")
    for script in scripts:
        text = script.read_text(encoding="utf-8")
        for line_no, line in enumerate(text.splitlines(), 1):
            if pattern.search(line):
                offenders.append(f"{script.relative_to(ROOT)}:{line_no}: {line.strip()}")
    assert not offenders, "Unbraced shell variable before non-ASCII text:\n" + "\n".join(offenders)


def test_shell_scripts_are_syntax_valid() -> None:
    scripts = [
        LIB,
        INSTALLER,
        MANAGER,
        ACL,
        ROOT / "Install_Hermes_LLM_AR.command",
        ROOT / "tools/legacy_launchers/Repair_Or_Install_Hermes_LLM_AR.command",
        ROOT / "tools/legacy_launchers/Manage_Hermes_LLM_AR.command",
        ROOT / "Configure_Hermes_Path_Policy.command",
        ROOT / "tools/legacy_launchers/Configure_LLM_AR.command",
        ROOT / "Doctor_Hermes_LLM_AR.command",
        ROOT / "Start_Hermes_LLM_AR.command",
    ]
    result = subprocess.run(
        ["bash", "-n", *map(str, scripts)], text=True, capture_output=True, check=False
    )
    assert result.returncode == 0, result.stderr


def test_project_owned_tools_do_not_hardcode_usr_bin_test() -> None:
    offenders: list[str] = []
    for script in list((ROOT / "tools").glob("*.sh")) + list(ROOT.glob("*.command")):
        text = script.read_text(encoding="utf-8")
        if "/usr/bin/test" in text:
            offenders.append(str(script.relative_to(ROOT)))
    assert not offenders, "macOS-incompatible /usr/bin/test references: " + ", ".join(offenders)


def test_user_path_probe_handles_spaces(tmp_path: Path) -> None:
    target = tmp_path / "Application Support" / "readable file.txt"
    target.parent.mkdir(parents=True)
    target.write_text("ok", encoding="utf-8")
    result = run_bash(
        f'source {shlex.quote(str(LIB))}; '
        f'ar_user_test_path hermes_agent -r {shlex.quote(str(target))}',
        env={"HERMES_LLM_AR_TEST_NO_SUDO": "1"},
    )
    assert result.returncode == 0, result.stderr


def test_runtime_user_validation_rejects_admin() -> None:
    result = run_bash(
        f'source {shlex.quote(str(LIB))}; ar_validate_runtime_user hermes_agent',
        env={"HERMES_LLM_AR_TEST_USER_IS_ADMIN": "1"},
    )
    assert result.returncode != 0
    assert "管理員帳號" in result.stderr


def test_layout_rejects_install_inside_runtime_home() -> None:
    result = run_bash(
        f'source {shlex.quote(str(LIB))}; '
        'ar_validate_layout_paths '
        '"/Users/hermes_agent/protected" '
        '"/Users/hermes_agent" '
        '"/Users/hermes_agent/.hermes" '
        '"/Users/hermes_agent/HermesWorkspace"'
    )
    assert result.returncode != 0
    assert "不可安裝" in result.stderr


def test_layout_accepts_protected_code_and_separate_runtime() -> None:
    result = run_bash(
        f'source {shlex.quote(str(LIB))}; '
        'ar_validate_layout_paths '
        '"/Library/Application Support/HermesAgent/LLM-AR" '
        '"/Users/hermes_agent" '
        '"/Users/hermes_agent/.hermes" '
        '"/Volumes/MyDrive/AgentWorkspace"'
    )
    assert result.returncode == 0, result.stderr


def test_external_volume_security_check_is_testable_without_macos() -> None:
    result = run_bash(
        f'source {shlex.quote(str(LIB))}; '
        'ar_check_external_volume_security "/Volumes/MyDrive/AgentWorkspace"'
    )
    assert result.returncode == 0, result.stderr


def test_manifest_round_trip(tmp_path: Path) -> None:
    manifest = tmp_path / "install.plist"
    result = run_bash(
        f'source {shlex.quote(str(LIB))}; '
        f'tmp=$(ar_write_manifest {str(manifest)!r} 0.1.7 admin_user hermes_agent '
        '"/Users/hermes_agent" "/Users/hermes_agent/.hermes" '
        '"/Volumes/MyDrive/AgentWorkspace" '
        '"/Library/Application Support/HermesAgent/LLM-AR" '
        '"2026-07-18T00:00:00Z"); '
        f'mv "$tmp" {str(manifest)!r}'
    )
    assert result.returncode == 0, result.stderr
    with manifest.open("rb") as handle:
        data = plistlib.load(handle)
    assert data["RuntimeUser"] == "hermes_agent"
    assert data["InstallDir"] == "/Library/Application Support/HermesAgent/LLM-AR"
    assert data["Workspace"] == "/Volumes/MyDrive/AgentWorkspace"


def test_installer_contains_required_isolation_guards() -> None:
    text = INSTALLER.read_text(encoding="utf-8")
    # ROOT_OWNER is root in production and the invoking user under TEST_NO_SUDO.
    assert 'chown -R "$ROOT_OWNER":"$ROOT_GROUP" "$INSTALL_DIR"' in text
    assert 'ROOT_OWNER="root"' in text
    assert 'chmod -R a+rX,u+w,go-w "$INSTALL_DIR"' in text
    assert 'ar_user_test_path "$RUNTIME_USER" -w "$INSTALL_DIR"' in text
    assert 'HERMES_WORKSPACE="$WORKSPACE"' in text
    assert 'ar_validate_runtime_user "$RUNTIME_USER"' in text
    assert 'ar_validate_layout_paths' in text
    assert 'ar_check_external_volume_security "$WORKSPACE"' in text
    assert r'case "\${1:-}" in' in text
    assert 'update)' in text
    assert 'MANIFEST_BACKUP' in text
    assert 'ar_exec_user_cwd' in text
    assert 'repair_managed_tree' in text
    assert 'acquire_install_lock' in text
    assert 'recover_interrupted_transaction' in text
    assert 'write_transaction committed' in text
    assert 'SHA256SUMS.txt' in text
    assert 'MANIFEST_TRACKING_ACTIVE' in text
    assert 'prepare_install_parent "$parent"' in text
    assert 'root_cmd chmod 0755 "$parent"' in text


def test_acl_tool_uses_explicit_deny_and_does_not_clear_all_acl() -> None:
    text = ACL.read_text(encoding="utf-8")
    assert " deny " in text
    assert "list,search,read" in text
    assert "file_inherit,directory_inherit" in text
    assert "chmod -RN" not in text
    assert 'chmod +a "$DENY_ENTRY"' in text
    assert 'verify_private_path_denied' in text
    assert 'ar_exec_user_cwd "$LLM_AR_RUNTIME_USER" "$LLM_AR_RUNTIME_HOME" "$LLM_AR_WORKSPACE"' in text
    assert '/bin/ls "$path"' in text



def test_runtime_commands_escape_a_removed_inherited_cwd(tmp_path: Path) -> None:
    vanished = tmp_path / "admin-only-downloads" / "extracted"
    workspace = tmp_path / "runtime workspace"
    vanished.mkdir(parents=True)
    workspace.mkdir(parents=True)
    script = (
        f'cd {shlex.quote(str(vanished))}; '
        f'rmdir {shlex.quote(str(vanished))}; '
        f'source {shlex.quote(str(LIB))}; '
        f'ar_exec_user_cwd hermes_agent /Users/hermes_agent {shlex.quote(str(workspace))} /bin/pwd'
    )
    result = run_bash(script, env={"HERMES_LLM_AR_TEST_NO_SUDO": "1"})
    assert result.returncode == 0, result.stdout + result.stderr
    assert result.stdout.strip() == str(workspace)
    assert "getcwd" not in result.stderr


def test_runtime_path_probe_escapes_a_removed_inherited_cwd(tmp_path: Path) -> None:
    vanished = tmp_path / "admin-only-downloads" / "extracted"
    target = tmp_path / "runtime readable.txt"
    vanished.mkdir(parents=True)
    target.write_text("ok", encoding="utf-8")
    script = (
        f'cd {shlex.quote(str(vanished))}; '
        f'rmdir {shlex.quote(str(vanished))}; '
        f'source {shlex.quote(str(LIB))}; '
        f'ar_user_test_path hermes_agent -r {shlex.quote(str(target))}'
    )
    result = run_bash(script, env={"HERMES_LLM_AR_TEST_NO_SUDO": "1"})
    assert result.returncode == 0, result.stdout + result.stderr
    assert "getcwd" not in result.stderr


def test_destructive_path_guard_rejects_broad_roots() -> None:
    result = run_bash(
        f'source {shlex.quote(str(LIB))}; ar_validate_destructive_path "/Users/hermes_agent"'
    )
    assert result.returncode != 0
    assert "過度寬廣" in result.stderr or "根目錄" in result.stderr




def test_workspace_path_allows_user_home() -> None:
    result = run_bash(
        f'source {shlex.quote(str(LIB))}; ar_validate_workspace_path "/Users/hermes_agent"'
    )
    assert result.returncode == 0, result.stderr


def test_workspace_path_still_rejects_users_root() -> None:
    result = run_bash(
        f'source {shlex.quote(str(LIB))}; ar_validate_workspace_path "/Users"'
    )
    assert result.returncode != 0

def test_absolute_path_guard_allows_macos_temp_folders() -> None:
    """Darwin pytest tmp_path resolves via /var/folders; must stay usable for installs."""
    for path in (
        "/var/folders/xx/yy/T/hermes-llm_ar-state",
        "/private/var/folders/xx/yy/T/hermes-llm_ar-state",
        # destructive guard requires depth >= 3 (/tmp/<a>/<b>)
        "/tmp/pytest/hermes-llm_ar-state",
        "/private/tmp/pytest/hermes-llm_ar-state",
    ):
        result = run_bash(
            f'source {shlex.quote(str(LIB))}; ar_validate_destructive_path {shlex.quote(path)}'
        )
        assert result.returncode == 0, path + "\n" + result.stderr


def test_early_preflight_failure_does_not_delete_existing_manifest(tmp_path: Path) -> None:
    state_dir = tmp_path / "Library" / "Application Support" / "HermesLLMAR"
    state_dir.mkdir(parents=True)
    manifest = state_dir / "install.plist"
    manifest.write_text("do-not-delete", encoding="utf-8")
    env = os.environ.copy()
    env.update(
        {
            "HERMES_LLM_AR_ALLOW_NON_DARWIN_TEST": "1",
            "HERMES_LLM_AR_TEST_NO_SUDO": "1",
            "HERMES_RUNTIME_USER": "bad runtime user",
            "HERMES_LLM_AR_REPORT_DIR": str(tmp_path / "reports"),
            "LLM_AR_GLOBAL_STATE_DIR": str(state_dir),
            "LLM_AR_INSTALL_MANIFEST": str(manifest),
        }
    )
    result = subprocess.run(
        [str(INSTALLER), "--non-interactive", "--skip-config"],
        cwd=ROOT,
        text=True,
        capture_output=True,
        env=env,
        check=False,
        timeout=60,
    )
    assert result.returncode != 0
    assert manifest.read_text(encoding="utf-8") == "do-not-delete"



def _recovery_env(tmp_path: Path, install_dir: Path, runtime_home: Path, state_dir: Path) -> dict[str, str]:
    workspace = tmp_path / "Volumes" / "MyDrive" / "AgentWorkspace"
    runtime_root = runtime_home / ".hermes"
    runtime_home.mkdir(parents=True, exist_ok=True)
    env = os.environ.copy()
    env.update(
        {
            "HERMES_LLM_AR_ALLOW_NON_DARWIN_TEST": "1",
            "HERMES_LLM_AR_TEST_NO_SUDO": "1",
            "HERMES_LLM_AR_TEST_STOP_AFTER_RECOVERY": "1",
            "HERMES_LLM_AR_TEST_RUNTIME_USER": "hermes_agent",
            "HERMES_LLM_AR_TEST_USER_HOME": str(runtime_home),
            "HERMES_LLM_AR_TEST_UID": "502",
            "HERMES_LLM_AR_TEST_GROUP": "staff",
            "HERMES_LLM_AR_TEST_USER_IS_ADMIN": "0",
            "HERMES_RUNTIME_USER": "hermes_agent",
            "HERMES_PROTECTED_INSTALL_DIR": str(install_dir),
            "HERMES_RUNTIME_ROOT": str(runtime_root),
            "HERMES_WORKSPACE": str(workspace),
            "HERMES_LLM_AR_REPORT_DIR": str(tmp_path / "reports"),
            "LLM_AR_GLOBAL_STATE_DIR": str(state_dir),
            "LLM_AR_INSTALL_MANIFEST": str(state_dir / "install.plist"),
        }
    )
    return env


def _write_interrupted_transaction(
    state_dir: Path,
    *,
    phase: str,
    install_dir: Path,
    backup_dir: Path,
    stage_dir: Path,
    runtime_home: Path,
) -> None:
    state_dir.mkdir(parents=True, exist_ok=True)
    runtime_root = runtime_home / ".hermes"
    workspace = runtime_home / "HermesWorkspace"
    content = "\n".join(
        [
            "Schema\tllm_ar.install.transaction.v0.2.6",
            f"Phase\t{phase}",
            f"InstallDir\t{install_dir}",
            f"BackupDir\t{backup_dir}",
            f"StageDir\t{stage_dir}",
            f"RuntimeRoot\t{runtime_root}",
            f"Workspace\t{workspace}",
            "RuntimeUser\thermes_agent",
            f"RuntimeHome\t{runtime_home}",
            f"ManifestPath\t{state_dir / 'install.plist'}",
            "RollbackDir\t",
            "StartedAt\t2026-07-18T00:00:00Z",
            "",
        ]
    )
    (state_dir / "install-transaction.tsv").write_text(content, encoding="utf-8")


def test_interrupted_prepared_phase_keeps_old_install(tmp_path: Path) -> None:
    runtime_home = tmp_path / "Users" / "hermes_agent"
    install_dir = tmp_path / "protected" / "HermesAgent"
    backup_dir = Path(str(install_dir) + ".backup-old")
    stage_dir = Path(str(install_dir) + ".stage-old")
    state_dir = tmp_path / "Library" / "Application Support" / "HermesLLMAR"
    install_dir.mkdir(parents=True)
    (install_dir / "identity.txt").write_text("old-good", encoding="utf-8")
    stage_dir.mkdir(parents=True)
    (stage_dir / "identity.txt").write_text("staged", encoding="utf-8")
    _write_interrupted_transaction(
        state_dir,
        phase="prepared",
        install_dir=install_dir,
        backup_dir=backup_dir,
        stage_dir=stage_dir,
        runtime_home=runtime_home,
    )
    result = subprocess.run(
        [str(INSTALLER), "--non-interactive", "--skip-config"],
        cwd=ROOT,
        text=True,
        capture_output=True,
        env=_recovery_env(tmp_path, install_dir, runtime_home, state_dir),
        check=False,
        timeout=60,
    )
    assert result.returncode == 0, result.stdout + result.stderr
    assert (install_dir / "identity.txt").read_text(encoding="utf-8") == "old-good"
    assert not stage_dir.exists()
    assert "既有程式尚未被替換" in result.stdout


def test_interrupted_old_backup_is_restored(tmp_path: Path) -> None:
    runtime_home = tmp_path / "Users" / "hermes_agent"
    install_dir = tmp_path / "protected" / "HermesAgent"
    backup_dir = Path(str(install_dir) + ".backup-old")
    stage_dir = Path(str(install_dir) + ".stage-old")
    state_dir = tmp_path / "Library" / "Application Support" / "HermesLLMAR"
    backup_dir.mkdir(parents=True)
    (backup_dir / "identity.txt").write_text("old-good", encoding="utf-8")
    stage_dir.mkdir(parents=True)
    _write_interrupted_transaction(
        state_dir,
        phase="old_backed_up",
        install_dir=install_dir,
        backup_dir=backup_dir,
        stage_dir=stage_dir,
        runtime_home=runtime_home,
    )
    result = subprocess.run(
        [str(INSTALLER), "--non-interactive", "--skip-config"],
        cwd=ROOT,
        text=True,
        capture_output=True,
        env=_recovery_env(tmp_path, install_dir, runtime_home, state_dir),
        check=False,
        timeout=60,
    )
    assert result.returncode == 0, result.stdout + result.stderr
    assert (install_dir / "identity.txt").read_text(encoding="utf-8") == "old-good"
    assert not backup_dir.exists()
    assert not stage_dir.exists()
    assert "已還原" in result.stdout


def test_protected_installer_transaction_simulation(tmp_path: Path) -> None:
    fake_uv = tmp_path / "fake-uv"
    fake_script = r"""#!/usr/bin/env bash
set -euo pipefail
case "${1:-}" in
  --version) echo 'uv 0.test'; exit 0 ;;
  python)
    case "${2:-}" in
      install) exit 0 ;;
      find) echo '__PYTHON__'; exit 0 ;;
    esac
    ;;
  venv)
    venv="$2"
    project="${venv%/venv}"
    mkdir -p "$venv/bin"
    cat > "$venv/bin/python" <<EOF
#!/usr/bin/env bash
export PYTHONPATH="$project${PYTHONPATH:+:$PYTHONPATH}"
exec __PYTHON__ "\$@"
EOF
    chmod +x "$venv/bin/python"
    cat > "$venv/bin/hermes" <<EOF
#!/usr/bin/env bash
echo fake-hermes
EOF
    chmod +x "$venv/bin/hermes"
    exit 0
    ;;
  sync) exit 0 ;;
  pip) exit 0 ;;
esac
echo "unsupported fake uv args: $*" >&2
exit 2
""".replace("__PYTHON__", shlex.quote(sys.executable))
    fake_uv.write_text(fake_script, encoding="utf-8")
    fake_uv.chmod(0o755)

    runtime_home = tmp_path / "Users" / "hermes_agent"
    runtime_home.mkdir(parents=True)
    (runtime_home / "Desktop").mkdir()
    install_dir = tmp_path / "protected" / "HermesAgent"
    runtime_root = runtime_home / ".hermes"
    polluted_dir = runtime_root / "cache" / "polluted"
    polluted_dir.mkdir(parents=True)
    polluted_file = polluted_dir / "root-owned-state.txt"
    polluted_file.write_text("state", encoding="utf-8")
    runtime_root.chmod(0o500)
    polluted_dir.chmod(0o500)
    polluted_file.chmod(0o400)
    workspace = tmp_path / "Volumes" / "MyDrive" / "AgentWorkspace"
    state_dir = tmp_path / "Library" / "Application Support" / "HermesLLMAR"
    report_dir = tmp_path / "reports"

    env = os.environ.copy()
    env.update(
        {
            "HERMES_LLM_AR_ALLOW_NON_DARWIN_TEST": "1",
            "HERMES_LLM_AR_TEST_NO_SUDO": "1",
            "HERMES_LLM_AR_TEST_RUNTIME_USER": "hermes_agent",
            "HERMES_LLM_AR_TEST_USER_HOME": str(runtime_home),
            "HERMES_LLM_AR_TEST_UID": "502",
            "HERMES_LLM_AR_TEST_GROUP": "staff",
            "HERMES_LLM_AR_TEST_USER_IS_ADMIN": "0",
            "HERMES_LLM_AR_UV_BIN": str(fake_uv),
            "HERMES_RUNTIME_USER": "hermes_agent",
            "HERMES_PROTECTED_INSTALL_DIR": str(install_dir),
            "HERMES_RUNTIME_ROOT": str(runtime_root),
            "HERMES_WORKSPACE": str(workspace),
            "HERMES_LLM_AR_SKIP_CONFIG": "1",
            "HERMES_LLM_AR_REPORT_DIR": str(report_dir),
            "LLM_AR_GLOBAL_STATE_DIR": str(state_dir),
            "LLM_AR_INSTALL_MANIFEST": str(state_dir / "install.plist"),
        }
    )
    result = subprocess.run(
        [str(INSTALLER), "--non-interactive", "--skip-config"],
        cwd=ROOT,
        text=True,
        capture_output=True,
        env=env,
        check=False,
        timeout=120,
    )
    assert result.returncode == 0, result.stdout + result.stderr
    assert (install_dir / "bin" / "hermes-protected").is_file()
    assert (install_dir.parent.stat().st_mode & 0o777) == 0o755
    assert (runtime_root / "bin" / "hermes").is_file()
    assert workspace.is_dir()
    assert (runtime_root.stat().st_mode & 0o777) == 0o700
    assert (polluted_dir.stat().st_mode & 0o777) == 0o700
    assert (polluted_file.stat().st_mode & 0o777) == 0o600
    polluted_file.write_text("runtime-writable", encoding="utf-8")
    manifest = state_dir / "install.plist"
    assert manifest.is_file()
    with manifest.open("rb") as handle:
        data = plistlib.load(handle)
    assert data["RuntimeUser"] == "hermes_agent"
    assert data["InstallDir"] == str(install_dir)
    assert data["RuntimeRoot"] == str(runtime_root)
    assert data["Workspace"] == str(workspace)
    assert "安裝完成" in result.stdout

    # 0.2.8 regression: an older cleanup may have moved the former global
    # install record into Legacy_Quarantine while leaving the protected
    # LLM-AR program and Runtime Gateway/data intact. Repair/Update must recover
    # the trusted topology instead of forcing a fresh install.
    quarantine = install_dir.parent / "Legacy_Quarantine" / "cleanup-case" / "programs" / "HermesLLMAR"
    quarantine.parent.mkdir(parents=True)
    state_dir.rename(quarantine)
    new_state = install_dir.parent / "LLM-AR-State"
    repair_env = dict(env)
    repair_env.update({
        "LLM_AR_GLOBAL_STATE_DIR": str(new_state),
        "LLM_AR_INSTALL_MANIFEST": str(new_state / "install.plist"),
        "HERMES_LLM_AR_TEST_STOP_AFTER_RECOVERY": "1",
    })
    repaired = subprocess.run(
        [str(INSTALLER), "--non-interactive", "--skip-config", "--repair-update"],
        cwd=ROOT,
        text=True,
        capture_output=True,
        env=repair_env,
        check=False,
        timeout=120,
    )
    assert repaired.returncode == 0, repaired.stdout + repaired.stderr
    assert "已從可信任紀錄復原既有拓撲" in repaired.stdout
    assert "修復／更新無法驗證既有拓撲" not in repaired.stdout


def test_failed_install_restores_runtime_entrypoints(tmp_path: Path) -> None:
    fake_uv = tmp_path / "fake-uv"
    fake_script = r"""#!/usr/bin/env bash
set -euo pipefail
case "${1:-}" in
  --version) echo 'uv 0.test'; exit 0 ;;
  python)
    case "${2:-}" in
      install) exit 0 ;;
      find) echo '__PYTHON__'; exit 0 ;;
    esac
    ;;
  venv)
    venv="$2"
    project="${venv%/venv}"
    mkdir -p "$venv/bin"
    cat > "$venv/bin/python" <<EOF
#!/usr/bin/env bash
export PYTHONPATH="$project${PYTHONPATH:+:$PYTHONPATH}"
exec __PYTHON__ "\$@"
EOF
    chmod +x "$venv/bin/python"
    cat > "$venv/bin/hermes" <<EOF
#!/usr/bin/env bash
echo fake-hermes
EOF
    chmod +x "$venv/bin/hermes"
    exit 0
    ;;
  sync) exit 0 ;;
  pip) exit 0 ;;
esac
exit 2
""".replace("__PYTHON__", shlex.quote(sys.executable))
    fake_uv.write_text(fake_script, encoding="utf-8")
    fake_uv.chmod(0o755)

    runtime_home = tmp_path / "Users" / "hermes_agent"
    desktop = runtime_home / "Desktop"
    runtime_root = runtime_home / ".hermes"
    (runtime_root / "bin").mkdir(parents=True)
    desktop.mkdir(parents=True)
    old_wrapper = runtime_root / "bin" / "hermes"
    old_profile = runtime_home / ".zprofile"
    old_desktop = desktop / "Start_Hermes_LLM_AR.command"
    old_wrapper.write_text("old-wrapper\n", encoding="utf-8")
    old_profile.write_text("old-profile\n", encoding="utf-8")
    old_desktop.write_text("old-desktop\n", encoding="utf-8")
    old_wrapper.chmod(0o755)
    old_desktop.chmod(0o755)

    install_dir = tmp_path / "protected" / "LLM-AR"
    workspace = tmp_path / "Volumes" / "MyDrive" / "AgentWorkspace"
    state_dir = tmp_path / "Library" / "Application Support" / "HermesLLMAR"
    report_dir = tmp_path / "reports"
    env = os.environ.copy()
    env.update(
        {
            "HERMES_LLM_AR_ALLOW_NON_DARWIN_TEST": "1",
            "HERMES_LLM_AR_TEST_NO_SUDO": "1",
            "HERMES_LLM_AR_TEST_FAIL_AFTER_RUNTIME_ARTIFACTS": "1",
            "HERMES_LLM_AR_TEST_RUNTIME_USER": "hermes_agent",
            "HERMES_LLM_AR_TEST_USER_HOME": str(runtime_home),
            "HERMES_LLM_AR_TEST_UID": "502",
            "HERMES_LLM_AR_TEST_GROUP": "staff",
            "HERMES_LLM_AR_TEST_USER_IS_ADMIN": "0",
            "HERMES_LLM_AR_UV_BIN": str(fake_uv),
            "HERMES_RUNTIME_USER": "hermes_agent",
            "HERMES_PROTECTED_INSTALL_DIR": str(install_dir),
            "HERMES_RUNTIME_ROOT": str(runtime_root),
            "HERMES_WORKSPACE": str(workspace),
            "HERMES_LLM_AR_SKIP_CONFIG": "1",
            "HERMES_LLM_AR_REPORT_DIR": str(report_dir),
            "LLM_AR_GLOBAL_STATE_DIR": str(state_dir),
            "LLM_AR_INSTALL_MANIFEST": str(state_dir / "install.plist"),
        }
    )
    result = subprocess.run(
        [str(INSTALLER), "--non-interactive", "--skip-config"],
        cwd=ROOT,
        text=True,
        capture_output=True,
        env=env,
        check=False,
        timeout=120,
    )
    assert result.returncode != 0
    assert old_wrapper.read_text(encoding="utf-8") == "old-wrapper\n"
    assert old_profile.read_text(encoding="utf-8") == "old-profile\n"
    assert old_desktop.read_text(encoding="utf-8") == "old-desktop\n"
    assert not install_dir.exists()
    assert not (state_dir / "install.plist").exists()
    assert "正在還原 Runtime 啟動入口與 Shell 設定" in result.stdout
