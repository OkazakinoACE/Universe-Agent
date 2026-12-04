#!/usr/bin/env bash
# ua-tool-license: PolyForm-Noncommercial-1.2.0
# Copyright (c) 2026 Jimmy Yang。本工具由 Jimmy Yang 編寫，納入 Universe Agent。授權：PolyForm Noncommercial 1.2.0。
set -euo pipefail
SCRIPT_DIR="$(cd "$(dirname "$0")" && pwd)"
# shellcheck source=/dev/null
. "$SCRIPT_DIR/protected_layout_lib.sh"
ar_require_macos || exit 1

say() { printf '\n==> %s\n' "$*"; }

root_cmd() { /usr/bin/sudo "$@"; }

safe_remove_managed_tree() {
    local path="$1" label="$2"
    ar_validate_destructive_path "$path" || return 1
    if root_cmd test -L "$path"; then
        root_cmd rm -f "$path"
    else
        ar_refuse_symlink_root "$path" "$label" || return 1
        root_cmd /usr/bin/chflags -R nouchg,noschg "$path" 2>/dev/null || true
        root_cmd rm -rf "$path"
    fi
}

repair_runtime_tree() {
    local path="$1" label="$2" group="$3"
    ar_validate_destructive_path "$path" || return 1
    if root_cmd test -L "$path"; then
        ar_fail "${label} 不可是符號連結：$path"
        return 1
    fi
    root_cmd install -d -o "$LLM_AR_RUNTIME_USER" -g "$group" -m 0700 "$path"
    root_cmd /usr/bin/chflags -R nouchg,noschg "$path" 2>/dev/null || true
    root_cmd /bin/chmod -RN "$path" 2>/dev/null || true
    root_cmd find -P "$path" -exec chown -h "$LLM_AR_RUNTIME_USER:$group" '{}' +
    root_cmd find -P "$path" -type d -exec chmod 0700 '{}' +
    root_cmd find -P "$path" -type f -exec chmod u+rwX,go-rwx '{}' +
}

status_view() {
    ar_load_manifest || return 1
    cat <<EOF_STATUS
============================================================
LLM A.R. Protected Runtime 狀態
============================================================
產品：LLM A.R.
版本：$LLM_AR_VERSION
管理員：$LLM_AR_ADMIN_USER
Runtime 帳號：$LLM_AR_RUNTIME_USER
Runtime 家目錄：$LLM_AR_RUNTIME_HOME
Runtime 資料：$LLM_AR_RUNTIME_ROOT
Workspace：$LLM_AR_WORKSPACE
受保護程式：$LLM_AR_INSTALL_DIR
安裝紀錄：$LLM_AR_INSTALL_MANIFEST
EOF_STATUS
    echo ""
    [ -d "$LLM_AR_INSTALL_DIR" ] && echo "PASS：受保護程式存在" || echo "FAIL：受保護程式不存在"
    [ -x "$LLM_AR_RUNTIME_ROOT/bin/hermes" ] && echo "PASS：Runtime hermes 指令存在" || echo "FAIL：Runtime hermes 指令不存在"
    if ar_user_test_path "$LLM_AR_RUNTIME_USER" -w "$LLM_AR_INSTALL_DIR"; then
        echo "FAIL：Runtime 帳號可以寫入受保護程式"
    else
        echo "PASS：Runtime 帳號不可寫入受保護程式"
    fi
}

