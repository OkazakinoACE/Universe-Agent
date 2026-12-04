"""Leased readback of uncertain operations. This module never reissues a tool."""
from __future__ import annotations

import json
import math
import time
import uuid
from dataclasses import dataclass
from typing import Any, Mapping

from .contracts import SideEffectGuarantee
from .control_plane import ControlPlane
from .db import connect
from .validation import canonical, digest

ACTIVE = ('RECONCILING', 'RECONCILING_DELAYED')
UNCERTAIN = (*ACTIVE, 'UNKNOWN_OUTCOME', 'CANCEL_UNCERTAIN')


@dataclass(frozen=True)
class ProbeResult:
    outcome: str  # APPLIED / NOT_APPLIED / PENDING / UNKNOWN
    evidence: Mapping[str, Any]
    result: Any = None

    def validate(self):
        if self.outcome not in {'APPLIED', 'NOT_APPLIED', 'PENDING', 'UNKNOWN'}:
            raise ValueError('invalid probe outcome')
        if not isinstance(self.evidence, Mapping) or not self.evidence:
            raise ValueError('probe evidence required')
        if self.outcome == 'NOT_APPLIED' and self.evidence.get('definitive_absence') is not True:
            raise ValueError('NOT_APPLIED requires definitive negative evidence')
        canonical({'evidence': self.evidence, 'result': self.result})
        return self


def _positive(value, name):
    if isinstance(value, bool) or not isinstance(value, (int, float)) or not math.isfinite(value) or value <= 0:
        raise ValueError(f'invalid {name}')


def schedule(operation_id: str, guarantee: SideEffectGuarantee | str, *,
             intervals=(30, 300, 900), ttl_seconds=3600, callback_key=None, conn=None) -> str:
    g = SideEffectGuarantee(guarantee)
    if g not in {SideEffectGuarantee.READBACK_DELAYED, SideEffectGuarantee.READBACK_PASSIVE,
                 SideEffectGuarantee.READBACK_IMMEDIATE}:
        raise ValueError('guarantee is not reconcilable')
    _positive(ttl_seconds, 'TTL')
    if len(intervals) > 100 or any(isinstance(v, bool) or not isinstance(v, (int, float))
                                  or not math.isfinite(v) or v < 0 for v in intervals):
        raise ValueError('invalid probe intervals')
    c = conn or connect()
    try:
        with ControlPlane(c).tx():
            op = c.execute('SELECT current_epoch,status FROM operations WHERE operation_id=?', (operation_id,)).fetchone()
            if not op:
                raise ValueError('unknown operation')
            # Never reset TTL, probe budget or callback identity on repeat scheduling.
            old = c.execute('SELECT reconciliation_id FROM reconciliations WHERE operation_id=? ORDER BY created_at LIMIT 1', (operation_id,)).fetchone()
            if old:
                return old[0]
            if op['status'] in {'EXECUTED', 'RECONCILED', 'CONFIRMED_NOT_EXECUTED'}:
                raise ValueError('operation is already resolved')
            rid, now = str(uuid.uuid4()), time.time()
            state = 'RECONCILING' if g == SideEffectGuarantee.READBACK_IMMEDIATE else 'RECONCILING_DELAYED'
            c.execute('''INSERT INTO reconciliations(reconciliation_id,operation_id,probe_type,state,
                probe_schedule,max_probes,next_probe_at,escalation_at,callback_key) VALUES(?,?,?,?,?,?,?,?,?)''',
                (rid, operation_id, g.value, state, canonical(list(intervals)), len(intervals),
                 now + (intervals[0] if intervals else ttl_seconds), now + ttl_seconds, callback_key))
            c.execute('INSERT INTO reconciliation_runtime(reconciliation_id,operation_epoch) VALUES(?,?)',
                      (rid, op['current_epoch']))
            return rid
    finally:
        if conn is None:
            c.close()


