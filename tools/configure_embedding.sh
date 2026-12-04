#!/usr/bin/env bash
# ua-tool-license: PolyForm-Noncommercial-1.2.0
# Copyright (c) 2026 Jimmy Yang。本工具由 Jimmy Yang 編寫，納入 Universe Agent。授權：PolyForm Noncommercial 1.2.0。
set -euo pipefail
ROOT="$(cd "$(dirname "$0")/.." && pwd)"; HERMES_HOME="${HERMES_HOME:-$HOME/.hermes}"
PY="${PYTHON_BIN:-$ROOT/venv/bin/python}"; [ -x "$PY" ] || PY=python3
exec "$PY" "$ROOT/tools/configure_embedding.py" --config "$HERMES_HOME/config.yaml" "$@"
