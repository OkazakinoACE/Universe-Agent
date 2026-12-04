#!/usr/bin/env bash
# ua-tool-license: PolyForm-Noncommercial-1.2.0
# Copyright (c) 2026 Jimmy Yang。本工具由 Jimmy Yang 編寫，納入 Universe Agent。授權：PolyForm Noncommercial 1.2.0。
set -euo pipefail
LLM_AR_REPAIR_UPDATE=0
for _arg in "$@"; do [ "$_arg" = "--repair-update" ] && LLM_AR_REPAIR_UPDATE=1; done
umask 077

SOURCE_DIR="${HERMES_LLM_AR_SOURCE_DIR:-$(cd "$(dirname "$0")/.." && pwd)}"
LIB="$SOURCE_DIR/tools/protected_layout_lib.sh"
[ -f "$LIB" ] || { echo "找不到：$LIB"; exit 1; }
# shellcheck source=/dev/null
. "$LIB"

VERSION="0.3.4"
DEFAULT_INSTALL_DIR="/Library/Application Support/HermesAgent/LLM-AR"
DEFAULT_INSTALL_PARENT="$(dirname "$DEFAULT_INSTALL_DIR")"
ADMIN_USER="$(/usr/bin/id -un)"
STAMP="$(date +%Y%m%d_%H%M%S)"
NON_INTERACTIVE=0
REPAIR_ONLY=0
SKIP_CONFIG="${HERMES_LLM_AR_SKIP_CONFIG:-0}"
RUNTIME_USER="${HERMES_RUNTIME_USER:-}"
INSTALL_DIR="${HERMES_PROTECTED_INSTALL_DIR:-}"
RUNTIME_ROOT="${HERMES_RUNTIME_ROOT:-}"
WORKSPACE="${HERMES_WORKSPACE:-}"
REPORT_DIR="${HERMES_LLM_AR_REPORT_DIR:-$HOME/Documents/Hermes_LLM_AR_Reports}"
LOG_FILE="$REPORT_DIR/install_protected_${STAMP}.log"
# Overridden to the invoking user when HERMES_LLM_AR_TEST_NO_SUDO=1.
ROOT_OWNER="root"
ROOT_GROUP="wheel"
TRUSTED_ROOT_UID=0
if [ "${HERMES_LLM_AR_TEST_NO_SUDO:-0}" = "1" ]; then
    TRUSTED_ROOT_UID="$(/usr/bin/id -u)"
fi
BACKUP_DIR=""
UV_TEMP=""
INSTALL_MUTATED=0
MANIFEST_BACKUP=""
MANIFEST_EXISTED=0
MANIFEST_TRACKING_ACTIVE=0
RUNTIME_WRAPPER_BACKUP=""
RUNTIME_WRAPPER_EXISTED=0
ZPROFILE_BACKUP=""
ZPROFILE_EXISTED=0
DESKTOP_LAUNCHER_BACKUP=""
DESKTOP_LAUNCHER_EXISTED=0
RUNTIME_ARTIFACTS_MUTATED=0
REPAIR_MANAGED_PERMISSIONS="${HERMES_LLM_AR_REPAIR_MANAGED_PERMISSIONS:-1}"
VERIFY_SOURCE_INTEGRITY="${HERMES_LLM_AR_VERIFY_SOURCE_INTEGRITY:-1}"
TEMP_ROOT=""
STAGE_DIR=""
LOCK_DIR=""
LOCK_ACQUIRED=0
TXN_FILE=""
TXN_ACTIVE=0
TXN_ROLLBACK_DIR=""
CONFIG_BACKUP=""
CONFIG_EXISTED=0
DEFER_MARKER_BACKUP=""
DEFER_MARKER_EXISTED=0
MODEL_STATUS_BACKUP=""
MODEL_STATUS_EXISTED=0
CONFIG_MUTATED=0
EXISTING_MANIFEST_VALID=0
GLOBAL_STATE_SYMLINK_DETECTED=0
MANIFEST_UNTRUSTED_DETECTED=0
# Legacy 0.2.5 migration support.  The retired architecture tag is assembled
# at runtime so it is not retained as product branding in this package.
LEGACY_TAG="M2""AB"
LEGACY_GLOBAL_STATE_DIR="/Library/Application Support/Hermes${LEGACY_TAG}"
LEGACY_INSTALL_MANIFEST="$LEGACY_GLOBAL_STATE_DIR/install.plist"
PREVIOUS_LLM_AR_STATE_DIR="/Library/Application Support/HermesLLMAR"
PREVIOUS_LLM_AR_INSTALL_MANIFEST="$PREVIOUS_LLM_AR_STATE_DIR/install.plist"
RECOVERED_TOPOLOGY=0
RECOVERED_MANIFEST_SOURCE=""
LEGACY_INSTALL_DIR=""
LEGACY_MIGRATION=0
REQUESTED_INSTALL_DIR="$INSTALL_DIR"

usage() {
    cat <<'USAGE'
LLM_AR.command options:
  --non-interactive
  --repair-update
  --runtime-user USER
  --install-dir ABSOLUTE_PATH
  --runtime-root ABSOLUTE_PATH
  --workspace ABSOLUTE_PATH
  --skip-config
  --no-repair-managed-permissions
  --skip-integrity-check
USAGE
}

while [ "$#" -gt 0 ]; do
    case "$1" in
        --non-interactive) NON_INTERACTIVE=1 ;;
        --repair-update) REPAIR_ONLY=1 ;;
        --runtime-user) shift; RUNTIME_USER="${1:-}" ;;
        --install-dir) shift; INSTALL_DIR="${1:-}" ;;
        --runtime-root) shift; RUNTIME_ROOT="${1:-}" ;;
        --workspace) shift; WORKSPACE="${1:-}" ;;
        --skip-config) SKIP_CONFIG=1 ;;
        --no-repair-managed-permissions) REPAIR_MANAGED_PERMISSIONS=0 ;;
        --skip-integrity-check) VERIFY_SOURCE_INTEGRITY=0 ;;
        -h|--help) usage; exit 0 ;;
        *) echo "未知參數：$1"; usage; exit 2 ;;
    esac
    shift
done

REQUESTED_INSTALL_DIR="${INSTALL_DIR:-}"
RECOVERY_INSTALL_DIR="${REQUESTED_INSTALL_DIR:-$DEFAULT_INSTALL_DIR}"
RECOVERY_INSTALL_PARENT="$(dirname "$RECOVERY_INSTALL_DIR")"

mkdir -p "$REPORT_DIR"
exec > >(tee -a "$LOG_FILE") 2>&1

say() { printf '\n==> %s\n' "$*"; }
fail() { echo "錯誤：$*"; exit 1; }

root_cmd() {
    if [ "${HERMES_LLM_AR_TEST_NO_SUDO:-0}" = "1" ]; then
        "$@"
    else
        /usr/bin/sudo "$@"
    fi
}

runtime_cmd() {
    # Never inherit the administrator's Downloads/extracted-ZIP cwd when
    # dropping to the Runtime account. Start sudo from / and chdir to the
    # managed Workspace before the real command is exec'd.
    ar_exec_user_cwd "$RUNTIME_USER" "$RUNTIME_HOME" "$WORKSPACE" \
        /usr/bin/env -u PYTHONPATH -u PYTHONHOME \
        HOME="$RUNTIME_HOME" USER="$RUNTIME_USER" LOGNAME="$RUNTIME_USER" \
        HERMES_HOME="$RUNTIME_ROOT" HERMES_INSTALL_DIR="$INSTALL_DIR" \
        HERMES_WORKSPACE="$WORKSPACE" HERMES_DISABLE_LAZY_INSTALLS=1 \
        PYTHONNOUSERSITE=1 \
        LLM_AR_DOCTOR_ALLOW_MISSING_CONFIG="${LLM_AR_DOCTOR_ALLOW_MISSING_CONFIG:-0}" \
        "$@"
}


safe_root_rm_tree() {
    local path="$1" label="$2"
    ar_validate_destructive_path "$path" || return 1
    ar_refuse_symlink_root "$path" "$label" || return 1
    root_cmd rm -rf "$path"
}

prepare_install_parent() {
    local parent="$1"
    ar_validate_absolute_path "$parent" || return 1
    if root_cmd test -L "$parent"; then
        fail "受保護程式父目錄不可為符號連結：$parent"
    fi
    if ! root_cmd test -e "$parent"; then
        root_cmd install -d -o "$ROOT_OWNER" -g "$ROOT_GROUP" -m 0755 "$parent"
    fi
    root_cmd test -d "$parent" || fail "受保護程式父路徑不是目錄：$parent"

    # The default HermesAgent container is installer-owned. A prior failed run
    # under umask 077 may have left it as root:wheel 0700, which makes the
    # protected LLM A.R. tree unreadable even when LLM A.R. itself is correctly 0755.
    if [ "$parent" = "$DEFAULT_INSTALL_PARENT" ]; then
        if [ "$(uname -s)" = "Darwin" ]; then
            root_cmd /usr/bin/chflags nouchg,noschg "$parent" 2>/dev/null || true
            root_cmd /bin/chmod -N "$parent" 2>/dev/null || true
        fi
        root_cmd chown "$ROOT_OWNER":"$ROOT_GROUP" "$parent"
        root_cmd chmod 0755 "$parent"
    fi

    ar_user_test_path "$RUNTIME_USER" -x "$parent" || \
        fail "Runtime 帳號無法穿越受保護程式父目錄：${parent}。請確認每一層父目錄允許讀取／穿越。"
}

