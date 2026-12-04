#!/usr/bin/env bash
# ua-tool-license: PolyForm-Noncommercial-1.2.0
# Copyright (c) 2026 Jimmy Yang。本工具由 Jimmy Yang 編寫，納入 Universe Agent。授權：PolyForm Noncommercial 1.2.0。
set -euo pipefail
SCRIPT_DIR="$(cd "$(dirname "$0")" && pwd)"
# shellcheck source=/dev/null
. "$SCRIPT_DIR/protected_layout_lib.sh"
ar_require_macos || exit 1
ar_load_manifest || exit 1

POLICY_FILE="$LLM_AR_GLOBAL_STATE_DIR/path-policy.txt"
RUNTIME_GROUP="$(ar_user_group "$LLM_AR_RUNTIME_USER")"
DENY_RIGHTS="list,search,read,readattr,readextattr,readsecurity,write,append,execute,delete,delete_child,writeattr,writeextattr,writesecurity,chown,file_inherit,directory_inherit"
DENY_ENTRY="$LLM_AR_RUNTIME_USER deny $DENY_RIGHTS"

root_cmd() { /usr/bin/sudo "$@"; }

show_status() {
    echo "Runtime 帳號：$LLM_AR_RUNTIME_USER"
    echo "Workspace：$LLM_AR_WORKSPACE"
    echo "受保護程式：$LLM_AR_INSTALL_DIR"
    echo ""
    if /usr/bin/sudo /bin/sh -c 'test -f "$1"' sh "$POLICY_FILE"; then
        echo "已記錄的黑名單根目錄："
        /usr/bin/sudo /bin/cat "$POLICY_FILE"
    else
        echo "目前沒有黑名單紀錄。"
    fi
}

validate_private_path() {
    local path="$1"
    ar_validate_absolute_path "$path" || return 1
    [ -e "$path" ] || { ar_fail "路徑不存在：$path"; return 1; }
    if ar_path_is_within "$path" "$LLM_AR_RUNTIME_HOME" || \
       ar_path_is_within "$LLM_AR_RUNTIME_HOME" "$path"; then
        ar_fail "不可把 Runtime 帳號家目錄設為黑名單。"
        return 1
    fi
    if ar_path_is_within "$path" "$LLM_AR_WORKSPACE" || \
       ar_path_is_within "$LLM_AR_WORKSPACE" "$path"; then
        ar_fail "黑名單不可包含 Agent Workspace。"
        return 1
    fi
    if ar_path_is_within "$path" "$LLM_AR_INSTALL_DIR" || \
       ar_path_is_within "$LLM_AR_INSTALL_DIR" "$path"; then
        ar_fail "黑名單不可包含 Hermes 程式本體。"
        return 1
    fi
}

