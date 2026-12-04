"""Regression coverage for the consolidated locked Termux profile."""

from pathlib import Path
import tomllib

REPO_ROOT = Path(__file__).resolve().parent.parent
PYPROJECT = REPO_ROOT / "pyproject.toml"
INSTALL_SH = REPO_ROOT / "scripts" / "install.sh"


def test_pyproject_consolidates_termux_into_locked_all_profile() -> None:
    data = tomllib.loads(PYPROJECT.read_text(encoding="utf-8"))
    extras = data["project"]["optional-dependencies"]
    assert "termux" not in extras and "termux-all" not in extras
    assert "all" in extras
    text = "\n".join(extras["all"])
    for blocker in ("mautrix", "faster-whisper", "python-olm"):
        assert blocker not in text


def test_install_script_uses_locked_all_without_fallbacks_on_termux() -> None:
    text = INSTALL_SH.read_text(encoding="utf-8")
    assert "uv sync --extra all --locked" in text
    assert ".[termux-all]" not in text
    assert ".[termux]" not in text
    assert "No resolver/pip fallback was attempted" in text
