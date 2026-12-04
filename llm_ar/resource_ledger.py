"""Durable release intents, with external release strictly outside SQL locks."""
from __future__ import annotations

import hashlib
import time
import uuid

from .checkpoint_validation import validate_checkpoint
from .control_plane import ControlPlane, ControlPlaneError
from .db import connect
from .validation import canonical


def register(job_id: str, resource_type: str, handle: str, *, node_id=None,
             release_policy='RELEASE_ON_PARK', owner='controller', expires_at=None, conn=None) -> str:
    c = conn or connect()
    try:
        with ControlPlane(c).tx():
            job = c.execute('SELECT state FROM jobs WHERE job_id=?', (job_id,)).fetchone()
            if not job or job['state'] not in {'PERSISTED', 'RUNNING', 'RESUMING'}:
                raise ControlPlaneError('resource acquisition blocked for this job state')
            rid = str(uuid.uuid4())
            c.execute('''INSERT INTO resource_ledgers(resource_id,job_id,node_id,resource_type,handle,
                release_policy,owner,expires_at) VALUES(?,?,?,?,?,?,?,?)''',
                (rid, job_id, node_id, resource_type, handle, release_policy, owner, expires_at))
            return rid
    finally:
        if conn is None:
            c.close()


def _failed(c, resource, operation_id, evidence):
    now = time.time()
    c.execute("UPDATE resource_ledgers SET status='FAILED_RELEASE',release_evidence=?,updated_at=? WHERE resource_id=?",
              (canonical(evidence), now, resource['resource_id']))
    c.execute("UPDATE operations SET status='UNKNOWN_OUTCOME',updated_at=? WHERE operation_id=?", (now, operation_id))
    c.execute('''INSERT OR IGNORE INTO residual_effects(residual_id,job_id,operation_id,effect_type,
        external_resource_id,description,owner,cleanup_deadline) VALUES(?,?,?,'ORPHANED_RESOURCE',?,?,?,?)''',
        (uuid.uuid4().hex, resource['job_id'], operation_id, resource['resource_id'],
         'Resource release is unconfirmed; verify externally before retrying.', resource['owner'], now))


def _finish_park(c, job_id):
    pending = c.execute("SELECT 1 FROM resource_ledgers WHERE job_id=? AND status='RELEASING'", (job_id,)).fetchone()
    if pending:
        return
    failed = c.execute("SELECT 1 FROM resource_ledgers WHERE job_id=? AND status IN ('HELD','FAILED_RELEASE')", (job_id,)).fetchone()
    c.execute("UPDATE jobs SET state=?,version=version+1,updated_at=? WHERE job_id=? AND state='PARKING'",
              ('BLOCKED_USER' if failed else 'PARKED', time.time(), job_id))


