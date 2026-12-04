"""SPEC_CONFIRMED A: local_r adapter. All mock — zero real network.

Proves: disabled by default (zero HTTP calls, chain result unchanged),
enabled only talks to the fake server, empty base_url also stays silent.
"""
import io
import json
import os
import shutil
import sys
import tempfile
import unittest
from unittest import mock

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from universe_bridge import assembler
from universe_bridge.adapters import make_adapter
from universe_bridge.adapters.base import AdapterError
from universe_bridge.adapters.local_r import LocalRAdapter
from universe_bridge.config import Config
from universe_bridge.engine import Engine

MARK = ("<<<JSON", "JSON>>>")


def fake_openai_payload(text="local reply"):
    return json.dumps({
        "choices": [{"message": {"role": "assistant", "content": text}}],
        "model": "local-r-test",
    }).encode("utf-8")


class FakeResp(io.BytesIO):
    status = 200

    def __enter__(self):
        return self

    def __exit__(self, *a):
        self.close()
        return False


def cfg(**over):
    base = dict(min_interval_s=0, daily_cap=1000, request_timeout_s=30,
                input_max_chars=6000, max_repairs=2, adapter_order=["mock"],
                model_prefs=["快速"], fallback_base_url=None,
                json_marker=list(MARK), host="127.0.0.1", port=8790,
                models=[{"id": "bridge/mock"}], mask_rules=[], adapter_cfg={})
    base.update(over)
    return Config(base)


class TestLocalRDefaults(unittest.TestCase):
    def test_registry_has_local_r(self):
        a = make_adapter("local_r")
        self.assertIsInstance(a, LocalRAdapter)

    def test_defaults_disabled_no_network(self):
        a = make_adapter("local_r")  # no cfg at all
        self.assertFalse(a.enabled)
        self.assertEqual(a.base_url, "")
        self.assertEqual(a.model, "")
        with mock.patch("urllib.request.urlopen") as u:
            with self.assertRaises(AdapterError):
                a.open_new_chat()
            self.assertEqual(u.call_count, 0)

    def test_enabled_but_empty_base_url_stays_silent(self):
        a = make_adapter("local_r", {"enabled": True, "base_url": "", "model": "m"})
        with mock.patch("urllib.request.urlopen") as u:
            with self.assertRaises(AdapterError):
                a.open_new_chat()
            self.assertEqual(u.call_count, 0)

    def test_disabled_send_also_silent(self):
        a = make_adapter("local_r", {"enabled": False, "base_url": "http://x/v1"})
        with mock.patch("urllib.request.urlopen") as u:
            with self.assertRaises(AdapterError):
                a.send("hi")
            self.assertEqual(u.call_count, 0)


class TestLocalREnabled(unittest.TestCase):
    def test_enabled_hits_fake_server_once(self):
        a = make_adapter("local_r", {
            "enabled": True, "base_url": "http://127.0.0.1:9/v1", "model": "local-r-test"})
        with mock.patch("urllib.request.urlopen",
                        return_value=FakeResp(fake_openai_payload("hello"))) as u:
            a.open_new_chat()
            label = a.select_model(["快速"])
            a.send("ping")
            a.wait_done(1)
            self.assertEqual(a.read_last_reply(), "hello")
            self.assertEqual(u.call_count, 1)
            self.assertEqual(label, "local-r-test")

    def test_engine_chain_disabled_local_r_falls_to_mock(self):
        """Chain with local_r first, disabled: result identical to no local_r,
        and zero HTTP through local_r's urlopen."""
        tmp = tempfile.mkdtemp(prefix="bridge-localr-test-")
        c = cfg(adapter_order=["local_r", "mock"],
                adapter_cfg={"local_r": {}, "mock": {"script": ["mock won"]}})
        eng = Engine(c, log_path=os.path.join(tmp, "bridge.jsonl")).start()
        try:
            with mock.patch("urllib.request.urlopen") as u:
                result = eng.submit({"messages": [{"role": "user", "content": "a"}]},
                                    [{"role": "user", "content": "a"}])
                self.assertEqual(u.call_count, 0)
            self.assertEqual(eng.adapter_name, "mock")
            self.assertIn("mock won", json.dumps(result))
        finally:
            eng.stop()

    def test_engine_chain_enabled_local_r_wins_via_fake_server(self):
        tmp = tempfile.mkdtemp(prefix="bridge-localr-test-")
        c = cfg(adapter_order=["local_r", "mock"],
                adapter_cfg={"local_r": {"enabled": True,
                                         "base_url": "http://127.0.0.1:9/v1",
                                         "model": "local-r-test"},
                             "mock": {"script": ["should not be used"]}})
        eng = Engine(c, log_path=os.path.join(tmp, "bridge.jsonl")).start()
        try:
            with mock.patch("urllib.request.urlopen",
                            return_value=FakeResp(fake_openai_payload("from local"))) as u:
                eng.submit({"messages": [{"role": "user", "content": "a"}]},
                           [{"role": "user", "content": "a"}])
                self.assertEqual(u.call_count, 1)
            self.assertEqual(eng.adapter_name, "local_r")
        finally:
            eng.stop()