refresh_loaded_runtime_gateway() {
    local uid launch_agents plist label domain found=0
    [ "$(uname -s)" = "Darwin" ] || return 0
    [ "${HERMES_LLM_AR_TEST_NO_SUDO:-0}" != "1" ] || return 0
    uid="$(/usr/bin/id -u "$RUNTIME_USER" 2>/dev/null || true)"
    [ -n "$uid" ] || return 0
    domain="gui/$uid"
    if ! root_cmd /bin/launchctl print "$domain" >/dev/null 2>&1; then
        echo "INFO: Runtime 使用者目前沒有 GUI 登入工作階段；Telegram Gateway 將在下次登入後由 launchd 啟動，或可執行 hermes gateway restart。"
        return 0
    fi
    launch_agents="$RUNTIME_HOME/Library/LaunchAgents"
    [ -d "$launch_agents" ] || return 0
    for plist in "$launch_agents"/ai.hermes.gateway*.plist; do
        [ -f "$plist" ] || continue
        [ ! -L "$plist" ] || { echo "警告：略過符號連結 Gateway plist：$plist"; continue; }
        label="$(/usr/bin/plutil -extract Label raw -o - "$plist" 2>/dev/null || true)"
        case "$label" in
            ai.hermes.gateway*) ;;
            *) continue ;;
        esac
        if root_cmd /bin/launchctl print "$domain/$label" >/dev/null 2>&1; then
            found=1
            if root_cmd /bin/launchctl kickstart -k "$domain/$label"; then
                echo "PASS: 已重新啟動既有 Hermes Gateway：$label"
            else
                echo "警告：無法自動重新啟動 ${label}；請登入 Runtime 帳號後執行 hermes gateway restart。"
            fi
        fi
    done
    [ "$found" -eq 1 ] || echo "INFO: 未發現已載入的 Hermes Gateway；需要時請在 Runtime 帳號執行 hermes gateway install --start-now。"
}

write_transaction() {
    local phase="$1" tmp
    [ -n "$TXN_FILE" ] || return 0
    tmp="$TEMP_ROOT/install-transaction.tsv"
    {
        printf 'Schema\t%s\n' 'llm_ar.install.transaction.v0.2.8'
        printf 'Phase\t%s\n' "$phase"
        printf 'InstallDir\t%s\n' "$INSTALL_DIR"
        printf 'BackupDir\t%s\n' "$BACKUP_DIR"
        printf 'StageDir\t%s\n' "$STAGE_DIR"
        printf 'RuntimeRoot\t%s\n' "$RUNTIME_ROOT"
        printf 'Workspace\t%s\n' "$WORKSPACE"
        printf 'RuntimeUser\t%s\n' "$RUNTIME_USER"
        printf 'RuntimeHome\t%s\n' "$RUNTIME_HOME"
        printf 'ManifestPath\t%s\n' "$LLM_AR_INSTALL_MANIFEST"
        printf 'RollbackDir\t%s\n' "$TXN_ROLLBACK_DIR"
        printf 'StartedAt\t%s\n' "$(date -u +%Y-%m-%dT%H:%M:%SZ)"
    } > "$tmp"
    root_cmd install -o "$ROOT_OWNER" -g "$ROOT_GROUP" -m 0600 "$tmp" "$TXN_FILE"
    TXN_ACTIVE=1
}

transaction_value() {
    local key="$1" file="$2"
    /usr/bin/awk -F '\t' -v key="$key" '$1 == key {sub(/^[^\t]*\t/, ""); print; exit}' "$file"
}

