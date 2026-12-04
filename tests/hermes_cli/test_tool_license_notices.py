"""Every tool source file states the license it keeps."""
import ast
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
SUFFIXES = {".py", ".sh", ".command"}

def _sources():
    found = []
    for path in (ROOT / "tools").rglob("*"):
        if path.is_file() and path.suffix.lower() in SUFFIXES and "__pycache__" not in path.parts:
            found.append(path)
    return found

def test_every_tool_states_its_license():
    plain = modified = own = 0
    for path in _sources():
        text = path.read_text(encoding="utf-8")
        if path.suffix.lower() == ".py":
            ast.parse(text)
        head = chr(10).join(text.splitlines()[:6])
        assert "ua-tool-license:" in head, path
        if "PolyForm-Noncommercial-1.2.0" in head:
            assert "Jimmy Yang 編寫" in head
            own += 1
        elif "修改部分由 Jimmy Yang 編寫" in head:
            assert "ua-tool-license: MIT" in head
            modified += 1
        else:
            assert "ua-tool-license: MIT" in head
            assert "原授權不變" in head
            plain += 1
    assert (plain, modified, own) == (103, 9, 22)