reconfigure_layout() {
    ar_load_manifest || return 1
    old_install="$LLM_AR_INSTALL_DIR"
    old_runtime_user="$LLM_AR_RUNTIME_USER"
    old_runtime_root="$LLM_AR_RUNTIME_ROOT"
    old_workspace="$LLM_AR_WORKSPACE"

    read -r -p "Runtime 帳號 [$old_runtime_user]: " new_user
    new_user="${new_user:-$old_runtime_user}"
    ar_validate_runtime_user "$new_user" || return 1
    new_home="$(ar_user_home "$new_user")"

    default_runtime_root="$old_runtime_root"
    default_workspace="$old_workspace"
    if [ "$new_user" != "$old_runtime_user" ]; then
        default_runtime_root="$new_home/.hermes"
        default_workspace="$new_home/HermesWorkspace"
    fi
    read -r -p "受保護程式位置 [$old_install]: " new_install
    new_install="${new_install:-$old_install}"
    read -r -p "Runtime 資料位置 [$default_runtime_root]: " new_runtime_root
    new_runtime_root="${new_runtime_root:-$default_runtime_root}"
    read -r -p "Workspace [$default_workspace]: " new_workspace
    new_workspace="${new_workspace:-$default_workspace}"
    ar_validate_layout_paths "$new_install" "$new_home" "$new_runtime_root" "$new_workspace" || return 1

    echo ""
    echo "即將重新部署："
    echo "  Runtime 帳號：$new_user"
    echo "  程式：$new_install"
    echo "  Runtime：$new_runtime_root"
    echo "  Workspace：$new_workspace"
    read -r -p "是否繼續？請輸入 YES（直接 Enter 取消）: " confirm
    [ "$confirm" = "YES" ] || { echo "已取消。"; return 0; }

    tmp_source="$(/usr/bin/mktemp -d "${TMPDIR:-/tmp}/hermes-llm_ar-reconfigure.XXXXXX")" || return 1
    chmod 0700 "$tmp_source"
    if command -v ditto >/dev/null 2>&1; then
        ditto "$old_install" "$tmp_source"
    else
        cp -a "$old_install/." "$tmp_source/"
    fi
    rm -rf "$tmp_source/venv" "$tmp_source/.python" "$tmp_source/.uv-cache" \
        "$tmp_source/.venv" "$tmp_source/.pytest_cache" "$tmp_source/bin/hermes-protected"
    find "$tmp_source" -type d -name __pycache__ -prune -exec rm -rf '{}' + 2>/dev/null || true

    set +e
    HERMES_LLM_AR_SOURCE_DIR="$tmp_source" \
    HERMES_RUNTIME_USER="$new_user" \
    HERMES_PROTECTED_INSTALL_DIR="$new_install" \
    HERMES_RUNTIME_ROOT="$new_runtime_root" \
    HERMES_WORKSPACE="$new_workspace" \
        "$tmp_source/tools/install_protected_macos.sh" --non-interactive
    install_rc=$?
    set -e
    rm -rf "$tmp_source"
    [ "$install_rc" -eq 0 ] || return "$install_rc"

    if [ "$new_install" != "$old_install" ] && [ -d "$old_install" ]; then
        read -r -p "新位置已完成。刪除舊程式位置 ${old_install}？請輸入 YES: " remove_old
        [ "$remove_old" = "YES" ] && safe_remove_managed_tree "$old_install" "舊程式位置"
    fi
    if [ "$new_user" != "$old_runtime_user" ]; then
        echo "舊 Runtime 資料沒有自動刪除：$old_runtime_root"
        echo "確認新帳號運作正常後，可由管理員自行移除。"
    fi
}

repair_update_architecture() {
    say "開始修復／更新至 LLM A.R. 0.3.4"
    "$SCRIPT_DIR/install_protected_macos.sh" --repair-update
}

