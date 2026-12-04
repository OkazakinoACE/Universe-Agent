#!/usr/bin/env python3
# ua-tool-license: PolyForm-Noncommercial-1.2.0
# Copyright (c) 2026 Jimmy Yang。本工具由 Jimmy Yang 編寫，納入 Universe Agent。授權：PolyForm Noncommercial 1.2.0。
"""Safely configure the bundled LLM A.R. A/R model roles in Hermes config.yaml.

LLM A is the main Hermes model. LLM R is the auxiliary semantic model stored in
Hermes' native ``auxiliary.compression`` section.  Versions before LLM A.R. 0.1.8
accidentally called B "V"; legacy V command-line options and config keys are
accepted only as migration inputs and are never emitted by this version.
"""
from __future__ import annotations

import argparse
import os
import shutil
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path
from typing import Any

import yaml
import sys

PROJECT_ROOT = Path(__file__).resolve().parents[1]
if str(PROJECT_ROOT) not in sys.path:
    sys.path.insert(0, str(PROJECT_ROOT))

from llm_ar.storage_pressure import resolve_policy_into_config

DEFAULTS = {
    "event_controller_version": "0.2.8",
    "trigger_threshold": 0.55,
    "emergency_threshold": 0.90,
    "protect_last_exchanges": 2,
    "scan_after_exchanges": 4,
    "scan_interval_exchanges": 1,
    "min_event_exchanges": 2,
    "plan_confidence": 0.65,
    "b_context_length": 1_000_000,
    "plan_max_tokens": 2048,
    "summary_max_tokens": 8192,
    "warm_event_soft_limit": 5,
    "warm_token_high_water": 100_000,
    "warm_token_low_water": 60_000,
    "retain_latest_warm_events": 1,
    # v0.1.9 hierarchical tool-context compression
    "tool_result_soft_tokens": 8_000,
    "tool_result_hard_tokens": 20_000,
    "tool_chunk_tokens": 32_000,
    "tool_summary_max_tokens": 3_072,
    "tool_decision_confidence": 0.55,
    "tool_line_trigger": 1_200,
    "tool_repetition_trigger": 0.35,
    "checkpoint_after_tool_rounds": 6,
    "checkpoint_force_after_tool_rounds": 12,
    "protect_last_tool_rounds": 2,
    "checkpoint_max_tokens": 4_096,
    "checkpoint_confidence": 0.55,
    "fallback_excerpt_chars": 4_000,
    "max_reduce_group": 16,
    "max_tool_chunk_count": 64,
    "expand_default_chars": 4_000,
    "b_json_repair_attempts": 2,
    "b_request_timeout": 300,
    "b_structured_output": True,
    "b_disable_thinking": True,
    "background_enabled": True,
    "background_wait_seconds": 180,
    "background_failure_backoff_seconds": 20,
    "background_max_lag_exchanges": 24,
    "planner_safe_fraction": 0.80,
}


@dataclass(frozen=True)
class ModelConfig:
    base_url: str = ""
    model_id: str = ""
    display_name: str = ""
    provider: str = "custom"
    context_length: int = 262_144
    api_key: str = ""
    # None means the transport probe was inconclusive.  True/False are
    # durable capability attestations produced by the configurator.
    supports_vision: bool | None = None
    vision_probe_status: str = ""
    vision_probe_detail: str = ""


def _mapping(parent: dict[str, Any], key: str, path: str) -> dict[str, Any]:
    value = parent.setdefault(key, {})
    if not isinstance(value, dict):
        raise SystemExit(f"{path} must be a mapping")
    return value


def _clean_optional(value: str) -> str:
    return str(value or "").strip()


def _migrate_legacy_display_name(value: Any) -> Any:
    text = str(value or "")
    replacements = {
        "V": "B",
        "V model": "B model",
        "V Model": "B Model",
        "V 模型": "B 模型",
        "V 長上下文模型": "B 長上下文模型",
        "長上下文 V": "長上下文 B",
        "V 顯示": "B 顯示",
    }
    return replacements.get(text, text)


