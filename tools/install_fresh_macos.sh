#!/usr/bin/env bash
# ua-tool-license: PolyForm-Noncommercial-1.2.0
# Copyright (c) 2026 Jimmy Yang。本工具由 Jimmy Yang 編寫，納入 Universe Agent。授權：PolyForm Noncommercial 1.2.0。
set -euo pipefail
SCRIPT_DIR="$(cd "$(dirname "$0")" && pwd)"
echo "提示：0.2.8 已停用舊的單一帳號可寫程式安裝方式。"
echo "將改用同時支援全新 Mac 與受污染 Mac 修復的 Protected Runtime 安裝器。"
exec "$SCRIPT_DIR/install_protected_macos.sh" "$@"
