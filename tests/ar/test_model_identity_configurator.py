from __future__ import annotations

import json
import subprocess
import sys
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

import yaml

TOOLS = Path(__file__).resolve().parents[2] / "tools"
CONFIGURATOR = TOOLS / "configure_llm_ar.py"
EXACT_MODEL = "/srv/models/Qwen3.6-35B-A3B-uncensored-heretic-mlx-8Bit"


class _Handler(BaseHTTPRequestHandler):
    def log_message(self, format, *args):  # pragma: no cover
        return

    def _send(self, status: int, payload: dict):
        raw = json.dumps(payload).encode()
        self.send_response(status)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(raw)))
        self.end_headers()
        self.wfile.write(raw)

    def do_GET(self):
        if self.path == "/v1/models":
            # Intentionally return a friendly name that the server does not
            # accept as the API model identifier.
            self._send(200, {"data": [{"id": "Qwen3.6", "object": "model"}]})
            return
        self._send(404, {"detail": "not found"})

    def do_POST(self):
        if self.path != "/v1/chat/completions":
            self._send(404, {"detail": "not found"})
            return
        length = int(self.headers.get("Content-Length", "0"))
        body = json.loads(self.rfile.read(length) or b"{}")
        if body.get("model") != EXACT_MODEL:
            self._send(
                500,
                {
                    "detail": (
                        "Failed to load model: 401 Client Error. Repository Not Found "
                        f"for url: https://huggingface.co/api/models/{body.get('model')}/revision/main"
                    )
                },
            )
            return
        self._send(
            200,
            {
                "id": "chatcmpl-test",
                "choices": [{"message": {"role": "assistant", "content": "OK"}}],
            },
        )


class FakeServer:
    def __enter__(self):
        self.server = ThreadingHTTPServer(("127.0.0.1", 0), _Handler)
        self.thread = threading.Thread(target=self.server.serve_forever, daemon=True)
        self.thread.start()
        self.base_url = f"http://127.0.0.1:{self.server.server_port}/v1"
        return self

    def __exit__(self, exc_type, exc, tb):
        self.server.shutdown()
        self.thread.join(timeout=5)
        self.server.server_close()


def _run(*args: str):
    return subprocess.run(
        [sys.executable, str(CONFIGURATOR), *args],
        cwd=str(TOOLS.parent),
        text=True,
        capture_output=True,
        timeout=30,
    )


def test_detected_display_name_is_not_silently_accepted(tmp_path):
    config = tmp_path / "config.yaml"
    with FakeServer() as server:
        result = _run(
            "--non-interactive",
            "--config", str(config),
            "--a-base-url", server.base_url,
            "--a-model-id", "Qwen3.6",
            "--b-base-url", server.base_url,
            "--b-model-id", EXACT_MODEL,
            "--timeout", "3",
        )
    assert result.returncode == 3
    data = yaml.safe_load(config.read_text())
    assert not (data.get("model") or {}).get("default")
    assert data["auxiliary"]["compression"]["model"] == EXACT_MODEL
    assert "Repository Not Found" in result.stderr


def test_exact_model_id_and_friendly_display_name_are_separate(tmp_path):
    config = tmp_path / "config.yaml"
    with FakeServer() as server:
        result = _run(
            "--non-interactive",
            "--config", str(config),
            "--a-base-url", server.base_url,
            "--a-model-id", EXACT_MODEL,
            "--a-display-name", "我的 Qwen 主模型",
            "--b-base-url", server.base_url,
            "--b-model-id", EXACT_MODEL,
            "--b-display-name", "長上下文 B",
            "--timeout", "3",
        )
    assert result.returncode == 0, result.stderr
    data = yaml.safe_load(config.read_text())
    assert data["model"]["default"] == EXACT_MODEL
    assert data["model"]["model"] == EXACT_MODEL
    assert data["model"]["display_name"] == "我的 Qwen 主模型"
    assert data["auxiliary"]["compression"]["model"] == EXACT_MODEL
    assert data["auxiliary"]["compression"]["display_name"] == "長上下文 B"


def test_failed_reconfiguration_preserves_existing_config(tmp_path):
    config = tmp_path / "config.yaml"
    original = "model:\n  default: preserved-model\n"
    config.write_text(original)
    with FakeServer() as server:
        result = _run(
            "--non-interactive",
            "--config", str(config),
            "--a-base-url", server.base_url,
            "--a-model-id", "bad-alias",
            "--b-base-url", server.base_url,
            "--b-model-id", EXACT_MODEL,
            "--timeout", "3",
        )
    assert result.returncode == 3
    data = yaml.safe_load(config.read_text())
    assert data["model"]["default"] == "preserved-model"
    assert data["auxiliary"]["compression"]["model"] == EXACT_MODEL
    assert list(tmp_path.glob("*.bak"))


