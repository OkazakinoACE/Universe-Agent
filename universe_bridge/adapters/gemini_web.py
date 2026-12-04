"""gemini_web adapter (W2, SPEC_UA1 U1-d) — Jimmy's logged-in Gemini web
subscription driven through ego-browser (~/.hermes/bin/ego-browser nodejs).

Each operation is a short Node script that claims the SAME task space
(spaceId persists across calls via a small id file), so the whole session
reuses one tab. One browser session at a time; close() always finishes the
space (finish({keep: []})) so memory is released (supervisor §3.8).

State machine (persistent flag, mirrors the agy 403/ToS flag):
  ok          : normal, browser calls allowed
  needs_login : sign-in wall / CAPTCHA detected -> flag written +
                ChallengeDetected raised (engine pauses the bridge)
  paused      : flag present -> every call raises AdapterError WITHOUT
                opening a browser (engine falls through the adapter chain);
                only a human clearing the flag (after Jimmy logs in)
                resumes normal operation.

Hard rules (GROK_SUPERVISOR §3.8):
- only Jimmy logs in; on a wall we stop — no auto-login, no anti-detection,
  no cookie clearing;
- >= min_interval_s (default 20s) + 0..jitter_s random jitter between
  generation turns (adapter-level gate, on top of the engine's global one);
- never clear the ego lite profile, never delete his conversations:
  no profile-clearing API, no delete-chat clicks; finish({keep: []}) only
  closes pages/spaces we opened, never user tabs;
- error messages carry the space name only — never account PII.

All ego-browser calls go through an injectable runner (cfg["runner"],
signature runner(script, timeout) -> (rc, combined_output)) so tests never
launch a real browser. DOM heuristics are validated only after Jimmy logs
in (smoke tests deferred; selectors live in adapters/gemini.json).
"""

import json
import os
import random
import subprocess
import time

from .base import (AdapterError, ChallengeDetected, BaseAdapter,
                   TimeoutDetected)

EGO = os.path.expanduser("~/.hermes/bin/ego-browser")
GEMINI_URL = "https://gemini.google.com/app"
SPACE_NAME = "webllm-gemini"
NODE_TIMEOUT_S = 90
DEFAULT_MIN_INTERVAL_S = 20.0
DEFAULT_JITTER_S = 5.0
DEFAULT_MODEL_LABEL = "gemini-web-default"

_HERE = os.path.dirname(os.path.abspath(__file__))
DEFAULTS_FILE = os.path.join(_HERE, "gemini.json")

# ── module-level shared state (engine builds a fresh adapter per job) ──
_last_call_mono = 0.0
_paused = None                # None | {"reason": ..., "at": ...}
_state_file = None            # persistent needs_login/paused flag path

_now = time.time              # monkeypatchable for tests
_mono = time.monotonic        # monkeypatchable for tests


def _jitter(lo, hi):
    """Random extra wait (human rhythm). Monkeypatchable for tests."""
    if hi <= 0:
        return 0.0
    return random.uniform(lo, hi)


def _load_defaults():
    """adapters/gemini.json ships the non-secret defaults; missing file is
    tolerated (built-in fallbacks keep the adapter alive)."""
    try:
        with open(DEFAULTS_FILE, encoding="utf-8") as f:
            return json.load(f)
    except (OSError, ValueError):
        return {}


# ── persistent paused/needs_login flag (manual clear only) ─────────────
def _get_state_file(cfg):
    global _state_file
    if _state_file is not None:
        return _state_file
    p = (cfg or {}).get("state_file")
    if not p:
        try:
            from hermes_constants import get_hermes_home
            p = str(get_hermes_home() / "bridge" / "gemini_web_state.json")
        except Exception:
            p = os.path.join(os.path.expanduser("~"), ".hermes", "bridge",
                             "gemini_web_state.json")
    _state_file = p
    return p


def _load_paused_flag(cfg):
    global _paused
    if _paused is not None:
        return _paused
    try:
        with open(_get_state_file(cfg), encoding="utf-8") as f:
            data = json.load(f)
        if data.get("paused"):
            _paused = {"reason": str(data.get("reason", ""))[:200],
                       "at": str(data.get("at", ""))}
    except (OSError, ValueError):
        pass
    return _paused


