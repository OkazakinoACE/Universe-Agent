#!/usr/bin/env python3
# ua-tool-license: PolyForm-Noncommercial-1.2.0
# Copyright (c) 2026 Jimmy Yang。本工具由 Jimmy Yang 編寫，納入 Universe Agent。授權：PolyForm Noncommercial 1.2.0。
"""Validation-first Hermes LLM A.R. A/R model configurator.

A and B are resolved, validated, saved, and rolled back independently.  The
0.1.7 "V" name was a typo; legacy V options/env/presets are accepted only as
migration aliases.  A and B may live on different hosts and ports.
"""
from __future__ import annotations

import argparse
import http.client
import json
import os
import re
import socket
import sys
import urllib.error
import urllib.request
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Callable, Iterable, Iterator
from urllib.parse import urlparse

import yaml

SCRIPT_ROOT = Path(__file__).resolve().parents[1]
if str(SCRIPT_ROOT) not in sys.path:
    sys.path.insert(0, str(SCRIPT_ROOT))
if str(SCRIPT_ROOT / "tools") not in sys.path:
    sys.path.insert(0, str(SCRIPT_ROOT / "tools"))

from enable_llm_ar import ModelConfig, apply_configuration
from llm_ar.storage_pressure import (
    SOFT_WATERMARK, HARD_WATERMARK, EMERGENCY_WATERMARK,
    resolve_policy_into_config, snapshot as storage_pressure_snapshot,
)

DEFAULT_PRESET_FILE = SCRIPT_ROOT / "LLM_AR_SERVER_PRESETS.json"
DEFAULT_LOCAL_HOST = "127.0.0.1"
STATUS_NAME = ".ar_model_setup_status.json"
LEGACY_DEFERRED_NAME = ".ar_model_setup_deferred"
URL_RE = re.compile(r"https?://[^\s\u3000]+", re.IGNORECASE)
HOST_RE = re.compile(r"^(?:[A-Za-z0-9._-]+|\[[0-9a-fA-F:]+\])(?::\d{1,5})?(?:/.*)?$")


@dataclass(frozen=True)
class ProbeResult:
    ok: bool
    status: int | None
    detail: str


@dataclass(frozen=True)
class ResolvedRole:
    config: ModelConfig
    source: str


@dataclass(frozen=True)
class VisionProbeResult:
    supports_vision: bool | None
    status: int | None
    detail: str


def _env(primary: str, legacy: str = "", default: str = "") -> str:
    if primary in os.environ:
        return os.environ[primary]
    if legacy and legacy in os.environ:
        return os.environ[legacy]
    return default


def _strip_url_punctuation(value: str) -> str:
    return value.rstrip("，。；;、）)]}>\"'\u3000")


def normalize_url(value: str, *, default: str = "", default_port: int | None = None) -> str:
    raw = str(value or "").replace("\x00", "").strip() or str(default or "").strip()
    match = URL_RE.search(raw)
    if match:
        raw = _strip_url_punctuation(match.group(0))
    else:
        compact = raw.splitlines()[-1].strip() if raw else ""
        for label in ("Base URL:", "Base URL：", "A 位址：", "B 位址：", "V Base URL："):
            compact = compact.removeprefix(label).strip()
        if HOST_RE.match(compact):
            raw = f"http://{compact}"
        else:
            raise ValueError(f"找不到有效網址：{value!r}")
    parsed = urlparse(raw)
    if parsed.scheme not in {"http", "https"} or not parsed.hostname:
        raise ValueError(f"無效的 Base URL：{raw}")
    port = parsed.port or default_port
    host = f"[{parsed.hostname}]" if ":" in parsed.hostname and not parsed.hostname.startswith("[") else parsed.hostname
    netloc = f"{host}:{port}" if parsed.port is None and port is not None else parsed.netloc
    path = parsed.path.rstrip("/")
    if not path or path == "/":
        path = "/v1"
    elif not path.endswith("/v1"):
        idx = path.find("/v1")
        path = path[:idx + 3] if idx >= 0 else path + "/v1"
    return f"{parsed.scheme}://{netloc}{path}"


def base_host(base_url: str) -> str:
    try:
        return str(urlparse(base_url).hostname or "")
    except ValueError:
        return ""


def base_port(base_url: str) -> int | None:
    try:
        return urlparse(base_url).port
    except ValueError:
        return None