def test_validate_config_uses_api_ids_not_display_names(tmp_path):
    config = tmp_path / "config.yaml"
    with FakeServer() as server:
        config.write_text(
            yaml.safe_dump(
                {
                    "model": {
                        "default": EXACT_MODEL,
                        "display_name": "Qwen3.6",
                        "base_url": server.base_url,
                    },
                    "auxiliary": {
                        "compression": {
                            "model": EXACT_MODEL,
                            "display_name": "B model",
                            "base_url": server.base_url,
                        }
                    },
                },
                sort_keys=False,
            )
        )
        result = _run("--validate-config", "--config", str(config), "--timeout", "3")
    assert result.returncode == 0, result.stderr
    assert f"model={EXACT_MODEL}" in result.stdout
    assert "model=Qwen3.6" not in result.stdout


def test_deferred_setup_enables_engine_without_model_overwrite(tmp_path):
    config = tmp_path / "config.yaml"
    config.write_text("model:\n  default: existing-model\n")
    result = _run("--defer-model-setup", "--config", str(config))
    assert result.returncode == 0, result.stderr
    data = yaml.safe_load(config.read_text())
    assert data["model"]["default"] == "existing-model"
    assert data["context"]["engine"] == "llm_ar"
    status = json.loads((tmp_path / ".ar_model_setup_status.json").read_text())
    assert status["pending_roles"] == ["A", "R"]
    assert not (tmp_path / ".ar_model_setup_deferred").exists()


def test_interactive_flow_reprompts_after_detected_alias_failure(monkeypatch):
    sys.path.insert(0, str(TOOLS))
    try:
        import configure_llm_ar as cfg

        monkeypatch.setattr(cfg, "discover_model_ids", lambda *a, **k: ["Qwen3.6"])

        def fake_probe(base_url, model_id, **kwargs):
            if model_id == "Qwen3.6":
                return cfg.ProbeResult(False, 500, "Repository Not Found")
            return cfg.ProbeResult(True, 200, "ok")

        monkeypatch.setattr(cfg, "probe_model", fake_probe)
        answers = iter(["", "", EXACT_MODEL, "我的 Qwen"])
        result = cfg.interactive_role(
            role="A 主模型",
            base_url_default="http://127.0.0.1:8766/v1",
            model_id_default="",
            display_name_default="",
            api_key="",
            timeout=3,
            input_fn=lambda _prompt: next(answers),
        )
        assert result.model_id == EXACT_MODEL
        assert result.display_name == "我的 Qwen"
    finally:
        sys.path.remove(str(TOOLS))


def test_normalize_url_extracts_url_from_pasted_label():
    sys.path.insert(0, str(TOOLS))
    try:
        import configure_llm_ar as cfg
        assert cfg.normalize_url("B Base URL：\nhttp://10.0.0.42:8767/v1") == "http://10.0.0.42:8767/v1"
        assert cfg.normalize_url("A 位址：http://10.0.0.42:8766/v1") == "http://10.0.0.42:8766/v1"
    finally:
        sys.path.remove(str(TOOLS))


class _RoleHandler(BaseHTTPRequestHandler):
    exact_model = ""
    friendly_model = ""

    def log_message(self, format, *args):  # pragma: no cover
        return

    def _send(self, status: int, payload: dict):
        raw = json.dumps(payload).encode()
        self.send_response(status)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(raw)))
        self.end_headers()
        self.wfile.write(raw)

    def do_GET(self):
        if self.path == "/v1/models":
            self._send(200, {"data": [{"id": self.friendly_model}]})
        elif self.path == "/health":
            self._send(200, {"status": "healthy"})
        else:
            self._send(404, {"detail": "not found"})

    def do_POST(self):
        if self.path != "/v1/chat/completions":
            self._send(404, {"detail": "not found"})
            return
        size = int(self.headers.get("Content-Length", "0"))
        body = json.loads(self.rfile.read(size) or b"{}")
        if body.get("model") != self.exact_model:
            self._send(500, {"detail": "Repository Not Found"})
            return
        self._send(200, {"choices": [{"message": {"role": "assistant", "content": "OK"}}]})


