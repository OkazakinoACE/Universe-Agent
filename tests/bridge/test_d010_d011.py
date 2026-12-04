"""D-010（bridge 時間預算三修正）＋ D-011（local_r 任務白名單／422 skip）單元測試。

D-010（Claude 2026-12-02 17:3x 裁、18:45 准跑）：
  ① 改法甲：no-time-left 檢查移到 send 前；已送出的請求不中斷、回來即採用。
  ② 送 local_r 帶標頭 X-UA-Deadline-S（bridge 剩餘預算−20s 邊際）。
  ③ 排隊等待上限（queue_wait_limit_s 預設 120s）→ 逾上限且尚未送出即 503。
D-011（Claude 18:4x 裁）：
  ① bridge：local_r 任務白名單（預設只送 compress）；其他任務 skip→下一轉接器。
  ② 8793 對非壓縮 schema 秒回 422 → bridge 視同 skip，不 repair。

每項一過一敗（PASS 案例＋FAIL/邊界案例），全 mock 零網路。
"""
import io
import json
import os
import sys
import tempfile
import threading
import time
import unittest
import urllib.error
import urllib.request
from unittest import mock

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from universe_bridge.adapters.base import AdapterError, BaseAdapter, TimeoutDetected
from universe_bridge.adapters.local_r import LocalRAdapter
from universe_bridge.adapters.mock import MockAdapter
from universe_bridge.config import Config
from universe_bridge.engine import BridgeError, Engine, _Job, task_type_of

MARK = ("<<<JSON", "JSON>>>")
PLAN_TEXT = "Stage 1 is boundary planning. "
SUMMARY_TEXT = "Stage 2 writes one event. "


def cfg(**over):
    base = dict(min_interval_s=0, daily_cap=1000, request_timeout_s=30,
                queue_wait_limit_s=0,  # 預設關，个别測試自行開啟
                input_max_chars=6000, max_repairs=2, adapter_order=["mock"],
                model_prefs=["快速"], fallback_base_url=None,
                json_marker=list(MARK), host="127.0.0.1", port=8790,
                models=[{"id": "bridge/mock"}], mask_rules=[],
                adapter_cfg={})
    base.update(over)
    return Config(base)


def new_engine(adapter_factory, **over):
    tmp = tempfile.mkdtemp(prefix="bridge-d010-log-")
    log = os.path.join(tmp, "bridge.jsonl")
    return Engine(cfg(**over), adapter_factory=adapter_factory, log_path=log).start(), log


class FakeResp:
    def __init__(self, payload, status=200):
        self._data = json.dumps(payload).encode("utf-8")
        self.status = status

    def read(self):
        return self._data

    def __enter__(self):
        return self

    def __exit__(self, *a):
        return False


def openai_payload(content):
    return {"model": "fake", "choices": [{"index": 0,
            "message": {"role": "assistant", "content": content}}],
            "usage": {"prompt_tokens": 1, "completion_tokens": 1}}


class ReplyAdapter(BaseAdapter):
    """可注入 sleep 的同步轉接器：send() 內睡 sleep_s（模擬 local_r 同步
    urlopen 阻塞），之後 read_last_reply 給合法 marker JSON。"""
    name = "reply"

    def __init__(self, cfg=None):
        super().__init__(cfg)
        c = cfg or {}
        self.sleep_s = float(c.get("sleep_s", 0))
        self.reply = c.get("reply", MARK[0] + '{"goal":"ok","decisions":[],"open_issues":[]}' + MARK[1])
        self.sends = []
        self.attachments = []
        self.deadline_notes = []

    def open_new_chat(self):
        self.sends = []

    def select_model(self, prefs):
        self.model_label = "reply-model"
        return "reply-model"

    def attach_file(self, path):
        self.attachments.append(path)

    def note_deadline(self, seconds):          # D-010② 接收端
        self.deadline_notes.append(float(seconds))

    def send(self, text):
        self.sends.append(text)
        if self.sleep_s:
            time.sleep(self.sleep_s)          # 同步送出＝simulate urlopen block

    def wait_done(self, timeout):
        pass

    def read_last_reply(self):
        return self.reply


def job_of(content):
    return _Job({}, [{"role": "user", "content": content}])


