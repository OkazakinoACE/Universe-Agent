#!/usr/bin/env bash
# ua-tool-license: PolyForm-Noncommercial-1.2.0
# Copyright (c) 2026 Jimmy Yang。本工具由 Jimmy Yang 編寫，納入 Universe Agent。授權：PolyForm Noncommercial 1.2.0。
set -euo pipefail
SCRIPT_DIR="$(cd "$(dirname "$0")" && pwd)"; . "$SCRIPT_DIR/protected_layout_lib.sh"; ar_require_macos || exit 1; ar_load_manifest || exit 1
safe_rm(){ local p="$1"; [ -e "$p" ] || [ -L "$p" ] || return 0; ar_validate_destructive_path "$p" || return 1; /usr/bin/sudo /usr/bin/chflags -R nouchg,noschg "$p" 2>/dev/null || true; /usr/bin/sudo rm -rf "$p"; }
export_memory(){ local dest="$1" stamp out tmp; [ -n "$dest" ] || return 1; case "$dest" in /*) ;; *) echo "匯出路徑必須是絕對路徑"; return 1;; esac
 stamp="$(date +%Y%m%d_%H%M%S)"; if [[ "$dest" == *.tar.gz ]]; then out="$dest"; mkdir -p "$(dirname "$out")"; else mkdir -p "$dest"; out="$dest/Hermes_LLM_AR_Memory_Export_${stamp}.tar.gz"; fi
 for doomed in "$LLM_AR_RUNTIME_ROOT" "$LLM_AR_WORKSPACE" "$LLM_AR_INSTALL_DIR" "$LLM_AR_GLOBAL_STATE_DIR"; do case "$out" in "$doomed"|"$doomed"/*) echo "匯出位置不可位於即將刪除的路徑內：$out"; return 1;; esac; done
 tmp="$(mktemp -d /tmp/llm-ar-memory-export.XXXXXX)"; /usr/bin/sudo mkdir -p "$tmp/payload"; for n in memories memory llm_ar ar_context mem0.json mem0_qdrant memory_store.db; do [ -e "$LLM_AR_RUNTIME_ROOT/$n" ] && /usr/bin/sudo cp -a "$LLM_AR_RUNTIME_ROOT/$n" "$tmp/payload/"; done
  /usr/bin/sudo mkdir -p "$tmp/payload/database_files"
 /usr/bin/sudo find "$LLM_AR_RUNTIME_ROOT" -maxdepth 4 -type f \( -name '*memory*.db*' -o -name '*.sqlite*' \) \
   -exec /bin/sh -c 'root="$1"; target="$2"; shift 2; for src do rel="${src#"$root"/}"; dst="$target/payload/database_files/$rel"; /bin/mkdir -p "$(/usr/bin/dirname "$dst")"; /bin/cp -p "$src" "$dst"; done' sh "$LLM_AR_RUNTIME_ROOT" "$tmp" '{}' + 2>/dev/null || true
 printf 'schema=llm-ar.memory-export.v0.2.8\nsource=%s\ncreated=%s\n' "$LLM_AR_RUNTIME_ROOT" "$(date -u +%FT%TZ)" > "$tmp/MANIFEST.txt"; /usr/bin/sudo tar -czf "$out" -C "$tmp" MANIFEST.txt payload; /usr/bin/sudo chown "$(id -un):$(id -gn)" "$out"; rm -rf "$tmp"; echo "記憶資料已匯出：$out"; }
echo "解除安裝會刪除程式、venv 依賴、Runtime 資料、Workspace、啟動項與安裝狀態。macOS 使用者帳號本身不會刪除。"
read -r -p "解除安裝前是否匯出記憶資料庫？[Y/n]: " ex; case "${ex:-Y}" in n|N) ;; *) read -r -p "請貼上匯出目錄或 .tar.gz 絕對路徑: " dest; export_memory "$dest" || exit 1;; esac
cat <<EOF
即將永久刪除：
  $LLM_AR_INSTALL_DIR
  $LLM_AR_RUNTIME_ROOT
  $LLM_AR_WORKSPACE
  $LLM_AR_GLOBAL_STATE_DIR
EOF
read -r -p "請輸入 DELETE LLM A.R. 確認完整解除安裝: " c; [ "$c" = "DELETE LLM A.R." ] || { echo "已取消。"; exit 0; }
/usr/bin/sudo -v
uid="$(ar_user_uid "$LLM_AR_RUNTIME_USER")"; for p in "$LLM_AR_RUNTIME_HOME/Library/LaunchAgents"/ai.hermes.gateway*.plist; do [ -e "$p" ] || continue; label="$(/usr/bin/plutil -extract Label raw -o - "$p" 2>/dev/null || true)"; [ -n "$label" ] && /usr/bin/sudo /bin/launchctl bootout "gui/$uid/$label" 2>/dev/null || true; /usr/bin/sudo rm -f "$p"; done
for p in "$LLM_AR_RUNTIME_HOME/Desktop/Start_Hermes_LLM_AR.command" "$LLM_AR_RUNTIME_HOME/Desktop/Start_Hermes_LLM_AR.command"; do /usr/bin/sudo rm -f "$p" 2>/dev/null || true; done
for f in "$LLM_AR_RUNTIME_HOME/.zprofile" "$LLM_AR_RUNTIME_HOME/.zshrc"; do if [ -f "$f" ]; then t="$(mktemp)"; /usr/bin/sed '/# BEGIN Hermes LLM A.R. Protected Runtime/,/# END Hermes LLM A.R. Protected Runtime/d; /# BEGIN Hermes LLM A.R. Protected Runtime/,/# END Hermes LLM A.R. Protected Runtime/d' "$f" > "$t"; /usr/bin/sudo install -o "$LLM_AR_RUNTIME_USER" -g "$(ar_user_group "$LLM_AR_RUNTIME_USER")" -m 0644 "$t" "$f"; rm -f "$t"; fi; done
safe_rm "$LLM_AR_INSTALL_DIR"; safe_rm "$LLM_AR_RUNTIME_ROOT"
if ar_is_user_home_path "$LLM_AR_WORKSPACE"; then
  echo "Workspace 是使用者家目錄，略過刪除：$LLM_AR_WORKSPACE"
else
  safe_rm "$LLM_AR_WORKSPACE"
fi
safe_rm "$LLM_AR_GLOBAL_STATE_DIR"
for p in "$LLM_AR_RUNTIME_HOME/Library/Caches/ai.hermes" "$LLM_AR_RUNTIME_HOME/Library/Logs/Hermes" "$LLM_AR_RUNTIME_HOME/Library/Application Support/Hermes"; do [ -e "$p" ] && safe_rm "$p" || true; done
rm -rf "$HOME/Documents/Hermes_LLM_AR_Reports" "$HOME/Documents/Hermes_LLM_AR_Reports" 2>/dev/null || true
res=0
for p in "$LLM_AR_INSTALL_DIR" "$LLM_AR_RUNTIME_ROOT" "$LLM_AR_GLOBAL_STATE_DIR"; do
  [ ! -e "$p" ] || { echo "殘留：$p"; res=1; }
done
if ! ar_is_user_home_path "$LLM_AR_WORKSPACE"; then
  [ ! -e "$LLM_AR_WORKSPACE" ] || { echo "殘留：$LLM_AR_WORKSPACE"; res=1; }
fi
[ "$res" -eq 0 ] && echo "PASS：LLM A.R. 已完整解除安裝。" || echo "解除安裝仍有殘留，請依上列路徑處理。"; exit "$res"