class SentCapture:
    """假 urlopen：記錄每次送出的 request body（含 messages），回 fake payload。"""

    def __init__(self, reply="ok"):
        self.reply = reply
        self.bodies = []

    def __call__(self, req, timeout=None):
        self.bodies.append(json.loads(req.data.decode("utf-8")))
        return FakeResp(fake_openai_payload(self.reply))

    def messages(self, i=0):
        return self.bodies[i]["messages"]


def enabled_adapter(**over):
    c = {"enabled": True, "base_url": "http://127.0.0.1:9/v1",
         "model": "local-r-test"}
    c.update(over)
    return make_adapter("local_r", c)


class TestLocalRAttachments(unittest.TestCase):
    """RMLX：attach_file 不再是 no-op，第一次 send 把附檔併進 content。
    用 assembler 產生真實附檔形狀；monkeypatch urlopen，不打真模型。"""

    PAYLOAD = "【payload 原文】從遠端壓縮過來的長文本，只准出現一次。"

    def _send_via_assembler(self, messages, a=None):
        """照 engine 的順序：assemble → open_new_chat → attach_file(s) → send。
        回 (capture, adapter, paths)。"""
        a = a or enabled_adapter()
        input_text, paths = assembler.assemble(messages)
        cap = SentCapture("r reply")
        with mock.patch("urllib.request.urlopen", cap):
            a.open_new_chat()
            a.select_model(["快速"])
            for p in paths:
                a.attach_file(p)
            a.send(input_text)
            self.assertEqual(a.read_last_reply(), "r reply")
        return cap, a, paths

    def test_1_pure_user_shape_payload_present_once(self):
        """① 純 user 形狀：payload 在 assembler 附檔裡 → 送出的
        messages[0].content 必須含 payload 原文（修正前為 no-op 會整段丟掉）。"""
        msgs = [{"role": "user", "content": self.PAYLOAD}]
        cap, a, paths = self._send_via_assembler(msgs)
        try:
            content = cap.messages(0)[0]["content"]
            self.assertEqual(cap.messages(0)[0]["role"], "user")
            self.assertIn(self.PAYLOAD, content)
            self.assertEqual(content.count(self.PAYLOAD), 1)
            self.assertEqual(len(cap.bodies), 1)
        finally:
            shutil.rmtree(os.path.dirname(paths[0]), ignore_errors=True)

    def test_2_with_system_shape_no_duplication(self):
        """② 帶 system 形狀：system 在 input box、payload 在附檔，
        兩者都只出現一次，不重複。"""
        system = "你是壓縮引擎的系統提示。"
        msgs = [{"role": "system", "content": system},
                {"role": "user", "content": self.PAYLOAD}]
        cap, a, paths = self._send_via_assembler(msgs)
        try:
            content = cap.messages(0)[0]["content"]
            self.assertEqual(content.count(system), 1)
            self.assertEqual(content.count(self.PAYLOAD), 1)
        finally:
            shutil.rmtree(os.path.dirname(paths[0]), ignore_errors=True)

    def test_3_repair_round_does_not_repeat_attachment(self):
        """③ repair 第二回合：只送 fix 文字，不再重複附檔內容；
        payload 在整段 messages 裡只出現一次（模型從歷史看得到）。"""
        msgs = [{"role": "user", "content": self.PAYLOAD}]
        a = enabled_adapter()
        input_text, paths = assembler.assemble(msgs)
        cap = SentCapture()
        with mock.patch("urllib.request.urlopen", cap):
            a.open_new_chat()
            a.select_model(["快速"])
            for p in paths:
                a.attach_file(p)
            a.send(input_text)
            a.send("格式錯誤，請重送合法 JSON")
        try:
            self.assertEqual(len(cap.bodies), 2)
            m0, m1 = cap.messages(0), cap.messages(1)
            self.assertIn(self.PAYLOAD, m0[0]["content"])
            self.assertNotIn(self.PAYLOAD, m1[-1]["content"])
            self.assertEqual(m1[-1]["content"], "格式錯誤，請重送合法 JSON")
            all_text = json.dumps(m1, ensure_ascii=False)
            self.assertEqual(all_text.count(self.PAYLOAD), 1)
        finally:
            shutil.rmtree(os.path.dirname(paths[0]), ignore_errors=True)