apply_workspace() {
    echo "正在確認 Workspace 權限：$LLM_AR_WORKSPACE"
    ar_validate_workspace_path "$LLM_AR_WORKSPACE" || return 1
    if root_cmd test -L "$LLM_AR_WORKSPACE"; then
        ar_fail "Workspace 不可是符號連結：$LLM_AR_WORKSPACE"
        return 1
    fi
    root_cmd install -d -o "$LLM_AR_RUNTIME_USER" -g "$RUNTIME_GROUP" -m 0700 "$LLM_AR_WORKSPACE"
    root_cmd /usr/bin/chflags -R nouchg,noschg "$LLM_AR_WORKSPACE" 2>/dev/null || true
    root_cmd find -P "$LLM_AR_WORKSPACE" -exec chown -h "$LLM_AR_RUNTIME_USER:$RUNTIME_GROUP" '{}' +
    root_cmd find -P "$LLM_AR_WORKSPACE" -type d -exec chmod 0700 '{}' +
    root_cmd find -P "$LLM_AR_WORKSPACE" -type f -exec chmod u+rwX,go-rwx '{}' +

    case "$LLM_AR_WORKSPACE" in
        /Volumes/*)
            info="$(/usr/sbin/diskutil info "$LLM_AR_WORKSPACE" 2>/dev/null || true)"
            if ! printf '%s\n' "$info" | /usr/bin/grep -Eq 'File System Personality:.*(APFS|Journaled HFS\+|Case-sensitive APFS)'; then
                echo "警告：外接 Workspace 似乎不是 APFS／HFS+；ACL 與擁有權可能無法可靠運作。"
            fi
            if printf '%s\n' "$info" | /usr/bin/grep -Eq 'Owners:[[:space:]]+Disabled'; then
                echo "錯誤：此磁碟停用了檔案擁有權。請先在 Finder『取得資訊』取消『忽略此卷宗的擁有權』。"
                return 1
            fi
            ;;
    esac
    echo "PASS：Workspace 由 $LLM_AR_RUNTIME_USER 擁有並可讀寫。"
}

verify_private_path_denied() {
    local path="$1"
    if ar_exec_user_cwd "$LLM_AR_RUNTIME_USER" "$LLM_AR_RUNTIME_HOME" "$LLM_AR_WORKSPACE" \
        /bin/ls "$path" >/dev/null 2>&1; then
        echo "FAIL：Runtime 帳號仍能列出黑名單目錄：$path"
        return 1
    fi
    if ar_user_test_path "$LLM_AR_RUNTIME_USER" -r "$path" || \
       ar_user_test_path "$LLM_AR_RUNTIME_USER" -w "$path" || \
       ar_user_test_path "$LLM_AR_RUNTIME_USER" -x "$path"; then
        echo "FAIL：Runtime 帳號仍保有黑名單目錄的讀／寫／搜尋權限：$path"
        return 1
    fi
    echo "PASS：已以 Runtime 帳號實測，無法列出、讀取、寫入或搜尋該目錄。"
}

apply_private_path() {
    local path="$1"
    validate_private_path "$path" || return 1
    echo "正在對黑名單根目錄加入 OS ACL：$path"
    # Remove an identical prior managed entry when present, then add one clean entry.
    root_cmd /bin/chmod -a "$DENY_ENTRY" "$path" 2>/dev/null || true
    root_cmd /bin/chmod +a "$DENY_ENTRY" "$path"
    root_cmd mkdir -p "$LLM_AR_GLOBAL_STATE_DIR"
    if root_cmd /bin/sh -c 'test -f "$1"' sh "$POLICY_FILE"; then
        if ! root_cmd /usr/bin/grep -Fxq "$path" "$POLICY_FILE"; then
            printf '%s\n' "$path" | root_cmd /usr/bin/tee -a "$POLICY_FILE" >/dev/null
        fi
    else
        printf '%s\n' "$path" | root_cmd /usr/bin/tee "$POLICY_FILE" >/dev/null
    fi
    root_cmd chown root:wheel "$POLICY_FILE"
    root_cmd chmod 0600 "$POLICY_FILE"
    verify_private_path_denied "$path"
}

remove_private_path() {
    local path="$1"
    validate_private_path "$path" || return 1
    root_cmd /bin/chmod -a "$DENY_ENTRY" "$path" 2>/dev/null || true
    if root_cmd /bin/sh -c 'test -f "$1"' sh "$POLICY_FILE"; then
        tmp="$(/usr/bin/mktemp "${TMPDIR:-/tmp}/llm_ar-policy.XXXXXX")" || return 1
        root_cmd /usr/bin/grep -Fvx "$path" "$POLICY_FILE" > "$tmp" || true
        root_cmd install -o root -g wheel -m 0600 "$tmp" "$POLICY_FILE"
        rm -f "$tmp"
    fi
    echo "已移除這一筆 Hermes 管理的拒絕 ACL：$path"
}

case "${1:-}" in
    --status) show_status; exit 0 ;;
    --apply-workspace) /usr/bin/sudo -v; apply_workspace; exit $? ;;
    --deny)
        [ -n "${2:-}" ] || { echo "用法：$0 --deny /path"; exit 2; }
        /usr/bin/sudo -v; apply_private_path "$2"; exit $?
        ;;
    --remove)
        [ -n "${2:-}" ] || { echo "用法：$0 --remove /path"; exit 2; }
        /usr/bin/sudo -v; remove_private_path "$2"; exit $?
        ;;
esac

cat <<EOF_MENU
============================================================
Hermes LLM A.R. 路徑隔離／ACL 設定
============================================================
Runtime 帳號：$LLM_AR_RUNTIME_USER
Workspace：$LLM_AR_WORKSPACE

這個工具只修改你明確指定的路徑。
黑名單 ACL 會拒絕 Runtime 帳號從 GUI 或 Terminal 存取該根目錄。
EOF_MENU

/usr/bin/sudo -v
apply_workspace

while true; do
    echo ""
    read -r -p "要加入黑名單的敏感資料夾（直接 Enter 結束）: " private_path
    [ -n "$private_path" ] || break
    apply_private_path "$private_path"
done

show_status