def _request_json(url: str, *, method: str = "GET", payload: dict[str, Any] | None = None, api_key: str = "", timeout: float = 15.0) -> tuple[int, Any, str]:
    body = None
    headers = {"Accept": "application/json"}
    if payload is not None:
        body = json.dumps(payload, ensure_ascii=False).encode("utf-8")
        headers["Content-Type"] = "application/json"
    if api_key:
        headers["Authorization"] = f"Bearer {api_key}"
    req = urllib.request.Request(url, data=body, headers=headers, method=method)
    try:
        with urllib.request.urlopen(req, timeout=timeout) as response:
            raw = response.read().decode("utf-8", "replace")
            try: obj = json.loads(raw) if raw else {}
            except json.JSONDecodeError: obj = None
            return int(response.status), obj, raw
    except urllib.error.HTTPError as exc:
        raw = exc.read().decode("utf-8", "replace")
        try: obj = json.loads(raw) if raw else {}
        except json.JSONDecodeError: obj = None
        return int(exc.code), obj, raw


def _safe_request_json(*args: Any, **kwargs: Any) -> tuple[int | None, Any, str]:
    try:
        return _request_json(*args, **kwargs)
    except (OSError, TimeoutError, socket.timeout, urllib.error.URLError, ValueError, http.client.InvalidURL, http.client.HTTPException) as exc:
        return None, None, str(exc)


def _walk_candidate_strings(value: Any, *, key: str = "") -> Iterator[tuple[str, str]]:
    if isinstance(value, dict):
        for child_key, child in value.items():
            yield from _walk_candidate_strings(child, key=str(child_key))
    elif isinstance(value, list):
        for child in value:
            yield from _walk_candidate_strings(child, key=key)
    elif isinstance(value, str) and value.strip():
        yield key.lower(), value.strip()


def _dedupe(values: Iterable[str]) -> list[str]:
    out: list[str] = []
    seen: set[str] = set()
    for value in values:
        item = str(value or "").strip()
        if item and item not in seen:
            seen.add(item); out.append(item)
    return out


def discover_model_ids(base_url: str, *, api_key: str = "", timeout: float = 8.0) -> list[str]:
    candidates: list[str] = []
    root = base_url.rsplit("/v1", 1)[0].rstrip("/")
    for url, is_models in ((base_url.rstrip("/") + "/models", True), (root + "/health", False)):
        status, obj, _ = _safe_request_json(url, api_key=api_key, timeout=timeout)
        if status is None or not 200 <= status < 300:
            continue
        if is_models and isinstance(obj, dict):
            for item in obj.get("data", []):
                if isinstance(item, dict):
                    mid = str(item.get("id") or item.get("model") or "").strip()
                    if mid: candidates.append(mid)
        for key, value in _walk_candidate_strings(obj):
            if key in {"model_path", "model", "model_id", "active_model", "loaded_model", "path", "id"}:
                candidates.append(value)
    return sorted(_dedupe(candidates), key=lambda x: (not x.startswith("/"), len(x)))


def endpoint_reachable(base_url: str, *, api_key: str = "", timeout: float = 3.0) -> bool:
    root = base_url.rsplit("/v1", 1)[0].rstrip("/")
    for url in (root + "/health", base_url.rstrip("/") + "/models"):
        status, _, _ = _safe_request_json(url, api_key=api_key, timeout=timeout)
        if status is not None:
            return True
    return False


def _extract_error_detail(obj: Any, raw: str) -> str:
    if isinstance(obj, dict):
        detail = obj.get("detail") or obj.get("error") or obj.get("message")
        if isinstance(detail, dict):
            detail = detail.get("message") or json.dumps(detail, ensure_ascii=False)
        if detail: return str(detail)
    return (raw or "unknown server error").strip()[:2000]


def probe_model(base_url: str, model_id: str, *, api_key: str = "", timeout: float = 120.0) -> ProbeResult:
    payload = {"model": model_id, "messages": [{"role": "user", "content": "Reply with exactly: OK"}], "max_tokens": 2, "temperature": 0, "stream": False}
    status, obj, raw = _safe_request_json(base_url.rstrip("/") + "/chat/completions", method="POST", payload=payload, api_key=api_key, timeout=timeout)
    if status is None: return ProbeResult(False, None, raw or "connection failed")
    if 200 <= status < 300 and isinstance(obj, dict) and isinstance(obj.get("choices"), list):
        return ProbeResult(True, status, "chat completion accepted")
    return ProbeResult(False, status, _extract_error_detail(obj, raw))


