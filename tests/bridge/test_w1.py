"""W1 unit tests: masker / extract / schema / assembler / engine queue rules /
repair flow / pause-resume / fallback / HTTP e2e. All mock, no web."""
import json
import os
import sys
import tempfile
import threading
import time
import unittest
import urllib.request
from datetime import date

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from universe_bridge import assembler, extract as extract_mod, schema as schema_mod
from universe_bridge.adapters.mock import MockAdapter
from universe_bridge.config import Config
from universe_bridge.engine import BridgeError, Engine
from universe_bridge.http_server import make_server
from universe_bridge.masker import Masker

MARK = ("<<<JSON", "JSON>>>")


def cfg(**over):
    base = dict(min_interval_s=0, daily_cap=1000, request_timeout_s=30,
                input_max_chars=6000, max_repairs=2, adapter_order=["mock"],
                model_prefs=["快速"], fallback_base_url=None,
                json_marker=list(MARK), host="127.0.0.1", port=8790,
                models=[{"id": "bridge/mock"}], mask_rules=[])
    base.update(over)
    return Config(base)


def engine_with(script=None, fn=None, **over):
    c = cfg(**over)
    tmp = tempfile.mkdtemp(prefix="bridge-test-log-")
    log = os.path.join(tmp, "bridge.jsonl")
    eng = Engine(c, adapter_factory=lambda name: MockAdapter(
        {"script": list(script) if script is not None else ["ok"], "fn": fn}),
        log_path=log)
    return eng.start()


def msgs(content, role="user"):
    return [{"role": role, "content": content}]


# ---------------------------------------------------------------- masker
class TestMasker(unittest.TestCase):
    def setUp(self):
        self.m = Masker()

    def test_bearer(self):
        out, n = self.m.mask("header: Authorization: Bearer abcDEF._123-+/=~ and more")
        self.assertIn("Bearer ***", out)
        self.assertNotIn("abcDEF", out)
        self.assertGreaterEqual(n, 1)

    def test_sk_key(self):
        out, n = self.m.mask("use sk-AbC123xyz_-9 please")
        self.assertEqual(out, "use sk-*** please")

    def test_kv_token_password(self):
        out, _ = self.m.mask("token=abc123, password=hunter2; api_key: xyz789")
        self.assertNotIn("abc123", out)
        self.assertNotIn("hunter2", out)
        self.assertNotIn("xyz789", out)

    def test_mixed_and_clean(self):
        out, n = self.m.mask("Bearer t0k.en= 與 sk-secretkey 與 pwd=1234 混合")
        self.assertNotIn("secretkey", out)
        self.assertNotIn("1234", out)
        clean, n2 = self.m.mask("這句沒有秘密")
        self.assertEqual(clean, "這句沒有秘密")
        self.assertEqual(n2, 0)

    def test_mask_messages_multimodal(self):
        ms = [{"role": "user", "content": [{"type": "text", "text": "key=sk-abcdef123"}]}]
        out, n = self.mask_out(ms)
        self.assertEqual(out[0]["content"], "key=sk-***")

    def mask_out(self, ms):
        return Masker().mask_messages(ms)


# ---------------------------------------------------------------- extract
class TestExtract(unittest.TestCase):
    def test_markers_with_noise(self):
        s = "好的，結果如下：\n<<<JSON\n{\"a\": 1, \"b\": [2,3]}\nJSON>>>\n以上。"
        obj, err = extract_mod.extract_json(s, MARK)
        self.assertIsNone(err)
        self.assertEqual(obj, {"a": 1, "b": [2, 3]})

    def test_markers_inside_code_fence(self):
        s = "```text\n<<<JSON\n{\"a\": 1}\nJSON>>>\n```"
        obj, err = extract_mod.extract_json(s, MARK)
        self.assertIsNone(err)
        self.assertEqual(obj, {"a": 1})

    def test_no_markers_fallback_fence(self):
        s = "說明\n```json\n{\"x\": true}\n```\n完"
        obj, err = extract_mod.extract_json(s, MARK)
        self.assertIsNone(err)
        self.assertEqual(obj, {"x": True})

    def test_whole_json(self):
        obj, err = extract_mod.extract_json('{"y": 2}', MARK)
        self.assertIsNone(err)
        self.assertEqual(obj, {"y": 2})

    def test_bad_json_in_markers(self):
        obj, err = extract_mod.extract_json("<<<JSON\n{a:1}\nJSON>>>", MARK)
        self.assertIsNone(obj)
        self.assertIn("invalid", err)

    def test_missing_close_marker(self):
        obj, err = extract_mod.extract_json("<<<JSON\n{\"a\":1}", MARK)
        self.assertIsNone(obj)
        self.assertIn("closing", err)

    def test_empty(self):
        obj, err = extract_mod.extract_json("   ", MARK)
        self.assertIsNone(obj)


