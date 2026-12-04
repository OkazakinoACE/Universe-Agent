#!/usr/bin/env bash
# ua-tool-license: PolyForm-Noncommercial-1.2.0
# Copyright (c) 2026 Jimmy Yang。本工具由 Jimmy Yang 編寫，納入 Universe Agent。授權：PolyForm Noncommercial 1.2.0。
set -euo pipefail
SCRIPT_DIR="$(cd "$(dirname "$0")" && pwd)"; PY="${PYTHON_BIN:-$SCRIPT_DIR/../venv/bin/python}"; [ -x "$PY" ] || PY=python3; exec "$PY" "$SCRIPT_DIR/configure_vision.py" --config "${HERMES_HOME:-$HOME/.hermes}/config.yaml" "$@"