def park_job(cp, job_id, checkpoint_payload, release_fn=None, *, lease_seconds=30):
    if cp.conn.in_transaction:
        raise ControlPlaneError('park_job cannot perform external I/O inside a caller transaction')
    if type(lease_seconds) not in (int, float) or not 0 < lease_seconds <= 3600:
        raise ValueError('invalid release lease')
    payload = validate_checkpoint(checkpoint_payload)
    state_hash = hashlib.sha256(payload.encode()).hexdigest()
    checkpoint_id, owner = uuid.uuid4().hex, uuid.uuid4().hex
    with cp.tx() as c:
        job = c.execute('SELECT * FROM jobs WHERE job_id=?', (job_id,)).fetchone()
        if not job:
            raise ControlPlaneError('unknown job')
        if job['state'] in {'PARKING', 'PARKED', 'BLOCKED_USER'}:
            old = c.execute('SELECT checkpoint_id,state_hash FROM checkpoints WHERE job_id=? ORDER BY created_at DESC LIMIT 1', (job_id,)).fetchone()
            if old and old['state_hash'] == state_hash:
                return old['checkpoint_id']  # never automatically repeat a release
            raise ControlPlaneError('park already in progress or requires explicit recovery')
        if job['state'] not in {'RUNNING', 'PERSISTED', 'RESUMING'}:
            raise ControlPlaneError('job cannot park from this state')
        c.execute('''INSERT INTO checkpoints(checkpoint_id,job_id,graph_epoch,state_hash,payload,credential_free)
            VALUES(?,?,?,?,?,1)''', (checkpoint_id, job_id, job['graph_epoch'], state_hash, payload))
        c.execute("UPDATE jobs SET state='PARKING',version=version+1,updated_at=? WHERE job_id=?", (time.time(), job_id))
        resources = [dict(r) for r in c.execute("SELECT * FROM resource_ledgers WHERE job_id=? AND status='HELD'", (job_id,))]
        for resource in resources:
            op = cp.create_operation(tool_name='controller.release_resource', guarantee='NON_FENCED_EXTERNAL',
                model_attempt_id=None, job_id=job_id, idempotency_key='release:' + resource['resource_id'])
            resource['operation_id'] = op
            c.execute("UPDATE operations SET status='RUNNING' WHERE operation_id=?", (op,))
            c.execute("UPDATE resource_ledgers SET status='RELEASING',updated_at=? WHERE resource_id=?", (time.time(), resource['resource_id']))
            c.execute('INSERT INTO resource_releases VALUES(?,?,?,?,?,?)',
                (resource['resource_id'], checkpoint_id, owner, 1, time.time() + lease_seconds, op))
    # All intents/checkpoint are durable before the first external release.
    for resource in resources:
        # The first slow release may have used later resources' lease windows.
        claim = cp.conn.execute('SELECT * FROM resource_releases WHERE resource_id=?', (resource['resource_id'],)).fetchone()
        if claim['lease_until'] <= time.time():
            recover_releases(cp.conn)
            continue
        ok, evidence = False, {'reason': 'RELEASE_ADAPTER_REQUIRED'}
        interrupted = None
        if release_fn is not None:
            try:
                ok, evidence = release_fn(dict(resource))
                ok = ok is True and isinstance(evidence, dict) and bool(evidence)
                canonical(evidence)
            except BaseException as exc:
                ok, evidence = False, {'reason': 'RELEASE_FAILED', 'error_type': type(exc).__name__}
                if not isinstance(exc, Exception):
                    interrupted = exc
        if not isinstance(evidence, dict) or not evidence:
            evidence = {'reason': 'RELEASE_EVIDENCE_REQUIRED'}
        with cp.tx() as c:
            current = c.execute('''SELECT r.status,l.* FROM resource_ledgers r JOIN resource_releases l
                USING(resource_id) WHERE resource_id=?''', (resource['resource_id'],)).fetchone()
            if current['status'] == 'RELEASING' and current['owner'] == owner and current['epoch'] == 1:
                if ok and current['lease_until'] > time.time():
                    c.execute("UPDATE resource_ledgers SET status='RELEASED',release_evidence=?,updated_at=? WHERE resource_id=?",
                              (canonical(evidence), time.time(), resource['resource_id']))
                    c.execute("UPDATE operations SET status='EXECUTED',updated_at=? WHERE operation_id=?", (time.time(), resource['operation_id']))
                else:
                    _failed(c, resource, resource['operation_id'], evidence if not ok else {'reason': 'STALE_RELEASE_RESULT'})
            _finish_park(c, job_id)
        if interrupted:
            raise interrupted
    with cp.tx() as c:
        _finish_park(c, job_id)
    return checkpoint_id


def recover_releases(conn=None):
    c = conn or connect()
    try:
        with ControlPlane(c).tx():
            rows = c.execute('''SELECT r.*,l.operation_id FROM resource_ledgers r JOIN resource_releases l
                USING(resource_id) WHERE r.status='RELEASING' AND l.lease_until<=?''', (time.time(),)).fetchall()
            for row in rows:
                _failed(c, row, row['operation_id'], {'reason': 'RELEASE_LEASE_EXPIRED', 'automatic_retry_allowed': False})
                c.execute('UPDATE resource_releases SET epoch=epoch+1 WHERE resource_id=?', (row['resource_id'],))
                _finish_park(c, row['job_id'])
            return len(rows)
    finally:
        if conn is None:
            c.close()