def bind_readback(operation_id, *, adapter_id, source_id, context=None,
                  credential_ref=None, callback_ttl_seconds=300, conn=None):
    """Trusted adapter/operator API; no model argument can change this binding."""
    _positive(callback_ttl_seconds, 'callback TTL')
    if not adapter_id or not source_id:
        raise ValueError('adapter and source required')
    if credential_ref is not None and (not credential_ref.startswith('env:') or
            not credential_ref[4:].isidentifier()):
        raise ValueError('credential_ref must be an env:NAME reference')
    c = conn or connect()
    try:
        with ControlPlane(c).tx():
            values = (operation_id, adapter_id, source_id, canonical(context or {}), credential_ref, callback_ttl_seconds)
            old = c.execute('SELECT * FROM readback_bindings WHERE operation_id=?', (operation_id,)).fetchone()
            if old and tuple(old) != values:
                raise ValueError('readback binding is immutable')
            c.execute('INSERT OR IGNORE INTO readback_bindings VALUES(?,?,?,?,?,?)', values)
    finally:
        if conn is None:
            c.close()


def due(now=None, conn=None):
    now = time.time() if now is None else now
    c = conn or connect()
    try:
        return [dict(r) for r in c.execute('''SELECT r.* FROM reconciliations r
            LEFT JOIN reconciliation_runtime l USING(reconciliation_id)
            WHERE r.state IN ('RECONCILING','RECONCILING_DELAYED')
              AND (r.escalation_at<=? OR (r.next_probe_at<=? AND r.probe_count<r.max_probes))
              AND (l.lease_until IS NULL OR l.lease_until<=?) ORDER BY r.escalation_at''', (now, now, now))]
    finally:
        if conn is None:
            c.close()