manifest_preflight_is_trusted() {
    local manifest="$1" state_dir="$2" file_owner file_mode dir_owner dir_mode
    if [ "$(uname -s)" != "Darwin" ]; then
        return 0
    fi
    file_owner="$(root_cmd /usr/bin/stat -f '%u' "$manifest" 2>/dev/null || true)"
    file_mode="$(root_cmd /usr/bin/stat -f '%Lp' "$manifest" 2>/dev/null || true)"
    dir_owner="$(root_cmd /usr/bin/stat -f '%u' "$state_dir" 2>/dev/null || true)"
    dir_mode="$(root_cmd /usr/bin/stat -f '%Lp' "$state_dir" 2>/dev/null || true)"
    [ "$file_owner" = "$TRUSTED_ROOT_UID" ] && [ "$dir_owner" = "$TRUSTED_ROOT_UID" ] || return 1
    [ -n "$file_mode" ] && [ -n "$dir_mode" ] || return 1
    [ $((8#$file_mode & 8#022)) -eq 0 ] && [ $((8#$dir_mode & 8#022)) -eq 0 ]
}


load_manifest_via_root() {
    local manifest="$1" copy
    copy="$TEMP_ROOT/recovered-install-$STAMP-$$.plist"
    root_cmd cat "$manifest" > "$copy" || return 1
    chmod 0600 "$copy"
    ar_load_manifest "$copy"
}

loaded_topology_is_safe() {
    local expected_home
    [ -n "${LLM_AR_RUNTIME_USER:-}" ] || return 1
    [ -n "${LLM_AR_RUNTIME_ROOT:-}" ] || return 1
    [ -n "${LLM_AR_WORKSPACE:-}" ] || return 1
    [ -n "${LLM_AR_INSTALL_DIR:-}" ] || return 1
    ar_validate_runtime_user "$LLM_AR_RUNTIME_USER" >/dev/null 2>&1 || return 1
    expected_home="$(ar_user_home "$LLM_AR_RUNTIME_USER" 2>/dev/null || true)"
    [ -n "$expected_home" ] && [ "$LLM_AR_RUNTIME_HOME" = "$expected_home" ] || return 1
    ar_validate_absolute_path "$LLM_AR_RUNTIME_ROOT" >/dev/null 2>&1 || return 1
    ar_validate_absolute_path "$LLM_AR_WORKSPACE" >/dev/null 2>&1 || return 1
    ar_validate_absolute_path "$LLM_AR_INSTALL_DIR" >/dev/null 2>&1 || return 1
    ar_validate_layout_paths "$LLM_AR_INSTALL_DIR" "$LLM_AR_RUNTIME_HOME" \
        "$LLM_AR_RUNTIME_ROOT" "$LLM_AR_WORKSPACE" >/dev/null 2>&1 || return 1
    case "$LLM_AR_INSTALL_DIR" in
        "$RECOVERY_INSTALL_DIR"|"$DEFAULT_INSTALL_DIR"|"/Library/Application Support/HermesAgent/"*) ;;
        *) return 1 ;;
    esac
    return 0
}

protected_current_install_is_trusted() {
    local owner mode manifest_owner manifest_mode
    if [ "$(uname -s)" != "Darwin" ]; then
        root_cmd test -d "$RECOVERY_INSTALL_DIR" || return 1
        root_cmd test ! -L "$RECOVERY_INSTALL_DIR" || return 1
        root_cmd test -f "$RECOVERY_INSTALL_DIR/LLM_AR_MANIFEST.json" || return 1
        root_cmd /usr/bin/python3 - "$RECOVERY_INSTALL_DIR/LLM_AR_MANIFEST.json" <<'PY_TRUST_TEST_MANIFEST' >/dev/null 2>&1
import json,sys
with open(sys.argv[1],encoding='utf-8') as f: data=json.load(f)
assert data.get('architecture_name') == 'LLM A.R.'
import re
version=str(data.get('architecture_version') or data.get('ar_version') or '')
assert re.fullmatch(r'0\.(?:2\.\d+|3(?:\.\d+)?)', version)
PY_TRUST_TEST_MANIFEST
        return $?
    fi
    root_cmd test -d "$RECOVERY_INSTALL_DIR" || return 1
    root_cmd test ! -L "$RECOVERY_INSTALL_DIR" || return 1
    root_cmd test -f "$RECOVERY_INSTALL_DIR/LLM_AR_MANIFEST.json" || return 1
    owner="$(root_cmd /usr/bin/stat -f '%u' "$RECOVERY_INSTALL_DIR" 2>/dev/null || true)"
    mode="$(root_cmd /usr/bin/stat -f '%Lp' "$RECOVERY_INSTALL_DIR" 2>/dev/null || true)"
    manifest_owner="$(root_cmd /usr/bin/stat -f '%u' "$RECOVERY_INSTALL_DIR/LLM_AR_MANIFEST.json" 2>/dev/null || true)"
    manifest_mode="$(root_cmd /usr/bin/stat -f '%Lp' "$RECOVERY_INSTALL_DIR/LLM_AR_MANIFEST.json" 2>/dev/null || true)"
    [ "$owner" = "$TRUSTED_ROOT_UID" ] && [ "$manifest_owner" = "$TRUSTED_ROOT_UID" ] || return 1
    [ -n "$mode" ] && [ -n "$manifest_mode" ] || return 1
    [ $((8#$mode & 8#022)) -eq 0 ] && [ $((8#$manifest_mode & 8#022)) -eq 0 ] || return 1
    root_cmd /usr/bin/python3 - "$RECOVERY_INSTALL_DIR/LLM_AR_MANIFEST.json" <<'PY_TRUST_MANIFEST' >/dev/null 2>&1
import json,sys
with open(sys.argv[1],encoding='utf-8') as f:
    data=json.load(f)
assert data.get('architecture_name') == 'LLM A.R.'
version=str(data.get('architecture_version') or data.get('ar_version') or '')
import re
assert re.fullmatch(r'0\.(?:2\.\d+|3(?:\.\d+)?)', version)
PY_TRUST_MANIFEST
}

recover_from_manifest_candidates() {
    local candidate state_dir found=""
    for candidate in "$LLM_AR_INSTALL_MANIFEST" "$PREVIOUS_LLM_AR_INSTALL_MANIFEST" "$LEGACY_INSTALL_MANIFEST"; do
        if root_cmd test -f "$candidate"; then
            state_dir="$(dirname "$candidate")"
            if manifest_preflight_is_trusted "$candidate" "$state_dir" && \
               load_manifest_via_root "$candidate" >/dev/null 2>&1 && \
               loaded_topology_is_safe; then
                found="$candidate"
                break
            fi
        fi
    done
    if [ -z "$found" ]; then
        candidate="$(root_cmd find "$RECOVERY_INSTALL_PARENT/Legacy_Quarantine" \
            -type f -path '*/programs/HermesLLMAR/install.plist' -print 2>/dev/null | \
            /usr/bin/sort | /usr/bin/tail -n 1 || true)"
        if [ -n "$candidate" ]; then
            state_dir="$(dirname "$candidate")"
            if manifest_preflight_is_trusted "$candidate" "$state_dir" && \
               load_manifest_via_root "$candidate" >/dev/null 2>&1 && \
               loaded_topology_is_safe; then
                found="$candidate"
            fi
        fi
    fi
    if [ -z "$found" ]; then
        candidate="$(root_cmd find "$RECOVERY_INSTALL_PARENT/Legacy_Quarantine" \
            -type f -path "*/programs/Hermes${LEGACY_TAG}/install.plist" -print 2>/dev/null | \
            /usr/bin/sort | /usr/bin/tail -n 1 || true)"
        if [ -n "$candidate" ]; then
            state_dir="$(dirname "$candidate")"
            if manifest_preflight_is_trusted "$candidate" "$state_dir" && \
               load_manifest_via_root "$candidate" >/dev/null 2>&1 && \
               loaded_topology_is_safe; then
                found="$candidate"
            fi
        fi
    fi
    [ -n "$found" ] || return 1
    EXISTING_MANIFEST_VALID=1
    RECOVERED_TOPOLOGY=1
    RECOVERED_MANIFEST_SOURCE="$found"
    RUNTIME_USER="${RUNTIME_USER:-$LLM_AR_RUNTIME_USER}"
    RUNTIME_ROOT="${RUNTIME_ROOT:-$LLM_AR_RUNTIME_ROOT}"
    WORKSPACE="${WORKSPACE:-$LLM_AR_WORKSPACE}"
    if [ "$LLM_AR_INSTALL_DIR" = "$RECOVERY_INSTALL_DIR" ] || [ "$LLM_AR_INSTALL_DIR" = "$DEFAULT_INSTALL_DIR" ]; then
        INSTALL_DIR="${INSTALL_DIR:-$RECOVERY_INSTALL_DIR}"
    else
        LEGACY_MIGRATION=1
        LEGACY_INSTALL_DIR="$LLM_AR_INSTALL_DIR"
        INSTALL_DIR="${REQUESTED_INSTALL_DIR:-$DEFAULT_INSTALL_DIR}"
    fi
    echo "已從可信任紀錄復原既有拓撲：$found"
    return 0
}

recover_from_gateway_plist() {
    local plist copy candidate_home candidate_user expected_home program home_env workspace_env
    protected_current_install_is_trusted || return 1
    plist="$(root_cmd find /Users -maxdepth 4 -type f -path '*/Library/LaunchAgents/ai.hermes.gateway.plist' -print 2>/dev/null | /usr/bin/head -n 1 || true)"
    [ -n "$plist" ] || return 1
    copy="$TEMP_ROOT/recovered-gateway.plist"
    root_cmd cat "$plist" > "$copy" || return 1
    candidate_home="$(dirname "$(dirname "$(dirname "$plist")")")"
    candidate_user="$(basename "$candidate_home")"
    ar_validate_runtime_user "$candidate_user" >/dev/null 2>&1 || return 1
    expected_home="$(ar_user_home "$candidate_user" 2>/dev/null || true)"
    [ "$candidate_home" = "$expected_home" ] || return 1
    program="$(/usr/bin/plutil -extract ProgramArguments.0 raw -o - "$copy" 2>/dev/null || /usr/bin/plutil -extract Program raw -o - "$copy" 2>/dev/null || true)"
    [ "$program" = "$RECOVERY_INSTALL_DIR/venv/bin/python" ] || return 1
    /usr/bin/plutil -p "$copy" 2>/dev/null | /usr/bin/grep -q 'hermes_cli.main' || return 1
    /usr/bin/plutil -p "$copy" 2>/dev/null | /usr/bin/grep -q 'gateway' || return 1
    home_env="$(/usr/bin/plutil -extract EnvironmentVariables.HERMES_HOME raw -o - "$copy" 2>/dev/null || true)"
    workspace_env="$(/usr/bin/plutil -extract EnvironmentVariables.HERMES_WORKSPACE raw -o - "$copy" 2>/dev/null || true)"
    [ -n "$home_env" ] || home_env="$expected_home/.hermes"
    [ -n "$workspace_env" ] || workspace_env="$expected_home/HermesWorkspace"
    ar_validate_absolute_path "$home_env" >/dev/null 2>&1 || return 1
    ar_validate_absolute_path "$workspace_env" >/dev/null 2>&1 || return 1
    ar_path_is_within "$home_env" "$expected_home" || return 1
    root_cmd test -f "$home_env/config.yaml" || return 1
    root_cmd "$RECOVERY_INSTALL_DIR/venv/bin/python" - "$home_env/config.yaml" <<'PY_TRUST_CONFIG' >/dev/null 2>&1
import sys,yaml
with open(sys.argv[1],encoding='utf-8') as f:
    data=yaml.safe_load(f) or {}
ctx=((data.get('context') or {}).get('llm_ar') or {})
assert str(ctx.get('event_controller_version') or '').startswith('0.2.')
PY_TRUST_CONFIG
    EXISTING_MANIFEST_VALID=1
    RECOVERED_TOPOLOGY=1
    RECOVERED_MANIFEST_SOURCE="$plist"
    RUNTIME_USER="${RUNTIME_USER:-$candidate_user}"
    INSTALL_DIR="${INSTALL_DIR:-$RECOVERY_INSTALL_DIR}"
    RUNTIME_ROOT="${RUNTIME_ROOT:-$home_env}"
    WORKSPACE="${WORKSPACE:-$workspace_env}"
    echo "已由受保護程式與 Gateway 定義重建既有拓撲：$plist"
    return 0
}

transaction_file_is_trusted() {
    local file="$1" owner mode
    if [ "$(uname -s)" != "Darwin" ]; then
        return 0
    fi
    owner="$(root_cmd /usr/bin/stat -f '%u' "$file" 2>/dev/null || true)"
    mode="$(root_cmd /usr/bin/stat -f '%Lp' "$file" 2>/dev/null || true)"
    [ "$owner" = "$TRUSTED_ROOT_UID" ] || return 1
    [ -n "$mode" ] || return 1
    [ $((8#$mode & 8#022)) -eq 0 ]
}

restore_interrupted_file() {
    local rollback_dir="$1" key="$2" target="$3" owner="$4" group="$5" mode="$6"
    if root_cmd test -f "$rollback_dir/${key}.existed" && root_cmd test -f "$rollback_dir/$key"; then
        root_cmd rm -f "$target" 2>/dev/null || true
        root_cmd install -o "$owner" -g "$group" -m "$mode" "$rollback_dir/$key" "$target"
    elif root_cmd test -f "$rollback_dir/${key}.absent"; then
        root_cmd rm -f "$target" 2>/dev/null || true
    fi
}

restore_interrupted_metadata() {
    local rollback_dir="$1" old_manifest="$2" old_runtime_user="$3"
    local old_runtime_home="$4" old_runtime_root="$5" old_group
    [ -n "$rollback_dir" ] || return 0
    ar_validate_destructive_path "$rollback_dir" >/dev/null 2>&1 || return 0
    ar_path_is_within "$rollback_dir" "$LLM_AR_GLOBAL_STATE_DIR" || return 0
    root_cmd test -d "$rollback_dir" || return 0

    if [ -n "$old_manifest" ] && ar_validate_absolute_path "$old_manifest" >/dev/null 2>&1 && \
       ar_path_is_within "$old_manifest" "$LLM_AR_GLOBAL_STATE_DIR"; then
        restore_interrupted_file "$rollback_dir" manifest.plist "$old_manifest" root "$ROOT_GROUP" 0644
    fi

    if ! ar_validate_runtime_user "$old_runtime_user" >/dev/null 2>&1; then
        echo "警告：舊 Runtime 帳號已不存在，略過使用者檔案自動還原。"
        return 0
    fi
    old_group="$(ar_user_group "$old_runtime_user")"
    ar_validate_absolute_path "$old_runtime_home" >/dev/null 2>&1 || return 0
    ar_validate_destructive_path "$old_runtime_root" >/dev/null 2>&1 || return 0
    if root_cmd test -L "$old_runtime_home" || root_cmd test -L "$old_runtime_root"; then
        echo "警告：舊 Runtime 路徑是符號連結，略過使用者檔案自動還原。"
        return 0
    fi
    root_cmd install -d -o "$old_runtime_user" -g "$old_group" -m 0700 "$old_runtime_root/bin"
    restore_interrupted_file "$rollback_dir" runtime-hermes "$old_runtime_root/bin/hermes" \
        "$old_runtime_user" "$old_group" 0755
    restore_interrupted_file "$rollback_dir" zprofile "$old_runtime_home/.zprofile" \
        "$old_runtime_user" "$old_group" 0644
    if root_cmd test -d "$old_runtime_home/Desktop"; then
        restore_interrupted_file "$rollback_dir" desktop-launcher \
            "$old_runtime_home/Desktop/Start_Hermes_LLM_AR.command" \
            "$old_runtime_user" "$old_group" 0755
    fi
    restore_interrupted_file "$rollback_dir" config.yaml "$old_runtime_root/config.yaml" \
        "$old_runtime_user" "$old_group" 0600
    restore_interrupted_file "$rollback_dir" deferred-marker \
        "$old_runtime_root/.ar_model_setup_deferred" \
        "$old_runtime_user" "$old_group" 0600
    restore_interrupted_file "$rollback_dir" model-status \
        "$old_runtime_root/.ar_model_setup_status.json" \
        "$old_runtime_user" "$old_group" 0600
}

recover_interrupted_transaction() {
    local copy phase old_install old_backup old_stage old_rollback old_manifest
    local old_runtime_user old_runtime_home old_runtime_root recovery_dir
    local install_exists=0 backup_exists=0 stage_exists=0
    [ -n "$TXN_FILE" ] || return 0
    if ! root_cmd test -f "$TXN_FILE"; then
        return 0
    fi

    say "偵測並處理上次中斷的安裝交易"
    recovery_dir="$LLM_AR_GLOBAL_STATE_DIR/recovery/interrupted-${STAMP}-$$"
    root_cmd install -d -o "$ROOT_OWNER" -g "$ROOT_GROUP" -m 0700 "$recovery_dir"
    if ! transaction_file_is_trusted "$TXN_FILE"; then
        echo "警告：舊交易紀錄不是可信任的 root 唯讀檔案；只封存，不依其內容搬動任何路徑。"
        root_cmd mv "$TXN_FILE" "$recovery_dir/untrusted-transaction.tsv"
        return 0
    fi

    copy="$TEMP_ROOT/previous-install-transaction.tsv"
    root_cmd cat "$TXN_FILE" > "$copy"
    phase="$(transaction_value Phase "$copy")"
    old_install="$(transaction_value InstallDir "$copy")"
    old_backup="$(transaction_value BackupDir "$copy")"
    old_stage="$(transaction_value StageDir "$copy")"
    old_rollback="$(transaction_value RollbackDir "$copy")"
    old_manifest="$(transaction_value ManifestPath "$copy")"
    old_runtime_user="$(transaction_value RuntimeUser "$copy")"
    old_runtime_home="$(transaction_value RuntimeHome "$copy")"
    old_runtime_root="$(transaction_value RuntimeRoot "$copy")"

    if [ -z "$phase" ] || [ -z "$old_install" ] || \
       ! ar_validate_destructive_path "$old_install" >/dev/null 2>&1; then
        echo "警告：舊交易紀錄格式無效；已封存，不依其內容變更任何程式目錄。"
        root_cmd mv "$TXN_FILE" "$recovery_dir/invalid-transaction.tsv"
        return 0
    fi
    if [ -n "$old_backup" ]; then
        case "$old_backup" in "$old_install".backup-*) ;; *) old_backup="" ;; esac
    fi
    if [ -n "$old_stage" ]; then
        case "$old_stage" in "$old_install".stage-*) ;; *) old_stage="" ;; esac
    fi

    (root_cmd test -e "$old_install" || root_cmd test -L "$old_install") && install_exists=1
    [ -n "$old_backup" ] && (root_cmd test -e "$old_backup" || root_cmd test -L "$old_backup") && backup_exists=1
    [ -n "$old_stage" ] && (root_cmd test -e "$old_stage" || root_cmd test -L "$old_stage") && stage_exists=1

    if [ "$phase" = "committed" ]; then
        echo "上次安裝已提交；保留目前安裝並封存遺留備份。"
        [ "$backup_exists" -eq 1 ] && root_cmd mv "$old_backup" "$recovery_dir/previous-install-backup"
        [ "$stage_exists" -eq 1 ] && root_cmd mv "$old_stage" "$recovery_dir/unexpected-stage"
    else
        echo "上次安裝未完整提交；依實際目錄狀態還原先前可用版本。"
        if [ "$backup_exists" -eq 1 ]; then
            [ "$install_exists" -eq 1 ] && root_cmd mv "$old_install" "$recovery_dir/incomplete-install"
            root_cmd mv "$old_backup" "$old_install"
            echo "已還原：$old_install"
        elif [ "$install_exists" -eq 1 ]; then
            case "$phase" in
                initialized|prepared|backing_up_old)
                    echo "既有程式尚未被替換，予以保留。"
                    ;;
                activating_new)
                    if [ "$stage_exists" -eq 1 ]; then
                        echo "新程式尚未啟用，保留既有程式。"
                    else
                        root_cmd mv "$old_install" "$recovery_dir/incomplete-fresh-install"
                    fi
                    ;;
                *) root_cmd mv "$old_install" "$recovery_dir/incomplete-fresh-install" ;;
            esac
        fi
        [ "$stage_exists" -eq 1 ] && root_cmd mv "$old_stage" "$recovery_dir/incomplete-stage"
        restore_interrupted_metadata "$old_rollback" "$old_manifest" "$old_runtime_user" \
            "$old_runtime_home" "$old_runtime_root"
    fi

    if [ -n "$old_rollback" ] && root_cmd test -d "$old_rollback"; then
        root_cmd mv "$old_rollback" "$recovery_dir/rollback-evidence"
    fi
    root_cmd mv "$TXN_FILE" "$recovery_dir/transaction.tsv"
    echo "中斷交易封存：$recovery_dir"
}