# ───────────────────────── D-010① 改法甲 ─────────────────────────
class TestD010AMethodA(unittest.TestCase):
    """一過一敗：過＝送出後才到期的回覆仍被採用；敗＝送出前已無時間→
    TimeoutDetected 且請求零送出。"""

    def test_pass_late_reply_adopted_after_send(self):
        """send 睡到 deadline 之後才回來：檢查點已過也必須採用（改法甲）。
        舊碼此时会在 send 後的 loop 頂 raise TimeoutDetected 丟棄成功回覆。"""
        eng, _ = new_engine(lambda n: ReplyAdapter({"sleep_s": 0.5}))
        try:
            job = job_of("壓縮任務原文" * 200)
            a = ReplyAdapter({"sleep_s": 0.5})
            # deadline＝now＋0.52s：send（睡 0.5s）完成後 rem≈0.02→實際 sleep 略多
            # 會跨過 0.05，新碼必須仍讀回覆。
            deadline = time.monotonic() + 0.55
            result = eng._run_adapter(a, job, 0.55, deadline)
            self.assertIn("goal", result["content"])
            self.assertEqual(a.sends and len(a.sends), 1)   # 只送一次，未被中斷重送
        finally:
            eng.stop()

    def test_fail_timeout_before_any_send(self):
        """deadline 已過才要送：raise TimeoutDetected 且 send 從未被呼叫。"""
        eng, _ = new_engine(lambda n: ReplyAdapter())
        try:
            job = job_of("壓縮任務原文")
            a = ReplyAdapter()
            past = time.monotonic() - 1.0
            with self.assertRaises(TimeoutDetected):
                eng._run_adapter(a, job, 0.0, past)
            self.assertEqual(a.sends, [])     # 未送出＝零副作用
        finally:
            eng.stop()


# ───────────────────────── D-010② 標頭傳遞 ─────────────────────────
class TestD010DeadlineHeader(unittest.TestCase):
    """一過一敗：過＝note_deadline 後請求帶 X-UA-Deadline-S（且 engine 送的
    值＝剩餘預算−20s）；敗＝未被告知（舊呼叫端）→ 不帶標頭。"""

    def _capture(self, note=None):
        a = LocalRAdapter({"enabled": True, "base_url": "http://127.0.0.1:9/v1",
                           "model": "local-r-test"})
        a.open_new_chat()
        a.select_model(["快速"])
        if note is not None:
            a.note_deadline(note)
        cap = {}

        def fake(req, timeout=None):
            # urllib Request.add_header 會 capitalize()：X-UA-Deadline-S → X-ua-deadline-s
            cap["header"] = (req.get_header("X-ua-deadline-s")
                             or req.get_header("X-Ua-deadline-s"))
            cap["timeout"] = timeout
            return FakeResp(openai_payload("r reply"))
        with mock.patch("urllib.request.urlopen", fake):
            a.send("payload")
        self.assertEqual(a.read_last_reply(), "r reply")
        return cap

    def test_pass_header_present_with_budget(self):
        cap = self._capture(note=99.7)
        self.assertEqual(cap["header"], "99")           # int 化、原值語義
        self.assertLessEqual(cap["timeout"], 99.7 + 5.0 + 1e-9)  # urlopen 同步收短（原值+5 邊際）

    def test_fail_no_header_without_note(self):
        cap = self._capture(note=None)
        self.assertIsNone(cap["header"])                # 舊行為完全不變
        self.assertEqual(cap["timeout"], 120.0)         # 預設 timeout_s

    def test_engine_passes_remaining_minus_margin(self):
        """engine 端：送前呼叫 note_deadline(剩餘−20)。30s 預算 → ~10s（睡後）
        或 ~29.x（立即）。此處以立即回覆驗證 ≈ request_timeout−20。"""
        a = ReplyAdapter()
        eng, _ = new_engine(lambda n: a, request_timeout_s=30)
        try:
            job = job_of("壓縮任務原文" * 100)
            eng._run_adapter(a, job, 30.0, time.monotonic() + 30.0)
            self.assertEqual(len(a.deadline_notes), 1)
            self.assertGreater(a.deadline_notes[0], 9.0)
            self.assertLess(a.deadline_notes[0], 10.1)  # 30 − 20.0 = 10.0±執行延遲
        finally:
            eng.stop()


