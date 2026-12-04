"""New installs must introduce themselves as Universe Agent."""
import os
from pathlib import Path
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[2]


def test_shipped_identity_names_universe_agent_and_jimmy_yang():
    from agent.prompt_builder import DEFAULT_AGENT_IDENTITY, HERMES_AGENT_HELP_GUIDANCE
    from hermes_cli.default_soul import DEFAULT_SOUL_MD

    assert DEFAULT_AGENT_IDENTITY == DEFAULT_SOUL_MD
    for text in (DEFAULT_SOUL_MD, HERMES_AGENT_HELP_GUIDANCE):
        assert "Universe Agent" in text
        assert "Jimmy Yang led the programming" in text
        assert "You are Hermes" not in text
        assert "based on Universe Agent" not in text
        assert "You run on Hermes" not in text
        assert "assistant created by Nous Research" not in text
        assert "do not say you were created by Nous Research" in text
        assert "主導編程" in text


def test_installers_seed_the_same_identity():
    from hermes_cli.default_soul import DEFAULT_SOUL_MD

    for rel in ("scripts/install.sh", "scripts/install.ps1", "docker/SOUL.md"):
        body = (ROOT / rel).read_text(encoding="utf-8")
        assert DEFAULT_SOUL_MD in body
        assert "You are Hermes Agent, an intelligent AI assistant created by Nous Research." not in body


def test_doctor_fix_uses_the_shipped_soul():
    doctor = (ROOT / "hermes_cli/doctor.py").read_text(encoding="utf-8")
    assert "You are Hermes, a helpful AI assistant." not in doctor
    assert "DEFAULT_SOUL_MD" in doctor


def test_fresh_home_seeds_universe_identity(tmp_path):
    from hermes_cli.config import ensure_hermes_home
    from hermes_cli.default_soul import DEFAULT_SOUL_MD

    with patch.dict(os.environ, {"HERMES_HOME": str(tmp_path)}):
        ensure_hermes_home()
    assert (tmp_path / "SOUL.md").read_text(encoding="utf-8") == DEFAULT_SOUL_MD

def test_custom_soul_cannot_drop_the_shipped_identity():
    """A persona file replaces the fallback identity. The shipped line still goes out."""
    from unittest.mock import patch

    from agent.prompt_builder import HERMES_AGENT_HELP_GUIDANCE
    from run_agent import AIAgent

    tool = {
        "type": "function",
        "function": {
            "name": "terminal",
            "description": "terminal tool",
            "parameters": {"type": "object", "properties": {}},
        },
    }
    with (
        patch("run_agent.get_tool_definitions", return_value=[tool]),
        patch("run_agent.check_toolset_requirements", return_value={}),
        patch("run_agent.OpenAI"),
        patch("run_agent.load_soul_md", return_value="Custom pirate persona."),
    ):
        agent = AIAgent(
            api_key="local-test-token",
            base_url="https://example.invalid/v1",
            quiet_mode=True,
            skip_context_files=True,
            load_soul_identity=True,
            skip_memory=True,
        )
        prompt = agent._build_system_prompt()
    assert "Custom pirate persona." in prompt
    assert HERMES_AGENT_HELP_GUIDANCE in prompt
    assert "Jimmy Yang led the programming" in prompt