class ReconciliationWorker:
    def __init__(self, conn=None, *, adapters=None, owner=None, lease_seconds=30):
        _positive(lease_seconds, 'worker lease')
        self.conn = conn or connect()
        self._owns_conn = conn is None
        self.owner = owner or uuid.uuid4().hex
        self.lease_seconds = lease_seconds
        if adapters is None:
            from .readback_adapters import default_readback_adapters
            adapters = default_readback_adapters()
        self.adapters = adapters

    def close(self):
        if self._owns_conn:
            self.conn.close()

    def recover(self):
        """Recover dispatch crashes and missing schedules without replaying effects."""
        c, now = self.conn, time.time()
        with ControlPlane(c).tx():
            expired = c.execute('''SELECT o.operation_id FROM operations o JOIN operation_dispatch d USING(operation_id)
                WHERE o.status='RUNNING' AND d.lease_until<=?''', (now,)).fetchall()
            for row in expired:
                op = row[0]
                c.execute("UPDATE operations SET status='UNKNOWN_OUTCOME',current_epoch=current_epoch+1,updated_at=? WHERE operation_id=?", (now, op))
                c.execute('''UPDATE operation_dispatch SET dispatch_epoch=dispatch_epoch+1,lease_owner=NULL,
                    result_json=? WHERE operation_id=?''', (canonical({'value': canonical({
                        'ok': False, 'status': 'UNKNOWN_OUTCOME', 'operation_id': op,
                        'automatic_retry_allowed': False, 'reason': 'DISPATCH_LEASE_EXPIRED'})}), op))
            rows = c.execute('''SELECT o.* FROM operations o WHERE o.status IN
                ('RECONCILING','RECONCILING_DELAYED','UNKNOWN_OUTCOME','CANCEL_UNCERTAIN')
                AND NOT EXISTS(SELECT 1 FROM reconciliations r WHERE r.operation_id=o.operation_id)''').fetchall()
            for row in rows:
                from .tool_contracts import contract_for
                contract = contract_for(row['tool_name'])
                g = row['side_effect_guarantee']
                if not g.startswith('READBACK_'):
                    g = 'READBACK_PASSIVE'
                schedule(row['operation_id'], g, intervals=contract.probe_schedule_seconds,
                         ttl_seconds=contract.reconciliation_ttl_seconds, conn=c)
            # Add lease metadata to legacy due rows without modifying their evidence.
            c.execute('''INSERT OR IGNORE INTO reconciliation_runtime(reconciliation_id,operation_epoch)
                SELECT r.reconciliation_id,o.current_epoch FROM reconciliations r
                JOIN operations o USING(operation_id)''')
        return len(expired)

    def claim(self, rid):
        c, now = self.conn, time.time()
        with ControlPlane(c).tx():
            row = c.execute('''SELECT r.*,l.epoch,l.operation_epoch,l.lease_until FROM reconciliations r
                JOIN reconciliation_runtime l USING(reconciliation_id) WHERE reconciliation_id=?''', (rid,)).fetchone()
            if not row or row['state'] not in ACTIVE or (row['lease_until'] or 0) > now:
                return None
            if row['escalation_at'] > now and (row['next_probe_at'] > now or row['probe_count'] >= row['max_probes']):
                return None
            c.execute('''UPDATE reconciliation_runtime SET lease_owner=?,lease_until=?,epoch=epoch+1
                WHERE reconciliation_id=?''', (self.owner, now + self.lease_seconds, rid))
            return dict(row, epoch=row['epoch'] + 1)

    def _request(self, row):
        c = self.conn
        op = c.execute('''SELECT o.*,d.input_hash FROM operations o LEFT JOIN operation_dispatch d USING(operation_id)
            WHERE operation_id=?''', (row['operation_id'],)).fetchone()
        binding = c.execute('SELECT * FROM readback_bindings WHERE operation_id=?', (row['operation_id'],)).fetchone()
        return dict(op), dict(binding) if binding else None

    def _settle(self, row, probe, *, callback=False):
        probe.validate()
        c, now, rid = self.conn, time.time(), row['reconciliation_id']
        with ControlPlane(c).tx():
            current = c.execute('''SELECT r.state,r.escalation_at,l.* FROM reconciliations r
                JOIN reconciliation_runtime l USING(reconciliation_id) WHERE reconciliation_id=?''', (rid,)).fetchone()
            if not current or current['state'] not in ACTIVE or current['epoch'] != row['epoch']:
                return 'STALE_PROBE'
            if not callback and (current['lease_owner'] != self.owner or current['lease_until'] <= now):
                return 'STALE_PROBE'
            op = c.execute('SELECT * FROM operations WHERE operation_id=?', (row['operation_id'],)).fetchone()
            if op['current_epoch'] != current['operation_epoch'] or op['status'] not in UNCERTAIN:
                # Keep stale evidence, but never overwrite a newer operation.
                c.execute("UPDATE reconciliations SET state='SUPERSEDED',resolution='STALE_OPERATION_EPOCH',updated_at=? WHERE reconciliation_id=?", (now, rid))
                return 'STALE_OPERATION'
            expired = current['escalation_at'] <= now
            outcome = 'ESCALATED' if expired else probe.outcome
            evidence = dict(probe.evidence, outcome=outcome, observed_at=now)
            encoded = canonical(evidence)
            c.execute('INSERT INTO reconciliation_probes VALUES(?,?,?,?,?)', (uuid.uuid4().hex, rid, row['epoch'], now, encoded))
            if outcome in {'APPLIED', 'NOT_APPLIED', 'ESCALATED'}:
                status = {'APPLIED': 'RECONCILED', 'NOT_APPLIED': 'CONFIRMED_NOT_EXECUTED', 'ESCALATED': 'UNKNOWN_OUTCOME'}[outcome]
                result = canonical({'ok': outcome == 'APPLIED', 'operation_id': op['operation_id'],
                    'status': status, 'result': probe.result if outcome == 'APPLIED' else None,
                    'evidence': evidence, 'automatic_retry_allowed': False,
                    'next_action': 'REVIEW_AND_REAUTHORIZE' if outcome == 'NOT_APPLIED' else
                                   'MANUAL_RECONCILIATION' if expired else 'CONTINUE_WITH_VERIFIED_RESULT'})
                c.execute('UPDATE operations SET status=?,current_epoch=current_epoch+1,updated_at=? WHERE operation_id=?', (status, now, op['operation_id']))
                c.execute('''UPDATE operation_dispatch SET result_json=?,completed_at=?,lease_owner=NULL,
                    lease_until=NULL,dispatch_epoch=dispatch_epoch+1 WHERE operation_id=?''',
                    (canonical({'value': result}), now, op['operation_id']))
                c.execute('''UPDATE reconciliations SET state=?,resolution=?,evidence=?,updated_at=? WHERE reconciliation_id=?''',
                          ('ESCALATED' if expired else 'RESOLVED', outcome, encoded, now, rid))
                if expired and op['job_id'] and c.execute('SELECT 1 FROM jobs WHERE job_id=?', (op['job_id'],)).fetchone():
                    c.execute('''INSERT OR IGNORE INTO residual_effects(residual_id,job_id,operation_id,effect_type,
                        description,owner,cleanup_deadline) VALUES(?,?,?,'INCONSISTENT_STATE',?,?,?)''',
                        (uuid.uuid4().hex, op['job_id'], op['operation_id'], 'Reconciliation TTL expired; review evidence before any retry.', self.owner, now))
            else:
                count = row['probe_count'] + (0 if callback else 1)
                intervals = json.loads(row['probe_schedule'])
                next_at = min(now + intervals[count], row['escalation_at']) if count < len(intervals) else row['escalation_at']
                c.execute('''UPDATE reconciliations SET probe_count=?,next_probe_at=?,evidence=?,updated_at=?
                    WHERE reconciliation_id=?''', (count, next_at, encoded, now, rid))
            c.execute('UPDATE reconciliation_runtime SET lease_owner=NULL,lease_until=NULL WHERE reconciliation_id=?', (rid,))
            return outcome

    def run_once(self, *, limit=100):
        if self.conn.in_transaction:
            raise RuntimeError('worker cannot run inside a database transaction')
        if not isinstance(limit, int) or not 1 <= limit <= 1000:
            raise ValueError('invalid worker limit')
        self.recover()
        results = []
        for candidate in due(conn=self.conn)[:limit]:
            row = self.claim(candidate['reconciliation_id'])
            if row is None:
                continue
            if row['escalation_at'] <= time.time():
                probe = ProbeResult('UNKNOWN', {'reason': 'TTL_EXPIRED'})
            else:
                op, binding = self._request(row)
                adapter = self.adapters.get(binding['adapter_id']) if binding else None
                if adapter is None:
                    probe = ProbeResult('UNKNOWN', {'reason': 'READBACK_ADAPTER_UNAVAILABLE'})
                else:
                    try:
                        # No SQL transaction spans adapter I/O. Adapters must enforce
                        # their own bounded I/O; an expired lease rejects late answers.
                        probe = adapter.probe(op, binding).validate()
                    except Exception as exc:
                        probe = ProbeResult('UNKNOWN', {'reason': 'PROBE_FAILED', 'error_type': type(exc).__name__})
            results.append({'reconciliation_id': row['reconciliation_id'], 'outcome': self._settle(row, probe)})
        return results

    def accept_callback(self, payload: bytes, signature: str):
        """Authenticate before dedup or mutation. Caller supplies raw signed bytes."""
        from .readback_adapters import verify_receipt
        from .validation import parse_arguments
        if self.conn.in_transaction:
            raise RuntimeError('callback cannot run inside a caller transaction')
        if len(payload) > 1024 * 1024:
            raise ValueError('callback too large')
        envelope = parse_arguments(payload.decode('utf-8'))
        op_id = envelope.get('operation_id')
        candidate = self.conn.execute('SELECT * FROM reconciliations WHERE operation_id=? ORDER BY created_at LIMIT 1', (op_id,)).fetchone()
        if not candidate:
            raise ValueError('unknown reconciliation')
        op, binding = self._request(candidate)
        if not binding:
            raise ValueError('callback source is not bound')
        probe = verify_receipt(payload, signature, op, binding)
        event_id = envelope.get('event_id')
        if not isinstance(event_id, str) or not event_id or len(event_id) > 256:
            raise ValueError('callback event ID required')
        c, now = self.conn, time.time()
        with ControlPlane(c).tx():
            old = c.execute('SELECT payload_hash FROM reconciliation_callbacks WHERE source_id=? AND event_id=?', (binding['source_id'], event_id)).fetchone()
            if old:
                if old[0] != digest(envelope):
                    raise ValueError('CALLBACK_EVENT_CONFLICT')
                return 'DUPLICATE'
            row = c.execute('''SELECT r.*,l.epoch FROM reconciliations r JOIN reconciliation_runtime l
                USING(reconciliation_id) WHERE reconciliation_id=?''', (candidate['reconciliation_id'],)).fetchone()
            if row['state'] not in ACTIVE or row['escalation_at'] <= now:
                raise ValueError('callback outside active reconciliation window')
            c.execute('UPDATE reconciliation_runtime SET epoch=epoch+1 WHERE reconciliation_id=?', (row['reconciliation_id'],))
            outcome = self._settle(dict(row, epoch=row['epoch'] + 1), probe, callback=True)
            if outcome.startswith('STALE'):
                raise ValueError(outcome)
            c.execute('INSERT INTO reconciliation_callbacks VALUES(?,?,?,?,?)', (binding['source_id'], event_id,
                      digest(envelope), row['reconciliation_id'], now))
            return outcome