# ───────────────────────── D-010③ 排隊上限 ─────────────────────────
class TestD010QueueLimit(unittest.TestCase):
    """一過一敗：過＝排隊逾上限且未送出→快速 503（queue_full）；
    敗（反例）＝已開始處理（請求已送出）→ 逾上限也不中斷，照樣 200。"""

    def test_pass_queue_limit_503_fast(self):
        seq = [ReplyAdapter({"sleep_s": 3.0}), ReplyAdapter()]
        eng, log = new_engine(lambda n: seq.pop(0),
                              request_timeout_s=30, queue_wait_limit_s=1)
        try:
            t0 = time.monotonic()
            th = threading.Thread(target=lambda: eng.submit({}, job_of("x").masked))
            th.start()
            time.sleep(0.1)                       # job1 佔住 worker（睡 3s）
            with self.assertRaises(BridgeError) as ctx:
                eng.submit({}, [{"role": "user", "content": "排隊者"}])
            self.assertEqual(ctx.exception.status, 503)
            self.assertEqual(ctx.exception.kind, "queue_full")
            el = time.monotonic() - t0
            self.assertLess(el, 2.5)              # ≈1.5s 即退，不乾等 300s
            th.join(10)
        finally:
            eng.stop()

    def test_fail_started_job_not_aborted(self):
        """反例：job2 在排隊上限前已被 worker 取走、請求已送出（sleep 在 send 內
        阻塞模擬 urlopen）→ 即使總等待超過 queue_wait_limit_s 也不中斷，
        回來即採用 200（改法甲在等待端的對應）。"""
        seq = [ReplyAdapter({"sleep_s": 0.3}), ReplyAdapter({"sleep_s": 2.0})]
        eng, _ = new_engine(lambda n: seq.pop(0),
                            request_timeout_s=30, queue_wait_limit_s=1)
        try:
            th = threading.Thread(target=lambda: eng.submit(
                {}, [{"role": "user", "content": "長任務"}]))
            th.start()
            time.sleep(0.1)
            # job2 在 ~0.35s（< limit 1s）被取走並送出（send 內睡 2s）。
            # submit 第一節 1.5s 醒時 started=True → 續等；總耗時 ~2.4s > 上限。
            result = eng.submit({}, [{"role": "user", "content": "排隊但已送出"}])
            self.assertIn("goal", result["content"])      # 不中斷、回來即採用
            th.join(10)
        finally:
            eng.stop()


# ───────────────────────── D-011① 白名單 ─────────────────────────
class TestD011Whitelist(unittest.TestCase):
    """一過一敗：過＝compress 任務照送 local_r；敗＝event_plan 任務被 skip
    （不送 local_r、走下一轉接器、log 記 skipped）。"""

    LOCAL = {"local_r": {"enabled": True, "base_url": "http://127.0.0.1:9/v1",
                         "model": "local-r-test"}}

    def _factory(self):
        return lambda name: (LocalRAdapter(self.LOCAL["local_r"])
                             if name == "local_r"
                             else MockAdapter({"script": ["mock won"]}))

    def test_pass_compress_still_goes_to_local_r(self):
        eng, log = new_engine(self._factory(), adapter_order=["local_r", "mock"],
                              adapter_cfg=dict(self.LOCAL))
        try:
            cap = []

            def fake(req, timeout=None):
                cap.append(1)
                return FakeResp(openai_payload(MARK[0] + '{"goal":"r","decisions":[],"open_issues":[]}' + MARK[1]))
            with mock.patch("urllib.request.urlopen", fake):
                result = eng.submit({}, [{"role": "user", "content": "純壓縮 payload"}])
            self.assertEqual(len(cap), 1)                 # local_r 有送出
            self.assertEqual(eng.adapter_name, "local_r")
            self.assertEqual(task_type_of([{"role": "user", "content": "x"}], {}),
                             "compress")
        finally:
            eng.stop()

    def test_fail_event_plan_skipped(self):
        eng, log = new_engine(self._factory(), adapter_order=["local_r", "mock"],
                              adapter_cfg=dict(self.LOCAL))
        try:
            def boom(req, timeout=None):
                raise AssertionError("event_plan 不應送到 local_r")
            with mock.patch("urllib.request.urlopen", boom):
                result = eng.submit({}, [{"role": "user",
                                          "content": PLAN_TEXT + "判定邊界"}])
            self.assertIn("mock won", json.dumps(result))  # 由下一个轉接器接手
            self.assertEqual(eng.adapter_name, "mock")
            lines = [json.loads(l) for l in open(log, encoding="utf-8")]
            skipped = [l for l in lines if "local_r skipped: task_type=event_plan" in (l.get("error") or "")]
            self.assertTrue(skipped)                      # log 有記 skip
        finally:
            eng.stop()