# A tiny valid 1x1 PNG.  The probe tests the actual OpenAI-compatible
# multimodal transport shape instead of guessing from the model name.
_TINY_PNG_DATA_URL = (
    "data:image/png;base64,"
    "iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAQAAAC1HAwCAAAAC0lEQVR42mP8/x8AAusB9WlL0ZAAAAAASUVORK5CYII="
)


def probe_vision_model(base_url: str, model_id: str, *, api_key: str = "", timeout: float = 120.0) -> VisionProbeResult:
    payload = {
        "model": model_id,
        "messages": [{
            "role": "user",
            "content": [
                {"type": "text", "text": "A one-pixel image is attached. Reply with VISION_OK."},
                {"type": "image_url", "image_url": {"url": _TINY_PNG_DATA_URL}},
            ],
        }],
        "max_tokens": 8,
        "temperature": 0,
        "stream": False,
    }
    status, obj, raw = _safe_request_json(
        base_url.rstrip("/") + "/chat/completions", method="POST", payload=payload,
        api_key=api_key, timeout=timeout,
    )
    if status is None:
        return VisionProbeResult(None, None, raw or "vision probe connection failed")
    if 200 <= status < 300 and isinstance(obj, dict) and isinstance(obj.get("choices"), list):
        return VisionProbeResult(True, status, "multimodal chat completion accepted")
    detail = _extract_error_detail(obj, raw)
    lowered = detail.lower()
    unsupported_terms = (
        "image is not supported", "images are not supported", "vision not supported",
        "multimodal not supported", "unsupported content type", "unsupported image",
        "text-only", "does not support image", "image_url is not supported",
    )
    if any(term in lowered for term in unsupported_terms) or status in {400, 404, 415, 422}:
        return VisionProbeResult(False, status, detail)
    return VisionProbeResult(None, status, detail)


def _vision_override(value: str, detected: VisionProbeResult) -> VisionProbeResult:
    value = str(value or "auto").strip().lower()
    if value == "yes":
        return VisionProbeResult(True, detected.status, "manually declared vision-capable")
    if value == "no":
        return VisionProbeResult(False, detected.status, "manually declared text-only")
    return detected


def _vision_label(result: VisionProbeResult) -> str:
    if result.supports_vision is True:
        return "PASS（原生視覺）"
    if result.supports_vision is False:
        return "NO（文字模型）"
    return "UNKNOWN（不會自動繞到 LLM R）"


def _load_config(path: Path) -> dict[str, Any]:
    if not path.exists(): return {}
    try: data = yaml.safe_load(path.read_text(encoding="utf-8")) or {}
    except (OSError, yaml.YAMLError): return {}
    return data if isinstance(data, dict) else {}


def _nested_mapping(data: dict[str, Any], *keys: str) -> dict[str, Any]:
    value: Any = data
    for key in keys:
        if not isinstance(value, dict): return {}
        value = value.get(key)
    return value if isinstance(value, dict) else {}


def _existing_role_values(existing: dict[str, Any]) -> tuple[dict[str, Any], dict[str, Any]]:
    return _nested_mapping(existing, "model"), _nested_mapping(existing, "auxiliary", "compression")


def _load_presets(path: Path) -> list[dict[str, Any]]:
    try: data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError): return []
    profiles = data.get("profiles", []) if isinstance(data, dict) else []
    return [x for x in profiles if isinstance(x, dict)]


def _preset_role(profile: dict[str, Any], role_key: str) -> dict[str, Any]:
    roles = profile.get("roles", {})
    if not isinstance(roles, dict): return {}
    role = roles.get(role_key)
    if role is None and role_key == "B":
        role = roles.get("V")  # 0.1.7 typo migration only
    return role if isinstance(role, dict) else {}


def _matching_preset_role(profiles: list[dict[str, Any]], base_url: str, role_key: str) -> list[tuple[str, str, str]]:
    host, port = base_host(base_url), base_port(base_url)
    result=[]
    for profile in profiles:
        hosts=[str(v) for v in profile.get("hosts", [])]
        role=_preset_role(profile, role_key)
        role_port=int(role.get("port") or 0)
        if (not hosts or host in hosts) and (not role_port or role_port == port):
            mid=str(role.get("model_id") or "").strip()
            if mid: result.append((mid, str(role.get("display_name") or "").strip(), str(profile.get("name") or "preset")))
    return result


