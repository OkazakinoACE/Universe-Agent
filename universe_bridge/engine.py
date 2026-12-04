"""Core engine: single-worker queue, min interval, daily cap, timeout,
pause/resume, adapter chain, JSON repair flow, fallback, jsonl logging.

All timing knobs come from config. Tests inject adapters via adapter_factory
and shrink intervals.
"""
import json
import os
import queue
import shutil
import threading
import time
import urllib.request
from datetime import date

from . import assembler, extract as extract_mod, schema as schema_mod
from .adapters import make_adapter
from .adapters.base import AdapterError, ChallengeDetected, TimeoutDetected

def default_log_path():
    """Log under $HERMES_HOME/bridge/ (no personal paths hardcoded)."""
    try:
        from hermes_constants import get_hermes_home
        return str(get_hermes_home() / "bridge" / "bridge.jsonl")
    except Exception:
        import os
        return os.path.join(os.path.expanduser("~"), ".hermes", "bridge", "bridge.jsonl")


class BridgeError(Exception):
    def __init__(self, message, status=503, kind="unavailable"):
        super().__init__(message)
        self.status = status
        self.kind = kind


def estimate_tokens(text):
    """Rough token estimate: CJK ~1 token/char, other ~4 chars/token."""
    if not text:
        return 0
    cjk = sum(1 for ch in text if "\u4e00" <= ch <= "\u9fff" or "\u3000" <= ch <= "\u303f")
    return cjk + max(0, (len(text) - cjk)) // 4 + 1


# ── D-011: 任務形態分類（規則與 ua_r_service.detect_task_and_ids 一致）──────
# 優先序：1) response_format.json_schema.schema.required（直打 8790 帶 rf）
#         2) assembler 規則區塊「JSON 必須符合此 schema：{...}」的 required
#         3) llm_ar 階段提示詞錨點（最早出現者）
#         4) 都不是 → compress（goal/decisions 壓縮任務）
RULES_MARK = "JSON 必須符合此 schema"
PLAN_PHRASE = "Stage 1 is boundary planning"
SUMMARY_PHRASE = "Stage 2 writes one event"


def _map_required(reqd):
    if "start_exchange_id" in reqd:
        return "event_plan"
    if "event_capsule" in reqd or "event_title" in reqd:
        return "event_summary"
    return None


def _schema_after_marker(text):
    """規則區塊內的 schema dict（brace 匹配，含字串掃描）；取不到回 None。"""
    i = text.find(RULES_MARK)
    if i < 0:
        return None
    ob = text.find("{", i)
    if ob < 0:
        return None
    depth, instr, esc = 0, False, False
    for j in range(ob, min(len(text), ob + 12000)):
        ch = text[j]
        if instr:
            if esc:
                esc = False
            elif ch == "\\":
                esc = True
            elif ch == '"':
                instr = False
            continue
        if ch == '"':
            instr = True
        elif ch == "{":
            depth += 1
        elif ch == "}":
            depth -= 1
            if depth == 0:
                try:
                    v = json.loads(text[ob:j + 1])
                    return v if isinstance(v, dict) else None
                except Exception:
                    return None
    return None


def task_type_of(masked_messages, request):
    """回 'compress' / 'event_plan' / 'event_summary'（白名單判定用）。"""
    rf = (request or {}).get("response_format") or {}
    if isinstance(rf, dict) and rf.get("type") == "json_schema":
        s = (rf.get("json_schema") or {}).get("schema")
        if isinstance(s, dict):
            t = _map_required(set(s.get("required") or []))
            if t:
                return t
    parts = []
    for m in masked_messages or []:
        c = m.get("content", "")
        if isinstance(c, list):
            c = " ".join(str(p.get("text", "")) for p in c if isinstance(p, dict))
        if c and str(c).strip():
            parts.append(str(c))
    text = "\n".join(parts)
    rs = _schema_after_marker(text)
    if rs is not None:
        t = _map_required(set(rs.get("required") or []))
        if t:
            return t
    pi, si = text.find(PLAN_PHRASE), text.find(SUMMARY_PHRASE)
    if pi >= 0 and (si < 0 or pi < si):
        return "event_plan"
    if si >= 0:
        return "event_summary"
    return "compress"


# D-010：送 local_r 標頭的安全邊際（X-UA-Deadline-S＝bridge 收到起算−20s）
DEADLINE_HEADER_MARGIN_S = 20.0


class _Job:
    def __init__(self, request, masked_messages):
        self.request = request
        self.masked = masked_messages
        self.enqueued_at = time.monotonic()
        self.started = False      # worker 已取走（開始處理＝請求可能已送出）
        self.done = threading.Event()
        self.result = None      # openai-style dict
        self.error = None       # BridgeError
        self.queue_pos = 0
        self.task_type = None   # D-011：compress / event_plan / event_summary（_process 內填）
        self.abandoned = False  # D-010③：submit 端已逾排隊上限先行 503 → worker 跳過不送


