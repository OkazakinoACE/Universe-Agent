"""HTTP layer: OpenAI-compatible endpoints on 127.0.0.1 (stdlib http.server).

POST /v1/chat/completions   -> engine queue
GET  /v1/models
GET  /health
POST /admin/pause   {reason}
POST /admin/resume
"""
import json
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

from .engine import BridgeError

VALID_ROLES = {"system", "user", "assistant", "tool"}


def validate_request(body):
    """Return (parsed_dict, None) or (None, error_string)."""
    if not isinstance(body, dict):
        return None, "body must be a JSON object"
    msgs = body.get("messages")
    if not isinstance(msgs, list) or not msgs:
        return None, "messages must be a non-empty list"
    for i, m in enumerate(msgs):
        if not isinstance(m, dict) or "role" not in m or "content" not in m:
            return None, f"messages[{i}] needs role and content"
        if m["role"] not in VALID_ROLES:
            return None, f"messages[{i}] has unsupported role {m['role']!r}"
    rf = body.get("response_format")
    if rf is not None:
        if not isinstance(rf, dict) or rf.get("type") not in ("text", "json_object", "json_schema"):
            return None, "response_format.type must be text/json_object/json_schema"
        if rf.get("type") == "json_schema":
            js = rf.get("json_schema")
            if not isinstance(js, dict) or not isinstance(js.get("schema"), dict):
                return None, "json_schema.response_format requires json_schema.schema object"
    return body, None


class Handler(BaseHTTPRequestHandler):
    engine = None      # set via class attr
    masker = None
    cfg = None
    protocol_version = "HTTP/1.1"

    def log_message(self, fmt, *args):  # quiet
        pass

    def _send(self, status, obj):
        data = json.dumps(obj, ensure_ascii=False).encode("utf-8")
        self.send_response(status)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)

    def _read_body(self):
        n = int(self.headers.get("Content-Length") or 0)
        if not n:
            return {}
        raw = self.rfile.read(n)
        return json.loads(raw.decode("utf-8"))

    def do_GET(self):
        if self.path == "/health":
            return self._send(200, self.engine.health())
        if self.path == "/v1/models":
            return self._send(200, {"object": "list",
                                    "data": self.cfg.get("models")})
        return self._send(404, {"error": {"message": "not found"}})

    def do_POST(self):
        try:
            body = self._read_body()
        except json.JSONDecodeError as e:
            return self._send(400, {"error": {"message": f"invalid JSON: {e}"}})

        if self.path == "/admin/pause":
            self.engine.pause(str(body.get("reason", "manual")))
            return self._send(200, self.engine.health())
        if self.path == "/admin/resume":
            self.engine.resume()
            return self._send(200, self.engine.health())

        if self.path == "/v1/chat/completions":
            req, err = validate_request(body)
            if err:
                return self._send(400, {"error": {"message": err}})
            masked, _hits = self.masker.mask_messages(req["messages"])
            try:
                result = self.engine.submit(req, masked)
            except BridgeError as e:
                return self._send(e.status, {"error": {"message": str(e), "type": e.kind}})
            resp = {
                "id": "bridge-%d" % int(result.get("created", 0) or __import__("time").time()),
                "object": "chat.completion",
                "created": int(__import__("time").time()),
                "model": result["model"],
                "choices": [{
                    "index": 0,
                    "message": {"role": "assistant", "content": result["content"]},
                    "finish_reason": "stop",
                }],
                "usage": result["usage"],
                "bridge": {"repairs": result.get("repairs", 0),
                           "adapter": "fallback" if result.get("_fallback_reason") else self.engine.adapter_name,
                           "fallback": bool(result.get("_fallback_reason")),
                           "fallback_reason": result.get("_fallback_reason")},
            }
            return self._send(200, resp)
        return self._send(404, {"error": {"message": "not found"}})


def make_server(cfg, engine, masker, host=None, port=None):
    host = host if host is not None else cfg["host"]
    port = port if port is not None else cfg["port"]
    Handler.engine = engine
    Handler.masker = masker
    Handler.cfg = cfg
    httpd = ThreadingHTTPServer((host, port), Handler)
    t = threading.Thread(target=httpd.serve_forever, daemon=True, name="bridge-http")
    return httpd, t