acquire_install_lock() {
    local pid stale_dir lock_tmp command_line
    LOCK_DIR="$LLM_AR_GLOBAL_STATE_DIR/.install.lock"
    root_cmd install -d -o "$ROOT_OWNER" -g "$ROOT_GROUP" -m 0700 "$LLM_AR_GLOBAL_STATE_DIR/recovery"
    if ! root_cmd mkdir "$LOCK_DIR" 2>/dev/null; then
        /bin/sleep 1
        pid="$(root_cmd cat "$LOCK_DIR/pid" 2>/dev/null || true)"
        command_line=""
        [ -n "$pid" ] && command_line="$(root_cmd /bin/ps -p "$pid" -o command= 2>/dev/null || true)"
        case "$command_line" in
            *install_protected_macos.sh*|*Repair_Or_LLM_AR.command*)
                fail "另一個 Hermes LLM A.R. 安裝程序仍在執行（PID ${pid}）。"
                ;;
        esac
        stale_dir="$LLM_AR_GLOBAL_STATE_DIR/recovery/stale-lock-${STAMP}-$$"
        root_cmd mv "$LOCK_DIR" "$stale_dir"
        echo "已封存上次異常留下的安裝鎖：$stale_dir"
        root_cmd mkdir "$LOCK_DIR" || fail "無法取得 Hermes LLM A.R. 安裝鎖。"
    fi
    lock_tmp="$TEMP_ROOT/lock-pid"
    printf '%s\n' "$$" > "$lock_tmp"
    root_cmd install -o "$ROOT_OWNER" -g "$ROOT_GROUP" -m 0600 "$lock_tmp" "$LOCK_DIR/pid"
    LOCK_ACQUIRED=1
}

prepare_workspace_tree() {
    local path="$1"
    ar_validate_workspace_path "$path" || return 1
    if ar_is_user_home_path "$path"; then
        root_cmd test -d "$path" || fail "Workspace 家目錄不存在：$path"
        if root_cmd test -L "$path"; then
            fail "Workspace 家目錄不可是符號連結：$path"
        fi
        ar_user_test_path "$RUNTIME_USER" -w "$path" || \
            fail "Runtime 帳號無法寫入 Workspace 家目錄：$path"
        ar_user_test_path "$RUNTIME_USER" -x "$path" || \
            fail "Runtime 帳號無法進入 Workspace 家目錄：$path"
        echo "Workspace 使用帳號家目錄，跳過遞迴權限正規化：$path"
        return 0
    fi
    repair_managed_tree "$path" "Workspace"
}

repair_managed_tree() {
    local path="$1" label="$2"
    ar_validate_destructive_path "$path" || return 1
    if root_cmd test -L "$path"; then
        fail "${label} 目前是符號連結，為避免追蹤到未預期位置，安裝器拒絕自動修復：$path"
    fi
    root_cmd install -d -o "$FILE_RUNTIME_USER" -g "$FILE_RUNTIME_GROUP" -m 0700 "$path"
    if [ "$(uname -s)" = "Darwin" ]; then
        # A broken prior installer may have left deny ACLs or immutable flags.
        # These trees are explicitly managed Runtime data, so normalize them.
        root_cmd /usr/bin/chflags -R nouchg,noschg "$path" 2>/dev/null || true
        root_cmd /bin/chmod -RN "$path" 2>/dev/null || true
    fi
    # Do not follow symlinks inside a polluted tree. Repair ownership for every
    # entry itself, then normalize only real directories and regular files.
    root_cmd find -P "$path" -exec chown -h "$FILE_RUNTIME_USER:$FILE_RUNTIME_GROUP" '{}' +
    root_cmd find -P "$path" -type d -exec chmod 0700 '{}' +
    root_cmd find -P "$path" -type f -exec chmod u+rwX,go-rwx '{}' +
    echo "已修復 ${label} 的擁有者與可寫權限：$path"
}

backup_file_state() {
    local key="$1" target="$2" tmp
    [ -n "$TXN_ROLLBACK_DIR" ] || { ar_fail "交易備份目錄尚未建立。"; return 1; }
    if root_cmd test -L "$target"; then
        ar_fail "拒絕覆寫符號連結：$target"
        return 1
    fi
    if root_cmd test -f "$target"; then
        tmp="$TEMP_ROOT/backup-${key//\//_}"
        root_cmd cat "$target" > "$tmp"
        root_cmd install -o "$ROOT_OWNER" -g "$ROOT_GROUP" -m 0600 "$tmp" "$TXN_ROLLBACK_DIR/$key"
        root_cmd touch "$TXN_ROLLBACK_DIR/${key}.existed"
        root_cmd chmod 0600 "$TXN_ROLLBACK_DIR/${key}.existed"
    else
        root_cmd touch "$TXN_ROLLBACK_DIR/${key}.absent"
        root_cmd chmod 0600 "$TXN_ROLLBACK_DIR/${key}.absent"
    fi
}

backup_runtime_config_state() {
    local config_path marker_path status_path
    config_path="$RUNTIME_ROOT/config.yaml"
    marker_path="$RUNTIME_ROOT/.ar_model_setup_deferred"
    status_path="$RUNTIME_ROOT/.ar_model_setup_status.json"
    backup_file_state config.yaml "$config_path" || return 1
    backup_file_state deferred-marker "$marker_path" || return 1
    backup_file_state model-status "$status_path" || return 1
    if root_cmd test -f "$TXN_ROLLBACK_DIR/config.yaml.existed"; then
        CONFIG_EXISTED=1
        CONFIG_BACKUP="$TXN_ROLLBACK_DIR/config.yaml"
    fi
    if root_cmd test -f "$TXN_ROLLBACK_DIR/deferred-marker.existed"; then
        DEFER_MARKER_EXISTED=1
        DEFER_MARKER_BACKUP="$TXN_ROLLBACK_DIR/deferred-marker"
    fi
    if root_cmd test -f "$TXN_ROLLBACK_DIR/model-status.existed"; then
        MODEL_STATUS_EXISTED=1
        MODEL_STATUS_BACKUP="$TXN_ROLLBACK_DIR/model-status"
    fi
    CONFIG_MUTATED=1
    write_transaction config_backed_up
}