def apply_configuration(
    *,
    config_path: Path,
    a: ModelConfig,
    b: ModelConfig | None = None,
    v: ModelConfig | None = None,
    backup: bool = True,
) -> Path | None:
    """Merge LLM A.R. settings with atomic, backup-first writes.

    ``v`` is a source-compatibility alias for callers from 0.1.7 and older.
    New code must pass ``b``.
    """
    if b is None:
        b = v or ModelConfig(context_length=1_000_000)
    path = config_path.expanduser()
    path.parent.mkdir(parents=True, exist_ok=True)
    backup_path: Path | None = None
    if path.exists():
        data = yaml.safe_load(path.read_text(encoding="utf-8")) or {}
        if backup:
            stamp = datetime.now().strftime("%Y%m%d_%H%M%S")
            backup_path = path.with_name(path.name + f".before_ar_020_{stamp}.bak")
            shutil.copy2(path, backup_path)
    else:
        data = {}
    if not isinstance(data, dict):
        raise SystemExit("config.yaml root must be a mapping")

    context = _mapping(data, "context", "config.yaml context")
    context["engine"] = "llm_ar"
    settings = _mapping(context, "llm_ar", "config.yaml context.llm_ar")
    legacy_v_len = settings.pop("v_context_length", None)

    # Upgrade the exact 0.1.9 event-controller defaults that caused slow or
    # reasoning-heavy local B models to exhaust the final JSON budget.  User
    # values that differ from those old shipped defaults are preserved.
    legacy_event_defaults = {
        "scan_after_exchanges": 8,
        "scan_interval_exchanges": 3,
        "plan_max_tokens": 900,
        "summary_max_tokens": 4096,
    }
    upgraded_event_defaults = {
        "scan_after_exchanges": 4,
        "scan_interval_exchanges": 1,
        "plan_max_tokens": 2048,
        "summary_max_tokens": 8192,
    }
    prior_controller_version = str(settings.get("event_controller_version") or "").strip()
    if prior_controller_version not in {"2", "2.0", "0.2.8"}:
        for key, old_value in legacy_event_defaults.items():
            if key not in settings or settings.get(key) == old_value:
                settings[key] = upgraded_event_defaults[key]
    settings["event_controller_version"] = "0.2.8"

    for key, value in DEFAULTS.items():
        settings.setdefault(key, value)
    if b.base_url or b.model_id or b.display_name:
        settings["b_context_length"] = int(b.context_length)
    elif legacy_v_len is not None:
        try:
            settings["b_context_length"] = int(legacy_v_len)
        except (TypeError, ValueError):
            pass
    settings["model_roles"] = "A/R"
    # v0.2.9 gives live image ownership to LLM A.  LLM R remains a semantic
    # worker and is never selected as an implicit vision fallback.
    vision_policy = _mapping(settings, "vision_policy", "config.yaml context.llm_ar.vision_policy")
    vision_policy.setdefault("owner", "A")
    vision_policy.setdefault("prefer_native_a", True)
    vision_policy.setdefault("allow_dedicated_fallback", True)
    vision_policy.setdefault("allow_r_fallback", False)
    vision_policy.setdefault("block_unverified_implicit_fallback", True)
    vision_policy.setdefault("suppress_redundant_vision_tool_on_native_turn", True)

    agent_cfg = _mapping(data, "agent", "config.yaml agent")
    agent_cfg.setdefault("image_input_mode", "auto")

    compression = _mapping(data, "compression", "config.yaml compression")
    compression["enabled"] = True
    compression["in_place"] = True

    if a.base_url or a.model_id or a.display_name:
        model = _mapping(data, "model", "config.yaml model")
        if a.provider:
            model["provider"] = a.provider
        if a.model_id:
            model["default"] = a.model_id
            model["model"] = a.model_id
        if a.display_name:
            model["display_name"] = a.display_name
        if a.base_url:
            model["base_url"] = a.base_url.rstrip("/")
        if a.api_key:
            model["api_key"] = a.api_key
        model["context_length"] = int(a.context_length)
        model["ar_role"] = "A"
        model.setdefault("api_mode", "chat_completions")
        if a.supports_vision is not None:
            model["supports_vision"] = bool(a.supports_vision)
        if a.vision_probe_status or a.vision_probe_detail:
            model["vision_capability"] = {
                "status": a.vision_probe_status or ("verified" if a.supports_vision else "not_supported"),
                "supports_vision": a.supports_vision,
                "detail": a.vision_probe_detail,
                "method": "multimodal_transport_probe",
                "contract_version": "llm_ar.vision.v0.2.9",
            }

    auxiliary = _mapping(data, "auxiliary", "config.yaml auxiliary")
    bcfg = _mapping(auxiliary, "compression", "config.yaml auxiliary.compression")
    if "display_name" in bcfg:
        bcfg["display_name"] = _migrate_legacy_display_name(bcfg["display_name"])
    if b.base_url or b.model_id or b.display_name:
        if b.provider:
            bcfg["provider"] = b.provider
        if b.model_id:
            bcfg["model"] = b.model_id
        if b.display_name:
            bcfg["display_name"] = _migrate_legacy_display_name(b.display_name)
        if b.base_url:
            bcfg["base_url"] = b.base_url.rstrip("/")
        if b.api_key:
            bcfg["api_key"] = b.api_key
        bcfg["context_length"] = int(b.context_length)
        bcfg.setdefault("timeout", 300)
        bcfg.setdefault("api_mode", "chat_completions")
        if b.supports_vision is not None:
            bcfg["supports_vision"] = bool(b.supports_vision)
        if b.vision_probe_status or b.vision_probe_detail:
            bcfg["vision_capability"] = {
                "status": b.vision_probe_status or ("verified" if b.supports_vision else "not_supported"),
                "supports_vision": b.supports_vision,
                "detail": b.vision_probe_detail,
                "method": "multimodal_transport_probe",
                "contract_version": "llm_ar.vision.v0.2.9",
                "live_routing_owner": False,
            }
    bcfg["ar_role"] = "R"

    tmp = path.with_name(path.name + f".tmp-{os.getpid()}")
    tmp.write_text(yaml.safe_dump(data, allow_unicode=True, sort_keys=False), encoding="utf-8")
    os.replace(tmp, path)
    # LLM A.R. 0.3.4 resolves the live Runtime volume into byte thresholds
    # and provisions the bounded AUTHORITATIVE reserve.  This is independent
    # of whether A/R or embedding models are configured.
    resolve_policy_into_config(path, monitored_path=path.parent, create_reserve=True)
    return backup_path


