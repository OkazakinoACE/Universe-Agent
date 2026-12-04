#!/usr/bin/env bash
# ua-tool-license: PolyForm-Noncommercial-1.2.0
# Copyright (c) 2026 Jimmy Yang。本工具由 Jimmy Yang 編寫，納入 Universe Agent。授權：PolyForm Noncommercial 1.2.0。
set -euo pipefail

SCRIPT_DIR="$(cd "$(dirname "$0")/.." && pwd)"
HERMES_HOME="${HERMES_HOME:-$HOME/.hermes}"
INSTALL_DIR="${HERMES_INSTALL_DIR:-$HERMES_HOME/hermes-agent}"

find_python() {
    local candidates=(
        "$INSTALL_DIR/venv/bin/python"
        "$SCRIPT_DIR/venv/bin/python"
    )
    local p
    for p in "${candidates[@]}"; do
        if [ -x "$p" ]; then
            printf '%s\n' "$p"
            return 0
        fi
    done
    return 1
}

PYTHON_BIN="${PYTHON_BIN:-}"
if [ -z "$PYTHON_BIN" ]; then
    if ! PYTHON_BIN="$(find_python)"; then
        echo "找不到 Hermes 專用 Python。"
        echo "請先雙擊 LLM_AR.command 完成安裝。"
        exit 1
    fi
fi

if ! "$PYTHON_BIN" -c 'import yaml' >/dev/null 2>&1; then
    echo "Hermes 虛擬環境缺少 PyYAML；請重新執行安裝器修復依賴。"
    exit 1
fi

exec "$PYTHON_BIN" "$SCRIPT_DIR/tools/configure_llm_ar.py" \
    --config "$HERMES_HOME/config.yaml" "$@"