cleanup() {
    local rc=$?
    trap - EXIT INT TERM
    if [ "$rc" -ne 0 ]; then
        echo ""
        echo "安裝失敗，代碼：$rc"
        if [ "$CONFIG_MUTATED" -eq 1 ] && [ -n "${RUNTIME_ROOT:-}" ]; then
            echo "正在還原 Runtime 模型設定..."
            if [ "$CONFIG_EXISTED" -eq 1 ] && [ -f "$CONFIG_BACKUP" ]; then
                root_cmd install -o "$FILE_RUNTIME_USER" -g "$FILE_RUNTIME_GROUP" -m 0600 \
                    "$CONFIG_BACKUP" "$RUNTIME_ROOT/config.yaml" 2>/dev/null || true
            else
                root_cmd rm -f "$RUNTIME_ROOT/config.yaml" 2>/dev/null || true
            fi
            if [ "$DEFER_MARKER_EXISTED" -eq 1 ] && [ -f "$DEFER_MARKER_BACKUP" ]; then
                root_cmd install -o "$FILE_RUNTIME_USER" -g "$FILE_RUNTIME_GROUP" -m 0600 \
                    "$DEFER_MARKER_BACKUP" "$RUNTIME_ROOT/.ar_model_setup_deferred" 2>/dev/null || true
            else
                root_cmd rm -f "$RUNTIME_ROOT/.ar_model_setup_deferred" 2>/dev/null || true
            fi
            if [ "$MODEL_STATUS_EXISTED" -eq 1 ] && [ -f "$MODEL_STATUS_BACKUP" ]; then
                root_cmd install -o "$FILE_RUNTIME_USER" -g "$FILE_RUNTIME_GROUP" -m 0600 \
                    "$MODEL_STATUS_BACKUP" "$RUNTIME_ROOT/.ar_model_setup_status.json" 2>/dev/null || true
            else
                root_cmd rm -f "$RUNTIME_ROOT/.ar_model_setup_status.json" 2>/dev/null || true
            fi
        fi
        if [ "$INSTALL_MUTATED" -eq 1 ] && [ -n "${INSTALL_DIR:-}" ]; then
            if ar_validate_destructive_path "$INSTALL_DIR" >/dev/null 2>&1; then
                root_cmd rm -rf "$INSTALL_DIR" 2>/dev/null || true
            fi
            if [ -n "$BACKUP_DIR" ] && root_cmd test -e "$BACKUP_DIR"; then
                echo "正在還原原有受保護程式..."
                root_cmd mv "$BACKUP_DIR" "$INSTALL_DIR" || true
            fi
        fi
        if [ -n "$STAGE_DIR" ] && ar_validate_destructive_path "$STAGE_DIR" >/dev/null 2>&1; then
            root_cmd rm -rf "$STAGE_DIR" 2>/dev/null || true
        fi
        if [ "$MANIFEST_TRACKING_ACTIVE" -eq 1 ]; then
            if [ "$MANIFEST_EXISTED" -eq 1 ] && [ -n "$MANIFEST_BACKUP" ] && [ -f "$MANIFEST_BACKUP" ]; then
                echo "正在還原原有全域安裝紀錄..."
                root_cmd install -o "$ROOT_OWNER" -g "$ROOT_GROUP" -m 0644 "$MANIFEST_BACKUP" "$LLM_AR_INSTALL_MANIFEST" 2>/dev/null || true
            elif [ "$MANIFEST_EXISTED" -eq 0 ]; then
                root_cmd rm -f "$LLM_AR_INSTALL_MANIFEST" 2>/dev/null || true
            fi
        fi
        if [ "$RUNTIME_ARTIFACTS_MUTATED" -eq 1 ]; then
            echo "正在還原 Runtime 啟動入口與 Shell 設定..."
            if [ "$RUNTIME_WRAPPER_EXISTED" -eq 1 ] && [ -f "$RUNTIME_WRAPPER_BACKUP" ]; then
                root_cmd install -o "$FILE_RUNTIME_USER" -g "$FILE_RUNTIME_GROUP" -m 0755 \
                    "$RUNTIME_WRAPPER_BACKUP" "$RUNTIME_ROOT/bin/hermes" 2>/dev/null || true
            else
                root_cmd rm -f "$RUNTIME_ROOT/bin/hermes" 2>/dev/null || true
            fi
            if [ "$ZPROFILE_EXISTED" -eq 1 ] && [ -f "$ZPROFILE_BACKUP" ]; then
                root_cmd install -o "$FILE_RUNTIME_USER" -g "$FILE_RUNTIME_GROUP" -m 0644 \
                    "$ZPROFILE_BACKUP" "$RUNTIME_HOME/.zprofile" 2>/dev/null || true
            else
                root_cmd rm -f "$RUNTIME_HOME/.zprofile" 2>/dev/null || true
            fi
            if [ "$DESKTOP_LAUNCHER_EXISTED" -eq 1 ] && [ -f "$DESKTOP_LAUNCHER_BACKUP" ]; then
                root_cmd install -o "$FILE_RUNTIME_USER" -g "$FILE_RUNTIME_GROUP" -m 0755 \
                    "$DESKTOP_LAUNCHER_BACKUP" "$RUNTIME_HOME/Desktop/Start_Hermes_LLM_AR.command" 2>/dev/null || true
            else
                root_cmd rm -f "$RUNTIME_HOME/Desktop/Start_Hermes_LLM_AR.command" 2>/dev/null || true
            fi
        fi
        if [ "$TXN_ACTIVE" -eq 1 ] && [ -n "$TXN_FILE" ]; then
            root_cmd rm -f "$TXN_FILE" 2>/dev/null || true
        fi
        if [ -n "$TXN_ROLLBACK_DIR" ] && ar_validate_destructive_path "$TXN_ROLLBACK_DIR" >/dev/null 2>&1; then
            root_cmd rm -rf "$TXN_ROLLBACK_DIR" 2>/dev/null || true
        fi
        echo "安裝紀錄：$LOG_FILE"
    fi
    if [ "$LOCK_ACQUIRED" -eq 1 ] && [ -n "$LOCK_DIR" ]; then
        root_cmd rm -rf "$LOCK_DIR" 2>/dev/null || true
    fi
    [ -n "$UV_TEMP" ] && rm -rf "$UV_TEMP" 2>/dev/null || true
    [ -n "$TEMP_ROOT" ] && rm -rf "$TEMP_ROOT" 2>/dev/null || true
    exit "$rc"
}
trap cleanup EXIT
trap 'exit 130' INT
trap 'exit 143' TERM

ar_require_macos || exit 1
ar_validate_destructive_path "$LLM_AR_GLOBAL_STATE_DIR" || exit 1
ar_validate_absolute_path "$LLM_AR_INSTALL_MANIFEST" || exit 1
ar_path_is_within "$LLM_AR_INSTALL_MANIFEST" "$LLM_AR_GLOBAL_STATE_DIR" ||     fail "安裝紀錄必須位於全域狀態目錄內：$LLM_AR_INSTALL_MANIFEST"
[ -f "$SOURCE_DIR/pyproject.toml" ] || fail "找不到 pyproject.toml：$SOURCE_DIR"
[ -f "$SOURCE_DIR/plugins/context_engine/llm_ar/__init__.py" ] || fail "來源不是 LLM A.R. 融合版。"
command -v curl >/dev/null 2>&1 || fail "系統沒有 curl。"
TEMP_ROOT="$(/usr/bin/mktemp -d "${TMPDIR:-/tmp}/hermes-llm_ar-install.XXXXXX")" || \
    fail "無法建立安全暫存目錄。"
chmod 0700 "$TEMP_ROOT"

if [ "$VERIFY_SOURCE_INTEGRITY" = "1" ] && \
   [ "${HERMES_LLM_AR_ALLOW_NON_DARWIN_TEST:-0}" != "1" ]; then
    say "驗證 ZIP 解壓內容完整性"
    [ -f "$SOURCE_DIR/SHA256SUMS.txt" ] || fail "缺少 SHA256SUMS.txt。"
    command -v shasum >/dev/null 2>&1 || fail "系統沒有 shasum。"
    if ! (cd "$SOURCE_DIR" && shasum -a 256 -c SHA256SUMS.txt >/dev/null); then
        fail "套件完整性驗證失敗。請重新下載或重新解壓 ZIP，不要繼續安裝。"
    fi
    echo "PASS: SHA-256 套件完整性"
fi

# On repair/update, first trust the new control-plane manifest. If it is
# absent (for example an older cleanup quarantined the former global-state
# directory), recover from a trusted previous/quarantined manifest or from the
# protected current install plus its exact Gateway LaunchAgent topology.
if root_cmd test -L "$LLM_AR_GLOBAL_STATE_DIR"; then
    GLOBAL_STATE_SYMLINK_DETECTED=1
    echo "警告：偵測到全域狀態符號連結；取得授權後只封存連結本身。"
elif root_cmd test -L "$LLM_AR_INSTALL_MANIFEST"; then
    MANIFEST_UNTRUSTED_DETECTED=1
    echo "警告：偵測到不安全的 install.plist 符號連結；將封存並重建。"
elif root_cmd test -f "$LLM_AR_INSTALL_MANIFEST"; then
    if manifest_preflight_is_trusted "$LLM_AR_INSTALL_MANIFEST" "$LLM_AR_GLOBAL_STATE_DIR" && \
       load_manifest_via_root "$LLM_AR_INSTALL_MANIFEST" >/dev/null 2>&1 && \
       loaded_topology_is_safe; then
        EXISTING_MANIFEST_VALID=1
        RUNTIME_USER="${RUNTIME_USER:-$LLM_AR_RUNTIME_USER}"
        INSTALL_DIR="${INSTALL_DIR:-$LLM_AR_INSTALL_DIR}"
        RUNTIME_ROOT="${RUNTIME_ROOT:-$LLM_AR_RUNTIME_ROOT}"
        WORKSPACE="${WORKSPACE:-$LLM_AR_WORKSPACE}"
        echo "已讀取 LLM A.R. 0.3.4 安裝拓撲；本次將以修復／更新模式重跑。"
    else
        MANIFEST_UNTRUSTED_DETECTED=1
        echo "警告：現有 install.plist 未通過完整拓撲驗證；將嘗試可信任復原。"
    fi
fi

if [ "$EXISTING_MANIFEST_VALID" -ne 1 ] && [ "$REPAIR_ONLY" -eq 1 ]; then
    recover_from_manifest_candidates || recover_from_gateway_plist || true
fi

if [ "$REPAIR_ONLY" -eq 1 ] && [ "$EXISTING_MANIFEST_VALID" -ne 1 ]; then fail "修復／更新無法驗證既有拓撲。請保留目前安裝，不要解除安裝；可改選安裝以建立新的管理紀錄。"; fi

say "選擇 Hermes Runtime 標準使用者"
if [ -z "$RUNTIME_USER" ]; then
    candidates="$(ar_list_candidate_users || true)"
    echo "可用的一般帳號："
    printf '%s\n' "$candidates" | while IFS= read -r u; do
        [ -n "$u" ] && echo "  - $u"
    done
    default_user="$(printf '%s\n' "$candidates" | while IFS= read -r u; do
        [ -n "$u" ] || continue
        if ! ar_is_admin_user "$u"; then echo "$u"; break; fi
    done)"
    if [ "$NON_INTERACTIVE" -eq 1 ]; then
        RUNTIME_USER="$default_user"
    else
        read -r -p "Runtime 帳號 [${default_user:-請輸入}]: " answer
        RUNTIME_USER="${answer:-$default_user}"
    fi
