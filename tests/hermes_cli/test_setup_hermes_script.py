from pathlib import Path
import subprocess


REPO_ROOT = Path(__file__).resolve().parents[2]
SETUP_SCRIPT = REPO_ROOT / "setup-hermes.sh"


def test_setup_hermes_script_is_valid_shell():
    result = subprocess.run(["bash", "-n", str(SETUP_SCRIPT)], capture_output=True, text=True)
    assert result.returncode == 0, result.stderr


def test_setup_hermes_script_uses_one_locked_dependency_path_on_termux_too():
    content = SETUP_SCRIPT.read_text(encoding="utf-8")
    assert "is_termux()" in content
    assert "sync --extra all --locked" in content
    assert ".[termux]" not in content
    assert "pip install -e" not in content
    assert "No fallback installation was attempted" in content
    assert "$PREFIX/bin" in content