repair_permissions() {
    ar_load_manifest || return 1
    group="$(ar_user_group "$LLM_AR_RUNTIME_USER")"
    ar_validate_destructive_path "$LLM_AR_INSTALL_DIR" || return 1
    ar_validate_destructive_path "$LLM_AR_RUNTIME_ROOT" || return 1
    ar_validate_workspace_path "$LLM_AR_WORKSPACE" || return 1
    /usr/bin/sudo -v
    if root_cmd test -L "$LLM_AR_INSTALL_DIR"; then
        ar_fail "受保護程式位置不可為符號連結：$LLM_AR_INSTALL_DIR"
        return 1
    fi
    root_cmd /usr/bin/chflags -R nouchg,noschg "$LLM_AR_INSTALL_DIR" 2>/dev/null || true
    root_cmd /bin/chmod -RN "$LLM_AR_INSTALL_DIR" 2>/dev/null || true
    root_cmd find -P "$LLM_AR_INSTALL_DIR" -exec chown -h root:wheel '{}' +
    root_cmd chmod -R a+rX,u+w,go-w "$LLM_AR_INSTALL_DIR"
    root_cmd chmod 0755 "$LLM_AR_INSTALL_DIR" "$LLM_AR_INSTALL_DIR/bin" "$LLM_AR_INSTALL_DIR/bin/hermes-protected"
    repair_runtime_tree "$LLM_AR_RUNTIME_ROOT" "Runtime 資料" "$group"
    if ar_is_user_home_path "$LLM_AR_WORKSPACE"; then
        echo "Workspace 是家目錄，跳過遞迴權限修復：$LLM_AR_WORKSPACE"
    else
        repair_runtime_tree "$LLM_AR_WORKSPACE" "Workspace" "$group"
    fi
    echo "權限、ACL 與不可變旗標已修復。"
    status_view
}

run_doctor() {
    ar_runtime_exec "$LLM_AR_INSTALL_MANIFEST" "$LLM_AR_INSTALL_DIR/tools/doctor_llm_ar.sh"
}

vector_rag_menu() {
    ar_load_manifest || return 1
    while true; do
        echo ""
        echo "============================================================"
        echo "LLM A.R. 0.3.4 向量 RAG 管理"
        echo "============================================================"
        echo "1. 查看狀態"
        echo "2. 立即同步 Outbox"
        echo "3. 以目前 embedding 設定重建 Shadow Generation"
        echo "0. 返回"
        read -r -p "請選擇: " vector_choice
        case "$vector_choice" in
            1) ar_runtime_exec "$LLM_AR_INSTALL_MANIFEST" "$LLM_AR_INSTALL_DIR/tools/configure_embedding.sh" --status ;;
            2) ar_runtime_exec "$LLM_AR_INSTALL_MANIFEST" "$LLM_AR_INSTALL_DIR/tools/configure_embedding.sh" --sync ;;
            3)
                read -r -p "將建立新索引 Generation，驗證後原子切換。請輸入 YES: " confirm
                [ "$confirm" = "YES" ] && ar_runtime_exec "$LLM_AR_INSTALL_MANIFEST" "$LLM_AR_INSTALL_DIR/tools/configure_embedding.sh" --rebuild --non-interactive
                ;;
            0) break ;;
            *) echo "無效選項。" ;;
        esac
    done
}

configure_model_role() {
    local role="$1"
    [ "$role" = "r" ] && role="b"
    ar_load_manifest || return 1
    ar_runtime_exec "$LLM_AR_INSTALL_MANIFEST"         "$LLM_AR_INSTALL_DIR/tools/configure_llm_ar.sh" --advanced --role "$role"
}


configure_vision_model() {
    ar_load_manifest || return 1
    ar_runtime_exec "$LLM_AR_INSTALL_MANIFEST" \
        "$LLM_AR_INSTALL_DIR/tools/configure_vision.sh"
}

vision_status() {
    ar_load_manifest || return 1
    ar_runtime_exec "$LLM_AR_INSTALL_MANIFEST" \
        "$LLM_AR_INSTALL_DIR/tools/configure_vision.sh" --status
}