fi
[ -n "$RUNTIME_USER" ] || fail "沒有選擇 Runtime 帳號。請先在 macOS 建立 Standard User。"
ar_validate_runtime_user "$RUNTIME_USER" || exit 1
RUNTIME_HOME="$(ar_user_home "$RUNTIME_USER")"
RUNTIME_GROUP="$(ar_user_group "$RUNTIME_USER")"
ROOT_OWNER="root"
ROOT_GROUP="wheel"
FILE_RUNTIME_USER="$RUNTIME_USER"
FILE_RUNTIME_GROUP="$RUNTIME_GROUP"
if [ "${HERMES_LLM_AR_TEST_NO_SUDO:-0}" = "1" ]; then
    # Unprivileged simulation cannot chown to uid 0 on macOS/Linux developer
    # hosts. Keep ownership on the invoking user while still exercising the
    # install/rollback control flow.
    ROOT_OWNER="$(/usr/bin/id -un)"
    ROOT_GROUP="$(/usr/bin/id -gn)"
    FILE_RUNTIME_USER="$(/usr/bin/id -un)"
    FILE_RUNTIME_GROUP="$(/usr/bin/id -gn)"
fi

if [ -z "$INSTALL_DIR" ]; then
    if [ "$NON_INTERACTIVE" -eq 1 ]; then
        INSTALL_DIR="$DEFAULT_INSTALL_DIR"
    else
        echo ""
        echo "程式本體將由 root 擁有；Runtime 帳號只能讀取與執行，不能修改或刪除。"
        read -r -p "受保護程式安裝位置 [$DEFAULT_INSTALL_DIR]: " answer
        INSTALL_DIR="${answer:-$DEFAULT_INSTALL_DIR}"
    fi
fi
RUNTIME_ROOT="${RUNTIME_ROOT:-$RUNTIME_HOME/.hermes}"
WORKSPACE="${WORKSPACE:-$RUNTIME_HOME/HermesWorkspace}"
if [ "$NON_INTERACTIVE" -ne 1 ]; then
    read -r -p "Runtime／設定／記憶位置 [$RUNTIME_ROOT]: " answer
    RUNTIME_ROOT="${answer:-$RUNTIME_ROOT}"
    read -r -p "Agent 可自由讀寫的 Workspace [$WORKSPACE]: " answer
    WORKSPACE="${answer:-$WORKSPACE}"
fi
ar_validate_layout_paths "$INSTALL_DIR" "$RUNTIME_HOME" "$RUNTIME_ROOT" "$WORKSPACE" || exit 1
ar_validate_destructive_path "$INSTALL_DIR" || exit 1
ar_validate_destructive_path "$RUNTIME_ROOT" || exit 1
ar_validate_workspace_path "$WORKSPACE" || exit 1
ar_check_external_volume_security "$WORKSPACE" || exit 1
if [ -L "$RUNTIME_HOME" ]; then
    fail "Runtime 家目錄不可為符號連結：$RUNTIME_HOME"
fi

say "安裝計畫"
echo "管理員帳號：$ADMIN_USER"
echo "Runtime 帳號：${RUNTIME_USER}（Standard User）"
echo "受保護程式：$INSTALL_DIR"
echo "Runtime 資料：$RUNTIME_ROOT"
echo "Agent Workspace：$WORKSPACE"
echo "全域安裝紀錄：$LLM_AR_INSTALL_MANIFEST"
echo "修復既有 Runtime 權限：$REPAIR_MANAGED_PERMISSIONS"
echo "模式：$([ "$EXISTING_MANIFEST_VALID" -eq 1 ] && echo 修復／更新 || echo 全新安裝)"
echo ""
echo "注意：Python 程式執行時必須可讀；此模式保證 Runtime 帳號不可寫入、替換或刪除程式本體。"
if [ "$NON_INTERACTIVE" -ne 1 ]; then
    echo "即將建立受保護程式、Runtime 入口與全域安裝紀錄。"
    read -r -p "是否繼續？請輸入 YES（直接 Enter 取消）: " confirm
    [ "$confirm" = "YES" ] || { echo "已取消。"; exit 0; }
fi

if [ "${HERMES_LLM_AR_TEST_NO_SUDO:-0}" != "1" ]; then
    say "取得管理員授權"
    /usr/bin/sudo -v
fi

ar_validate_destructive_path "$LLM_AR_GLOBAL_STATE_DIR" || exit 1
if root_cmd test -L "$LLM_AR_GLOBAL_STATE_DIR"; then
    quarantined_state="${LLM_AR_GLOBAL_STATE_DIR}.quarantined-${STAMP}-$$"
    root_cmd mv "$LLM_AR_GLOBAL_STATE_DIR" "$quarantined_state"
    echo "已封存不安全的全域狀態符號連結：$quarantined_state"
fi
root_cmd install -d -o "$ROOT_OWNER" -g "$ROOT_GROUP" -m 0755 "$LLM_AR_GLOBAL_STATE_DIR"
root_cmd chown "$ROOT_OWNER":"$ROOT_GROUP" "$LLM_AR_GLOBAL_STATE_DIR"
root_cmd chmod 0755 "$LLM_AR_GLOBAL_STATE_DIR"
TXN_FILE="$LLM_AR_GLOBAL_STATE_DIR/install-transaction.tsv"
acquire_install_lock
recover_interrupted_transaction
if [ "${HERMES_LLM_AR_TEST_STOP_AFTER_RECOVERY:-0}" = "1" ]; then
    echo "PASS: 測試模式完成中斷交易復原"
    exit 0
fi

# Preserve the previous global mapping and Runtime entry points in a persistent,
# root-only rollback directory so a later rerun can recover even after power loss.
TXN_ROLLBACK_DIR="$LLM_AR_GLOBAL_STATE_DIR/install-rollback-${STAMP}-$$"
ar_validate_destructive_path "$TXN_ROLLBACK_DIR" || exit 1
root_cmd install -d -o "$ROOT_OWNER" -g "$ROOT_GROUP" -m 0700 "$TXN_ROLLBACK_DIR"
MANIFEST_TRACKING_ACTIVE=1
if root_cmd test -L "$LLM_AR_INSTALL_MANIFEST" || [ "$MANIFEST_UNTRUSTED_DETECTED" -eq 1 ]; then
    quarantined_manifest="$LLM_AR_GLOBAL_STATE_DIR/recovery/unsafe-install-plist-${STAMP}-$$"
    if root_cmd test -e "$LLM_AR_INSTALL_MANIFEST" || root_cmd test -L "$LLM_AR_INSTALL_MANIFEST"; then
        root_cmd mv "$LLM_AR_INSTALL_MANIFEST" "$quarantined_manifest"
        echo "已封存不可信任的 install.plist：$quarantined_manifest"
    fi
fi
backup_file_state manifest.plist "$LLM_AR_INSTALL_MANIFEST" || exit 1
if root_cmd test -f "$TXN_ROLLBACK_DIR/manifest.plist.existed"; then
    MANIFEST_EXISTED=1
    MANIFEST_BACKUP="$TXN_ROLLBACK_DIR/manifest.plist"
fi
write_transaction initialized

say "準備 uv 與 Python 3.11"
UV_BIN="${HERMES_LLM_AR_UV_BIN:-}"
if [ -z "$UV_BIN" ]; then
    if command -v uv >/dev/null 2>&1; then
        UV_BIN="$(command -v uv)"
    elif [ -x "$HOME/.local/bin/uv" ]; then
        UV_BIN="$HOME/.local/bin/uv"
    else
        UV_TEMP="$TEMP_ROOT/uv"
        mkdir -p "$UV_TEMP/bin"
        installer="$UV_TEMP/uv-installer.sh"
        curl -LsSf https://astral.sh/uv/install.sh -o "$installer"
        UV_UNMANAGED_INSTALL="$UV_TEMP/bin" sh "$installer"
        UV_BIN="$UV_TEMP/bin/uv"
    fi
fi
[ -x "$UV_BIN" ] || fail "無法取得 uv。"
"$UV_BIN" --version

say "準備受保護程式 staging 與可復原切換"
parent="$(dirname "$INSTALL_DIR")"
STAGE_DIR="${INSTALL_DIR}.stage-${STAMP}-$$"
BACKUP_DIR="${INSTALL_DIR}.backup-${STAMP}-$$"
ar_validate_destructive_path "$STAGE_DIR" || exit 1
ar_validate_destructive_path "$BACKUP_DIR" || exit 1
prepare_install_parent "$parent"
root_cmd mkdir -p "$LLM_AR_GLOBAL_STATE_DIR"
if root_cmd test -e "$STAGE_DIR"; then
    safe_root_rm_tree "$STAGE_DIR" "staging 目錄" || exit 1
fi
root_cmd mkdir -p "$STAGE_DIR"
if command -v ditto >/dev/null 2>&1; then
    root_cmd ditto "$SOURCE_DIR" "$STAGE_DIR"
else
    root_cmd cp -a "$SOURCE_DIR/." "$STAGE_DIR/"
fi
root_cmd rm -rf "$STAGE_DIR/venv" "$STAGE_DIR/.venv" "$STAGE_DIR/.pytest_cache" \
    "$STAGE_DIR/.python" "$STAGE_DIR/.uv-cache" "$STAGE_DIR/bin/hermes-protected"
root_cmd find "$STAGE_DIR" -type d -name __pycache__ -prune -exec rm -rf '{}' + 2>/dev/null || true
root_cmd test -f "$STAGE_DIR/pyproject.toml" || fail "staging 缺少 pyproject.toml。"
root_cmd test -f "$STAGE_DIR/tools/install_protected_macos.sh" || fail "staging 缺少安裝器。"
if command -v xattr >/dev/null 2>&1; then
    root_cmd xattr -dr com.apple.quarantine "$STAGE_DIR" 2>/dev/null || true
fi

write_transaction prepared
INSTALL_MUTATED=1
if root_cmd test -e "$INSTALL_DIR" || root_cmd test -L "$INSTALL_DIR"; then
    write_transaction backing_up_old
    if [ "$(uname -s)" = "Darwin" ] && ! root_cmd test -L "$INSTALL_DIR"; then
        root_cmd /usr/bin/chflags -R nouchg,noschg "$INSTALL_DIR" 2>/dev/null || true
    fi
    if root_cmd test -e "$BACKUP_DIR" || root_cmd test -L "$BACKUP_DIR"; then
        if root_cmd test -L "$BACKUP_DIR"; then
            root_cmd rm -f "$BACKUP_DIR"
        else
            safe_root_rm_tree "$BACKUP_DIR" "舊備份目錄" || exit 1
        fi
    fi
    root_cmd mv "$INSTALL_DIR" "$BACKUP_DIR"
    echo "既有程式暫存於：$BACKUP_DIR"
    write_transaction old_backed_up
