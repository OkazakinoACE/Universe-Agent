#!/usr/bin/env bash
# ua-tool-license: PolyForm-Noncommercial-1.2.0
# Copyright (c) 2026 Jimmy Yang。本工具由 Jimmy Yang 編寫，納入 Universe Agent。授權：PolyForm Noncommercial 1.2.0。
# Shared macOS protected-install/runtime-layout helpers for LLM A.R. 0.3.4.
# Bash 3.2 compatible.

LLM_AR_GLOBAL_STATE_DIR="${LLM_AR_GLOBAL_STATE_DIR:-/Library/Application Support/HermesAgent/LLM-AR-State}"
LLM_AR_INSTALL_MANIFEST="${LLM_AR_INSTALL_MANIFEST:-$LLM_AR_GLOBAL_STATE_DIR/install.plist}"

ar_fail() {
    echo "錯誤：$*" >&2
    return 1
}

# Test a path as a target Runtime user without assuming where the external
# `test` executable lives. macOS provides `test` as a /bin/sh builtin, while
# a fixed external `test` path is not guaranteed to exist. Positional parameters keep paths
# containing spaces and non-ASCII characters intact.
ar_user_test_path() {
    local user="$1" predicate="$2" path="$3"
    case "$predicate" in
        -e|-f|-d|-r|-w|-x) ;;
        *) ar_fail "不支援的路徑測試：$predicate"; return 2 ;;
    esac
    if [ "${HERMES_LLM_AR_TEST_NO_SUDO:-0}" = "1" ]; then
        (
            cd / || exit 72
            /bin/sh -c 'test "$1" "$2"' sh "$predicate" "$path"
        )
    else
        (
            cd / || exit 72
            /usr/bin/sudo -H -u "$user" /bin/sh -c 'test "$1" "$2"' sh "$predicate" "$path"
        )
    fi
}

# Execute a command as the Runtime user without inheriting the administrator's
# current working directory.  This is important when the ZIP lives under an
# administrator-only Downloads directory: sudo normally preserves cwd, and the
# target Standard User may fail in getcwd() before Python even starts.
#
# The outer subshell first changes to / (world-traversable), then the child shell
# changes to the explicitly approved Runtime cwd before exec.  Positional
# parameters preserve spaces and non-ASCII characters safely on macOS Bash 3.2.
ar_exec_user_cwd() {
    local user="$1" runtime_home="$2" safe_cwd="$3"
    shift 3
    [ "$#" -gt 0 ] || { ar_fail "Runtime 執行命令不可為空。"; return 2; }
    ar_validate_runtime_user "$user" || return 1
    ar_validate_absolute_path "$runtime_home" || return 1
    ar_validate_absolute_path "$safe_cwd" || return 1

    if [ "${HERMES_LLM_AR_TEST_NO_SUDO:-0}" = "1" ] || [ "$(/usr/bin/id -un)" = "$user" ]; then
        (
            cd / || exit 72
            /usr/bin/env HOME="$runtime_home" USER="$user" LOGNAME="$user" \
                /bin/sh -c 'cd "$1" || exit 73; shift; exec "$@"' \
                llm_ar-runtime "$safe_cwd" "$@"
        )
    else
        (
            cd / || exit 72
            /usr/bin/sudo -H -u "$user" /usr/bin/env \
                HOME="$runtime_home" USER="$user" LOGNAME="$user" \
                /bin/sh -c 'cd "$1" || exit 73; shift; exec "$@"' \
                llm_ar-runtime "$safe_cwd" "$@"
        )
    fi
}

ar_require_macos() {
    if [ "$(uname -s)" != "Darwin" ] && [ "${HERMES_LLM_AR_ALLOW_NON_DARWIN_TEST:-0}" != "1" ]; then
        ar_fail "這個功能只支援 macOS。"
    fi
}

ar_validate_plain_value() {
    case "$1" in
        *$'\n'*|*$'\r'*|*$'\t'*) return 1 ;;
    esac
    return 0
}

