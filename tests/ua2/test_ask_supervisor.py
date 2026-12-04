"""ask_supervisor plugin tests (SPEC_CONFIRMED D). All mock, zero network."""
import importlib.util
import json
import os
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

REPO = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
sys.path.insert(0, REPO)

_spec = importlib.util.spec_from_file_location(
    "ask_supervisor_plugin",
    os.path.join(REPO, "plugins", "ask_supervisor", "__init__.py"),
)
asup = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(asup)


class TestTempHomeMixin(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        home = Path(self.tmp.name)
        self.state_dir = home / ".hermes" / "ask_supervisor"
        self.config_file = self.state_dir / "config.json"
        self.log_file = self.state_dir / "log.jsonl"
        # redirect module paths into the temp home
        self._patches = [
            mock.patch.object(asup, "STATE_DIR", self.state_dir),
            mock.patch.object(asup, "CONFIG_FILE", self.config_file),
            mock.patch.object(asup, "LOG_FILE", self.log_file),
        ]
        for p in self._patches:
            p.start()
            self.addCleanup(p.stop)

    def write_config(self, cfg):
        self.state_dir.mkdir(parents=True, exist_ok=True)
        self.config_file.write_text(json.dumps(cfg), encoding="utf-8")

    def read_log(self):
        if not self.log_file.exists():
            return []
        return [json.loads(l) for l in
                self.log_file.read_text(encoding="utf-8").splitlines() if l.strip()]


class TestNoBackend(TestTempHomeMixin):
    """No config file = no supervisor: both tools answer, zero network."""

    def test_both_tools_answer_without_network(self):
        with mock.patch.object(asup.urllib.request, "urlopen") as uo, \
             mock.patch.object(asup.subprocess, "run") as sr:
            r1 = asup.handle_ask_supervisor({"kind": "question", "text": "help"})
            r2 = asup.handle_ask_claude({"question": "help"})
        self.assertEqual(r1, asup.NO_SUPERVISOR)
        self.assertEqual(r2, asup.NO_SUPERVISOR)
        uo.assert_not_called()
        sr.assert_not_called()

    def test_invalid_kind_zero_requests(self):
        self.write_config({"backends": {"supervisor": {"type": "openai_http",
                                                        "base_url": "http://x",
                                                        "model": "m"}}})
        with mock.patch.object(asup.urllib.request, "urlopen") as uo:
            r = asup.handle_ask_supervisor({"kind": "bogus", "text": "hi"})
        self.assertIn("kind 不合法", r)
        uo.assert_not_called()

    def test_empty_text_zero_requests(self):
        with mock.patch.object(asup.urllib.request, "urlopen") as uo, \
             mock.patch.object(asup.subprocess, "run") as sr:
            r = asup.handle_ask_supervisor({"kind": "report", "text": "  "})
        self.assertIn("text 為空", r)
        uo.assert_not_called()
        sr.assert_not_called()


class TestFakeBackend(TestTempHomeMixin):
    def test_openai_http_backend_reply(self):
        self.write_config({"backends": {"supervisor": {
            "type": "openai_http", "base_url": "http://127.0.0.1:9",
            "model": "fake-model"}}})
        payload = {"choices": [{"message": {"content": "督導建議：先跑測試。"}}]}

        class FakeResp:
            def read(self):
                return json.dumps(payload).encode("utf-8")

            def __enter__(self):
                return self

            def __exit__(self, *a):
                return False

        with mock.patch.object(asup.urllib.request, "urlopen",
                               return_value=FakeResp()) as uo:
            r = asup.handle_ask_supervisor({"kind": "review_request",
                                            "text": "請看 commit abc"})
        self.assertEqual(r, "督導建議：先跑測試。")
        self.assertEqual(uo.call_count, 1)
        # request went to /chat/completions
        req = uo.call_args[0][0]
        self.assertTrue(req.full_url.endswith("/chat/completions"))

    def test_ask_claude_uses_the_backend_the_user_set(self):
        self.write_config({
            "default_backend": "local",
            "backends": {
                "local": {"type": "openai_http", "base_url": "http://local",
                          "model": "user-model"},
                "claude": {"type": "openai_http", "base_url": "http://c",
                           "model": "c"},
            },
        })

        class FakeResp:
            def read(self):
                return json.dumps({"choices": [{"message": {"content": "ok"}}]}).encode()

            def __enter__(self):
                return self

            def __exit__(self, *a):
                return False

        with mock.patch.object(asup.urllib.request, "urlopen",
                               return_value=FakeResp()) as uo:
            r = asup.handle_ask_claude({"question": "q", "context": "ctx"})
        self.assertEqual(r, "ok")
        self.assertTrue(uo.call_args[0][0].full_url.startswith("http://local"))


    def test_two_backends_without_default_does_not_guess_claude(self):
        self.write_config({"backends": {
            "claude": {"type": "openai_http", "base_url": "http://c", "model": "c"},
            "local": {"type": "openai_http", "base_url": "http://local", "model": "m"},
        }})
        with mock.patch.object(asup.urllib.request, "urlopen") as uo,              mock.patch.object(asup.subprocess, "run") as sr:
            r1 = asup.handle_ask_claude({"question": "q"})
            r2 = asup.handle_ask_supervisor({"kind": "question", "text": "q"})
        self.assertEqual(r1, asup.NO_SUPERVISOR)
        self.assertEqual(r2, asup.NO_SUPERVISOR)
        uo.assert_not_called()
        sr.assert_not_called()

    def test_missing_type_does_not_call_out(self):
        self.write_config({"default_backend": "supervisor", "backends": {
            "supervisor": {"model": "whatever"}}})
        with mock.patch.object(asup.urllib.request, "urlopen") as uo,              mock.patch.object(asup.subprocess, "run") as sr:
            r = asup.handle_ask_supervisor({"kind": "question", "text": "q"})
        self.assertIn("缺 type", r)
        uo.assert_not_called()
        sr.assert_not_called()

    def test_log_has_no_secrets(self):
        self.write_config({"backends": {"supervisor": {
            "type": "openai_http", "base_url": "http://127.0.0.1:9",
            "model": "m", "api_key_env": "FAKE_KEY_ENV"}}})
        os.environ["FAKE_KEY_ENV"] = "super-secret-token-123"
        self.addCleanup(os.environ.pop, "FAKE_KEY_ENV", None)

        class FakeResp:
            def read(self):
                return json.dumps({"choices": [{"message": {"content": "done"}}]}).encode()

            def __enter__(self):
                return self

            def __exit__(self, *a):
                return False

        with mock.patch.object(asup.urllib.request, "urlopen",
                               return_value=FakeResp()):
            asup.handle_ask_supervisor({"kind": "blocked",
                                        "text": "卡住了 super-secret-token-123"})
        recs = self.read_log()
        self.assertEqual(len(recs), 1)
        rec = recs[0]
        self.assertEqual(rec["kind"], "blocked")
        self.assertEqual(rec["backend"], "supervisor")
        self.assertEqual(rec["outcome"], "ok")
        self.assertIsInstance(rec["chars"], int)
        raw = self.log_file.read_text(encoding="utf-8")
        for banned in ("super-secret", "token", "Bearer", "卡住了"):
            self.assertNotIn(banned, raw, f"log leaked: {banned}")

    def test_backend_error_degrades_without_hang(self):
        self.write_config({"backends": {"supervisor": {
            "type": "openai_http", "base_url": "http://127.0.0.1:9",
            "model": "m"}}})
        with mock.patch.object(asup.urllib.request, "urlopen",
                               side_effect=OSError("conn refused")):
            r = asup.handle_ask_supervisor({"kind": "question", "text": "x"})
        self.assertIn("呼叫失敗", r)
        self.assertEqual(self.read_log()[-1]["outcome"], "error")


class TestRegistration(TestTempHomeMixin):
    def test_register_provides_both_tools(self):
        registered = {}

        class Ctx:
            def register_tool(self, name=None, **kw):
                registered[name] = kw

        asup.register(Ctx())
        self.assertEqual(set(registered), {"ask_supervisor", "ask_claude"})
        for kw in registered.values():
            self.assertTrue(callable(kw["handler"]))
            self.assertTrue(kw["check_fn"]())


if __name__ == "__main__":
    unittest.main()