class TestLocalRSizeGate(unittest.TestCase):
    """RMLX：max_input_tokens_est（預設 0＝不限）。估算＝(text＋附檔) 的
    UTF-8 bytes ÷ 3；超過在任何網路 I/O 前 raise AdapterError，
    引擎退回下一個 adapter／fallback。"""

    def test_4_over_limit_raises_before_network(self):
        a = enabled_adapter(max_input_tokens_est=10)
        big = "長" * 4000  # UTF-8 3 bytes/字 → est 遠大於 10
        tmpd = tempfile.mkdtemp(prefix="localr-gate-")
        p = os.path.join(tmpd, "01_user.txt")
        with open(p, "w", encoding="utf-8") as f:
            f.write(big)
        with mock.patch("urllib.request.urlopen") as u:
            a.open_new_chat()
            a.select_model(["快速"])
            a.attach_file(p)
            with self.assertRaises(AdapterError) as cm:
                a.send("任務說明")
            self.assertIn("local_r input too large (est", str(cm.exception))
            self.assertEqual(u.call_count, 0)  # 未發生任何網路 I/O
            self.assertEqual(a._messages, [])  # 沒污染歷史，引擎可照原樣換下一個
        shutil.rmtree(tmpd, ignore_errors=True)

    def test_gate_counts_attachments(self):
        """門檻估算必須含附檔：只有 text 時不過線，加上大附檔就過線。"""
        a = enabled_adapter(max_input_tokens_est=100)
        small = "x" * 299  # est 99 < 100
        cap = SentCapture()
        with mock.patch("urllib.request.urlopen", cap):
            a.open_new_chat()
            a.select_model(["快速"])
            a.send(small)
        self.assertEqual(len(cap.bodies), 1)
        # 同樣 text ＋ 大附檔 → 過線
        b = enabled_adapter(max_input_tokens_est=100)
        tmpd = tempfile.mkdtemp(prefix="localr-gate-")
        p = os.path.join(tmpd, "01_user.txt")
        with open(p, "w", encoding="utf-8") as f:
            f.write("y" * 3000)
        with mock.patch("urllib.request.urlopen") as u:
            b.open_new_chat()
            b.select_model(["快速"])
            b.attach_file(p)
            with self.assertRaises(AdapterError):
                b.send(small)
            self.assertEqual(u.call_count, 0)
        shutil.rmtree(tmpd, ignore_errors=True)

    def test_default_zero_means_unlimited(self):
        a = enabled_adapter()  # max_input_tokens_est 預設 0
        self.assertEqual(a.max_input_tokens_est, 0)
        big = "長" * 40000  # est 40000 tokens，照樣放行
        cap = SentCapture()
        with mock.patch("urllib.request.urlopen", cap):
            a.open_new_chat()
            a.select_model(["快速"])
            a.send(big)
        self.assertEqual(len(cap.bodies), 1)

    def test_engine_falls_through_on_gate(self):
        """引擎端到端：local_r 被門檻擋下 → 不呼叫 urlopen，自動落到 mock。"""
        tmp = tempfile.mkdtemp(prefix="bridge-localr-test-")
        c = cfg(adapter_order=["local_r", "mock"],
                adapter_cfg={"local_r": {"enabled": True,
                                         "base_url": "http://127.0.0.1:9/v1",
                                         "model": "local-r-test",
                                         "max_input_tokens_est": 10},
                             "mock": {"script": ["mock won"]}})
        eng = Engine(c, log_path=os.path.join(tmp, "bridge.jsonl")).start()
        try:
            with mock.patch("urllib.request.urlopen") as u:
                result = eng.submit({"messages": [{"role": "user",
                                                   "content": "長" * 4000}]},
                                    [{"role": "user", "content": "長" * 4000}])
                self.assertEqual(u.call_count, 0)
            self.assertEqual(eng.adapter_name, "mock")
            self.assertIn("mock won", json.dumps(result))
        finally:
            eng.stop()


if __name__ == "__main__":
    unittest.main()