def public_role(role: str) -> str:
    return "R" if role == "B" else role


def public_roles(roles: list[str]) -> list[str]:
    return [public_role(role) for role in roles]


def default_display_name(model_id: str) -> str:
    value=str(model_id or "").rstrip("/")
    return value.split("/")[-1] if value else ""


def _role_candidates(*, base_url: str, role_key: str, explicit_id: str, existing_id: str, display_name: str, profiles: list[dict[str, Any]], api_key: str) -> list[tuple[str,str,str]]:
    result=[]
    if explicit_id: result.append((explicit_id, display_name, "explicit"))
    result.extend(_matching_preset_role(profiles, base_url, role_key))
    for value in discover_model_ids(base_url, api_key=api_key):
        result.append((value, display_name or default_display_name(value), "server discovery"))
    if existing_id: result.append((existing_id, display_name or default_display_name(existing_id), "existing config"))
    out=[]; seen=set()
    for mid, shown, source in result:
        if mid and mid not in seen:
            seen.add(mid); out.append((mid, shown or default_display_name(mid), source))
    return out


def resolve_role(*, role_label: str, role_key: str, base_url: str, explicit_id: str, existing_id: str, display_name: str, profiles: list[dict[str, Any]], api_key: str, timeout: float, context_length: int, vision_mode: str = "auto", verbose: bool=True) -> ResolvedRole | None:
    if verbose: print(f"正在辨識 {role_label}：{base_url}")
    if not endpoint_reachable(base_url, api_key=api_key, timeout=min(timeout, 3.0)):
        if verbose: print(f"  {role_label} Server 無回應。")
        return None
    candidates=_role_candidates(base_url=base_url, role_key=role_key, explicit_id=explicit_id, existing_id=existing_id, display_name=display_name, profiles=profiles, api_key=api_key)
    if not candidates:
        if verbose: print("  Server 可連線，但未公布 model ID；請使用進階設定輸入 Server 實際接受的 model ID。")
        return None
    last=""
    for mid, shown, source in candidates:
        if verbose: print(f"  測試：{default_display_name(mid)}（{source}）")
        result=probe_model(base_url, mid, api_key=api_key, timeout=timeout)
        if result.ok:
            vision = _vision_override(vision_mode, probe_vision_model(base_url, mid, api_key=api_key, timeout=timeout))
            if verbose:
                print(f"  PASS：{role_label}")
                print(f"  視覺能力：{_vision_label(vision)}")
                if vision.detail and vision.supports_vision is not True:
                    print("  視覺探測：" + vision.detail.replace("\n", " ")[:300])
            return ResolvedRole(
                ModelConfig(base_url, mid, shown, "custom", context_length, api_key,
                            vision.supports_vision,
                            "verified" if vision.supports_vision is True else "not_supported" if vision.supports_vision is False else "unknown",
                            vision.detail),
                source,
            )
        last=result.detail
    if verbose:
        print(f"  FAIL：{role_label} 沒有候選值通過 Chat API。")
        if last: print("  Server 回覆："+last.replace("\n"," ")[:500])
    return None


def _candidate_urls(role: str, args: argparse.Namespace, existing_cfg: dict[str, Any], profiles: list[dict[str, Any]]) -> list[str]:
    role_l=role.lower(); port=getattr(args, f"{role_l}_port")
    explicit=getattr(args, f"{role_l}_base_url")
    values=[]
    if explicit:
        values.append(normalize_url(explicit, default_port=port))
    old=str(existing_cfg.get("base_url") or "")
    if old:
        try: values.append(normalize_url(old, default_port=port))
        except ValueError: pass
    role_host=getattr(args, f"{role_l}_host")
    if role_host: values.append(normalize_url(role_host, default_port=port))
    if args.server_host: values.append(normalize_url(args.server_host, default_port=port))
    for profile in profiles:
        pr=_preset_role(profile, role)
        pport=int(pr.get("port") or port)
        for host in profile.get("hosts", []):
            try: values.append(normalize_url(str(host), default_port=pport))
            except ValueError: pass
    values.append(normalize_url(DEFAULT_LOCAL_HOST, default_port=port))
    return _dedupe(values)