ar_validate_absolute_path() {
    local value="$1"
    [ -n "$value" ] || { ar_fail "路徑不可為空。"; return 1; }
    ar_validate_plain_value "$value" || { ar_fail "路徑不可包含換行或 Tab。"; return 1; }
    case "$value" in
        /*) ;;
        *) ar_fail "必須使用絕對路徑：$value"; return 1 ;;
    esac
    case "$value" in
        //*|*/./*|*/../*|*/.|*/..|*//*)
            ar_fail "路徑不可包含 //、. 或 .. 元件：$value"
            return 1
            ;;
    esac
    # Allow macOS ephemeral temp roots. On Darwin, pytest/mktemp often resolve
    # through the /var/folders symlink (not only /private/var/folders), and the
    # broad /var/* ban below would otherwise reject every tmp_path-based test
    # install while still correctly blocking /var itself and other system dirs.
    case "$value" in
        /tmp|/tmp/*|/private/tmp|/private/tmp/*|/var/folders|/var/folders/*|/private/var/folders|/private/var/folders/*|/var/tmp|/var/tmp/*|/private/var/tmp|/private/var/tmp/*)
            return 0
            ;;
    esac
    case "$value" in
        /|/System|/System/*|/bin|/bin/*|/sbin|/sbin/*|/usr|/usr/bin|/usr/bin/*|/usr/sbin|/usr/sbin/*|/etc|/etc/*|/private|/private/etc|/private/etc/*|/var|/var/*)
            ar_fail "不允許使用 macOS 系統或過度寬廣的路徑：$value"
            return 1
            ;;
    esac
    return 0
}

# Destructive operations (rm -rf / recursive ownership repair) require a path
# that is both valid and sufficiently specific.  This is a second line of
# defense against a malformed manifest or accidental custom path.
ar_validate_destructive_path() {
    local value="$1" stripped depth
    ar_validate_absolute_path "$value" || return 1
    stripped="${value#/}"
    depth="$(printf '%s\n' "$stripped" | /usr/bin/awk -F/ '{print NF}')"
    if [ "$depth" -lt 3 ] 2>/dev/null; then
        ar_fail "拒絕對過度寬廣的路徑執行破壞性操作：$value"
        return 1
    fi
    case "$value" in
        /Applications|/Library|/Library/Application\ Support|/Users|/Users/*|/Volumes|/Volumes/*)
            # /Users/<name> and /Volumes/<name> themselves are still too broad.
            if [ "$depth" -lt 3 ] 2>/dev/null; then
                ar_fail "拒絕對使用者家目錄或磁碟根目錄執行破壞性操作：$value"
                return 1
            fi
            ;;
    esac
    return 0
}


ar_is_user_home_path() {
    local value="$1" stripped depth
    case "$value" in
        /Users/*)
            stripped="${value#/}"
            depth="$(printf '%s\n' "$stripped" | /usr/bin/awk -F/ '{print NF}')"
            [ "$depth" -eq 2 ] 2>/dev/null && return 0
            ;;
    esac
    return 1
}

# Workspace may be a dedicated subtree OR the runtime user's home directory.
# Callers must never recursively chown/chmod/rm -rf a home root.
ar_validate_workspace_path() {
    local value="$1"
    ar_validate_absolute_path "$value" || return 1
    if ar_is_user_home_path "$value"; then
        return 0
    fi
    ar_validate_destructive_path "$value"
}

ar_refuse_symlink_root() {
    local path="$1" label="$2"
    if [ -L "$path" ]; then
        ar_fail "${label} 不可是符號連結：$path"
        return 1
    fi
    return 0
}

ar_user_home() {
    local user="$1"
    if [ "${HERMES_LLM_AR_ALLOW_NON_DARWIN_TEST:-0}" = "1" ]; then
        printf '%s\n' "${HERMES_LLM_AR_TEST_USER_HOME:-/Users/$user}"
        return 0
    fi
    /usr/bin/dscl . -read "/Users/$user" NFSHomeDirectory 2>/dev/null | /usr/bin/awk '{$1=""; sub(/^ /,""); print}'
}

ar_user_uid() {
    local user="$1"
    if [ "${HERMES_LLM_AR_ALLOW_NON_DARWIN_TEST:-0}" = "1" ]; then
        printf '%s\n' "${HERMES_LLM_AR_TEST_UID:-501}"
        return 0
    fi
    /usr/bin/id -u "$user" 2>/dev/null
}

ar_user_group() {
    local user="$1"
    if [ "${HERMES_LLM_AR_ALLOW_NON_DARWIN_TEST:-0}" = "1" ]; then
        printf '%s\n' "${HERMES_LLM_AR_TEST_GROUP:-staff}"
        return 0
    fi
    /usr/bin/id -gn "$user" 2>/dev/null
}

ar_is_admin_user() {
    local user="$1"
    if [ "${HERMES_LLM_AR_ALLOW_NON_DARWIN_TEST:-0}" = "1" ]; then
        [ "${HERMES_LLM_AR_TEST_USER_IS_ADMIN:-0}" = "1" ]
        return
    fi
    /usr/sbin/dseditgroup -o checkmember -m "$user" admin 2>/dev/null | /usr/bin/grep -q 'yes'
}

ar_validate_runtime_user() {
    local user="$1"
    local uid home
    ar_validate_plain_value "$user" || { ar_fail "帳號名稱格式無效。"; return 1; }
    case "$user" in
        ''|_*|root|daemon|nobody) ar_fail "不可使用系統帳號：$user"; return 1 ;;
        *[!A-Za-z0-9._-]*) ar_fail "帳號名稱含有不允許字元：$user"; return 1 ;;
    esac
    uid="$(ar_user_uid "$user" 2>/dev/null || true)"
    [ -n "$uid" ] || { ar_fail "找不到本機帳號：$user"; return 1; }
    if [ "$uid" -lt 500 ] 2>/dev/null; then
        ar_fail "帳號 ${user} 的 UID=${uid}，不是一般互動式使用者。"
        return 1
    fi
    home="$(ar_user_home "$user" 2>/dev/null || true)"
    [ -n "$home" ] || { ar_fail "無法取得 $user 的家目錄。"; return 1; }
    ar_validate_absolute_path "$home" || return 1
    if ar_is_admin_user "$user" && [ "${HERMES_LLM_AR_ALLOW_ADMIN_RUNTIME:-0}" != "1" ]; then
        ar_fail "$user 是管理員帳號。請選擇 Standard User；若刻意允許，設定 HERMES_LLM_AR_ALLOW_ADMIN_RUNTIME=1。"
        return 1
    fi
    return 0
}

ar_list_candidate_users() {
    if [ "${HERMES_LLM_AR_ALLOW_NON_DARWIN_TEST:-0}" = "1" ]; then
        printf '%s\n' "${HERMES_LLM_AR_TEST_RUNTIME_USER:-hermes_agent}"
        return 0
    fi
    /usr/bin/dscl . -list /Users UniqueID 2>/dev/null | /usr/bin/awk '$2 >= 500 {print $1}' | while IFS= read -r user; do
        case "$user" in _*|root|daemon|nobody|'') continue ;; esac
        home="$(ar_user_home "$user" 2>/dev/null || true)"
        [ -n "$home" ] || continue
        printf '%s\n' "$user"
    done
}

ar_check_external_volume_security() {
    local path="$1" probe info
    case "$path" in
        /Volumes/*) ;;
        *) return 0 ;;
    esac
    if [ "${HERMES_LLM_AR_ALLOW_NON_DARWIN_TEST:-0}" = "1" ]; then
        return 0
    fi
    probe="$path"
    while [ ! -e "$probe" ] && [ "$probe" != "/Volumes" ] && [ "$probe" != "/" ]; do
        probe="$(/usr/bin/dirname "$probe")"
    done
    info="$(/usr/sbin/diskutil info "$probe" 2>/dev/null || true)"
    [ -n "$info" ] || { ar_fail "無法辨識外接磁碟：$path"; return 1; }
    if ! printf '%s
' "$info" | /usr/bin/grep -Eq 'File System Personality:.*(APFS|Journaled HFS\+)'; then
        ar_fail "外接 Workspace 必須位於 APFS 或 HFS+：$path"
        return 1
    fi
    if printf '%s
' "$info" | /usr/bin/grep -Eq 'Owners:[[:space:]]+Disabled'; then
        ar_fail "外接磁碟已停用檔案擁有權。請在 Finder『取得資訊』取消『忽略此卷宗的擁有權』。"
        return 1
    fi
    return 0
}

ar_path_is_within() {
    local child="${1%/}"
    local parent="${2%/}"
    [ "$child" = "$parent" ] && return 0
    case "$child" in "$parent"/*) return 0 ;; esac
    return 1
}

ar_validate_layout_paths() {
    local install_dir="$1" runtime_home="$2" runtime_root="$3" workspace="$4"
    ar_validate_absolute_path "$install_dir" || return 1
    ar_validate_absolute_path "$runtime_root" || return 1
    ar_validate_absolute_path "$workspace" || return 1
    if ar_path_is_within "$install_dir" "$runtime_home"; then
        ar_fail "受保護程式不可安裝在 Runtime 帳號家目錄內：$install_dir"
        return 1
    fi
    if ar_path_is_within "$install_dir" "$runtime_root" || ar_path_is_within "$runtime_root" "$install_dir"; then
        ar_fail "程式位置與 Runtime 資料位置不可互相包含。"
        return 1
    fi
    if ar_path_is_within "$install_dir" "$workspace" || ar_path_is_within "$workspace" "$install_dir"; then
        ar_fail "程式位置與 Workspace 不可互相包含。"
        return 1
    fi
    return 0
}

ar_manifest_get() {
    local key="$1" manifest="${2:-$LLM_AR_INSTALL_MANIFEST}"
    [ -f "$manifest" ] || return 1
    if [ "${HERMES_LLM_AR_ALLOW_NON_DARWIN_TEST:-0}" = "1" ] && [ ! -x /usr/bin/plutil ]; then
        /usr/bin/python3 - "$manifest" "$key" <<'PY'
import plistlib, sys
with open(sys.argv[1], 'rb') as f:
    data = plistlib.load(f)
value = data.get(sys.argv[2], '')
print(value if not isinstance(value, bool) else ('true' if value else 'false'))
PY
    else
        /usr/bin/plutil -extract "$key" raw -o - "$manifest" 2>/dev/null
    fi
}

ar_load_manifest() {
    local manifest="${1:-$LLM_AR_INSTALL_MANIFEST}"
    [ -f "$manifest" ] || { ar_fail "找不到安裝紀錄：$manifest"; return 1; }
    LLM_AR_VERSION="$(ar_manifest_get Version "$manifest")"
    LLM_AR_RUNTIME_USER="$(ar_manifest_get RuntimeUser "$manifest")"
    LLM_AR_RUNTIME_HOME="$(ar_manifest_get RuntimeHome "$manifest")"
    LLM_AR_RUNTIME_ROOT="$(ar_manifest_get RuntimeRoot "$manifest")"
    LLM_AR_WORKSPACE="$(ar_manifest_get Workspace "$manifest")"
    LLM_AR_INSTALL_DIR="$(ar_manifest_get InstallDir "$manifest")"
    LLM_AR_ADMIN_USER="$(ar_manifest_get AdminUser "$manifest")"
    [ -n "$LLM_AR_RUNTIME_USER" ] && [ -n "$LLM_AR_RUNTIME_HOME" ] && \
        [ -n "$LLM_AR_RUNTIME_ROOT" ] && [ -n "$LLM_AR_WORKSPACE" ] && \
        [ -n "$LLM_AR_INSTALL_DIR" ] || {
        ar_fail "安裝紀錄缺少必要拓撲欄位：$manifest"
        return 1
    }
    export LLM_AR_VERSION LLM_AR_RUNTIME_USER LLM_AR_RUNTIME_HOME LLM_AR_RUNTIME_ROOT
    export LLM_AR_WORKSPACE LLM_AR_INSTALL_DIR LLM_AR_ADMIN_USER
}

ar_write_manifest() {
    local manifest="$1" version="$2" admin_user="$3" runtime_user="$4"
    local runtime_home="$5" runtime_root="$6" workspace="$7" install_dir="$8"
    local created_at="$9"
    local tmp
    local plist_tool="/usr/bin/plutil"
    tmp="$(/usr/bin/mktemp "${TMPDIR:-/tmp}/llm_ar-install-manifest.XXXXXX")" || return 1

    if [ "${HERMES_LLM_AR_ALLOW_NON_DARWIN_TEST:-0}" = "1" ] && [ ! -x "$plist_tool" ]; then
        /usr/bin/python3 - "$tmp" "$version" "$admin_user" "$runtime_user" "$runtime_home" "$runtime_root" "$workspace" "$install_dir" "$created_at" <<'PY'
import plistlib, sys
keys = ['Version','AdminUser','RuntimeUser','RuntimeHome','RuntimeRoot','Workspace','InstallDir','InstalledAt']
with open(sys.argv[1], 'wb') as f:
    plistlib.dump(dict(zip(keys, sys.argv[2:])), f)
PY
    else
        "$plist_tool" -create xml1 "$tmp"
        "$plist_tool" -insert Version -string "$version" "$tmp"
        "$plist_tool" -insert AdminUser -string "$admin_user" "$tmp"
        "$plist_tool" -insert RuntimeUser -string "$runtime_user" "$tmp"
        "$plist_tool" -insert RuntimeHome -string "$runtime_home" "$tmp"
        "$plist_tool" -insert RuntimeRoot -string "$runtime_root" "$tmp"
        "$plist_tool" -insert Workspace -string "$workspace" "$tmp"
        "$plist_tool" -insert InstallDir -string "$install_dir" "$tmp"
        "$plist_tool" -insert InstalledAt -string "$created_at" "$tmp"
    fi
    printf '%s\n' "$tmp"
}

ar_runtime_exec() {
    ar_load_manifest "${1:-$LLM_AR_INSTALL_MANIFEST}" || return 1
    shift || true
    if [ "$#" -eq 0 ]; then
        set -- "$LLM_AR_RUNTIME_ROOT/bin/hermes"
    fi
    ar_exec_user_cwd "$LLM_AR_RUNTIME_USER" "$LLM_AR_RUNTIME_HOME" "$LLM_AR_WORKSPACE" \
        /usr/bin/env \
        HOME="$LLM_AR_RUNTIME_HOME" USER="$LLM_AR_RUNTIME_USER" LOGNAME="$LLM_AR_RUNTIME_USER" \
        HERMES_HOME="$LLM_AR_RUNTIME_ROOT" HERMES_INSTALL_DIR="$LLM_AR_INSTALL_DIR" \
        HERMES_WORKSPACE="$LLM_AR_WORKSPACE" \
        VIRTUAL_ENV="$LLM_AR_INSTALL_DIR/venv" HERMES_DISABLE_LAZY_INSTALLS=1 \
        "$@"
}