# ───────────────────────── D-011② 422 skip ─────────────────────────
class TestD011UnsupportedSchema422(unittest.TestCase):
    """一過一敗：過＝收到 422 轉 AdapterError（視同 skip、不 repair，engine
    續下一轉接器）；敗（對照）＝500 一樣跳過但不是 unsupported_schema 語義。"""

    def _http_error(self, code):
        return urllib.error.HTTPError(
            "http://127.0.0.1:9/v1/chat/completions", code, "err", None,
            io.BytesIO(b'{"ok":false,"error":"unsupported_schema"}'))

    def _local(self):
        return LocalRAdapter({"enabled": True, "base_url": "http://127.0.0.1:9/v1",
                              "model": "local-r-test"})

    def test_pass_422_is_skip_not_repair(self):
        err = self._http_error(422)

        def fake(req, timeout=None):
            raise err
        with mock.patch("urllib.request.urlopen", fake):
            a = self._local()
            a.open_new_chat()
            a.select_model(["快速"])
            with self.assertRaises(AdapterError) as ctx:
                a.send("payload")
            self.assertIn("422", str(ctx.exception))
            self.assertIn("unsupported_schema", str(ctx.exception))
        # engine 層：422→AdapterError→跳下一轉接器，repairs=0（不 repair）
        seq = []

        def factory(name):
            if name == "local_r":
                return self._local()
            return MockAdapter({"script": ["mock won"]})
        eng, _ = new_engine(factory, adapter_order=["local_r", "mock"],
                            adapter_cfg=self.LOCAL)
        try:
            def fake2(req, timeout=None):
                raise self._http_error(422)
            with mock.patch("urllib.request.urlopen", fake2):
                result = eng.submit({}, [{"role": "user", "content": "compress me"}])
            self.assertIn("mock won", json.dumps(result))
            self.assertEqual(result.get("repairs"), 0)
        finally:
            eng.stop()

    LOCAL = {"local_r": {"enabled": True, "base_url": "http://127.0.0.1:9/v1",
                         "model": "local-r-test"}}

    def test_fail_500_control_not_labelled_unsupported(self):
        with mock.patch("urllib.request.urlopen",
                        lambda req, timeout=None: (_ for _ in ()).throw(self._http_error(500))):
            a = self._local()
            a.open_new_chat()
            a.select_model(["快速"])
            with self.assertRaises(AdapterError) as ctx:
                a.send("payload")
            self.assertNotIn("unsupported_schema", str(ctx.exception))


# ───────────────────────── task_type_of 分類邊界 ─────────────────────────
class TestTaskTypeOf(unittest.TestCase):
    def test_schema_required_priority(self):
        # request 層級＝gateway call_llm 的 body（response_format 在頂層）
        rf = {"response_format": {"type": "json_schema", "json_schema": {"schema": {
            "required": ["action", "start_exchange_id", "end_exchange_id",
                         "confidence", "reason"]}}}}
        self.assertEqual(task_type_of([{"role": "user", "content": "x"}], rf),
                         "event_plan")
        rf2 = {"response_format": {"type": "json_schema", "json_schema": {"schema": {
            "required": ["event_title", "event_capsule"]}}}}
        self.assertEqual(task_type_of([{"role": "user", "content": "x"}], rf2),
                         "event_summary")

    def test_rules_block_and_anchor_and_default(self):
        # 規則區塊（經 bridge 時 local_r 剝掉 rf，靠 assembler 規則文字）
        rules = ("任務開頭。\n[輸出格式規則]\nJSON 必須符合此 schema：\n"
                 + json.dumps({"required": ["event_capsule"]}) + "\nEXCHANGES: X1")
        self.assertEqual(task_type_of([{"role": "user", "content": rules}], {}),
                         "event_summary")
        # 提示詞錨點
        self.assertEqual(task_type_of([{"role": "user", "content": SUMMARY_TEXT + "x"}], {}),
                         "event_summary")
        # 預設＝壓縮
        self.assertEqual(task_type_of([{"role": "user", "content": "一般對話原文"}], {}),
                         "compress")


if __name__ == "__main__":
    unittest.main()
