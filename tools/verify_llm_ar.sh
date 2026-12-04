#!/usr/bin/env bash
# ua-tool-license: PolyForm-Noncommercial-1.2.0
# Copyright (c) 2026 Jimmy Yang。本工具由 Jimmy Yang 編寫，納入 Universe Agent。授權：PolyForm Noncommercial 1.2.0。
set -euo pipefail
ROOT="$(cd "$(dirname "$0")/.." && pwd)"; fail=0
MANIFEST="${LLM_AR_INSTALL_MANIFEST:-/Library/Application Support/HermesAgent/LLM-AR-State/install.plist}"
pass(){ echo "PASS: $*"; }; bad(){ echo "FAIL: $*"; fail=1; }

[ -f "$ROOT/LLM_AR_MANIFEST.json" ] && pass "套件 manifest" || bad "套件 manifest"
[ -x "$ROOT/LLM_AR.command" ] && pass "統一選單入口" || bad "統一選單入口"
command_count="$(find "$ROOT" -maxdepth 1 -type f -name '*.command' | wc -l | tr -d ' ')"
[ "$command_count" = "1" ] && pass "根目錄只有一個 .command 入口" || bad "根目錄 .command 入口數量=$command_count"
grep -q 'hermes ar menu' "$ROOT/LLM_AR.command" && pass "macOS 薄殼入口" || bad "macOS 薄殼入口"
PY="$ROOT/.venv/bin/python"; [ -x "$PY" ] || PY="$ROOT/venv/bin/python"; [ -x "$PY" ] || PY=python3
"$PY" - "$ROOT" <<'PY_VERSION' && pass "LLM A.R. 版本身分一致" || bad "版本身分"
import json,sys
from pathlib import Path
root=Path(sys.argv[1]);sys.path.insert(0,str(root))
from llm_ar.contracts import ARCHITECTURE_NAME, ARCHITECTURE_VERSION
manifest=json.loads((root/'LLM_AR_MANIFEST.json').read_text(encoding='utf-8'))
assert manifest['architecture_name']==ARCHITECTURE_NAME
assert manifest['architecture_version']==manifest['ar_version']==ARCHITECTURE_VERSION
PY_VERSION
"$PY" "$ROOT/tools/verify_pyproject_lock.py" "$ROOT" \
  && pass "pyproject 與 uv.lock 離線一致性" || bad "pyproject 與 uv.lock 離線一致性"
"$PY" "$ROOT/tools/check_architecture_boundaries.py" \
  && pass "Core/Interface 架構邊界" || bad "Core/Interface 架構邊界"
"$ROOT/hermes" ar --help >/dev/null \
  && "$ROOT/hermes" ar configure --help >/dev/null \
  && "$ROOT/hermes" ar embedding setup --help >/dev/null \
  && "$ROOT/hermes" ar vector status --help >/dev/null \
  && pass "hermes ar 統一 CLI" || bad "hermes ar 統一 CLI"

retired="M2""AB"
if find "$ROOT" -name "*${retired}*" -print -quit | grep -q .; then
  bad "仍有舊架構名稱的檔名"
elif grep -RIl --exclude='*.pyc' --exclude-dir='__pycache__' --exclude-dir='.pytest_cache' "$retired" "$ROOT" 2>/dev/null | grep -q .; then
  bad "仍有舊架構名稱的文字"
else
  pass "舊架構名稱已移除"
fi

/bin/bash -n \
  "$ROOT/LLM_AR.command" \
  "$ROOT/tools/install_protected_macos.sh" \
  "$ROOT/tools/admin_manage_llm_ar.sh" \
  "$ROOT/tools/uninstall_llm_ar.sh" \
  "$ROOT/tools/configure_embedding.sh" \
  "$ROOT/tools/configure_vision.sh" && pass "Shell 語法" || bad "Shell 語法"

"$PY" -m py_compile \
  "$ROOT/run_agent.py" \
  "$ROOT/hermes_state.py" \
  "$ROOT/tools/registry.py" \
  "$ROOT/tools/memory_tool.py" \
  "$ROOT/tools/configure_embedding.py" \
  "$ROOT/tools/configure_llm_ar.py" \
  "$ROOT/tools/configure_vision.py" \
  "$ROOT/agent/image_routing.py" \
  "$ROOT/agent/chat_completion_helpers.py" \
  "$ROOT/tools/enable_llm_ar.py" \
  "$ROOT/plugins/context_engine/llm_ar/__init__.py" \
  "$ROOT/llm_ar/contracts.py" \
  "$ROOT/llm_ar/control_plane.py" \
  "$ROOT/llm_ar/state_schema.py" \
  "$ROOT/llm_ar/runtime_guard.py" \
  "$ROOT/llm_ar/physical_capacity.py" \
  "$ROOT/llm_ar/tool_gateway.py" \
  "$ROOT/llm_ar/memory.py" \
  "$ROOT/llm_ar/reconciliation.py" \
  "$ROOT/llm_ar/embedding.py" \
  "$ROOT/llm_ar/vector_schema.py" \
  "$ROOT/llm_ar/vector_index.py" \
  "$ROOT/llm_ar/storage_pressure.py" \
  "$ROOT/tools/session_search_tool.py" \
  "$ROOT/gateway/run.py" \
  "$ROOT/hermes_cli/ar_commands.py" \
  "$ROOT/hermes_cli/chat/formatting.py" \
  "$ROOT/hermes_cli/packaging_checks.py" \
  "$ROOT/hermes_state_core/schema.py" \
  "$ROOT/tools/check_architecture_boundaries.py" \
  "$ROOT/tools/verify_pyproject_lock.py" \
  "$ROOT/tools/generate_offline_review_artifacts.py" && pass "Python compile" || bad "Python compile"