uninstall_all() {
    ar_load_manifest || return 1
    ar_validate_destructive_path "$LLM_AR_INSTALL_DIR" || return 1
    ar_validate_destructive_path "$LLM_AR_RUNTIME_ROOT" || return 1
    ar_validate_workspace_path "$LLM_AR_WORKSPACE" || return 1
    echo "將刪除受保護程式：$LLM_AR_INSTALL_DIR"
    read -r -p "確定刪除程式本體？請輸入 YES: " confirm
    [ "$confirm" = "YES" ] || { echo "已取消。"; return 0; }
    /usr/bin/sudo -v
    safe_remove_managed_tree "$LLM_AR_INSTALL_DIR" "受保護程式"
    root_cmd rm -f "$LLM_AR_INSTALL_MANIFEST"
    echo "程式本體與安裝紀錄已刪除。"
    read -r -p "同時刪除 Runtime 資料 ${LLM_AR_RUNTIME_ROOT}？請輸入 YES: " remove_runtime
    [ "$remove_runtime" = "YES" ] && safe_remove_managed_tree "$LLM_AR_RUNTIME_ROOT" "Runtime 資料"
    read -r -p "同時刪除 Workspace ${LLM_AR_WORKSPACE}？請輸入 YES: " remove_workspace
    [ "$remove_workspace" = "YES" ] && safe_remove_managed_tree "$LLM_AR_WORKSPACE" "Workspace"
}

case "${1:-}" in
    --status) status_view; exit $? ;;
    --repair) repair_permissions; exit $? ;;
    --doctor) run_doctor; exit $? ;;
    --acl) exec "$SCRIPT_DIR/configure_path_policy_macos.sh" ;;
    --uninstall) exec "$SCRIPT_DIR/uninstall_llm_ar.sh" ;;
    --configure-role) configure_model_role "${2:-}"; exit $? ;;
    --embedding) ar_load_manifest || exit 1; ar_runtime_exec "$LLM_AR_INSTALL_MANIFEST" "$LLM_AR_INSTALL_DIR/tools/configure_embedding.sh"; exit $? ;;
    --vision) configure_vision_model; exit $? ;;
    --vision-status) vision_status; exit $? ;;
    --vector-menu) vector_rag_menu; exit $? ;;
    --vector-status) ar_load_manifest || exit 1; ar_runtime_exec "$LLM_AR_INSTALL_MANIFEST" "$LLM_AR_INSTALL_DIR/tools/configure_embedding.sh" --status; exit $? ;;
    --vector-sync) ar_load_manifest || exit 1; ar_runtime_exec "$LLM_AR_INSTALL_MANIFEST" "$LLM_AR_INSTALL_DIR/tools/configure_embedding.sh" --sync; exit $? ;;
    --vector-rebuild) ar_load_manifest || exit 1; ar_runtime_exec "$LLM_AR_INSTALL_MANIFEST" "$LLM_AR_INSTALL_DIR/tools/configure_embedding.sh" --rebuild --non-interactive; exit $? ;;
esac

while true; do
    echo ""
    echo "============================================================"
    echo "LLM A.R. 0.3.4 管理工具"
    echo "============================================================"
    echo "1. 查看目前拓撲與權限"
    echo "2. 修復／更新"
    echo "3. 修改 Runtime 帳號／程式位置／Workspace"
    echo "4. 修復 root／Runtime 權限"
    echo "5. 設定敏感資料夾黑名單 ACL"
    echo "6. 執行 Doctor"
    echo "7. 設定 LLM A 主模型"
    echo "8. 設定 LLM R 語意模型"
    echo "9. 設定專用視覺模型／查看視覺路由"
    echo "10. 向量 RAG 狀態／同步／重建"
    echo "11. 移除 LLM A.R."
    echo "0. 離開"
    read -r -p "請選擇: " choice
    case "$choice" in
        1) status_view ;;
        2) repair_update_architecture ;;
        3) reconfigure_layout ;;
        4) repair_permissions ;;
        5) "$SCRIPT_DIR/configure_path_policy_macos.sh" ;;
        6) run_doctor ;;
        7) configure_model_role a ;;
        8) configure_model_role b ;;
        9)
            echo "1. 設定專用視覺模型"
            echo "2. 查看視覺路由狀態"
            read -r -p "請選擇: " vision_choice
            case "$vision_choice" in
                1) configure_vision_model ;;
                2) vision_status ;;
            esac
            ;;
        10) vector_rag_menu ;;
        11) exec "$SCRIPT_DIR/uninstall_llm_ar.sh" ;;
        0) break ;;
        *) echo "無效選項。" ;;
    esac
done
