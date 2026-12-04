"""local_r — adapter for a locally served R model (OpenAI-compatible endpoint).

SPEC_CONFIRMED A: the interface exists now but is wired off by default.
Defaults: enabled=False, base_url="", model="". While disabled (or with an
empty base_url) the adapter raises before any network I/O, so the fallback
chain behaves exactly as if local_r were absent. Nothing here ever starts a
model server; it only talks to one the operator already runs.

RMLX（Universe-Agent 修正）：
- attach_file() 不再是 no-op：照 agy.py 的模式，把附檔 utf-8 文字存進
  _attachments，第一次 send() 時併進 content（修掉壓縮附檔被丟掉的 bug）。
- 新增 max_input_tokens_est 大小門檻（預設 0＝不限）。估算＝(text＋全部
  附檔) 的 UTF-8 bytes ÷ 3；超過門檻在任何網路 I/O 前 raise AdapterError，
  讓引擎退回下一個 adapter／fallback。
- bridge.json adapter_cfg.local_r 建議值（R 未切換前正式 bridge 維持現狀、
  local_r.enabled=false，不套用）：
      "max_input_tokens_est": 40000,   # 實測 40k≈224s，留餘裕
      "timeout_s": 280                 # 必須小於 gateway auxiliary timeout 300
"""
import json
import urllib.error
import urllib.request

from .base import BaseAdapter, AdapterError


class LocalRAdapter(BaseAdapter):
    name = "local_r"

    def __init__(self, cfg=None):
        super().__init__(cfg)
        c = cfg or {}
        self.enabled = bool(c.get("enabled", False))
        self.base_url = (c.get("base_url") or "").rstrip("/")
        self.model = c.get("model") or ""
        self.timeout_s = float(c.get("timeout_s", 120))
        # RMLX 大小門檻：0＝不限；超過在任何網路 I/O 前 raise，引擎照原流程退回下一級
        self.max_input_tokens_est = int(c.get("max_input_tokens_est", 0) or 0)
        self.disabled_reason = None
        if not self.enabled:
            self.disabled_reason = "local_r disabled (enabled=false)"
        elif not self.base_url:
            self.disabled_reason = "local_r disabled (empty base_url)"
        self.logged_in = self.disabled_reason is None
        self._messages = []
        self._reply = None
        # RMLX：照 agy 模式暫存附檔內容（agy 曾因未初始化而在首個真實 job 炸
        # AttributeError，這裡一開始就建好）
        self._attachments = []
        # D-010②：engine 在每次 send 前經 note_deadline() 告知「該請求剩餘
        # 秒數」（bridge 收到起算−20s 邊際）。None＝未被告知（舊呼叫端），
        # 行為完全不變：不帶標頭、urlopen 用 timeout_s。
        self._deadline_s = None

    # --- D-010② 時間預算標頭 -------------------------------------------
    def note_deadline(self, seconds):
        """engine 送前呼叫：剩餘預算秒數。send 帶 X-UA-Deadline-S 標頭給
        8793（其自我時限收為 min(240, 標頭值)），urlopen timeout 也同步收短，
        確保 bridge 排隊＋8793 處理合計 < bridge request_timeout_s。"""
        try:
            self._deadline_s = max(1.0, float(seconds))
        except (TypeError, ValueError):
            self._deadline_s = None

    # --- lifecycle -----------------------------------------------------
    def open_new_chat(self):
        if self.disabled_reason:
            raise AdapterError(self.disabled_reason)
        self._messages = []
        self._reply = None
        self._attachments = []

    def select_model(self, prefs):
        if self.disabled_reason:
            raise AdapterError(self.disabled_reason)
        self.model_label = self.model or (prefs[0] if prefs else "local_r")
        return self.model_label

    def attach_file(self, path):
        # RMLX：端點純文字，assembler 產生的附檔本來就是 utf-8 文字。
        # 讀進來暫存，第一次 send() 併進 content（照 agy.attach_file）。
        try:
            with open(path, encoding="utf-8") as f:
                self._attachments.append(f.read())
        except OSError:
            self._attachments.append("")

    def _est_tokens(self, text):
        # 粗估：UTF-8 bytes ÷ 3（對中文≈1 token/字，對英文偏保守）
        return len(text.encode("utf-8")) // 3

    def send(self, text):
        if self.disabled_reason:
            raise AdapterError(self.disabled_reason)
        content = text
        if not self._messages:
            # 第一回合（assembler 把 payload 放進附檔）：照 agy 模式把附檔
            # 併進 content；repair 回合（_messages 已含原文）照舊只送 text。
            content = text + "\n\n" + "\n\n".join(self._attachments)
        # RMLX 大小門檻：在任何網路 I/O 前檢查（估算含第一回合的附檔），
        # 超過就 raise，引擎照原流程退回下一個 adapter／fallback。
        if self.max_input_tokens_est > 0:
            est = self._est_tokens(content)
            if est > self.max_input_tokens_est:
                raise AdapterError(f"local_r input too large (est {est} tokens)")
        self._messages.append({"role": "user", "content": content})
        url = self.base_url
        if not url.endswith("/chat/completions"):
            url = url + "/chat/completions"
        body = json.dumps({
            "model": self.model_label or self.model,
            "messages": self._messages,
        }).encode("utf-8")
        req = urllib.request.Request(
            url, data=body,
            headers={"Content-Type": "application/json"},
            method="POST")
        # D-010②：被告知剩餘預算時帶標頭，8793 自我時限＝min(240, 標頭值)；
        # urlopen timeout 同步收短（取 min(timeout_s, 剩餘)），不會比 8793 晚放棄。
        io_timeout = self.timeout_s
        if self._deadline_s is not None:
            req.add_header("X-UA-Deadline-S", str(int(self._deadline_s)))
            io_timeout = min(self.timeout_s, self._deadline_s + 5.0)
        try:
            with urllib.request.urlopen(req, timeout=io_timeout) as resp:
                if resp.status != 200:
                    raise AdapterError(f"local_r http {resp.status}")
                payload = json.loads(resp.read().decode("utf-8"))
        except AdapterError:
            raise
        except urllib.error.HTTPError as e:
            # D-011②：8793 對非壓縮 schema 秒回 422 unsupported_schema。
            # 這裡轉 AdapterError 讓 engine 直接跳下一個轉接器（視同 skip，
            # 不進 repair 迴圈——repair 只发生在 send 成功回 200 之後）。
            if e.code == 422:
                raise AdapterError("local_r 422 unsupported_schema (skip)")
            raise AdapterError(f"local_r endpoint failure: {e}")
        except (urllib.error.URLError, OSError, ValueError) as e:
            raise AdapterError(f"local_r endpoint failure: {e}")
        try:
            self._reply = payload["choices"][0]["message"]["content"]
        except (KeyError, IndexError, TypeError):
            raise AdapterError("local_r malformed response (no choices[0].message.content)")
        if self._reply is None:
            raise AdapterError("local_r empty reply")

    def wait_done(self, timeout):
        return  # send() is synchronous

    def read_last_reply(self):
        if self._reply is None:
            raise AdapterError("local_r no reply to read")
        return self._reply
