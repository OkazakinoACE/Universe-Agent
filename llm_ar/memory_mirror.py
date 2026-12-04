"""Markdown-to-SQL mirror via the Phase 3 authoritative memory writer.

Each successful file mutation mirrors a precise change list through
``MemoryAuthority`` (single writer lease). Projection failure is visible.
"""
from __future__ import annotations

import json
import uuid

from .memory import scope_hash
from .memory_authority import MemoryAuthority
from .tool_gateway import current_dispatch


def mirror_changes(target, changes):
    authority = MemoryAuthority()
    conn = authority.conn
    context = current_dispatch()
    source = (f'operation:{context.operation_id}/attempt:{context.attempt_id}/tool_call:{context.tool_call_id}'
              if context else 'memory_tool:unattributed')
    trust = 'LOW' if context else 'UNTRUSTED'
    prefix = f'memory:{target}:'
    sh = scope_hash({'target':target})
    updated = []
    try:
        # One writer lease + one outer transaction so a mid-batch promote failure
        # rolls every entry mutation back (keeps Markdown/SQL sync evidence honest).
        with authority.atomic():
            for change in changes:
                action, old, new = change['action'], change.get('old'), change.get('new')
                def find(value):
                    return conn.execute('''SELECT c.* FROM memory_current mc
                        JOIN memory_claims c ON c.claim_id=mc.current_claim_id
                        WHERE c.tenant_id='default' AND c.predicate='entry' AND c.scope_hash=?
                          AND (c.subject LIKE ? OR c.subject=?) AND c.value_json=?
                          AND c.status='ACTIVE' AND c.system_to IS NULL''',
                        (sh,prefix+'%',f'memory:{target}',json.dumps(value,ensure_ascii=False,sort_keys=True))).fetchall()
                old_rows = find(old)[:1] if old is not None else []
                # Old 0.3 target-wide keys are never used for a new entry.
                subject = (old_rows[0]['subject'] if old_rows and old_rows[0]['subject'].startswith(prefix)
                           else prefix + uuid.uuid4().hex)
                if action == 'add':
                    existing = find(new)
                    if existing:
                        updated.extend(r['claim_id'] for r in existing)
                        continue
                if action in {'add','replace'}:
                    cid = authority.write_entry(
                        target=target,
                        subject=subject,
                        value=new,
                        source_ref=source,
                        trust_level=trust,
                        derived_from_untrusted=True,
                        transformation_trust=0.35,
                        lineage_chain=[{'kind':'model_tool' if context else 'unattributed',
                                        'source_ref':source,'entry_id':subject[len(prefix):]}],
                    )
                    updated.append(cid)
                if action in {'replace','remove'}:
                    for row in old_rows:
                        # write_entry supersedes matching subject via promote(); other
                        # exact legacy matches are retracted by ID, never substring.
                        if authority.retract_entry(claim_id=row['claim_id']):
                            pass
        return {'success':True,'status':'SYNCED','claim_ids':updated,'source_ref':source,
                'writer':'memory_authority'}
    finally:
        conn.close()


def sync_result(result, target, changes):
    """Keep the existing return shape, adding explicit mirror evidence."""
    result = dict(result)
    try:
        result['llm_ar_temporal_sync'] = mirror_changes(target,changes)
    except Exception as exc:
        result.update(done=False, note='Markdown saved; SQL mirror needs repair. Do not blindly repeat the write.')
        result['llm_ar_temporal_sync'] = {'success':False,'status':'SYNC_FAILED','error':str(exc)}
    return result