def _persist_paused(reason):
    """Write the flag (state -> needs_login/paused). Survives restarts."""
    global _paused
    _paused = {"reason": str(reason)[:200],
               "at": time.strftime("%Y-%m-%dT%H:%M:%S")}
    path = _get_state_file(None)
    payload = {"paused": True, "needs_login": True,
               "reason": _paused["reason"], "at": _paused["at"]}
    try:
        os.makedirs(os.path.dirname(path), exist_ok=True)
        with open(path, "w", encoding="utf-8") as f:
            json.dump(payload, f, ensure_ascii=False)
    except OSError:
        pass


def reset_paused_flag_for_test():
    """Manual-clear path: only a human (Jimmy logs in) clears the flag."""
    global _paused
    _paused = None
    try:
        os.unlink(_get_state_file(None))
    except OSError:
        pass


def _run_node(script, timeout):
    """Execute one ego-browser nodejs script. Returns (rc, combined_output).
    Injectable via cfg["runner"] — tests never touch a real browser."""
    try:
        p = subprocess.run([EGO, "nodejs"], input=script, capture_output=True,
                           text=True, timeout=timeout)
    except subprocess.TimeoutExpired:
        return 124, "ego-browser nodejs timeout after %ds" % timeout
    return p.returncode, (p.stdout or "") + "\n" + (p.stderr or "")