class Engine:
    def __init__(self, cfg, adapter_factory=None, log_path=None):
        self.cfg = cfg
        self.log_path = log_path or default_log_path()
        self._make_adapter = adapter_factory or (lambda name: make_adapter(name, cfg.get("adapter_cfg", {}).get(name)))
        self.q = queue.Queue()
        self.paused = False
        self.pause_reason = None
        self._last_start = 0.0          # monotonic of last processed job start
        self._today = date.today().isoformat()
        self.today_count = 0
        self.last_ok = None
        self.model_label = None
        self.adapter_name = None
        self.logged_in = True
        self._worker = None
        self._stop = threading.Event()

    # --- lifecycle -----------------------------------------------------
    def start(self):
        if self._worker is None:
            self._worker = threading.Thread(target=self._loop, daemon=True, name="bridge-worker")
            self._worker.start()
        return self

    def stop(self):
        self._stop.set()
        if self._worker is not None:
            self._worker.join(timeout=5)
            self._worker = None

    # --- public API ----------------------------------------------------
    def submit(self, request, masked_messages):
        """Enqueue and block until processed (or deadline + slack). Raises BridgeError.

        D-010③：排隊等待上限（queue_wait_limit_s，預設 120s）——等待逾上限時
        若尚未被 worker 取走（＝請求未送出）立即 503，讓 gateway 盡快退 A；
        已取走處理中（請求可能已送 local_r）則不中斷，續等到總上限
        （＝改法甲「已送出不中斷、回來即採用」在等待端的對應）。
        """
        if self.paused:
            raise BridgeError(f"bridge paused ({self.pause_reason or 'manual'})", 503, "paused")
        job = _Job(request, masked_messages)
        self.q.put(job)
        timeout = self.cfg["request_timeout_s"] + 10
        queue_limit = float(self.cfg.get("queue_wait_limit_s", 120) or 0)
        if queue_limit > 0:
            first = min(queue_limit + 0.5, timeout)
            if not job.done.wait(timeout=first):
                if not job.started:
                    # 仍在排隊（尚未輪到、請求未送出）→ 立即 503 退 A。
                    # 標記 abandoned：worker 之後取到這個 job 時直接跳過，
                    # 不再白送一次（請求從未送出，gateway 已拿到 503）。
                    job.abandoned = True
                    raise BridgeError(
                        f"queue wait exceeded limit ({queue_limit:.0f}s)", 503, "queue_full")
                # 已開始處理＝請求可能已送出 → 不中斷，續等剩餘預算
                if not job.done.wait(timeout=max(0.5, timeout - first)):
                    raise BridgeError("queue wait exceeded request timeout", 504, "timeout")
        else:
            if not job.done.wait(timeout):
                raise BridgeError("queue wait exceeded request timeout", 504, "timeout")
        if job.error:
            raise job.error
        return job.result

    def health(self):
        return {
            "logged_in": self.logged_in,
            "adapter": self.adapter_name,
            "model_label": self.model_label,
            "last_ok": self.last_ok,
            "queue_len": self.q.qsize(),
            "today_count": self.today_count,
            "paused": self.paused,
            "pause_reason": self.pause_reason,
        }

    def pause(self, reason="manual"):
        self.paused = True
        self.pause_reason = reason

    def resume(self):
        self.paused = False
        self.pause_reason = None

    # --- worker --------------------------------------------------------
    def _loop(self):
        while not self._stop.is_set():
            try:
                job = self.q.get(timeout=0.2)
            except queue.Empty:
                continue
            try:
                if job.abandoned:
                    # D-010③：submit 已先行 503（請求從未送出）→ 跳過不處理，
                    # 不佔 daily_cap、不送 adapter。
                    job.done.set()
                    continue
                job.started = True  # D-010③：已取走＝請求可能已送出，submit 端不該再中斷
                job.result = self._process(job)
            except BridgeError as e:
                job.error = e
            except Exception as e:  # defensive: never kill the worker
                job.error = BridgeError(f"internal error: {e!r}", 500, "internal")
            finally:
                job.done.set()

    def _roll_day(self):
        today = date.today().isoformat()
        if today != self._today:
            self._today = today
            self.today_count = 0

    def _process(self, job):
        self._roll_day()
        # deadline: enqueued_at + request_timeout_s (monotonic clock)
        deadline = job.enqueued_at + self.cfg["request_timeout_s"]

        # ── D-010③ 排隊等待上限（預設 120s）：worker 單槽，排隊超過上限立即
        #    503 讓 gateway 盡快退 A，不乾等 request_timeout_s(300s)。
        #    注意「已送出不中斷」：只在尚未送出前生效；已在 _run_adapter 中
        #    的請求由 local_r 標頭時限（D-010②）約束，回來即採用（改法甲）。
        queue_limit = float(self.cfg.get("queue_wait_limit_s", 120) or 0)
        if queue_limit > 0:
            queued = time.monotonic() - job.enqueued_at
            if queued > queue_limit:
                self._log(job, None, 0,
                          f"queue wait exceeded limit ({queue_limit:.0f}s)", False)
                raise BridgeError(
                    f"queue wait exceeded limit ({queue_limit:.0f}s)", 503, "queue_full")

        # min interval gate (bounded by deadline)
        wait = self._last_start + self.cfg["min_interval_s"] - time.monotonic()
        if wait > 0:
            if time.monotonic() + wait > deadline:
                self._log(job, None, 0, "timeout before slot", False)
                raise BridgeError("request would exceed timeout waiting for slot", 503, "timeout")
            time.sleep(wait)

        if self.today_count >= self.cfg["daily_cap"]:
            self._log(job, None, 0, "daily cap reached", False)
            raise BridgeError(f"daily cap reached ({self.cfg['daily_cap']})", 503, "daily_cap")

        self._last_start = time.monotonic()
        self.today_count += 1

        order = self.cfg["adapter_order"]
        # D-011①：任務白名單。local_r 只收白名單內的任務（預設僅壓縮＝
        # compress）。其他任務（event_plan 邊界判定／event_summary）不送
        # local_r，直接走下一個 adapter／fallback；記 log。
        job.task_type = task_type_of(job.masked, job.request)
        last_err = None
        for name in order:
            allowed = (self.cfg.get("adapter_cfg", {}).get(name) or {}).get("task_types")
            if allowed is None and name == "local_r":
                allowed = ["compress"]
            if allowed and job.task_type not in allowed:
                self._log(job, None, 0, f"{name} skipped: task_type={job.task_type}", False)
                continue
            remaining = deadline - time.monotonic()
            if remaining <= 0.05:
                last_err = last_err or "timeout"
                break
            adapter = None
            try:
                adapter = self._make_adapter(name)
                result = self._run_adapter(adapter, job, remaining, deadline)
                self.adapter_name = name
                self.model_label = result["model"]
                self.logged_in = True
                self.last_ok = time.time()
                self._log(job, result, result.get("_repairs", 0), None, True)
                return result
            except ChallengeDetected as e:
                self.pause(f"challenge/signin wall on {name}")
                self.logged_in = False
                self._log(job, None, 0, f"challenge on {name}: {e}", False)
                raise BridgeError(f"challenge/sign-in wall detected ({name}); bridge paused", 503, "challenge")
            except (AdapterError, TimeoutDetected, BridgeError) as e:
                last_err = f"{name}: {e}"
                self._log(job, None, 0, last_err, False)
                continue
            finally:
                if adapter is not None:
                    try:
                        adapter.close()
                    except Exception:
                        pass

        # all adapters failed -> fallback or 503
        fb = self.cfg.get("fallback_base_url")
        if fb:
            result = self._fallback(job, fb, reason=last_err or "adapters failed")
            if result is not None:
                self._log(job, result, 0, f"fallback used ({last_err})", True)
                return result
        raise BridgeError(f"all adapters failed ({last_err})", 503, "adapter_failure")

    # --- one adapter attempt (incl. repair flow) ------------------------
    def _run_adapter(self, adapter, job, remaining, deadline):
        req = job.request
        rf = req.get("response_format")
        markers = tuple(self.cfg["json_marker"])
        input_text, paths = assembler.assemble(
            job.masked, rf, self.cfg["input_max_chars"], markers)

        adapter.open_new_chat()
        model_label = adapter.select_model(self.cfg["model_prefs"])

        for p in paths:
            adapter.attach_file(p)

        repairs = 0
        errors = []
        pending = input_text
        while True:
            if pending is not None:
                # D-010① 改法甲：no-time-left 檢查點移到 send **前**。原位置在
                # send 之後（旧 engine.py:223），local_r 同步 send 已成功送出、
                # 8793 的 200 回來後才被無條件丟棄（15:27:34 實測）。
                rem = deadline - time.monotonic()
                if rem <= 0.05:
                    raise TimeoutDetected("no time left before send")
                # D-010②：支援標頭的轉接器（local_r）送前拿剩餘預算−20s 邊際，
                # 8793 據此把自我時限收為 min(240, 剩餘)。
                if hasattr(adapter, "note_deadline"):
                    adapter.note_deadline(max(1.0, rem - DEADLINE_HEADER_MARGIN_S))
                adapter.send(pending)
                pending = None
            # D-010①：已送出的請求不中斷——到這裡一律等回覆並採用（wait_done
            # 至少給 1s 收尾；local_r 的 wait_done 是 no-op，send 已拿到回覆）。
            adapter.wait_done(min(max(deadline - time.monotonic(), 1.0),
                                   self.cfg["request_timeout_s"]))
            if adapter.detect_signin() or adapter.detect_challenge():
                raise ChallengeDetected(f"{adapter.name} sign-in/challenge wall")
            reply = adapter.read_last_reply()

            if not rf or rf.get("type") not in ("json_schema", "json_object"):
                content = reply
                obj = None
                errors = []
                break
            else:
                obj, err = extract_mod.extract_json(reply, markers)
                errors = [] if err else []
                if err:
                    errors = [err]
                elif rf["type"] == "json_schema":
                    js = (rf.get("json_schema") or {}).get("schema")
                    if js:
                        errors = schema_mod.validate(obj, js)
                if not errors:
                    content = json.dumps(obj, ensure_ascii=False)
                    break
                if repairs >= self.cfg["max_repairs"]:
                    raise AdapterError(
                        "format still invalid after "
                        f"{repairs} repair(s): " + "; ".join(errors[:5]))
                repairs += 1
                fix = self._repair_text(errors, markers)
                if hasattr(adapter, "note_repair"):
                    adapter.note_repair(fix)
                pending = fix

        try:
            shutil.rmtree(os.path.dirname(paths[0]), ignore_errors=True)
        except Exception:
            pass

        prompt_chars = sum(len(m.get("content", "") or "") for m in job.masked)
        usage = {
            "prompt_tokens": estimate_tokens("\n".join(m.get("content", "") or "" for m in job.masked)),
            "completion_tokens": estimate_tokens(content),
            "total_tokens": 0,
        }
        usage["total_tokens"] = usage["prompt_tokens"] + usage["completion_tokens"]
        return {
            "content": content,
            "model": model_label,
            "usage": usage,
            "repairs": repairs,
            "extract_ok": obj is not None if rf else None,
            "_repairs": repairs,
            "_prompt_chars": prompt_chars,
        }

    def _repair_text(self, errors, markers):
        return (
            "格式不合格，請重新輸出。錯誤原因：\n- "
            + "\n- ".join(str(e) for e in errors[:8])
            + f"\n請只輸出夾在 {markers[0]} 與 {markers[1]} 之間、符合 schema 的 JSON，不要其他文字。"
        )

    # --- fallback (MBP Qwen etc.) ---------------------------------------
    def _fallback(self, job, base_url, reason):
        url = base_url.rstrip("/") + "/chat/completions"
        body = dict(job.request)
        body.pop("stream", None)
        data = json.dumps(body).encode("utf-8")
        try:
            req = urllib.request.Request(url, data=data, headers={"Content-Type": "application/json"})
            fb_key = self.cfg.get("fallback_api_key")
            if fb_key:
                req.add_header("Authorization", f"Bearer {fb_key}")
            with urllib.request.urlopen(req, timeout=self.cfg["request_timeout_s"]) as resp:
                payload = json.loads(resp.read().decode("utf-8"))
        except Exception as e:
            self._log(job, None, 0, f"fallback failed: {e}", False)
            return None
        try:
            choice = payload["choices"][0]
            content = choice["message"]["content"]
        except Exception:
            return None
        usage = payload.get("usage") or {
            "prompt_tokens": estimate_tokens("\n".join(m.get("content", "") or "" for m in job.masked)),
            "completion_tokens": estimate_tokens(content),
            "total_tokens": 0,
        }
        usage.setdefault("total_tokens", usage.get("prompt_tokens", 0) + usage.get("completion_tokens", 0))
        return {
            "content": content,
            "model": payload.get("model", "fallback"),
            "usage": usage,
            "repairs": 0,
            "_repairs": 0,
            "_fallback_reason": reason,
        }

    # --- logging ---------------------------------------------------------
    def _log(self, job, result, repairs, error, ok):
        try:
            os.makedirs(os.path.dirname(self.log_path), exist_ok=True)
            rec = {
                "ts": time.time(),
                "duration_s": round(time.monotonic() - job.enqueued_at, 2),
                "input_chars": sum(len(m.get("content", "") or "") for m in job.masked),
                "output_chars": len((result or {}).get("content", "") or ""),
                "model": (result or {}).get("model"),
                "repairs": repairs,
                "ok": ok,
                "error": error,
                "task": getattr(job, "task_type", None),  # D-011 觀察欄（compress/event_plan/…）
            }
            with open(self.log_path, "a", encoding="utf-8") as f:
                f.write(json.dumps(rec, ensure_ascii=False) + "\n")
        except Exception:
            pass