def auto_configure(args: argparse.Namespace, existing: dict[str, Any]) -> tuple[ModelConfig | None, ModelConfig | None]:
    profiles=_load_presets(args.preset_file)
    acfg, bcfg=_existing_role_values(existing)
    print("\n=== LLM A.R. A/R 自動設定 ===")
    print("你不需要輸入模型路徑；LLM A 與 LLM R 會獨立尋找、獨立驗證，且可位於不同主機。\n")
    found: dict[str, ModelConfig | None]={"A":None,"B":None}
    for role, cfg in (("A",acfg),("B",bcfg)):
        if args.role not in ("both", role.lower()):
            continue
        rl=role.lower()
        existing_id=str(cfg.get("default") or cfg.get("model") or "").strip() if role=="A" else str(cfg.get("model") or "").strip()
        for url in _candidate_urls(role,args,cfg,profiles):
            resolved=resolve_role(role_label=("LLM A 主模型" if role=="A" else "LLM R 語意模型"), role_key=role, base_url=url, explicit_id=getattr(args,f"{rl}_model_id"), existing_id=existing_id, display_name=getattr(args,f"{rl}_display_name") or str(cfg.get("display_name") or ""), profiles=profiles, api_key=getattr(args,f"{rl}_api_key") or str(cfg.get("api_key") or ""), timeout=args.timeout, context_length=getattr(args,f"{rl}_context_length"), vision_mode=getattr(args,f"{rl}_vision"))
            if resolved:
                found[role]=resolved.config; break
    return found["A"], found["B"]


def prompt_value(label: str, default: str="", *, input_fn: Callable[[str],str]=input) -> str:
    suffix=f" [{default}]" if default else ""
    try: value=input_fn(f"{label}{suffix}: ").strip()
    except EOFError: return default
    return value or default


def interactive_role(*, role: str, base_url_default: str, model_id_default: str, display_name_default: str, api_key: str, timeout: float, input_fn: Callable[[str],str]=input, context_length: int | None=None, vision_mode: str = "auto") -> ModelConfig:
    while True:
        try: base_url=normalize_url(prompt_value(f"{role} Base URL",base_url_default,input_fn=input_fn))
        except ValueError as exc: print(f"錯誤：{exc}"); continue
        break
    discovered=discover_model_ids(base_url,api_key=api_key)
    if not model_id_default and len(discovered)==1: model_id_default=discovered[0]
    while True:
        mid=prompt_value(f"{role} API model ID",model_id_default,input_fn=input_fn).strip()
        if not mid: print("錯誤：model ID 不可為空。"); continue
        result=probe_model(base_url,mid,api_key=api_key,timeout=timeout)
        if result.ok: break
        print(f"驗證失敗：{result.detail[:500]}"); model_id_default=mid
    shown=prompt_value(f"{role} 顯示名稱",display_name_default or default_display_name(mid),input_fn=input_fn)
    length=context_length or (262_144 if role.startswith("A") else 1_000_000)
    vision = _vision_override(vision_mode, probe_vision_model(base_url, mid, api_key=api_key, timeout=timeout))
    print(f"視覺能力：{_vision_label(vision)}")
    return ModelConfig(base_url,mid,shown,"custom",length,api_key,vision.supports_vision,
                       "verified" if vision.supports_vision is True else "not_supported" if vision.supports_vision is False else "unknown",
                       vision.detail)

advanced_interactive_role = interactive_role


def _existing_vision_value(cfg: dict[str, Any]) -> bool | None:
    raw = cfg.get("supports_vision")
    if isinstance(raw, bool):
        return raw
    if isinstance(raw, str) and raw.strip().lower() in {"true", "yes", "1", "on"}:
        return True
    if isinstance(raw, str) and raw.strip().lower() in {"false", "no", "0", "off"}:
        return False
    return None


def _role_from_existing_or_args(role: str, args: argparse.Namespace, cfg: dict[str, Any]) -> ModelConfig:
    rl=role.lower(); port=getattr(args,f"{rl}_port")
    base_raw=getattr(args,f"{rl}_base_url") or str(cfg.get("base_url") or "")
    base=normalize_url(base_raw, default=f"http://{DEFAULT_LOCAL_HOST}:{port}/v1", default_port=port) if base_raw or getattr(args,f"{rl}_model_id") else ""
    mid=getattr(args,f"{rl}_model_id") or (str(cfg.get("default") or cfg.get("model") or "") if role=="A" else str(cfg.get("model") or ""))
    vision_mode = getattr(args, f"{rl}_vision")
    existing_vision = _existing_vision_value(cfg)
    declared = True if vision_mode == "yes" else False if vision_mode == "no" else existing_vision
    return ModelConfig(base,mid.strip(),getattr(args,f"{rl}_display_name") or str(cfg.get("display_name") or ""),"custom",getattr(args,f"{rl}_context_length"),getattr(args,f"{rl}_api_key") or str(cfg.get("api_key") or ""),declared, "existing_or_manual" if declared is not None else "", "")


