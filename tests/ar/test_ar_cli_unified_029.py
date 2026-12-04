from __future__ import annotations

import argparse
import tomllib
from pathlib import Path

from hermes_cli.ar_commands import register_ar_parser

ROOT = Path(__file__).resolve().parents[2]


def _parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser()
    subs = parser.add_subparsers(dest="root")
    register_ar_parser(subs)
    return parser


def test_ar_parser_exposes_complete_command_surface() -> None:
    parser = _parser()
    commands = [
        ["ar", "local-setup"],
        ["ar", "install"],
        ["ar", "repair"],
        ["ar", "configure", "--role", "A"],
        ["ar", "configure", "--role", "R"],
        ["ar", "configure", "--role", "vision"],
        ["ar", "embedding", "setup"],
        ["ar", "vector", "status"],
        ["ar", "vector", "sync"],
        ["ar", "vector", "rebuild"],
        ["ar", "verify"],
        ["ar", "uninstall"],
    ]
    for argv in commands:
        assert callable(parser.parse_args(argv).func)


def test_main_registers_ar_as_builtin_subcommand() -> None:
    text = (ROOT / "hermes_cli" / "main.py").read_text(encoding="utf-8")
    assert '"acp", "ar", "auth"' in text
    assert "register_ar_parser(subparsers)" in text


def test_vision_shell_is_only_a_python_wrapper() -> None:
    shell = (ROOT / "tools" / "configure_vision.sh").read_text(encoding="utf-8")
    assert "configure_vision.py" in shell
    assert "exec" in shell
    assert "curl " not in shell
    assert "chat/completions" not in shell


def test_packaging_is_pyproject_lock_only_with_ten_extras() -> None:
    data = tomllib.loads((ROOT / "pyproject.toml").read_text(encoding="utf-8"))
    assert not (ROOT / "setup.py").exists()
    assert set(data["project"]["optional-dependencies"]) == {
        "dev", "providers", "search", "media", "messaging", "messaging-cn",
        "cloud-sandbox", "memory", "runtime", "all",
    }
    setup = (ROOT / "setup-hermes.sh").read_text(encoding="utf-8")
    assert "sync --extra all --locked" in setup
    assert "No fallback installation was attempted" in setup
    assert "_try_install" not in setup


def test_initial_cli_state_decomposition_and_boundary_docs_exist() -> None:
    assert (ROOT / "ARCHITECTURE.md").is_file()
    assert (ROOT / "hermes_cli" / "chat" / "formatting.py").is_file()
    assert (ROOT / "hermes_state_core" / "schema.py").is_file()
    state = (ROOT / "hermes_state.py").read_text(encoding="utf-8")
    cli = (ROOT / "cli.py").read_text(encoding="utf-8")
    assert "from hermes_state_core.schema import" in state
    assert "from hermes_cli.chat.formatting import" in cli