def _env(primary: str, legacy: str, default: str = "") -> str:
    return os.getenv(primary, os.getenv(legacy, default))


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser()
    parser.add_argument("--config", type=Path, default=Path.home() / ".hermes" / "config.yaml")
    parser.add_argument("--a-base-url", default="")
    parser.add_argument("--a-model-id", "--a-model", dest="a_model_id", default="")
    parser.add_argument("--a-display-name", default="")
    parser.add_argument("--a-provider", default="custom")
    parser.add_argument("--a-context-length", type=int, default=262_144)
    parser.add_argument("--a-api-key", default="")
    parser.add_argument("--a-vision", choices=("auto", "yes", "no"), default="auto")
    parser.add_argument("--b-base-url", "--v-base-url", dest="b_base_url", default=_env("LLM_AR_B_BASE_URL", "LLM_AR_V_BASE_URL"))
    parser.add_argument("--b-model-id", "--b-model", "--v-model-id", "--v-model", dest="b_model_id", default=_env("LLM_AR_B_MODEL", "LLM_AR_V_MODEL"))
    parser.add_argument("--b-display-name", "--v-display-name", dest="b_display_name", default=_env("LLM_AR_B_DISPLAY_NAME", "LLM_AR_V_DISPLAY_NAME"))
    parser.add_argument("--b-provider", "--v-provider", dest="b_provider", default="custom")
    parser.add_argument("--b-context-length", "--v-context-length", dest="b_context_length", type=int, default=int(_env("LLM_AR_B_CONTEXT_LENGTH", "LLM_AR_V_CONTEXT_LENGTH", "1000000")))
    parser.add_argument("--b-api-key", "--v-api-key", dest="b_api_key", default=_env("LLM_AR_B_API_KEY", "LLM_AR_V_API_KEY"))
    parser.add_argument("--b-vision", "--r-vision", choices=("auto", "yes", "no"), default="auto")
    return parser


def main() -> int:
    args = build_parser().parse_args()
    a_vision = True if args.a_vision == "yes" else False if args.a_vision == "no" else None
    b_vision = True if args.b_vision == "yes" else False if args.b_vision == "no" else None
    a = ModelConfig(_clean_optional(args.a_base_url), _clean_optional(args.a_model_id), _clean_optional(args.a_display_name), _clean_optional(args.a_provider) or "custom", args.a_context_length, _clean_optional(args.a_api_key), a_vision, "manual" if a_vision is not None else "", "")
    b = ModelConfig(_clean_optional(args.b_base_url), _clean_optional(args.b_model_id), _clean_optional(args.b_display_name), _clean_optional(args.b_provider) or "custom", args.b_context_length, _clean_optional(args.b_api_key), b_vision, "manual" if b_vision is not None else "", "")
    backup_path = apply_configuration(config_path=args.config, a=a, b=b)
    if backup_path:
        print(f"Backup: {backup_path}")
    print(f"Enabled LLM A.R. A/R in: {args.config.expanduser()}")
    if not a.base_url or not a.model_id:
        print("LLM A endpoint/API model identifier is incomplete. Use LLM_AR.command -> 設定模型。")
    if not b.base_url or not b.model_id:
        print("LLM R endpoint/API model identifier is incomplete. Use LLM_AR.command -> 設定模型。")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