def _attest_model_vision(cfg: ModelConfig, vision_mode: str, timeout: float) -> ModelConfig:
    if not cfg.base_url or not cfg.model_id:
        return cfg
    vision = _vision_override(
        vision_mode,
        probe_vision_model(cfg.base_url, cfg.model_id, api_key=cfg.api_key, timeout=timeout),
    )
    return ModelConfig(
        cfg.base_url, cfg.model_id, cfg.display_name, cfg.provider, cfg.context_length, cfg.api_key,
        vision.supports_vision,
        "verified" if vision.supports_vision is True else "not_supported" if vision.supports_vision is False else "unknown",
        vision.detail,
    )


def _validate_roles(a: ModelConfig, b: ModelConfig, timeout: float, target: str="both") -> tuple[list[str],list[str]]:
    errors=[]; missing=[]
    for label,cfg in (("A",a),("B",b)):
        if target not in ("both",label.lower()): continue
        if not cfg.base_url or not cfg.model_id:
            missing.append(label); continue
        result=probe_model(cfg.base_url,cfg.model_id,api_key=cfg.api_key,timeout=timeout)
        shown = public_role(label)
        if result.ok:
            vision = probe_vision_model(cfg.base_url, cfg.model_id, api_key=cfg.api_key, timeout=timeout)
            print(f"PASS: {shown} {cfg.base_url} model={cfg.model_id} vision={_vision_label(vision)}")
        else: errors.append(f"{shown}: HTTP {result.status if result.status is not None else '--'}: {result.detail}")
    return errors,missing


def _write_status(path: Path, pending: list[str], configured: list[str], detail: str="") -> None:
    status={"schema":"llm_ar.model_setup.v0.2.8","official_roles":["A","R"],"pending_roles":public_roles(pending),"configured_roles":public_roles(configured),"legacy_b_v_compatible":True,"detail":detail}
    sp=path.parent/STATUS_NAME
    sp.write_text(json.dumps(status,ensure_ascii=False,indent=2)+"\n",encoding="utf-8")
    (path.parent/LEGACY_DEFERRED_NAME).unlink(missing_ok=True)


def _configured_roles(path: Path) -> list[str]:
    data=_load_config(path); a,b=_existing_role_values(data); out=[]
    if (a.get("default") or a.get("model")) and a.get("base_url"): out.append("A")
    if b.get("model") and b.get("base_url"): out.append("B")
    return out


def _defer(path: Path, args: argparse.Namespace) -> int:
    apply_configuration(config_path=path,a=ModelConfig(),b=ModelConfig(context_length=args.b_context_length))
    configured=_configured_roles(path); pending=[r for r in ("A","B") if r not in configured]
    _write_status(path,pending,configured,"Servers unavailable during install; configure later.")
    print("Hermes LLM A.R. 已安裝；LLM A/R 未完成的角色已標記為待設定，不會偽裝成驗證通過。")
    return 0


def _configure_storage_pressure(path: Path) -> dict[str, Any]:
    policy = resolve_policy_into_config(path, monitored_path=path.parent, create_reserve=True)
    current = storage_pressure_snapshot(path)
    print(
        "Storage Pressure："
        f"SOFT={policy['soft_watermark']:.0%} "
        f"HARD={policy['hard_watermark']:.0%} "
        f"EMERGENCY={policy['emergency_watermark']:.0%}"
    )
    print(
        "Volume 配額："
        f"total={current.total_bytes} "
        f"soft_limit={current.soft_limit_bytes} "
        f"hard_limit={current.hard_limit_bytes} "
        f"reserve={current.authoritative_reserve_bytes}"
    )
    return policy