"$PY" - "$ROOT/AR_TOOL_CONTRACTS.json" <<'PY' && pass "六類副作用契約" || bad "六類副作用契約"
import json,sys
required={
 'CAS_SUPPORTED','IDEMPOTENCY_KEY','READBACK_IMMEDIATE',
 'READBACK_DELAYED','READBACK_PASSIVE','NON_FENCED_EXTERNAL'
}
data=json.load(open(sys.argv[1],encoding='utf-8'))
assert set(data['guarantee_classes'])==required
for name,row in data['tools'].items():
    assert row['side_effect_guarantee'] in required, name
    if row.get('fast_path_eligible'):
        assert row.get('output_schema_is_strong') is True, name
PY

grep -q '"llm_ar", "llm_ar\.\*"' "$ROOT/pyproject.toml" \
  && grep -q 'from llm_ar.storage_pressure import SOFT_WATERMARK, HARD_WATERMARK, snapshot' "$ROOT/tools/install_protected_macos.sh" \
  && grep -q '/usr/bin/env -u PYTHONPATH -u PYTHONHOME' "$ROOT/tools/install_protected_macos.sh" \
  && pass "0.2.8 安裝封裝與 venv import 修復" || bad "0.2.8 安裝封裝與 venv import 修復"

grep -q 'SOFT_WATERMARK = 0.70' "$ROOT/llm_ar/storage_pressure.py" \
  && grep -q 'HARD_WATERMARK = 0.85' "$ROOT/llm_ar/storage_pressure.py" \
  && grep -q 'block_background_memory_promotion' "$ROOT/llm_ar/storage_pressure.py" \
  && grep -q 'prepare_authoritative_write' "$ROOT/hermes_state.py" \
  && grep -q 'recover_from_gateway_plist' "$ROOT/tools/install_protected_macos.sh" \
  && pass "0.2.8 Repair/Update 與 Storage Pressure 閉環" || bad "0.2.8 Repair/Update 與 Storage Pressure 閉環"

grep -q 'build_shadow_generation' "$ROOT/tools/configure_embedding.py" \
  && grep -q 'llm_ar_vector_index_watcher' "$ROOT/gateway/run.py" \
  && grep -q 'hard_scope_sql_revalidation' "$ROOT/tools/configure_embedding.py" \
  && grep -q 'memory.claim.retracted' "$ROOT/llm_ar/memory.py" \
  && pass "0.2.8 optional Vector RAG 閉環" || bad "0.2.8 optional Vector RAG 閉環"



grep -q 'return "blocked"' "$ROOT/agent/image_routing.py" \
  && grep -q 'allow_r_fallback", False' "$ROOT/tools/enable_llm_ar.py" \
  && grep -q 'probe_vision_model' "$ROOT/tools/configure_llm_ar.py" \
  && grep -q '_tools_for_current_turn' "$ROOT/agent/chat_completion_helpers.py" \
  && grep -q '_exchange_has_unresolved_native_image' "$ROOT/plugins/context_engine/llm_ar/__init__.py" \
  && [ -x "$ROOT/tools/configure_vision.sh" ] \
  && pass "0.2.9 視覺 Owner／探測／Fail-closed／防迴圈閉環" \
  || bad "0.2.9 視覺閉環"

"$PY" - "$ROOT" <<'PY_VECTOR_CONTRACT' && pass "Vector RAG Schema／Generation 契約" || bad "Vector RAG Schema／Generation 契約"
import pathlib,sys
root=pathlib.Path(sys.argv[1])
state=(root/'llm_ar/state_schema.py').read_text(encoding='utf-8')
vector=(root/'llm_ar/vector_schema.py').read_text(encoding='utf-8')
retrieval=(root/'llm_ar/vector_index.py').read_text(encoding='utf-8')
for token in ('vector_index_state','vector_index_jobs','retrieval_traces'):
    assert token in state
for token in ('vector_generations','vector_documents','vector_event_receipts','vector_dead_letters'):
    assert token in vector
for token in ('source_watermark','profile_hash','build_shadow_generation','hybrid_search','_revalidate_memory'):
    assert token in retrieval
PY_VECTOR_CONTRACT

if [ -f "$ROOT/SHA256SUMS.txt" ] && command -v shasum >/dev/null; then
  (cd "$ROOT" && shasum -a 256 -c SHA256SUMS.txt >/dev/null) && pass "套件 SHA-256" || bad "套件 SHA-256"
fi
if "$PY" -c 'import pytest' >/dev/null 2>&1; then
  (cd "$ROOT" && "$PY" -m pytest -q tests/ar) && pass "LLM A.R. 架構測試" || bad "LLM A.R. 架構測試"
else
  echo "INFO: 安裝環境未包含 pytest，略過來源測試；已執行 compile/contract/integrity 驗證。"
fi
if [ -n "${HERMES_HOME:-}" ] || [ -d "$HOME/.hermes" ]; then
  H="${HERMES_HOME:-$HOME/.hermes}"; [ -w "$H" ] && pass "Runtime 可寫" || bad "Runtime 不可寫：$H"
fi
if [ "$(uname -s 2>/dev/null || true)" = "Darwin" ] && [ -f "$MANIFEST" ] && [ -f "$ROOT/tools/protected_layout_lib.sh" ]; then
  # shellcheck source=/dev/null
  . "$ROOT/tools/protected_layout_lib.sh"
  if ar_runtime_exec "$MANIFEST" "$ROOT/tools/doctor_llm_ar.sh"; then pass "已安裝 Runtime Doctor"; else bad "已安裝 Runtime Doctor"; fi
fi
exit "$fail"
