from __future__ import annotations
import hashlib, json, os
from pathlib import Path
from .contracts import SideEffectGuarantee, ToolContract

_POLICY_PATH = Path(__file__).resolve().parent.parent/'AR_TOOL_CONTRACTS.json'

def _load_policy() -> dict:
    try: return json.loads(_POLICY_PATH.read_text(encoding='utf-8'))
    except Exception: return {'tools':{}}

def contract_for(name:str, *, explicit_guarantee=None, fast_path_eligible=None, output_schema_is_strong=None, readback_probe=None, contract_version='llm-ar/0.2.8')->ToolContract:
    row=_load_policy().get('tools',{}).get(name,{})
    guarantee=explicit_guarantee or row.get('side_effect_guarantee','NON_FENCED_EXTERNAL')
    c=ToolContract(
        name=name,
        side_effect_guarantee=SideEffectGuarantee(guarantee),
        fast_path_eligible=bool(row.get('fast_path_eligible',False) if fast_path_eligible is None else fast_path_eligible),
        output_schema_is_strong=bool(row.get('output_schema_is_strong',False) if output_schema_is_strong is None else output_schema_is_strong),
        readback_probe=readback_probe or row.get('readback_probe'),
        contract_version=contract_version,
        probe_schedule_seconds=tuple(row.get('probe_schedule_seconds',[30,300,900])),
        callback_ttl_seconds=row.get('callback_ttl_seconds',300),
        reconciliation_ttl_seconds=row.get('reconciliation_ttl_seconds',3600),
    )
    c.validate(); return c

def registry_digest()->str:
    data=_POLICY_PATH.read_bytes() if _POLICY_PATH.exists() else b'{}'
    return hashlib.sha256(data).hexdigest()