# ---------------------------------------------------------------- schema
SCHEMA = {
    "type": "object",
    "required": ["summary", "tags"],
    "properties": {
        "summary": {"type": "string"},
        "tags": {"type": "array", "items": {"type": "string", "enum": ["a", "b"]}},
        "meta": {"type": "object", "required": ["n"],
                 "properties": {"n": {"type": "integer"}},
                 "additionalProperties": False},
    },
    "additionalProperties": False,
}


class TestSchema(unittest.TestCase):
    def test_valid(self):
        obj = {"summary": "s", "tags": ["a", "b"], "meta": {"n": 3}}
        self.assertEqual(schema_mod.validate(obj, SCHEMA), [])

    def test_missing_required(self):
        errs = schema_mod.validate({"tags": []}, SCHEMA)
        self.assertTrue(any("missing required property 'summary'" in e for e in errs))

    def test_wrong_type_and_nested_path(self):
        errs = schema_mod.validate({"summary": 5, "tags": ["a"], "meta": {"n": "x"}}, SCHEMA)
        self.assertTrue(any(e.startswith("$.summary: expected type string") for e in errs))
        self.assertTrue(any(e.startswith("$.meta.n: expected type integer") for e in errs))

    def test_enum(self):
        errs = schema_mod.validate({"summary": "s", "tags": ["zz"]}, SCHEMA)
        self.assertTrue(any("not in enum" in e for e in errs))

    def test_items_type(self):
        errs = schema_mod.validate({"summary": "s", "tags": [1, 2]}, SCHEMA)
        self.assertTrue(any(".tags[0]" in e for e in errs))

    def test_additional_properties_false(self):
        errs = schema_mod.validate({"summary": "s", "tags": [], "extra": 1}, SCHEMA)
        self.assertTrue(any("additional properties not allowed" in e for e in errs))

    def test_additional_properties_schema(self):
        sch = {"type": "object", "properties": {"a": {"type": "string"}},
               "additionalProperties": {"type": "integer"}}
        self.assertEqual(schema_mod.validate({"a": "x", "b": 2}, sch), [])
        errs = schema_mod.validate({"a": "x", "b": "no"}, sch)
        self.assertTrue(any("$.b" in e for e in errs))

    def test_number_vs_integer_bool(self):
        self.assertTrue(schema_mod.is_valid(3, {"type": "number"}))
        self.assertTrue(schema_mod.is_valid(3.5, {"type": "number"}))
        self.assertFalse(schema_mod.is_valid(True, {"type": "integer"}))
        self.assertFalse(schema_mod.is_valid(True, {"type": "number"}))


# ---------------------------------------------------------------- assembler
class TestAssembler(unittest.TestCase):
    def test_system_in_input_rest_attachments_in_order(self):
        ms = [{"role": "system", "content": "你是壓縮員"},
              {"role": "user", "content": "U1"},
              {"role": "assistant", "content": "A1"},
              {"role": "tool", "content": "T1", "tool_call_id": "c1"}]
        text, paths = assembler.assemble(ms, None, 6000, MARK)
        self.assertTrue(text.startswith("你是壓縮員"))
        self.assertEqual(len(paths), 3)
        names = [os.path.basename(p) for p in paths]
        self.assertEqual(names, ["01_user.txt", "02_assistant.txt", "03_tool.txt"])
        with open(paths[0], encoding="utf-8") as f:
            self.assertIn("[user]", f.read())
        with open(paths[2], encoding="utf-8") as f:
            self.assertIn("[tool result for c1]", f.read())

    def test_system_overflow_to_attachment_head(self):
        sys_text = "長" * 7000
        ms = [{"role": "system", "content": sys_text}, {"role": "user", "content": "U"}]
        text, paths = assembler.assemble(ms, None, 6000, MARK)
        self.assertLessEqual(len(text), 6000)
        self.assertEqual(os.path.basename(paths[0]), "00_system_overflow.txt")
        with open(paths[0], encoding="utf-8") as f:
            self.assertEqual(f.read(), "長" * 1000)

    def test_rules_appended_for_json_schema(self):
        rf = {"type": "json_schema", "json_schema": {"schema": {"type": "object"}}}
        text, _ = assembler.assemble([{"role": "system", "content": "S"}], rf, 6000, MARK)
        self.assertIn("<<<JSON", text)
        self.assertIn("schema", text)


