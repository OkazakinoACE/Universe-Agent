"""Auto-supervisor watchdog tests (SPEC_CONFIRMED C). Default = zero calls."""
import os
import sys
import time
import unittest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__)))))

from hermes_cli.auto_supervisor import should_fire, tick

DAY = 86400.0
BASE = 1_800_000_000.0  # fixed epoch for determinism

DEFAULT_CFG = {
    "enabled": False,
    "model": "",
    "interval_minutes": 30,
    "max_per_hour": 1,
    "max_per_day": 8,
    "status_file": "",
}
ARMED_CFG = dict(DEFAULT_CFG, enabled=True, model="some/model")


class Counters:
    def __init__(self):
        self.reads = 0
        self.sends = []

    def reader(self):
        self.reads += 1
        return "WAITING_REVIEW"

    def sender(self, msg):
        self.sends.append(msg)


class TestDefaultZeroCalls(unittest.TestCase):
    def test_default_config_never_fires(self):
        """DEFAULT off: tick() returns None and calls NOTHING (no read, no send)."""
        c = Counters()
        state = {}
        self.assertIsNone(tick(DEFAULT_CFG, state, c.reader, c.sender, now=BASE))
        self.assertEqual(c.sends, [])
        self.assertEqual(state, {})

    def test_enabled_but_model_empty_never_fires(self):
        c = Counters()
        cfg = dict(ARMED_CFG, model="")
        self.assertFalse(should_fire(cfg, BASE, {}, status_state="WAITING_REVIEW"))
        self.assertIsNone(tick(cfg, {}, c.reader, c.sender, now=BASE))
        self.assertEqual(c.sends, [])

    def test_repo_default_config_is_off(self):
        from hermes_cli.config import DEFAULT_CONFIG

        sup = DEFAULT_CONFIG["supervisor"]
        self.assertFalse(sup["enabled"])
        self.assertEqual(sup["model"], "")
        c = Counters()
        self.assertIsNone(tick(dict(sup), {}, c.reader, c.sender, now=BASE))
        self.assertEqual(c.sends, [])


class TestArmedBehaviour(unittest.TestCase):
    def test_fires_once_when_waiting_review(self):
        c = Counters()
        state = {}
        msg = tick(ARMED_CFG, state, c.reader, c.sender, now=BASE)
        self.assertIsNotNone(msg)
        self.assertIn("WAITING_REVIEW", msg)
        self.assertEqual(len(c.sends), 1)
        self.assertEqual(state["last_check_ts"], BASE)
        self.assertEqual(state["send_ts"], [BASE])

    def test_interval_gate_30min(self):
        c = Counters()
        state = {}
        tick(ARMED_CFG, state, c.reader, c.sender, now=BASE)
        # 29 minutes later: blocked by interval
        self.assertIsNone(tick(ARMED_CFG, state, c.reader, c.sender, now=BASE + 29 * 60))
        # 31 minutes later: interval ok, but hourly cap (1/h) blocks the send
        self.assertIsNone(tick(ARMED_CFG, state, c.reader, c.sender, now=BASE + 31 * 60))
        self.assertEqual(len(c.sends), 1)

    def test_max_one_per_hour(self):
        c = Counters()
        state = {"last_check_ts": 0.0, "send_ts": [BASE - 10]}
        self.assertFalse(should_fire(ARMED_CFG, BASE, state, status_state="WAITING_REVIEW"))

    def test_max_eight_per_day(self):
        cfg = dict(ARMED_CFG, max_per_hour=99)
        # 8 sends inside the 24h window -> blocked
        state = {"last_check_ts": 0.0, "send_ts": [BASE - 60 * i for i in range(1, 9)]}
        self.assertFalse(should_fire(cfg, BASE, state, status_state="blocked"))
        # 7 inside + 1 outside the window -> allowed
        state2 = {"last_check_ts": 0.0,
                  "send_ts": [BASE - 60 * i for i in range(1, 8)] + [BASE - DAY - 1]}
        self.assertTrue(should_fire(cfg, BASE, state2, status_state="blocked"))

    def test_only_waiting_review_or_blocked(self):
        state = {"last_check_ts": 0.0, "send_ts": []}
        for st in ("WORKING", "DONE", None):
            self.assertFalse(
                should_fire(ARMED_CFG, BASE, state, status_state=st),
                f"should not fire on {st}",
            )
        for st in ("WAITING_REVIEW", "blocked"):
            self.assertTrue(should_fire(ARMED_CFG, BASE, state, status_state=st))

    def test_sender_none_no_state_mutation(self):
        state = {}
        self.assertIsNone(tick(ARMED_CFG, state, lambda: "WAITING_REVIEW", None, now=BASE))
        self.assertEqual(state, {})


class TestStatusFile(unittest.TestCase):
    def test_read_state_first_line(self):
        import tempfile

        with tempfile.NamedTemporaryFile("w", suffix=".md", delete=False,
                                         encoding="utf-8") as f:
            f.write("STATE: WAITING_REVIEW\n# comment\n- item\n")
            path = f.name
        try:
            from hermes_cli.auto_supervisor import read_state

            self.assertEqual(read_state(path), "WAITING_REVIEW")
            self.assertIsNone(read_state(""))
            self.assertIsNone(read_state("/nonexistent/nope.md"))
        finally:
            os.unlink(path)


if __name__ == "__main__":
    unittest.main()