class RoleServer:
    def __init__(self, exact_model: str, friendly_model: str):
        self.exact_model = exact_model
        self.friendly_model = friendly_model

    def __enter__(self):
        handler = type(
            "ConfiguredRoleHandler",
            (_RoleHandler,),
            {"exact_model": self.exact_model, "friendly_model": self.friendly_model},
        )
        self.server = ThreadingHTTPServer(("127.0.0.1", 0), handler)
        self.thread = threading.Thread(target=self.server.serve_forever, daemon=True)
        self.thread.start()
        return self

    @property
    def port(self):
        return self.server.server_port

    def __exit__(self, exc_type, exc, tb):
        self.server.shutdown()
        self.thread.join(timeout=5)
        self.server.server_close()


def test_one_click_auto_configuration_uses_preset_without_model_prompts(tmp_path):
    config = tmp_path / "config.yaml"
    preset = tmp_path / "presets.json"
    a_model = "/server/models/A-exact"
    b_model = "/server/models/B-exact"
    with RoleServer(a_model, "A-friendly") as a_server, RoleServer(b_model, "B-friendly") as b_server:
        preset.write_text(json.dumps({
            "profiles": [{
                "name": "test pair",
                "hosts": ["127.0.0.1"],
                "roles": {
                    "A": {"port": a_server.port, "model_id": a_model, "display_name": "A 顯示"},
                    "B": {"port": b_server.port, "model_id": b_model, "display_name": "B 顯示"},
                },
            }]
        }))
        result = _run(
            "--auto", "--non-interactive",
            "--config", str(config),
            "--preset-file", str(preset),
            "--server-host", "127.0.0.1",
            "--a-port", str(a_server.port),
            "--b-port", str(b_server.port),
            "--timeout", "3",
        )
    assert result.returncode == 0, result.stdout + result.stderr
    data = yaml.safe_load(config.read_text())
    assert data["model"]["default"] == a_model
    assert data["model"]["display_name"] == "A 顯示"
    assert data["auxiliary"]["compression"]["model"] == b_model
    assert data["auxiliary"]["compression"]["display_name"] == "B 顯示"
    assert "不需要輸入模型路徑" in result.stdout


def test_validate_config_a_only_mode_passes_without_auxiliary(tmp_path):
    """U1-b2 (Jimmy 21:42): 沒接 R（無 auxiliary.compression）時 validate-config
    要 PASS，R 顯示 INFO「由 A 自行壓縮」，不是 PENDING/FAIL。"""
    config = tmp_path / "config.yaml"
    with FakeServer() as server:
        config.write_text(
            yaml.safe_dump(
                {"model": {"default": EXACT_MODEL, "base_url": server.base_url}},
                sort_keys=False,
            )
        )
        result = _run("--validate-config", "--config", str(config), "--timeout", "3")
    assert result.returncode == 0, result.stdout + result.stderr
    assert "INFO: R" in result.stdout
    assert "PENDING" not in result.stderr
    assert "FAIL" not in result.stderr


def test_validate_config_model_roles_a_passes_with_auxiliary_present(tmp_path):
    """model_roles: A（R 有殘留設定但宣告只用 A）→ 同樣 PASS＋INFO。"""
    config = tmp_path / "config.yaml"
    with FakeServer() as server:
        config.write_text(
            yaml.safe_dump(
                {
                    "model": {"default": EXACT_MODEL, "base_url": server.base_url},
                    "auxiliary": {"compression": {"model": "gone-model", "base_url": "http://127.0.0.1:9/v1"}},
                    "context": {"llm_ar": {"model_roles": "A"}},
                },
                sort_keys=False,
            )
        )
        result = _run("--validate-config", "--config", str(config), "--timeout", "3")
    assert result.returncode == 0, result.stdout + result.stderr
    assert "INFO: R" in result.stdout


def test_validate_config_a_r_wired_but_unreachable_still_fails(tmp_path):
    """A/R 都有設時維持嚴格：R 連不到 → FAIL（rc=2），不退化成 INFO。"""
    config = tmp_path / "config.yaml"
    with FakeServer() as server:
        config.write_text(
            yaml.safe_dump(
                {
                    "model": {"default": EXACT_MODEL, "base_url": server.base_url},
                    "auxiliary": {"compression": {"model": "r-model", "base_url": "http://127.0.0.1:9/v1"}},
                    "context": {"llm_ar": {"model_roles": "A/R"}},
                },
                sort_keys=False,
            )
        )
        result = _run("--validate-config", "--config", str(config), "--timeout", "1")
    assert result.returncode == 2, result.stdout + result.stderr
    assert "FAIL: R" in result.stderr