fi
write_transaction activating_new
root_cmd mv "$STAGE_DIR" "$INSTALL_DIR"
write_transaction new_tree_active

UV_PYTHON_DIR="$INSTALL_DIR/.python"
UV_CACHE_DIR="$INSTALL_DIR/.uv-cache"
root_cmd env UV_PYTHON_INSTALL_DIR="$UV_PYTHON_DIR" UV_CACHE_DIR="$UV_CACHE_DIR" \
    "$UV_BIN" python install 3.11
PY311="$(root_cmd env UV_PYTHON_INSTALL_DIR="$UV_PYTHON_DIR" UV_CACHE_DIR="$UV_CACHE_DIR" \
    "$UV_BIN" python find 3.11 | tail -n 1)"
[ -n "$PY311" ] || fail "無法取得 Python 3.11 路徑。"
root_cmd env UV_PYTHON_INSTALL_DIR="$UV_PYTHON_DIR" UV_CACHE_DIR="$UV_CACHE_DIR" \
    "$UV_BIN" venv "$INSTALL_DIR/venv" --python "$PY311" --clear
VENV_PY="$INSTALL_DIR/venv/bin/python"

say "安裝 Hermes 鎖定依賴"
SYNC_OK=0
if root_cmd test -f "$INSTALL_DIR/uv.lock"; then
    if root_cmd env UV_PROJECT_ENVIRONMENT="$INSTALL_DIR/venv" UV_PYTHON="$VENV_PY" \
        UV_CACHE_DIR="$UV_CACHE_DIR" "$UV_BIN" sync --locked --no-dev --extra messaging --project "$INSTALL_DIR"; then
        SYNC_OK=1
    else
        echo "鎖定安裝失敗，改用 pyproject 安裝。"
    fi
fi
if [ "$SYNC_OK" -ne 1 ]; then
    root_cmd env VIRTUAL_ENV="$INSTALL_DIR/venv" UV_PYTHON="$VENV_PY" UV_CACHE_DIR="$UV_CACHE_DIR" \
        "$UV_BIN" pip install "$INSTALL_DIR[messaging]"
fi

if [ "${HERMES_LLM_AR_TEST_NO_SUDO:-0}" = "1" ]; then
    echo "PASS: 測試模式完成虛擬環境交易模擬"
else
    root_cmd "$VENV_PY" - <<'PY'
import openai, yaml, telegram
from gateway.config import PlatformConfig
from plugins.platforms.telegram.adapter import TelegramAdapter, check_telegram_requirements
from plugins.context_engine import load_context_engine
from llm_ar.storage_pressure import SOFT_WATERMARK, HARD_WATERMARK
engine = load_context_engine("llm_ar")
assert engine is not None and engine.name == "llm_ar"
assert SOFT_WATERMARK == 0.70 and HARD_WATERMARK == 0.85
assert check_telegram_requirements()
TelegramAdapter(PlatformConfig(enabled=True, token="123456:TESTTOKEN", extra={}))
assert telegram.__version__ == "22.6"
print("PASS: Hermes, Telegram 22.6 adapter, and installed LLM A.R. package")
PY
fi
HERMES_ENTRY="$INSTALL_DIR/venv/bin/hermes"
root_cmd test -x "$HERMES_ENTRY" || fail "Hermes CLI 不存在：$HERMES_ENTRY"

say "建立受保護 Runtime 入口"
root_cmd mkdir -p "$INSTALL_DIR/bin"
launcher_tmp="$TEMP_ROOT/hermes-protected"
cat > "$launcher_tmp" <<EOF_LAUNCHER
#!/usr/bin/env bash
set -euo pipefail
export HERMES_HOME="\${HERMES_HOME:-$RUNTIME_ROOT}"
export HERMES_WORKSPACE="\${HERMES_WORKSPACE:-$WORKSPACE}"
export HERMES_PROTECTED_MANAGED=1
export VIRTUAL_ENV="$INSTALL_DIR/venv"
export HERMES_DISABLE_LAZY_INSTALLS=1
export HERMES_PROTECTED_INSTALL_MANIFEST="$LLM_AR_INSTALL_MANIFEST"
export XDG_CACHE_HOME="\${XDG_CACHE_HOME:-\$HERMES_HOME/cache}"
export PYTHONPYCACHEPREFIX="\${PYTHONPYCACHEPREFIX:-\$HERMES_HOME/cache/pycache}"
export TMPDIR="\${TMPDIR:-\$HERMES_HOME/tmp}"
export PYTHONNOUSERSITE=1
mkdir -p "\$HERMES_HOME/cache/pycache" "\$HERMES_HOME/tmp" "\$HERMES_WORKSPACE"
cd "\$HERMES_WORKSPACE"
unset PYTHONPATH PYTHONHOME
case "\${1:-}" in
    update)
        echo "此 Hermes 程式由管理員保護安裝管理，Runtime 帳號不能直接更新程式本體。"
        echo "請由管理員使用新版 ZIP 的 LLM_AR.command 更新。"
        exit 64
        ;;
esac
exec "$HERMES_ENTRY" "\$@"
EOF_LAUNCHER
root_cmd install -o "$ROOT_OWNER" -g "$ROOT_GROUP" -m 0755 "$launcher_tmp" "$INSTALL_DIR/bin/hermes-protected"
rm -f "$launcher_tmp"

say "鎖定程式權限"
if [ "$(uname -s)" = "Darwin" ]; then
    root_cmd /usr/bin/chflags -R nouchg,noschg "$INSTALL_DIR" 2>/dev/null || true
    root_cmd /bin/chmod -RN "$INSTALL_DIR" 2>/dev/null || true
fi
root_cmd chown -R "$ROOT_OWNER":"$ROOT_GROUP" "$INSTALL_DIR"
root_cmd chmod -R a+rX,u+w,go-w "$INSTALL_DIR"
root_cmd chmod 0755 "$INSTALL_DIR" "$INSTALL_DIR/bin" "$INSTALL_DIR/bin/hermes-protected"

say "建立並修復 Runtime 與 Workspace"
ar_user_test_path "$RUNTIME_USER" -x "$RUNTIME_HOME" || \
    fail "Runtime 帳號無法穿越自己的家目錄：$RUNTIME_HOME"
if [ "$REPAIR_MANAGED_PERMISSIONS" = "1" ]; then
    repair_managed_tree "$RUNTIME_ROOT" "Runtime 資料樹"
    prepare_workspace_tree "$WORKSPACE"
else
    root_cmd install -d -o "$FILE_RUNTIME_USER" -g "$FILE_RUNTIME_GROUP" -m 0700 \
        "$RUNTIME_ROOT" "$WORKSPACE"
fi
root_cmd install -d -o "$FILE_RUNTIME_USER" -g "$FILE_RUNTIME_GROUP" -m 0700 \
    "$RUNTIME_ROOT/bin" "$RUNTIME_ROOT/cache" "$RUNTIME_ROOT/logs" \
    "$RUNTIME_ROOT/tmp" "$RUNTIME_ROOT/sessions" "$RUNTIME_ROOT/memories"

runtime_wrapper_path="$RUNTIME_ROOT/bin/hermes"
backup_file_state runtime-hermes "$runtime_wrapper_path" || exit 1
if root_cmd test -f "$TXN_ROLLBACK_DIR/runtime-hermes.existed"; then
    RUNTIME_WRAPPER_EXISTED=1
    RUNTIME_WRAPPER_BACKUP="$TXN_ROLLBACK_DIR/runtime-hermes"
fi
RUNTIME_ARTIFACTS_MUTATED=1
write_transaction runtime_entrypoints_backed_up
runtime_wrapper_tmp="$TEMP_ROOT/hermes-runtime-wrapper"
cat > "$runtime_wrapper_tmp" <<EOF_RUNTIME
#!/usr/bin/env bash
set -euo pipefail
export HOME="$RUNTIME_HOME"
export HERMES_HOME="$RUNTIME_ROOT"
export HERMES_INSTALL_DIR="$INSTALL_DIR"
export HERMES_WORKSPACE="$WORKSPACE"
exec "$INSTALL_DIR/bin/hermes-protected" "\$@"
EOF_RUNTIME
root_cmd install -o "$FILE_RUNTIME_USER" -g "$FILE_RUNTIME_GROUP" -m 0755 \
    "$runtime_wrapper_tmp" "$RUNTIME_ROOT/bin/hermes"
rm -f "$runtime_wrapper_tmp"

say "寫入 Runtime 帳號 PATH"
zprofile="$RUNTIME_HOME/.zprofile"
zprofile_tmp="$TEMP_ROOT/hermes-zprofile"
backup_file_state zprofile "$zprofile" || exit 1
if root_cmd test -f "$TXN_ROLLBACK_DIR/zprofile.existed"; then
    ZPROFILE_EXISTED=1
    ZPROFILE_BACKUP="$TXN_ROLLBACK_DIR/zprofile"
    root_cmd cat "$zprofile" > "$zprofile_tmp"
else
    : > "$zprofile_tmp"
fi
/usr/bin/sed -i.bak '/# BEGIN Hermes LLM A.R. Protected Runtime/,/# END Hermes LLM A.R. Protected Runtime/d' "$zprofile_tmp" 2>/dev/null || true
rm -f "${zprofile_tmp}.bak"
cat >> "$zprofile_tmp" <<EOF_PROFILE

# BEGIN Hermes LLM A.R. Protected Runtime
export PATH="$RUNTIME_ROOT/bin:\$PATH"
export HERMES_HOME="$RUNTIME_ROOT"
export HERMES_WORKSPACE="$WORKSPACE"
# END Hermes LLM A.R. Protected Runtime
EOF_PROFILE
root_cmd install -o "$FILE_RUNTIME_USER" -g "$FILE_RUNTIME_GROUP" -m 0644 "$zprofile_tmp" "$zprofile"
rm -f "$zprofile_tmp"

