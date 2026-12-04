#!/usr/bin/env bash
set -euo pipefail
SCRIPT_DIR="$(cd "$(dirname "$0")" && pwd)"

# macOS double-click compatibility only. The public command surface lives in
# hermes_cli/ar_commands.py and is available as `hermes ar ...`.
# Prefer the launcher shipped beside this file so an older global Hermes binary
# cannot shadow the new `ar` subcommand while the ZIP is being installed.
if [ -x "$SCRIPT_DIR/hermes" ]; then
  exec "$SCRIPT_DIR/hermes" ar menu
fi
# Some archive/copy tools can drop the executable bit.  Prefer the local
# launcher anyway and invoke it explicitly with the pre-install system Python;
# its `ar` bootstrap path is Python 3.9 compatible and does not import the full
# Python 3.11+ Hermes CLI.
if [ -f "$SCRIPT_DIR/hermes" ]; then
  exec "${PYTHON_BIN:-python3}" "$SCRIPT_DIR/hermes" ar menu
fi
if command -v hermes >/dev/null 2>&1; then
  exec hermes ar menu
fi
cd "$SCRIPT_DIR"
exec "${PYTHON_BIN:-python3}" -m hermes_cli.main ar menu
