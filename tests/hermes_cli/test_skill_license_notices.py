"""Every shipped skill states the license it keeps."""
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
MODIFIED = {
    "skills/productivity/ocr-and-documents/SKILL.md",
    "optional-skills/finance/pptx-author/SKILL.md",
}


def _skills():
    found = []
    for folder in ("skills", "optional-skills"):
        found.extend((ROOT / folder).rglob("SKILL.md"))
    return found


def test_every_skill_states_a_license():
    paths = _skills()
    assert len(paths) == 174
    for path in paths:
        text = path.read_text(encoding="utf-8")
        rel = str(path.relative_to(ROOT))
        front = text.split("---", 2)[1].lower()
        assert "license:" in front, rel
        if rel == "skills/productivity/ua-slides/SKILL.md":
            assert "polyform-noncommercial-1.0.0" in front
            assert "jimmy yang" in text.lower()
            continue
        assert "<!-- ua-skill-license -->" in text, rel
        assert "mit" in front or "apache-2.0" in front, rel
        if rel in MODIFIED:
            assert "Jimmy Yang 編寫" in text, rel
        else:
            assert "Jimmy Yang 編寫" not in text, rel