def build_parser() -> argparse.ArgumentParser:
    p=argparse.ArgumentParser()
    p.add_argument("--config",type=Path,default=Path.home()/".hermes"/"config.yaml")
    p.add_argument("--preset-file",type=Path,default=DEFAULT_PRESET_FILE)
    p.add_argument("--auto",action="store_true")
    p.add_argument("--advanced",action="store_true")
    p.add_argument("--non-interactive",action="store_true")
    p.add_argument("--allow-unverified",action="store_true")
    p.add_argument("--defer-model-setup",action="store_true")
    p.add_argument("--validate-config",action="store_true")
    p.add_argument("--role",choices=("both","a","b"),default="both")
    p.add_argument("--timeout",type=float,default=120.0)
    p.add_argument("--server-host",default=os.getenv("LLM_AR_SERVER_HOST",""))
    p.add_argument("--a-host",default=os.getenv("LLM_AR_A_HOST",""))
    p.add_argument("--b-host","--v-host",dest="b_host",default=_env("LLM_AR_B_HOST","LLM_AR_V_HOST"))
    p.add_argument("--a-port",type=int,default=int(os.getenv("LLM_AR_A_PORT","8766")))
    p.add_argument("--b-port","--v-port",dest="b_port",type=int,default=int(_env("LLM_AR_B_PORT","LLM_AR_V_PORT","8767")))
    p.add_argument("--a-base-url",default=os.getenv("LLM_AR_A_BASE_URL",""))
    p.add_argument("--a-model-id","--a-model",dest="a_model_id",default=os.getenv("LLM_AR_A_MODEL",""))
    p.add_argument("--a-display-name",default=os.getenv("LLM_AR_A_DISPLAY_NAME",""))
    p.add_argument("--a-context-length",type=int,default=int(os.getenv("LLM_AR_A_CONTEXT_LENGTH","262144")))
    p.add_argument("--a-api-key",default=os.getenv("LLM_AR_A_API_KEY",""))
    p.add_argument("--a-vision",choices=("auto","yes","no"),default=os.getenv("LLM_AR_A_VISION","auto"))
    p.add_argument("--b-base-url","--v-base-url",dest="b_base_url",default=_env("LLM_AR_B_BASE_URL","LLM_AR_V_BASE_URL"))
    p.add_argument("--b-model-id","--b-model","--v-model-id","--v-model",dest="b_model_id",default=_env("LLM_AR_B_MODEL","LLM_AR_V_MODEL"))
    p.add_argument("--b-display-name","--v-display-name",dest="b_display_name",default=_env("LLM_AR_B_DISPLAY_NAME","LLM_AR_V_DISPLAY_NAME"))
    p.add_argument("--b-context-length","--v-context-length",dest="b_context_length",type=int,default=int(_env("LLM_AR_B_CONTEXT_LENGTH","LLM_AR_V_CONTEXT_LENGTH","1000000")))
    p.add_argument("--b-api-key","--v-api-key",dest="b_api_key",default=_env("LLM_AR_B_API_KEY","LLM_AR_V_API_KEY"))
    p.add_argument("--b-vision","--r-vision",dest="b_vision",choices=("auto","yes","no"),default=_env("LLM_AR_B_VISION","LLM_AR_R_VISION","auto"))
    return p


