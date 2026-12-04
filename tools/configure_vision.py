#!/usr/bin/env python3
# ua-tool-license: PolyForm-Noncommercial-1.2.0
# Copyright (c) 2026 Jimmy Yang。本工具由 Jimmy Yang 編寫，納入 Universe Agent。授權：PolyForm Noncommercial 1.2.0。
"""Configure the optional dedicated LLM A.R. vision fallback.

LLM A remains the sole live visual owner when it passes the multimodal probe.
This backend is used only when A is verified text-only.  LLM R is never selected
implicitly, even when its underlying model happens to support images.
"""
from __future__ import annotations

import argparse
import os
import shutil
from datetime import datetime
from pathlib import Path
from typing import Any

import yaml

from configure_llm_ar import normalize_url, probe_vision_model, default_display_name


def _load(path: Path) -> dict[str, Any]:
    if not path.exists():
        return {}
    data = yaml.safe_load(path.read_text(encoding="utf-8")) or {}
    if not isinstance(data, dict):
        raise SystemExit("config.yaml root must be a mapping")
    return data


def _mapping(parent: dict[str, Any], key: str) -> dict[str, Any]:
    value = parent.setdefault(key, {})
    if not isinstance(value, dict):
        raise SystemExit(f"config key {key} must be a mapping")
    return value


def _vision_cfg(data: dict[str, Any]) -> dict[str, Any]:
    aux = data.get("auxiliary") or {}
    if not isinstance(aux, dict):
        return {}
    value = aux.get("vision") or {}
    return value if isinstance(value, dict) else {}


def _safe_write(path: Path, data: dict[str, Any]) -> Path | None:
    path.parent.mkdir(parents=True, exist_ok=True)
    backup = None
    if path.exists():
        stamp = datetime.now().strftime("%Y%m%d_%H%M%S")
        backup = path.with_name(path.name + f".before_vision_029_{stamp}.bak")
        shutil.copy2(path, backup)
    tmp = path.with_name(path.name + f".tmp-{os.getpid()}")
    tmp.write_text(yaml.safe_dump(data, allow_unicode=True, sort_keys=False), encoding="utf-8")
    os.replace(tmp, path)
    return backup


def _prompt(label: str, default: str = "") -> str:
    suffix = f" [{default}]" if default else ""
    try:
        value = input(f"{label}{suffix}: ").strip()
    except EOFError:
        return default
    return value or default


def show_status(path: Path) -> int:
    data = _load(path)
    model = data.get("model") or {}
    vision = _vision_cfg(data)
    policy = (((data.get("context") or {}).get("llm_ar") or {}).get("vision_policy") or {})
    print("============================================================")
    print("LLM A.R. 0.3.4 視覺路由狀態")
    print("============================================================")
    print(f"LLM A supports_vision：{model.get('supports_vision', 'UNKNOWN') if isinstance(model, dict) else 'UNKNOWN'}")
    if vision:
        print(f"專用視覺模型：{vision.get('display_name') or vision.get('model') or '未命名'}")
        print(f"Base URL：{vision.get('base_url') or '--'}")
        print(f"Model ID：{vision.get('model') or '--'}")
        print(f"已通過多模態探測：{vision.get('supports_vision') is True}")
        print(f"dedicated：{vision.get('dedicated') is True}")
    else:
        print("專用視覺模型：未設定")
    print(f"live owner：{policy.get('owner', 'A') if isinstance(policy, dict) else 'A'}")
    print(f"允許 LLM R 隱式視覺 fallback：{policy.get('allow_r_fallback', False) if isinstance(policy, dict) else False}")
    return 0


