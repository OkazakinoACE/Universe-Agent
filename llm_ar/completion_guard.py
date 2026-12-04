"""Current-turn completion evidence derived from the durable operation ledger."""
from __future__ import annotations

from .db import connect


def turn_reliability(agent, turn_id=None):
    scope = str(getattr(agent, '_llm_ar_request_id', '') or
                getattr(agent, '_current_turn_id', '') or turn_id or
                getattr(agent, '_llm_ar_attempt_id', '') or '')
    session = str(getattr(agent, 'session_id', '') or '')
    if not scope or not session:
        return {'verified': True, 'unresolved_operations': [], 'scope': 'NO_TRACKED_TURN'}
    c = connect()
    try:
        rows = c.execute('''SELECT o.operation_id,o.status,o.job_id FROM operations o
            JOIN model_attempts a ON a.attempt_id=o.model_attempt_id
            JOIN attempt_validations v ON v.attempt_id=a.attempt_id
            WHERE a.session_id=? AND json_extract(v.report_json,'$.operation_scope')=?
            AND (o.status NOT IN ('EXECUTED','RECONCILED','CONFIRMED_NOT_EXECUTED')
              OR EXISTS(SELECT 1 FROM residual_effects r WHERE r.job_id=o.job_id AND r.resolution_state<>'CLEARED')
              OR EXISTS(SELECT 1 FROM resource_ledgers r WHERE r.job_id=o.job_id AND r.status IN ('HELD','RELEASING','FAILED_RELEASE')))''',
            (session, scope)).fetchall()
        return {'verified': not rows, 'unresolved_operations': [dict(r) for r in rows],
                'scope': scope, 'automatic_retry_allowed': False}
    finally:
        c.close()
