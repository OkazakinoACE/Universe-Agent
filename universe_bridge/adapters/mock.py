"""Mock adapter for W1. Replies are driven by cfg["script"]:

- a list of reply strings (consumed one per send()); the special token
  "REPLY:<text>" is equivalent to a plain string;
  "DELAY:<sec>" sleeps inside wait_done (simulating a slow generation);
  "SIGNIN" makes detect_signin() true from then on;
  "CHALLENGE" makes detect_challenge() true from then on;
  "FAIL" raises AdapterError on the next send().
- or a callable(sent_history) -> reply string, called per send().

The mock records everything it received (sends, attachments) so tests
can assert on the assembled payload.

Schema mode (cfg["schema_mode"] = True): instead of the scripted reply,
the mock inspects the JSON schema embedded in the assembled input text
and answers with a schema-valid object for the LLM A.R. B prompts
(event_plan / event_summary). Used by U1-b to prove the real compression
round-trip through the bridge without a live web adapter.
"""
import json
import re
import time

from .base import BaseAdapter, AdapterError


class MockAdapter(BaseAdapter):
    name = "mock"

    def __init__(self, cfg=None):
        super().__init__(cfg)
        self.script = list(self.cfg.get("script", ["ok"]))
        self.fn = self.cfg.get("fn")
        self.schema_mode = bool(self.cfg.get("schema_mode", False))
        self.sends = []            # list of texts sent via send()
        self.repairs = []          # subset of sends that are repair instructions
        self.attachments = []      # paths passed to attach_file()
        self.new_chats = 0
        self._pending_delay = 0.0
        self._signin = False
        self._challenge = False
        self._last_reply = ""
        self._model_label = self.cfg.get("model_label", "mock-flash")

    # --- lifecycle -----------------------------------------------------
    def open_new_chat(self):
        self.new_chats += 1
        self.sends = []
        self.attachments = []

    def select_model(self, prefs):
        prefs = prefs or ["mock-flash"]
        self.model_label = prefs[0] if prefs else self._model_label
        return self.model_label

    def attach_file(self, path):
        self.attachments.append(path)

    def send(self, text):
        self.sends.append(text)
        if self.fn is not None:
            self._last_reply = self.fn(list(self.sends))
            return
        if self.schema_mode:
            self._last_reply = self._schema_reply()
            return
        # consume script tokens until we get a reply for this send
        while self.script:
            tok = self.script.pop(0)
            if isinstance(tok, str) and tok.startswith("DELAY:"):
                self._pending_delay = float(tok.split(":", 1)[1])
                continue
            if tok == "SIGNIN":
                self._signin = True
                continue
            if tok == "CHALLENGE":
                self._challenge = True
                continue
            if tok == "FAIL":
                raise AdapterError("mock scripted failure")
            self._last_reply = tok[7:] if isinstance(tok, str) and tok.startswith("REPLY:") else str(tok)
            return
        self._last_reply = "no more scripted replies"

    # --- schema_mode: answer LLM A.R. B prompts with schema-valid JSON ---
    def _schema_reply(self):
        """Pick the requested schema from the rules text (input box) and
        build a valid answer from the attached payload files."""
        text = self.sends[-1] if self.sends else ""
        blob = text
        for p in self.attachments:
            try:
                with open(p, encoding="utf-8") as f:
                    blob += "\n" + f.read()
            except OSError:
                pass
        if "start_exchange_id" in text:                      # event_plan
            ids = re.findall(r'"exchange_id":\s*"(X\d+)"', blob)
            end = ids[-1] if ids else "X1"
            return json.dumps({
                "action": "compress",
                "start_exchange_id": "X1",
                "end_exchange_id": end,
                "confidence": 0.9,
                "reason": "mock schema_mode: one coherent task window",
            }, ensure_ascii=False)
        if "event_capsule" in text:                          # event_summary
            m = re.search(r'"source_exchange_ids":\s*(\[[^\]]*\])', blob)
            try:
                ids = json.loads(m.group(1)) if m else ["X1"]
            except ValueError:
                ids = ["X1"]
            if not ids:
                ids = ["X1"]
            return json.dumps({
                "event_title": "mock event",
                "event_capsule": "mock capsule for U1-b round-trip proof",
                "detailed_summary": "mock detailed summary proving the "
                                    "bridge B round trip commits a capsule",
                "source_exchange_ids": ids,
                "decisions": [{"text": "mock decision", "source_exchange_ids": ids[:1]}],
                "exact_values": [],
                "resolved_item_ids": [],
                "superseded_item_ids": [],
                "active_state": {"constraints": [], "open_loops": [], "current_state": []},
            }, ensure_ascii=False)
        return json.dumps({"ok": True})

    def wait_done(self, timeout):
        if self._pending_delay:
            d = self._pending_delay
            self._pending_delay = 0.0
            if d > timeout:
                time.sleep(min(d, timeout))
                from .base import TimeoutDetected
                raise TimeoutDetected(f"mock generation took {d}s > {timeout}s")
            time.sleep(d)
        return True

    def read_last_reply(self):
        return self._last_reply or ""

    def detect_signin(self):
        return self._signin

    def detect_challenge(self):
        return self._challenge

    def note_repair(self, text):
        self.repairs.append(text)