def configure(args: argparse.Namespace) -> int:
    path = args.config.expanduser()
    data = _load(path)
    current = _vision_cfg(data)

    base_raw = args.base_url or str(current.get("base_url") or "")
    model_id = args.model_id or str(current.get("model") or "")
    display_name = args.display_name or str(current.get("display_name") or "")
    provider = args.provider or str(current.get("provider") or "custom") or "custom"
    api_key = args.api_key or str(current.get("api_key") or "")

    if not args.non_interactive:
        base_raw = _prompt("專用視覺模型 Base URL", base_raw or "http://127.0.0.1:8769/v1")
        model_id = _prompt("專用視覺模型 API model ID", model_id)
        display_name = _prompt("顯示名稱", display_name or default_display_name(model_id))
    if not base_raw or not model_id:
        print("FAIL：Base URL 與 model ID 都是必要欄位。")
        return 2

    try:
        base_url = normalize_url(base_raw)
    except ValueError as exc:
        print(f"FAIL：{exc}")
        return 2

    compression = ((data.get("auxiliary") or {}).get("compression") or {})
    if isinstance(compression, dict):
        r_identity = (
            str(compression.get("provider") or "").strip().lower(),
            str(compression.get("base_url") or "").strip().rstrip("/").lower(),
            str(compression.get("model") or "").strip().lower(),
        )
        vision_identity = (provider.strip().lower(), base_url.rstrip("/").lower(), model_id.strip().lower())
        if r_identity != ("", "", "") and vision_identity == r_identity:
            print("FAIL：此 endpoint/model 與 LLM R 完全相同，不是專用視覺後端。")
            print("請讓 LLM A 直接使用原生視覺，或指定另一個獨立的視覺模型。")
            return 4

    print(f"正在執行真正的多模態傳輸探測：{base_url} model={model_id}")
    probe = probe_vision_model(base_url, model_id, api_key=api_key, timeout=args.timeout)
    if probe.supports_vision is not True:
        state = "NO" if probe.supports_vision is False else "UNKNOWN"
        print(f"FAIL：視覺探測 {state}。不會寫入設定。")
        if probe.detail:
            print(probe.detail[:1000])
        return 3

    auxiliary = _mapping(data, "auxiliary")
    vision = _mapping(auxiliary, "vision")
    vision.update({
        "provider": provider,
        "base_url": base_url.rstrip("/"),
        "model": model_id,
        "display_name": display_name or default_display_name(model_id),
        "api_key": api_key,
        "supports_vision": True,
        "dedicated": True,
        "ar_role": "VISION_FALLBACK",
        "api_mode": "chat_completions",
        "vision_capability": {
            "status": "verified",
            "supports_vision": True,
            "detail": probe.detail,
            "method": "multimodal_transport_probe",
            "contract_version": "llm_ar.vision.v0.2.9",
        },
    })
    context = _mapping(data, "context")
    context["engine"] = "llm_ar"
    ar = _mapping(context, "llm_ar")
    policy = _mapping(ar, "vision_policy")
    policy.update({
        "owner": "A",
        "prefer_native_a": True,
        "allow_dedicated_fallback": True,
        "allow_r_fallback": False,
        "block_unverified_implicit_fallback": True,
        "suppress_redundant_vision_tool_on_native_turn": True,
    })
    agent = _mapping(data, "agent")
    agent["image_input_mode"] = "auto"

    backup = _safe_write(path, data)
    if backup:
        print(f"原設定備份：{backup}")
    print("PASS：專用視覺 fallback 已驗證並寫入；LLM R 不參與即時視覺路由。")
    return 0


def remove(args: argparse.Namespace) -> int:
    path = args.config.expanduser()
    data = _load(path)
    aux = data.get("auxiliary") or {}
    if isinstance(aux, dict):
        aux.pop("vision", None)
    backup = _safe_write(path, data)
    if backup:
        print(f"原設定備份：{backup}")
    print("專用視覺 fallback 已移除。若 LLM A 未通過視覺探測，圖片路由將安全 BLOCKED。")
    return 0


def build_parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser()
    p.add_argument("--config", type=Path, default=Path.home() / ".hermes" / "config.yaml")
    p.add_argument("--base-url", default=os.getenv("LLM_AR_VISION_BASE_URL", ""))
    p.add_argument("--model-id", "--model", dest="model_id", default=os.getenv("LLM_AR_VISION_MODEL", ""))
    p.add_argument("--display-name", default=os.getenv("LLM_AR_VISION_DISPLAY_NAME", ""))
    p.add_argument("--provider", default=os.getenv("LLM_AR_VISION_PROVIDER", "custom"))
    p.add_argument("--api-key", default=os.getenv("LLM_AR_VISION_API_KEY", ""))
    p.add_argument("--timeout", type=float, default=120.0)
    p.add_argument("--non-interactive", action="store_true")
    p.add_argument("--status", action="store_true")
    p.add_argument("--remove", action="store_true")
    return p


def main() -> int:
    args = build_parser().parse_args()
    if args.status:
        return show_status(args.config.expanduser())
    if args.remove:
        return remove(args)
    return configure(args)


if __name__ == "__main__":
    raise SystemExit(main())
