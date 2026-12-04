#!/usr/bin/env bash
# ua-tool-license: PolyForm-Noncommercial-1.2.0
# Copyright (c) 2026 Jimmy Yang。本工具由 Jimmy Yang 編寫，納入 Universe Agent。授權：PolyForm Noncommercial 1.2.0。
set -euo pipefail
HERMES_HOME="${HERMES_HOME:-$HOME/.hermes}"
INSTALL_DIR="${HERMES_INSTALL_DIR:-$HERMES_HOME/hermes-agent}"
WORKSPACE="${HERMES_WORKSPACE:-$HOME/HermesWorkspace}"
PY="$INSTALL_DIR/venv/bin/python"
HERMES="$INSTALL_DIR/venv/bin/hermes"
CONFIG="$HERMES_HOME/config.yaml"
STATUS="$HERMES_HOME/.ar_model_setup_status.json"
fail=0
check() { local label="$1"; shift; if "$@" >/dev/null 2>&1; then echo "PASS: $label"; else echo "FAIL: $label"; fail=1; fi; }
check "受保護安裝目錄" test -d "$INSTALL_DIR"
check "Hermes 專用 Python" test -x "$PY"
check "Hermes CLI" test -x "$HERMES"
check "Runtime 資料可寫" test -w "$HERMES_HOME"
check "Workspace 可寫" test -w "$WORKSPACE"
if [ "${HERMES_LLM_AR_TEST_NO_SUDO:-0}" = "1" ]; then echo "INFO: 測試模式略過跨帳號權限探測";
elif test -w "$INSTALL_DIR"; then echo "FAIL: Runtime 不應能寫入受保護程式"; fail=1; else echo "PASS: Runtime 不可寫入受保護程式"; fi
if [ -f "$CONFIG" ]; then echo "PASS: config.yaml"; elif [ "${LLM_AR_DOCTOR_ALLOW_MISSING_CONFIG:-0}" = "1" ]; then echo "INFO: config.yaml 尚未建立"; else echo "FAIL: config.yaml"; fail=1; fi
if [ -x "$PY" ] && [ "${HERMES_LLM_AR_TEST_NO_SUDO:-0}" != "1" ]; then
    check "PyYAML" "$PY" -c 'import yaml'
    check "OpenAI SDK" "$PY" -c 'import openai'
    check "Telegram SDK 22.6" "$PY" -c 'import telegram; assert telegram.__version__ == "22.6"'
    check "Telegram Adapter 可建立" "$PY" -c 'from gateway.config import PlatformConfig; from plugins.platforms.telegram.adapter import TelegramAdapter, check_telegram_requirements; assert check_telegram_requirements(); TelegramAdapter(PlatformConfig(enabled=True, token="123456:TESTTOKEN", extra={}))'
    check "LLM A.R. Loader" "$PY" -c 'from plugins.context_engine import load_context_engine; e=load_context_engine("llm_ar"); assert e and e.name=="llm_ar"'
fi
if [ -x "$PY" ] && [ -f "$CONFIG" ]; then
    "$PY" - "$CONFIG" "$STATUS" <<'PY_DOCTOR_018' || fail=1
import json,sys,yaml
p,status=sys.argv[1:]
data=yaml.safe_load(open(p,encoding='utf-8')) or {}
ctx=data.get('context') or {}; model=data.get('model') or {}; b=((data.get('auxiliary') or {}).get('compression') or {})
print('CONFIG context.engine:',ctx.get('engine','<missing>'))
print('CONFIG A API ID:',model.get('default') or model.get('model') or '<pending>')
print('CONFIG A URL:',model.get('base_url') or '<pending>')
print('CONFIG B API ID:',b.get('model') or '<pending>')
print('CONFIG B URL:',b.get('base_url') or '<pending>')
print('CONFIG role schema:',((ctx.get('llm_ar') or {}).get('model_roles') or 'legacy'))
assert ctx.get('engine')=='llm_ar'
if __import__('pathlib').Path(status).exists():
    st=json.load(open(status,encoding='utf-8')); print('STATUS pending_roles:',','.join(st.get('pending_roles',[])) or 'none')
PY_DOCTOR_018
    set +e
    "$PY" "$INSTALL_DIR/tools/configure_llm_ar.py" --validate-config --config "$CONFIG" --timeout "${LLM_AR_DOCTOR_TIMEOUT:-30}"
    model_rc=$?
    set -e
    case "$model_rc" in
      0) echo "PASS: LLM A/R API model identifiers" ;;
      3) if [ "${LLM_AR_DOCTOR_ALLOW_PENDING_MODELS:-0}" = "1" ]; then echo "WARN: LLM A/R 至少一個角色仍待設定（安裝允許，未宣稱通過）"; else echo "FAIL: LLM A/R 至少一個角色仍待設定"; fail=1; fi ;;
      *) echo "FAIL: LLM A/R API model identifiers"; fail=1 ;;
    esac
fi
if [ -x "$PY" ] && [ -f "$CONFIG" ]; then
    "$PY" - "$CONFIG" <<'PY_PRESSURE_028' || fail=1
import sys,yaml
from llm_ar.storage_pressure import SOFT_WATERMARK,HARD_WATERMARK,snapshot
path=sys.argv[1]
data=yaml.safe_load(open(path,encoding='utf-8')) or {}
row=data.get('storage_pressure') or {}
assert abs(float(row.get('soft_watermark'))-SOFT_WATERMARK) < 1e-9
assert abs(float(row.get('hard_watermark'))-HARD_WATERMARK) < 1e-9
assert int(row.get('resolved_volume_total_bytes') or 0) > 0
assert int(row.get('soft_limit_bytes') or 0) > 0
assert int(row.get('hard_limit_bytes') or 0) > int(row.get('soft_limit_bytes') or 0)
current=snapshot(path)
print(f"PASS: Storage Pressure SOFT=70% HARD=85% level={current.level_name} hard_limit={current.hard_limit_bytes}")
PY_PRESSURE_028
fi
if [ -x "$PY" ] && [ -f "$CONFIG" ]; then
    set +e
    "$PY" - "$CONFIG" <<'PY_VECTOR_028'
import json,sys,yaml
from pathlib import Path
config=Path(sys.argv[1])
data=yaml.safe_load(config.read_text(encoding='utf-8')) or {}
name=(((data.get('context') or {}).get('llm_ar') or {}).get('embedding_profile') or 'default')
row=((data.get('embedding') or {}).get(name) or {})
if not row or not row.get('verified'):
    print('PASS: Vector RAG optional-disabled (embedding not configured)')
    raise SystemExit(0)
from llm_ar.embedding import EmbeddingProfile
from llm_ar.vector_index import VectorIndexManager
profile=EmbeddingProfile.from_mapping(name,row)
with VectorIndexManager(
    state_db_path=config.parent/'state.db',
    config_path=config,
    profile=profile,
) as manager:
    status=manager.status()
print('VECTOR_RAG:',json.dumps(status,ensure_ascii=False,sort_keys=True))
if status.get('status') not in {'READY','CATCHING_UP'}:
    raise SystemExit(2)
PY_VECTOR_028
    vector_rc=$?
    set -e
    if [ "$vector_rc" -eq 0 ]; then echo "PASS: Optional Vector RAG closure"; else echo "FAIL: Optional Vector RAG closure"; fail=1; fi
fi
printf 'LAYOUT install=%s\n' "$INSTALL_DIR"
printf 'LAYOUT runtime=%s\n' "$HERMES_HOME"
printf 'LAYOUT workspace=%s\n' "$WORKSPACE"
exit "$fail"