# ---------------------------------------------------------------- engine
def rf_obj():
    return {"type": "json_schema", "json_schema":
            {"schema": {"type": "object", "required": ["ok"],
                        "properties": {"ok": {"type": "boolean"}}}}}


class TestEngine(unittest.TestCase):
    def test_min_interval(self):
        eng = engine_with(script=["r1", "r2"], min_interval_s=0.4)
        try:
            t0 = time.monotonic()
            eng.submit({"messages": msgs("a", "user")}, msgs("a", "user"))
            eng.submit({"messages": msgs("b", "user")}, msgs("b", "user"))
            dt = time.monotonic() - t0
            self.assertGreaterEqual(dt, 0.38)
        finally:
            eng.stop()

    def test_daily_cap_and_reset(self):
        eng = engine_with(script=["r1", "r2", "r3"], daily_cap=1)
        try:
            eng.submit({"messages": msgs("a", "user")}, msgs("a", "user"))
            with self.assertRaises(BridgeError) as cm:
                eng.submit({"messages": msgs("b", "user")}, msgs("b", "user"))
            self.assertEqual(cm.exception.kind, "daily_cap")
            self.assertEqual(cm.exception.status, 503)
            eng._today = "2000-01-01"  # simulate day rollover
            eng.submit({"messages": msgs("c", "user")}, msgs("c", "user"))
            self.assertEqual(eng.today_count, 1)
        finally:
            eng.stop()

    def test_timeout_slow_adapter(self):
        eng = engine_with(script=["DELAY:1.5", "late"], request_timeout_s=0.5)
        try:
            with self.assertRaises(BridgeError) as cm:
                eng.submit({"messages": msgs("a", "user")}, msgs("a", "user"))
            self.assertEqual(cm.exception.status, 503)
            self.assertIn("mock", str(cm.exception))
        finally:
            eng.stop()

    def test_timeout_before_slot(self):
        eng = engine_with(script=["r"], min_interval_s=5, request_timeout_s=1)
        try:
            eng.submit({"messages": msgs("a", "user")}, msgs("a", "user"))
            with self.assertRaises(BridgeError) as cm:
                eng.submit({"messages": msgs("b", "user")}, msgs("b", "user"))
            self.assertEqual(cm.exception.kind, "timeout")
        finally:
            eng.stop()

    def test_repair_flow_success(self):
        script = ["garbage no json", "<<<JSON\n{\"ok\": true}\nJSON>>>"]
        eng = engine_with(script=script)
        try:
            res = eng.submit({"messages": msgs("s", "system"), "response_format": rf_obj()},
                             msgs("s", "system"))
            self.assertEqual(res["repairs"], 1)
            self.assertEqual(json.loads(res["content"]), {"ok": True})
            self.assertEqual(res["model"], "快速")
        finally:
            eng.stop()

    def test_repair_exhausted_503(self):
        script = ["bad1", "bad2", "bad3"]
        eng = engine_with(script=script)
        try:
            with self.assertRaises(BridgeError) as cm:
                eng.submit({"messages": msgs("s", "system"), "response_format": rf_obj()},
                           msgs("s", "system"))
            self.assertEqual(cm.exception.status, 503)
            self.assertIn("format still invalid", str(cm.exception))
        finally:
            eng.stop()

    def test_repair_schema_errors_passed_to_adapter(self):
        script = ["<<<JSON\n{\"ok\": \"notbool\"}\nJSON>>>", "<<<JSON\n{\"ok\": false}\nJSON>>>"]
        eng = engine_with(script=script)
        try:
            res = eng.submit({"messages": msgs("s", "system"), "response_format": rf_obj()},
                             msgs("s", "system"))
            self.assertEqual(res["repairs"], 1)
            self.assertEqual(json.loads(res["content"]), {"ok": False})
        finally:
            eng.stop()

    def test_pause_resume(self):
        eng = engine_with(script=["r1", "r2"])
        try:
            eng.pause("test")
            with self.assertRaises(BridgeError) as cm:
                eng.submit({"messages": msgs("a", "user")}, msgs("a", "user"))
            self.assertEqual(cm.exception.kind, "paused")
            eng.resume()
            eng.submit({"messages": msgs("a", "user")}, msgs("a", "user"))
        finally:
            eng.stop()

    def test_challenge_pauses_bridge(self):
        eng = engine_with(script=["CHALLENGE", "whatever"])
        try:
            with self.assertRaises(BridgeError) as cm:
                eng.submit({"messages": msgs("a", "user")}, msgs("a", "user"))
            self.assertEqual(cm.exception.kind, "challenge")
            self.assertTrue(eng.paused)
            self.assertFalse(eng.health()["logged_in"])
            eng.resume()
            self.assertFalse(eng.paused)
        finally:
            eng.stop()

    def test_adapter_chain_falls_to_second(self):
        c = cfg(min_interval_s=0, daily_cap=100, request_timeout_s=10,
                adapter_order=["mock", "mock"])
        calls = {"n": 0}

        def factory(name):
            calls["n"] += 1
            script = ["FAIL"] if calls["n"] == 1 else ["second ok"]
            return MockAdapter({"script": script})
        tmp = tempfile.mkdtemp()
        eng = Engine(c, adapter_factory=factory,
                     log_path=os.path.join(tmp, "b.jsonl")).start()
        try:
            res = eng.submit({"messages": msgs("a", "user")}, msgs("a", "user"))
            self.assertEqual(res["content"], "second ok")
            self.assertEqual(calls["n"], 2)
        finally:
            eng.stop()

    def test_fallback_to_http(self):
        from http.server import BaseHTTPRequestHandler, HTTPServer

        class FB(BaseHTTPRequestHandler):
            def do_POST(self):
                body = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
                out = json.dumps({"id": "fb", "object": "chat.completion",
                                  "model": "qwen-local",
                                  "choices": [{"index": 0, "message": {
                                      "role": "assistant", "content": "fb answer"}}],
                                  "usage": {}}).encode()
                self.send_response(200)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(out)))
                self.end_headers()
                self.wfile.write(out)

            def log_message(self, *a):
                pass

        fb_srv = HTTPServer(("127.0.0.1", 0), FB)
        port = fb_srv.server_address[1]
        t = threading.Thread(target=fb_srv.serve_forever, daemon=True)
        t.start()
        eng = engine_with(script=["FAIL"], fallback_base_url=f"http://127.0.0.1:{port}/v1")
        try:
            res = eng.submit({"messages": msgs("a", "user")}, msgs("a", "user"))
            self.assertEqual(res["content"], "fb answer")
            self.assertTrue(res.get("_fallback_reason"))
        finally:
            eng.stop()
            fb_srv.shutdown()
            fb_srv.server_close()


