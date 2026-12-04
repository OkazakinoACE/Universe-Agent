"""Safe-stop interrupt checkpoint tests (SPEC_CONFIRMED B). All mock, no network."""
import os
import sys
import unittest
from types import SimpleNamespace

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__)))))

from gateway.interrupt import INTERRUPT_NOTICE, safe_stop_at_checkpoint


class FakeAgent:
    """Stub mirroring the real agent's interrupt surface (run_agent.py)."""

    def __init__(self, requested=False):
        self._interrupt_requested = requested
        self.cleared = 0
        self.persisted = []

    def clear_interrupt(self):
        self._interrupt_requested = False
        self.cleared += 1

    def _persist_session(self, messages, conversation_history=None):
        self.persisted.append((list(messages), conversation_history))


def fake_tool_call(tc_id, name):
    return SimpleNamespace(id=tc_id, function=SimpleNamespace(name=name))


def fake_assistant(tool_calls):
    return SimpleNamespace(tool_calls=tool_calls, content="")


class TestSafeStopCheckpoint(unittest.TestCase):
    def test_flag_not_set_returns_none(self):
        agent = FakeAgent(requested=False)
        messages = [{"role": "user", "content": "hi"}]
        result = safe_stop_at_checkpoint(
            agent, messages, fake_assistant([fake_tool_call("t1", "terminal")]), 3,
        )
        self.assertIsNone(result)
        # untouched transcript, no clears, no persists
        self.assertEqual(len(messages), 1)
        self.assertEqual(agent.cleared, 0)
        self.assertEqual(agent.persisted, [])

    def test_flag_set_stops_before_dispatch(self):
        agent = FakeAgent(requested=True)
        tcs = [fake_tool_call("t1", "terminal"), fake_tool_call("t2", "read_file")]
        messages = [
            {"role": "user", "content": "do stuff"},
            {"role": "assistant", "content": "", "tool_calls": tcs},
        ]
        result = safe_stop_at_checkpoint(
            agent, messages, fake_assistant(tcs), 4, conversation_history="hist",
        )
        self.assertIsNotNone(result)
        self.assertTrue(result["interrupted"])
        self.assertFalse(result["completed"])
        self.assertEqual(result["final_response"], INTERRUPT_NOTICE)
        self.assertEqual(result["api_calls"], 4)

        # transcript closed legally: synthetic tool result per call, then notice
        tail = messages[-3:]
        self.assertEqual([m["role"] for m in tail], ["tool", "tool", "assistant"])
        self.assertEqual(tail[0]["tool_call_id"], "t1")
        self.assertEqual(tail[0]["name"], "terminal")
        self.assertEqual(tail[1]["tool_call_id"], "t2")
        self.assertEqual(tail[1]["name"], "read_file")
        self.assertEqual(tail[2]["content"], INTERRUPT_NOTICE)

        # flag cleared exactly once, session persisted once with history passed
        self.assertEqual(agent.cleared, 1)
        self.assertFalse(agent._interrupt_requested)
        self.assertEqual(len(agent.persisted), 1)
        self.assertEqual(agent.persisted[0][1], "hist")

    def test_no_tool_calls_still_produces_notice(self):
        agent = FakeAgent(requested=True)
        messages = [{"role": "assistant", "content": "thinking"}]
        result = safe_stop_at_checkpoint(
            agent, messages, fake_assistant([]), 1,
        )
        self.assertIsNotNone(result)
        self.assertEqual(messages[-1], {"role": "assistant", "content": INTERRUPT_NOTICE})

    def test_persist_failure_does_not_break_turn(self):
        agent = FakeAgent(requested=True)

        def boom(messages, conversation_history=None):
            raise RuntimeError("db down")

        agent._persist_session = boom
        result = safe_stop_at_checkpoint(
            agent, [], fake_assistant([fake_tool_call("t1", "x")]), 2,
        )
        self.assertIsNotNone(result)
        self.assertTrue(result["interrupted"])
        self.assertEqual(agent.cleared, 1)

    def test_no_process_kill_in_module(self):
        """B must not kill processes: module must not touch kill/terminate/launchctl."""
        import gateway.interrupt as mod

        src = open(mod.__file__, encoding="utf-8").read()
        for token in ("os.kill", "subprocess", "terminate", "launchctl", "SIGKILL"):
            self.assertNotIn(token, src, f"forbidden token in interrupt module: {token}")


if __name__ == "__main__":
    unittest.main()