class GeminiWebAdapter(BaseAdapter):
    name = "gemini_web"

    def __init__(self, cfg=None):
        super().__init__(cfg)
        # defaults: adapters/gemini.json, overridden by bridge.json
        # adapter_cfg.gemini_web (engine can pass an empty cfg and we work)
        d = _load_defaults()
        cfg = self.cfg
        self.url = cfg.get("url", d.get("url", GEMINI_URL))
        self.space_name = cfg.get("space_name", d.get("space_name", SPACE_NAME))
        self.space_id_file = cfg.get(
            "space_id_file", d.get("space_id_file", "/tmp/webllm_space_id"))
        self.min_interval_s = float(cfg.get(
            "min_interval_s", d.get("min_interval_s", DEFAULT_MIN_INTERVAL_S)))
        self.jitter_s = float(cfg.get("jitter_s",
                                      d.get("jitter_s", DEFAULT_JITTER_S)))
        self.timeout_s = float(cfg.get(
            "request_timeout_s", d.get("request_timeout_s", 120)))
        self.node_timeout_s = int(cfg.get("node_timeout_s",
                                          d.get("node_timeout_s", NODE_TIMEOUT_S)))
        self.poll_interval_s = float(cfg.get(
            "poll_interval_s", d.get("poll_interval_s", 3)))
        self.model_prefs = list(cfg.get("model_prefs")
                                or d.get("model_prefs") or ["快速", "Fast", "Flash"])
        self.selectors = {**_DEFAULT_SELECTORS,
                          **(d.get("selectors") or {}),
                          **(cfg.get("selectors") or {})}
        self.space_id = None  # filled after first successful open
        self.page_label = "p1"
        self._turn_gated = False
        self._runner = cfg.get("runner")  # test injection: (script, timeout)

    # --- state machine + rate gate --------------------------------------
    def _check_flag(self):
        """Paused flag -> AdapterError with ZERO browser calls (engine then
        falls through the adapter chain; manual clear only resumes)."""
        flag = _load_paused_flag(self.cfg)
        if flag:
            raise AdapterError(
                "gemini_web paused: sign-in wall / challenge at "
                f"{flag['at']} ({flag['reason']}); needs Jimmy to log in "
                "and a manual flag clear to resume")

    def _gate(self):
        """Called at the start of each generation turn (open_new_chat/send).
        Flag check + one min_interval+jitter wait per turn (module clock,
        cross-instance)."""
        global _last_call_mono
        self._check_flag()
        if self._turn_gated:
            return
        wait = (_last_call_mono + self.min_interval_s
                + _jitter(0.0, self.jitter_s) - _mono())
        if wait > 0:
            if wait > self.timeout_s:
                raise AdapterError(
                    f"gemini_web min interval {self.min_interval_s}s not "
                    "reachable before timeout")
            time.sleep(wait)
        _last_call_mono = _mono()
        self._turn_gated = True

    def _wall_hit(self, kind, detail):
        """Sign-in wall / CAPTCHA: persist flag, then ChallengeDetected so
        the engine pauses the bridge (no auto-login, no anti-detection)."""
        _persist_paused(f"{kind}: {detail}"[:200])
        self.logged_in = False
        raise ChallengeDetected(
            f"gemini_web {kind} detected (space {self.space_name!r}); "
            "bridge paused, Jimmy must log in manually")

    # --- ego-browser plumbing --------------------------------------------
    def _node(self, body, timeout=None):
        """Run `ego-browser nodejs` with a script body; return parsed dict.

        `body` is the JS *inside* an async context where `task` is already
        claimed via claimTaskSpace(spaceId) (or created when space_id is
        None). The script must `console.log(JSON.stringify(out))`.
        """
        timeout = timeout or self.node_timeout_s
        if self.space_id is None:
            head = "const task = await taskSpace(%r);\n" % self.space_name
        else:
            head = "const task = await claimTaskSpace(%d);\n" % self.space_id
        tail = (
            "if (task.spaceId) { const fs = await import('node:fs/promises');"
            " await fs.writeFile(%r, String(task.spaceId)); }\n"
            % self.space_id_file
        )
        script = head + body + tail
        runner = self._runner or _run_node
        rc, out = runner(script, timeout)
        if rc == 124:
            raise AdapterError("ego-browser nodejs timeout after %ds" % timeout)
        if rc != 0:
            raise AdapterError(
                "ego-browser exit %d: %s" % (rc, (out or "")[:300]))
        # NOTE: with stdin-fed scripts ego-cli writes console.log to STDERR;
        # merge both streams before parsing.
        out = (out or "").strip()
        try:
            with open(self.space_id_file, encoding="utf-8") as f:
                self.space_id = int(f.read().strip())
        except (OSError, ValueError):
            pass
        if not out:
            return {}
        # last JSON line is the payload
        for line in reversed(out.splitlines()):
            line = line.strip()
            if line.startswith("{"):
                try:
                    return json.loads(line)
                except ValueError:
                    continue
        return {"raw": out[:500]}

    def _probe(self, page_js, sels, marker):
        """JS snippet: first selector from `sels` present in the DOM, else
        null (bound to `sel`). `marker` tags the script for mock tests."""
        return (
            page_js +
            "//probe:%s\n" % marker +
            "const sel = await page.evaluate((sels) => {\n"
            "  for (const s of sels) { try { if (document.querySelector(s))"
            " return s; } catch (e) {} }\n"
            "  return null;\n"
            "}, %s);\n" % json.dumps(list(sels))
        )

    # --- lifecycle -------------------------------------------------------
    def open_new_chat(self):
        """Open Gemini in the shared space (or start a fresh chat).
        Never deletes any older conversation."""
        self._gate()
        body = (
            "const pages = await task.pages();\n"
            "let page = pages.find(p => p.label === %r);\n"
            "if (!page) { page = await task.newPage(); }\n"
            "await page.goto(%r, {timeout: 45000});\n"
            "await page.waitForTimeout(3000);\n"
            % (self.page_label, self.url)
            + self._probe("", self.selectors["new_chat"], "new_chat") +
            "if (sel) { try { await page.click(sel, {label: 'new chat'});"
            " await page.waitForTimeout(1500); } catch (e) {} }\n"
            "console.log(JSON.stringify({url: await page.url(),"
            " label: page.label}));\n"
        )
        out = self._node(body)
        if not out.get("url"):
            raise AdapterError("open_new_chat: no url back: %r" % out)
        self.page_label = out.get("label", "p1")
        return {"ok": True, "url": out["url"], "space_id": self.space_id}

    def select_model(self, prefs):
        """Model-menu heuristic: no menu -> keep DEFAULT_MODEL_LABEL (never
        force a pick); menu found -> click the first pref-matching item.
        DOM heuristics validated after Jimmy logs in."""
        self._check_flag()
        prefs = list(prefs or self.model_prefs)
        page_js = "const page = task.page(%r);\n" % self.page_label
        out = self._node(
            self._probe(page_js, self.selectors["model_menu"], "model_probe")
            + "console.log(JSON.stringify({menu: sel}));\n")
        menu = out.get("menu")
        if not menu:
            self.model_label = DEFAULT_MODEL_LABEL
            return self.model_label
        out = self._node(
            page_js
            + "await page.click(%r, {label: 'open model menu'});\n"
              "await page.waitForTimeout(800);\n" % menu
            + "const items = await page.evaluate(() => Array.from("
              "document.querySelectorAll('[role=menuitem], mat-option,"
              " [role=option]')).map(e => (e.textContent || '').trim())"
              ".filter(Boolean).slice(0, 20));\n"
              "console.log(JSON.stringify({items}));\n")
        items = [str(i) for i in (out.get("items") or [])]
        chosen = None
        for pref in prefs:
            p = str(pref).lower()
            for it in items:
                if p in it.lower():
                    chosen = it
                    break
            if chosen:
                break
        if chosen is None:
            # no pref match: back out of the menu, keep the default label
            self._node(page_js
                       + "try { await page.keyboard.press('Escape'); }"
                         " catch (e) {}\n"
                         "console.log(JSON.stringify({kept: true}));\n")
            self.model_label = DEFAULT_MODEL_LABEL
            return self.model_label
        out = self._node(
            page_js
            + "await page.click(%r, {label: 'pick model'});\n"
              "await page.waitForTimeout(800);\n" % ("text=" + json.dumps(chosen))
            + self._probe("", self.selectors["model_menu"], "pick_model")
            + "console.log(JSON.stringify({label: %r}));\n" % chosen)
        self.model_label = out.get("label") or chosen
        return self.model_label

    def attach_file(self, path):
        """Upload via input[type=file] when present, else FileChooser +
        upload-button heuristic. Absolute path required (ego rule)."""
        self._check_flag()
        ap = os.path.abspath(os.path.expanduser(path))
        page_js = "const page = task.page(%r);\n" % self.page_label
        out = self._node(
            page_js
            + "const has = await page.evaluate(() =>"
              " !!document.querySelector(%r));\n"
              "let via = 'none';\n"
              "if (has) {\n"
              "  await page.setInputFiles(%r, [%r]);\n"
              "  via = 'input';\n"
              "} else {\n"
              % (self.selectors["file_input"][0],
                 self.selectors["file_input"][0], ap)
            + self._probe("", self.selectors["upload_btn"], "upload")
            + "  if (sel) {\n"
              "    const chooserP = page.waitForFileChooser({timeout: 10000});\n"
              "    await page.click(sel, {label: 'open file chooser'});\n"
              "    const chooser = await chooserP;\n"
              "    await chooser.setFiles(%r);\n"
              "    via = 'chooser';\n"
              "  }\n"
              "}\n"
              "console.log(JSON.stringify({via}));\n" % ap)
        if out.get("via") in ("none", None):
            raise AdapterError("attach_file: no upload control found")
        return {"ok": True, "via": out["via"]}

    def send(self, text):
        """Type into the prompt (click + keyboard.paste, mac restores the
        user clipboard) then send via Enter or the send button."""
        self._gate()
        page_js = "const page = task.page(%r);\n" % self.page_label
        out = self._node(
            self._probe(page_js, self.selectors["input"], "send")
            + "if (!sel) { console.log(JSON.stringify({err: 'no input'}));"
              " } else {\n"
              "  await page.click(sel, {label: 'focus prompt'});\n"
              "  await page.keyboard.paste(%r);\n"
              "  const btn = await page.evaluate((sels) => {\n"
              "    for (const s of sels) { try { const el ="
              " document.querySelector(s);\n"
              "      if (el && !el.disabled) return s; } catch (e) {} }\n"
              "    return null;\n"
              "  }, %s);\n"
              "  if (btn) { await page.click(btn, {label: 'send prompt'}); }"
              " else { await page.keyboard.press('Enter'); }\n"
              "  console.log(JSON.stringify({sent: true,"
              " via: btn ? 'button' : 'enter'}));\n"
              "}\n"
              % (text, json.dumps(list(self.selectors["send"]))))
        if out.get("err"):
            raise AdapterError("send: prompt input not found")
        if not out.get("sent"):
            raise AdapterError("send: not sent: %r" % out)
        return {"ok": True, "via": out.get("via")}

    def wait_done(self, timeout):
        """Done = stop-generating button gone AND last reply length stable
        across two consecutive polls. Bounded by min(timeout, ours)."""
        self._check_flag()
        budget = max(1.0, float(timeout or self.timeout_s))
        page_js = "const page = task.page(%r);\n" % self.page_label
        out = self._node(
            page_js
            + "const deadline = Date.now() + %d;\n"
              "const poll = %d;\n"
              "let lastLen = -1, done = false, stopSeen = false;\n"
              "while (Date.now() < deadline) {\n"
              "  const st = await page.evaluate((sels) => ({\n"
              "    stop: sels.stop.some(s => { try { return"
              " !!document.querySelector(s); } catch (e) { return false; } }),\n"
              "    len: (() => { for (const s of sels.reply) { try {"
              " const els = document.querySelectorAll(s);\n"
              "        if (els.length) return (els[els.length - 1].innerText"
              " || '').length; } catch (e) {} } return 0; })(),\n"
              "  }), %s);\n"
              "  if (st.stop) { stopSeen = true; }\n"
              "  if (!st.stop && st.len > 0 && st.len === lastLen) {"
              " done = true; break; }\n"
              "  lastLen = st.len;\n"
              "  await page.waitForTimeout(poll);\n"
              "}\n"
              "console.log(JSON.stringify({done, stopSeen, len: lastLen}));\n"
              % (int(budget * 1000), int(self.poll_interval_s * 1000),
                 json.dumps({"stop": list(self.selectors["stop"]),
                             "reply": list(self.selectors["reply"])})),
            timeout=int(budget) + 15)
        if not out.get("done"):
            raise TimeoutDetected(
                "gemini_web reply not finished within %ds (space %r)"
                % (int(budget), self.space_name))
        return True

    def read_last_reply(self):
        """innerText of the last model turn (reply selectors)."""
        self._check_flag()
        page_js = "const page = task.page(%r);\n" % self.page_label
        out = self._node(
            page_js
            + "const text = await page.evaluate((sels) => {\n"
              "  for (const s of sels) { try {\n"
              "    const els = document.querySelectorAll(s);\n"
              "    if (els.length) { const t ="
              " els[els.length - 1].innerText;\n"
              "      if (t && t.trim()) return t; } } catch (e) {} }\n"
              "  return '';\n"
              "}, %s);\n"
              "console.log(JSON.stringify({text}));\n"
              % json.dumps(list(self.selectors["reply"])))
        return out.get("text") or ""

    # --- wall detection (persist flag + ChallengeDetected) ---------------
    def detect_signin(self):
        """True when the Google sign-in wall is shown (Jimmy must log in).
        Hit -> paused flag + ChallengeDetected (engine pauses the bridge)."""
        out = self._node(
            "const page = task.page(%r);\n"
            "const r = await page.evaluate(() => ({\n"
            "  url: location.href,\n"
            "  hasPasswd: !!document.querySelector('input[type=password]'),\n"
            "  chooser: /\\/ChooseAccount|\\/SignIn|accounts\\.google\\.com/"
            ".test(location.href),\n"
            "}));\n"
            "console.log(JSON.stringify(r));\n" % self.page_label
        )
        hit = bool(out.get("hasPasswd") or out.get("chooser")
                   or "accounts.google.com" in (out.get("url") or ""))
        if hit:
            self._wall_hit("sign-in wall", "google sign-in page")
        return False

    def detect_challenge(self):
        """True on CAPTCHA / consent / unusual verification interstitials.
        Hit -> paused flag + ChallengeDetected."""
        out = self._node(
            "const page = task.page(%r);\n"
            "const r = await page.evaluate(() => ({\n"
            "  captcha: !!document.querySelector('iframe[src*=recaptcha],"
            " iframe[src*=captcha], #captcha, form[action*=challenge]'),\n"
            "  consent: /consent\\.youtube|consent\\.google/"
            ".test(location.href),\n"
            "  text: (document.body && document.body.innerText || '')"
            ".slice(0, 400),\n"
            "}));\n"
            "r.captcha = r.captcha || /unusual traffic|確認您不是機器人|captcha/i"
            ".test(r.text || '');\n"
            "console.log(JSON.stringify(r));\n" % self.page_label
        )
        if bool(out.get("captcha") or out.get("consent")):
            self._wall_hit("challenge", "captcha/consent interstitial")
        return False

    def close(self):
        """Engine calls this in finally: always finish the space so the
        browser session is released (keep: [] closes only OUR pages)."""
        self._turn_gated = False
        if self.space_id is None:
            return
        try:
            self._node(
                "const p = task.page(%r);"
                " if (p) { try { await p.close(); } catch (e) {} }\n"
                "await task.finish({ keep: [] });\n" % self.page_label,
                timeout=30,
            )
        except Exception:
            pass
        self.space_id = None
        try:
            os.unlink(self.space_id_file)  # space closed: drop the stale id
        except OSError:
            pass


_DEFAULT_SELECTORS = {
    "input": ['rich-textarea [contenteditable="true"]',
              'div[contenteditable="true"]'],
    "send": ['button[aria-label*="Send"]', 'button[aria-label*="發送"]',
             'button[aria-label*="傳送"]'],
    "stop": ['button[aria-label*="Stop"]', 'button[aria-label*="停止"]'],
    "reply": [".model-response-text", "message-content"],
    "model_menu": ['button[aria-label*="model"]',
                   'button[aria-label*="模型"]'],
    "file_input": ["input[type=file]"],
    "upload_btn": ['button[aria-label*="Upload"]',
                   'button[aria-label*="上傳"]'],
    "new_chat": ['button[aria-label*="New chat"]',
                 'button[aria-label*="新對話"]'],
}