# ---------------------------------------------------------------- HTTP e2e
class TestHTTP(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.eng = engine_with(fn=lambda hist: "<<<JSON\n{\"ok\": true}\nJSON>>>"
                              if len(hist) > 1 else "not json yet")
        cls.masker = Masker()
        cls.httpd, cls.t = make_server(cfg(), cls.eng, cls.masker, port=0)
        cls.port = cls.httpd.server_address[1]
        cls.t.start()

    @classmethod
    def tearDownClass(cls):
        cls.httpd.shutdown()
        cls.httpd.server_close()
        cls.eng.stop()

    def _post(self, path, obj):
        data = json.dumps(obj).encode()
        req = urllib.request.Request(f"http://127.0.0.1:{self.port}{path}",
                                     data=data, headers={"Content-Type": "application/json"})
        try:
            with urllib.request.urlopen(req, timeout=30) as r:
                return r.status, json.loads(r.read().decode())
        except urllib.error.HTTPError as e:
            return e.code, json.loads(e.read().decode())

    def _get(self, path):
        with urllib.request.urlopen(f"http://127.0.0.1:{self.port}{path}", timeout=10) as r:
            return r.status, json.loads(r.read().decode())

    def test_health_and_models(self):
        s, h = self._get("/health")
        self.assertEqual(s, 200)
        for k in ("logged_in", "adapter", "model_label", "last_ok",
                  "queue_len", "today_count", "paused"):
            self.assertIn(k, h)
        s, m = self._get("/v1/models")
        self.assertEqual(s, 200)
        self.assertEqual(m["object"], "list")

    def test_completion_with_repair(self):
        s, r = self._post("/v1/chat/completions",
                          {"messages": msgs("精簡系統 sk-secret123", "system"),
                           "response_format": rf_obj()})
        self.assertEqual(s, 200)
        self.assertEqual(r["choices"][0]["message"]["content"], '{"ok": true}')
        self.assertEqual(r["bridge"]["repairs"], 1)
        self.assertEqual(r["model"], "快速")
        self.assertIn("total_tokens", r["usage"])

    def test_bad_request(self):
        s, r = self._post("/v1/chat/completions", {"messages": []})
        self.assertEqual(s, 400)
        s, r = self._post("/v1/chat/completions",
                          {"messages": [{"role": "wizard", "content": "x"}]})
        self.assertEqual(s, 400)

    def test_pause_resume_endpoints(self):
        s, h = self._post("/admin/pause", {"reason": "e2e"})
        self.assertTrue(h["paused"])
        s, r = self._post("/v1/chat/completions", {"messages": msgs("hi", "user")})
        self.assertEqual(s, 503)
        self.assertEqual(r["error"]["type"], "paused")
        s, h = self._post("/admin/resume", {})
        self.assertFalse(h["paused"])
        s, r = self._post("/v1/chat/completions", {"messages": msgs("hi", "user")})
        self.assertEqual(s, 200)


class TestMockSchemaMode(unittest.TestCase):
    """schema_mode: mock answers LLM A.R. event_plan / event_summary prompts."""

    def _send_plan(self):
        eng = Engine(cfg(), adapter_factory=lambda name: MockAdapter(
            {"schema_mode": True}), log_path=os.devnull).start()
        try:
            rf = {"type": "json_schema", "json_schema": {"schema": {
                "type": "object", "required": ["action", "start_exchange_id",
                                               "end_exchange_id", "confidence", "reason"],
                "properties": {"action": {"type": "string",
                                          "enum": ["compress", "pass_through"]}}}}}
            payload = ('EXCHANGES: [{"exchange_id": "X1", "messages": []}, '
                       '{"exchange_id": "X2", "messages": []}]')
            r = eng.submit({"messages": [{"role": "system", "content": "Stage 1 boundary planning"},
                                         {"role": "user", "content": payload}],
                            "response_format": rf},
                           [{"role": "user", "content": payload}])
            import json as _json
            obj = _json.loads(r["content"])
            self.assertEqual(obj["action"], "compress")
            self.assertEqual(obj["start_exchange_id"], "X1")
            self.assertEqual(obj["end_exchange_id"], "X2")
            self.assertEqual(r["repairs"], 0)
        finally:
            eng.stop()

    def _send_summary(self):
        eng = Engine(cfg(), adapter_factory=lambda name: MockAdapter(
            {"schema_mode": True}), log_path=os.devnull).start()
        try:
            rf = {"type": "json_schema", "json_schema": {"schema": {
                "type": "object", "required": ["event_title", "event_capsule",
                                               "detailed_summary", "source_exchange_ids",
                                               "decisions", "active_state"]}}}
            payload = ('APPROVED RAW EVENT: [{"exchange_id": "X1"}] '
                       'expected source_exchange_ids: ["X1"]')
            r = eng.submit({"messages": [{"role": "system", "content": "Stage 2 writes one event; event_capsule"},
                                         {"role": "user", "content": payload}],
                            "response_format": rf},
                           [{"role": "user", "content": payload}])
            import json as _json
            obj = _json.loads(r["content"])
            self.assertEqual(obj["source_exchange_ids"], ["X1"])
            self.assertTrue(obj["event_capsule"])
            self.assertEqual(r["repairs"], 0)
        finally:
            eng.stop()

    def test_event_plan_round_trip(self):
        self._send_plan()

    def test_event_summary_round_trip(self):
        self._send_summary()


if __name__ == "__main__":
    unittest.main(verbosity=2)
