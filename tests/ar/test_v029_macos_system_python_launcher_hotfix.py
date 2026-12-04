from __future__ import annotations

import ast
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]


def test_source_launcher_dispatches_ar_before_full_cli_import() -> None:
    text = (ROOT / "hermes").read_text(encoding="utf-8")
    ar_branch = text.index('sys.argv[1] == "ar"')
    full_import = text.index("from hermes_cli.main import main")
    assert ar_branch < full_import
    assert "from hermes_cli.ar_commands import main as ar_main" in text
    shell = (ROOT / "LLM_AR.command").read_text(encoding="utf-8")
    assert 'if [ -f "$SCRIPT_DIR/hermes" ]' in shell
    assert '"$SCRIPT_DIR/hermes" ar menu' in shell


def test_ar_command_module_parses_as_python_39() -> None:
    source = (ROOT / "hermes_cli" / "ar_commands.py").read_text(encoding="utf-8")
    ast.parse(source, filename="ar_commands.py", feature_version=(3, 9))


def test_extracted_launcher_can_open_and_exit_ar_menu() -> None:
    proc = subprocess.run(
        [sys.executable, str(ROOT / "hermes"), "ar", "menu"],
        input="0\n",
        text=True,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        cwd=ROOT,
        timeout=20,
        check=False,
    )
    assert proc.returncode == 0, proc.stderr
    assert "LLM A.R. 0.3" in proc.stdout
    assert "統一管理選單" in proc.stdout


def test_standalone_ar_help_does_not_duplicate_ar_in_usage() -> None:
    proc = subprocess.run(
        [sys.executable, str(ROOT / "hermes"), "ar", "--help"],
        text=True,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        cwd=ROOT,
        timeout=20,
        check=False,
    )
    assert proc.returncode == 0, proc.stderr
    assert "usage: hermes ar " in proc.stdout
    assert "usage: hermes ar ar " not in proc.stdout