runtime_desktop="$RUNTIME_HOME/Desktop"
if root_cmd test -d "$runtime_desktop"; then
    desktop_launcher_path="$runtime_desktop/Start_Hermes_LLM_AR.command"
    backup_file_state desktop-launcher "$desktop_launcher_path" || exit 1
    if root_cmd test -f "$TXN_ROLLBACK_DIR/desktop-launcher.existed"; then
        DESKTOP_LAUNCHER_EXISTED=1
        DESKTOP_LAUNCHER_BACKUP="$TXN_ROLLBACK_DIR/desktop-launcher"
    fi
    desktop_launcher_tmp="$TEMP_ROOT/Start_Hermes_LLM_AR.command"
    cat > "$desktop_launcher_tmp" <<EOF_DESKTOP
#!/usr/bin/env bash
set -euo pipefail
exec "$RUNTIME_ROOT/bin/hermes" "\$@"
EOF_DESKTOP
    root_cmd install -o "$FILE_RUNTIME_USER" -g "$FILE_RUNTIME_GROUP" -m 0755 \
        "$desktop_launcher_tmp" "$runtime_desktop/Start_Hermes_LLM_AR.command"
    rm -f "$desktop_launcher_tmp"
else
    root_cmd touch "$TXN_ROLLBACK_DIR/desktop-launcher.absent"
    root_cmd chmod 0600 "$TXN_ROLLBACK_DIR/desktop-launcher.absent"
fi
write_transaction runtime_entrypoints_ready

say "建立全域安裝紀錄"
manifest_tmp="$(TMPDIR="$TEMP_ROOT" ar_write_manifest "$LLM_AR_INSTALL_MANIFEST" "$VERSION" "$ADMIN_USER" \
    "$RUNTIME_USER" "$RUNTIME_HOME" "$RUNTIME_ROOT" "$WORKSPACE" "$INSTALL_DIR" \
    "$(date -u +%Y-%m-%dT%H:%M:%SZ)")"
root_cmd install -o "$ROOT_OWNER" -g "$ROOT_GROUP" -m 0644 "$manifest_tmp" "$LLM_AR_INSTALL_MANIFEST"
rm -f "$manifest_tmp"

say "驗證 Runtime 帳號不能修改程式，但可以執行"
ar_user_test_path "$RUNTIME_USER" -x "$(dirname "$INSTALL_DIR")" || \
    fail "Runtime 無法穿越受保護程式父目錄：$(dirname "$INSTALL_DIR")"
ar_user_test_path "$RUNTIME_USER" -r "$INSTALL_DIR/pyproject.toml" || \
    fail "Runtime 無法讀取程式。"
ar_user_test_path "$RUNTIME_USER" -x "$INSTALL_DIR/bin/hermes-protected" || \
    fail "Runtime 無法執行程式。"
if [ "${HERMES_LLM_AR_TEST_NO_SUDO:-0}" != "1" ]; then
    if ar_user_test_path "$RUNTIME_USER" -w "$INSTALL_DIR"; then
        fail "安全驗證失敗：Runtime 帳號仍可寫入受保護程式目錄。"
    fi
fi
say "驗證 Runtime 可寫資料區與安全工作目錄"
runtime_pwd="$(runtime_cmd /bin/pwd)"
[ "$runtime_pwd" = "$WORKSPACE" ] || \
    fail "Runtime 安全工作目錄錯誤：預期 ${WORKSPACE}，實際 ${runtime_pwd}"
runtime_cmd /bin/sh -c 'probe="$HERMES_HOME/tmp/.llm_ar-write-probe-$$"; : > "$probe"; rm -f "$probe"'
if [ "${HERMES_LLM_AR_TEST_NO_SUDO:-0}" != "1" ]; then
    runtime_cmd "$VENV_PY" - <<'PY_RUNTIME'
import openai, yaml, telegram
from gateway.config import PlatformConfig
from plugins.platforms.telegram.adapter import TelegramAdapter, check_telegram_requirements
from plugins.context_engine import load_context_engine
from llm_ar.storage_pressure import SOFT_WATERMARK, HARD_WATERMARK, snapshot
engine = load_context_engine("llm_ar")
assert engine is not None and engine.name == "llm_ar"
assert SOFT_WATERMARK == 0.70 and HARD_WATERMARK == 0.85
assert callable(snapshot)
assert check_telegram_requirements()
TelegramAdapter(PlatformConfig(enabled=True, token="123456:TESTTOKEN", extra={}))
assert telegram.__version__ == "22.6"
print("PASS: Runtime imports Telegram 22.6 adapter, OpenAI, PyYAML and installed LLM A.R. package")
PY_RUNTIME
fi
write_transaction runtime_ready

if [ "${HERMES_LLM_AR_TEST_FAIL_AFTER_RUNTIME_ARTIFACTS:-0}" = "1" ]; then
    fail "測試注入：Runtime 交易完成後中止。"
fi

say "解析 Runtime Volume 磁碟壓力配額"
runtime_cmd "$VENV_PY" "$INSTALL_DIR/tools/enable_llm_ar.py" \
    --config "$RUNTIME_ROOT/config.yaml"
runtime_cmd "$VENV_PY" - "$RUNTIME_ROOT/config.yaml" <<'PY_STORAGE_PRESSURE'
import sys,yaml
from llm_ar.storage_pressure import SOFT_WATERMARK,HARD_WATERMARK,snapshot
path=sys.argv[1]
data=yaml.safe_load(open(path,encoding='utf-8')) or {}
policy=data.get('storage_pressure') or {}
current=snapshot(path)
assert abs(float(policy['soft_watermark'])-SOFT_WATERMARK) < 1e-9
assert abs(float(policy['hard_watermark'])-HARD_WATERMARK) < 1e-9
assert ((data.get('context') or {}).get('engine')) == 'llm_ar'
print(f"PASS: Storage Pressure SOFT=70% HARD=85% total={current.total_bytes} soft_limit={current.soft_limit_bytes} hard_limit={current.hard_limit_bytes} reserve={current.reserve_present_bytes}")
PY_STORAGE_PRESSURE

say "自動設定 LLM A／LLM R 模型"
if [ "$SKIP_CONFIG" = "1" ]; then
    echo "已略過模型設定。"
else
    backup_runtime_config_state
    set +e
    runtime_cmd "$INSTALL_DIR/tools/configure_llm_ar.sh" --auto --non-interactive
    config_rc=$?
    set -e
    case "$config_rc" in
        0) echo "LLM A／LLM R 模型設定完成。" ;;
        3) echo "LLM A／LLM R 已獨立處理；至少一個角色仍待設定，既有成功角色已保留。" ;;
        *)
            echo "目前尚未完成 LLM A／LLM R Server 設定；安裝仍完成，待設定狀態會明確記錄。"
            runtime_cmd "$INSTALL_DIR/tools/configure_llm_ar.sh" --defer-model-setup || \
                fail "無法建立 LLM A／LLM R 待設定狀態；Runtime 設定可能不可寫。"
            ;;
    esac
fi

say "執行安裝後檢查"
if [ "$SKIP_CONFIG" = "1" ]; then
    runtime_cmd /usr/bin/env LLM_AR_DOCTOR_ALLOW_MISSING_CONFIG=1 LLM_AR_DOCTOR_ALLOW_PENDING_MODELS=1 "$INSTALL_DIR/tools/doctor_llm_ar.sh"
else
    runtime_cmd /usr/bin/env LLM_AR_DOCTOR_ALLOW_PENDING_MODELS=1 "$INSTALL_DIR/tools/doctor_llm_ar.sh"
fi

write_transaction committed
# Upgrade cleanup: remove only the obsolete desktop launcher after the transaction committed.
root_cmd rm -f "$RUNTIME_HOME/Desktop/Start_Hermes_LLM_AR.command" 2>/dev/null || true
refresh_loaded_runtime_gateway
if [ -n "$BACKUP_DIR" ] && (root_cmd test -e "$BACKUP_DIR" || root_cmd test -L "$BACKUP_DIR"); then
    root_cmd rm -rf "$BACKUP_DIR"
fi
root_cmd rm -f "$TXN_FILE"
if [ -n "$TXN_ROLLBACK_DIR" ]; then
    root_cmd rm -rf "$TXN_ROLLBACK_DIR"
fi
TXN_ACTIVE=0
MANIFEST_TRACKING_ACTIVE=0
INSTALL_MUTATED=0
RUNTIME_ARTIFACTS_MUTATED=0
CONFIG_MUTATED=0

# Only after the new installation has committed and verified do we retire the
# 0.2.5 protected-code/state paths.  They are moved to neutral rollback names,
# eliminating the old architecture name while preserving a manual recovery
# point.  A failure before this point leaves the previous installation intact.
if [ "$LEGACY_MIGRATION" -eq 1 ]; then
    legacy_code_archive="$DEFAULT_INSTALL_PARENT/.legacy-0.2.5-code-${STAMP}"
    legacy_state_archive="$LLM_AR_GLOBAL_STATE_DIR/legacy-0.2.5-state-${STAMP}"
    if [ -n "$LEGACY_INSTALL_DIR" ] && [ "$LEGACY_INSTALL_DIR" != "$INSTALL_DIR" ] &&        (root_cmd test -e "$LEGACY_INSTALL_DIR" || root_cmd test -L "$LEGACY_INSTALL_DIR"); then
        ar_validate_destructive_path "$LEGACY_INSTALL_DIR" || fail "舊安裝路徑不安全，拒絕遷移。"
        root_cmd mv "$LEGACY_INSTALL_DIR" "$legacy_code_archive"
        echo "舊版程式已移至中性回復點：$legacy_code_archive"
    fi
    if root_cmd test -d "$LEGACY_GLOBAL_STATE_DIR" && [ "$LEGACY_GLOBAL_STATE_DIR" != "$LLM_AR_GLOBAL_STATE_DIR" ]; then
        ar_validate_destructive_path "$LEGACY_GLOBAL_STATE_DIR" || fail "舊狀態路徑不安全，拒絕遷移。"
        root_cmd mv "$LEGACY_GLOBAL_STATE_DIR" "$legacy_state_archive"
        echo "舊版安裝紀錄已移至中性回復點：$legacy_state_archive"
    fi
fi

cat <<EOF_DONE

============================================================
LLM A.R. 0.3.4 安裝完成
============================================================
受保護程式：$INSTALL_DIR
Runtime 帳號：$RUNTIME_USER
Runtime 資料：$RUNTIME_ROOT
Workspace：$WORKSPACE
管理紀錄：$LLM_AR_INSTALL_MANIFEST
安裝紀錄：$LOG_FILE

請登入「${RUNTIME_USER}」帳號後開啟 Terminal，執行：
  hermes

管理員日後可雙擊：
  LLM_AR.command
EOF_DONE