def main() -> int:
    args=build_parser().parse_args(); path=args.config.expanduser(); existing=_load_config(path); acfg,bcfg=_existing_role_values(existing)
    if args.defer_model_setup: return _defer(path,args)
    if args.validate_config:
        a=_role_from_existing_or_args("A",args,acfg); b=_role_from_existing_or_args("B",args,bcfg)
        # U1-b2 (Jimmy 21:42): A is the only required role. When no R is wired
        # at all — auxiliary.compression absent/empty, or model_roles declares
        # A only — validation passes with R reported as INFO ("A compresses by
        # itself"). R configured but unreachable still FAILs; R configured but
        # missing its model id still reports PENDING.
        roles_raw = str(_nested_mapping(existing, "context", "llm_ar").get("model_roles") or "").upper()
        r_wired = bool(bcfg.get("base_url") or bcfg.get("model"))
        a_only = (not r_wired) or roles_raw.strip() in {"A", "A/"}
        errors,missing=_validate_roles(a,b,args.timeout,"both" if not a_only else "a")
        for e in errors: print(f"FAIL: {e}",file=sys.stderr)
        for r in missing: print(f"PENDING: {public_role(r)} missing Base URL or API model identifier",file=sys.stderr)
        if a_only:
            print("INFO: R：未接，由 A 自行壓縮（model_roles=A 或無 auxiliary.compression）")
        try:
            current = storage_pressure_snapshot(path)
            print(
                f"PASS: Storage Pressure SOFT={SOFT_WATERMARK:.0%} "
                f"HARD={HARD_WATERMARK:.0%} level={current.level_name}"
            )
        except Exception as exc:
            print(f"FAIL: Storage Pressure config: {exc}", file=sys.stderr)
            return 4
        if errors: return 2
        if missing: return 3
        return 0

    a: ModelConfig | None=None; b: ModelConfig | None=None
    explicit=bool(args.a_model_id or args.b_model_id)
    if args.non_interactive and explicit:
        cand_a=_role_from_existing_or_args("A",args,acfg); cand_b=_role_from_existing_or_args("B",args,bcfg)
        for role,cand in (("A",cand_a),("B",cand_b)):
            if args.role not in ("both",role.lower()): continue
            errors,missing=_validate_roles(cand_a if role=="A" else ModelConfig(), cand_b if role=="B" else ModelConfig(), args.timeout, role.lower())
            if not errors and not missing:
                cand = _attest_model_vision(cand, getattr(args, f"{role.lower()}_vision"), args.timeout)
                if role=="A": a=cand
                else: b=cand
            elif args.allow_unverified and cand.base_url and cand.model_id:
                if role=="A": a=cand
                else: b=cand
            else:
                for e in errors: print(e,file=sys.stderr)
    elif args.advanced:
        if args.role in ("both","a"):
            a=interactive_role(role="LLM A 主模型",base_url_default=str(acfg.get("base_url") or f"http://{DEFAULT_LOCAL_HOST}:{args.a_port}/v1"),model_id_default=str(acfg.get("default") or acfg.get("model") or ""),display_name_default=str(acfg.get("display_name") or ""),api_key=args.a_api_key,timeout=args.timeout,context_length=args.a_context_length,vision_mode=args.a_vision)
        if args.role in ("both","b"):
            b=interactive_role(role="LLM R 語意模型",base_url_default=str(bcfg.get("base_url") or f"http://{DEFAULT_LOCAL_HOST}:{args.b_port}/v1"),model_id_default=str(bcfg.get("model") or ""),display_name_default=str(bcfg.get("display_name") or ""),api_key=args.b_api_key,timeout=args.timeout,context_length=args.b_context_length,vision_mode=args.b_vision)
    else:
        a,b=auto_configure(args,existing)
        if not args.non_interactive:
            if args.role in ("both","a") and a is None:
                print("\nA 尚未自動完成；可輸入 A Server 的 Base URL。")
                raw=prompt_value("A Base URL",args.a_base_url or f"http://{DEFAULT_LOCAL_HOST}:{args.a_port}/v1")
                args.a_base_url=raw; a,_=auto_configure(argparse.Namespace(**{**vars(args),"role":"a"}),existing)
            if args.role in ("both","b") and b is None:
                print("\nLLM R 尚未自動完成；可輸入 LLM R Server 的 Base URL。")
                raw=prompt_value("LLM R Base URL",args.b_base_url or f"http://{DEFAULT_LOCAL_HOST}:{args.b_port}/v1")
                args.b_base_url=raw; _,b=auto_configure(argparse.Namespace(**{**vars(args),"role":"b"}),existing)

    successes=[]
    if a: successes.append("A")
    if b: successes.append("B")
    if successes:
        backup=apply_configuration(config_path=path,a=a or ModelConfig(),b=b or ModelConfig(context_length=args.b_context_length))
        if backup: print(f"原設定備份：{backup}")
    configured=_configured_roles(path); pending=[r for r in ("A","B") if r not in configured]
    _write_status(path,pending,configured,"Independent LLM A/R validation; rerun only the pending role if needed.")
    print("\n============================================================")
    print("LLM A.R. A/R 設定結果")
    print("============================================================")
    print("已驗證並寫入："+(", ".join(public_roles(successes)) if successes else "無"))
    print("目前已具備設定："+(", ".join(public_roles(configured)) if configured else "無"))
    print("待設定："+(", ".join(public_roles(pending)) if pending else "無"))
    if a: print(f"LLM A：{a.display_name} · {a.base_url} · 視覺={a.supports_vision}")
    if b: print(f"LLM R：{b.display_name} · {b.base_url} · 視覺紀錄={b.supports_vision}（不作隱式路由）")
    _configure_storage_pressure(path)
    requested=[r.upper() for r in (("a","b") if args.role=="both" else (args.role,))]
    unresolved=[r for r in requested if r not in successes and r not in configured]
    if not unresolved: return 0
    return 3 if successes or configured else 2


if __name__ == "__main__":
    raise SystemExit(main())
