"""One durable dispatch per operation; uncertainty never authorizes a resend."""
from __future__ import annotations

import json
import time
import uuid
from contextvars import ContextVar
from dataclasses import asdict, dataclass
from typing import Any, Callable

from .contracts import SideEffectGuarantee
from .db import connect
from .policy_grant import PolicyGrantError, require_grant
from .reconciliation import schedule
from .task_kernel import (
    bind_step_and_alias,
    link_child_operation,
    principal_for_session,
    resolve_step_operation,
)
from .tool_contracts import contract_for
from .validation import canonical, digest


class OperationError(RuntimeError):
    pass


@dataclass(frozen=True)
class DispatchContext:
    operation_id: str
    idempotency_key: str
    attempt_id: str
    tool_call_id: str
    tool_name: str
    input_hash: str
    lease_owner: str
    epoch: int


_context: ContextVar[DispatchContext | None] = ContextVar('llm_ar_dispatch', default=None)


def current_dispatch() -> DispatchContext | None:
    """Trusted adapter metadata, never model-supplied arguments."""
    return _context.get()


def assert_dispatch_arguments(tool_name: str, args: dict) -> None:
    """Do not let execution middleware change a claimed operation's payload."""
    context = current_dispatch()
    if context is not None and (tool_name != context.tool_name or digest(args) != context.input_hash):
        raise OperationError('OPERATION_INPUT_CHANGED_AFTER_CLAIM')


def _outcome(operation_id, state, **extra):
    return canonical({'ok': False, 'operation_id': operation_id, 'status': state,
                      'automatic_retry_allowed': False,
                      'original_operation_must_not_be_blindly_reemitted': True, **extra})


def _committed_attempt(agent, tool_call_id: str) -> str:
    attempt = str(getattr(agent, '_llm_ar_committed_attempt_id', '') or '')
    if not attempt:
        raise OperationError('UNTRACKED_DISPATCH_BLOCKED: no committed attempt')
    if not tool_call_id:
        raise OperationError('TOOL_CALL_ID_REQUIRED')
    return attempt


def prepare_operation(agent: Any, tool_name: str, *, task_id='', tool_call_id='',
                      function_args=None, parent_operation_id: str | None = None,
                      child_input_hash: str | None = None) -> tuple[str, Any]:
    """Validate committed evidence and bind semantic step, grant, and contract.

    ``child_input_hash`` marks a nested child operation: the call need not appear
    in the committed model plan (parent already authorized the outer effect), but
    a PolicyGrant for the child tool+hash is still required.
    """
    contract = contract_for(tool_name)
    attempt = _committed_attempt(agent, tool_call_id)
    session_id = str(getattr(agent, 'session_id', '') or '')
    conn = connect()
    try:
        conn.execute('BEGIN IMMEDIATE')
        row = conn.execute('''SELECT a.state,a.session_id,v.report_json FROM model_attempts a
            JOIN attempt_validations v ON v.attempt_id=a.attempt_id WHERE a.attempt_id=?''', (attempt,)).fetchone()
        if not row or row['state'] != 'COMMITTED' or row['session_id'] != session_id:
            raise OperationError('COMMITTED_VALIDATION_REQUIRED')
        report = json.loads(row['report_json'])
        scope = str(report.get('operation_scope') or attempt)
        planned = next((c for c in report['calls'] if c['tool_call_id'] == tool_call_id
                        and c['tool_name'] == tool_name), None)
        if child_input_hash is not None:
            if not report['schema_valid'] or not report['policy_valid']:
                raise OperationError('TOOL_NOT_IN_COMMITTED_PLAN')
            if parent_operation_id is None:
                raise OperationError('CHILD_OPERATION_REQUIRES_PARENT')
            input_hash = child_input_hash if function_args is None else digest(function_args)
            if input_hash != child_input_hash:
                raise OperationError('COMMITTED_INPUT_MISMATCH')
        else:
            if not planned or not report['schema_valid'] or not report['policy_valid']:
                raise OperationError('TOOL_NOT_IN_COMMITTED_PLAN')
            # None is reserved for a trusted replay of the already-bound input.
            input_hash = planned['input_hash'] if function_args is None else digest(function_args)
            if input_hash != planned['input_hash']:
                raise OperationError('COMMITTED_INPUT_MISMATCH')
        try:
            require_grant(
                conn,
                principal=principal_for_session(session_id),
                tool_name=tool_name,
                input_hash=input_hash,
                scope=scope,
            )
        except PolicyGrantError as exc:
            raise OperationError(str(exc)) from exc
        try:
            existing_op_id, semantic_key = resolve_step_operation(
                conn,
                session_id=session_id,
                scope=scope,
                tool_name=tool_name,
                tool_call_id=tool_call_id,
                input_hash=input_hash,
            )
        except ValueError as exc:
            raise OperationError(str(exc)) from exc
        contract_hash = digest(asdict(contract))
        if existing_op_id:
            existing = conn.execute(
                '''SELECT o.*,d.input_hash,d.contract_hash FROM operations o
                   LEFT JOIN operation_dispatch d USING(operation_id)
                   WHERE o.operation_id=?''',
                (existing_op_id,),
            ).fetchone()
            if existing is None:
                raise OperationError('STEP_OPERATION_MISSING')
            if existing['tool_name'] != tool_name or existing['input_hash'] != input_hash:
                raise OperationError('IDEMPOTENCY_CONFLICT')
            if existing['contract_hash'] != contract_hash:
                raise OperationError('OPERATION_CONTRACT_CHANGED')
            operation_id = existing['operation_id']
        else:
            # Semantic key is the durable idempotency identity (Phase 3).
            operation_id = str(uuid.uuid5(uuid.NAMESPACE_URL, semantic_key))
            by_key = conn.execute(
                '''SELECT o.*,d.input_hash,d.contract_hash FROM operations o
                   LEFT JOIN operation_dispatch d USING(operation_id)
                   WHERE o.idempotency_key=?''',
                (semantic_key,),
            ).fetchone()
            if by_key:
                if by_key['tool_name'] != tool_name or by_key['input_hash'] != input_hash:
                    raise OperationError('IDEMPOTENCY_CONFLICT')
                if by_key['contract_hash'] != contract_hash:
                    raise OperationError('OPERATION_CONTRACT_CHANGED')
                operation_id = by_key['operation_id']
            else:
                parent = parent_operation_id
                if parent is None:
                    current = current_dispatch()
                    if current is not None:
                        parent = current.operation_id
                conn.execute('''INSERT INTO operations(operation_id,request_id,job_id,model_attempt_id,
                    tool_name,idempotency_key,side_effect_guarantee,risk_class,status,policy_decision)
                    VALUES(?,?,?,?,?,?,?,?,?,?)''', (operation_id,getattr(agent,'_llm_ar_request_id',None),
                    task_id or None,attempt,tool_name,semantic_key,contract.side_effect_guarantee.value,'LOW','PENDING',
                    canonical({'attempt_validation':attempt,'input_hash':input_hash,'validator':report['validator'],
                               'principal':principal_for_session(session_id),'scope':scope,
                               'child': bool(child_input_hash)})))
                conn.execute('''INSERT INTO operation_dispatch(operation_id,input_hash,contract_hash)
                    VALUES(?,?,?)''',(operation_id,input_hash,contract_hash))
                if parent:
                    link_child_operation(conn, parent_operation_id=parent, child_operation_id=operation_id)
        bind_step_and_alias(
            conn,
            session_id=session_id,
            scope=scope,
            tool_name=tool_name,
            tool_call_id=tool_call_id,
            input_hash=input_hash,
            operation_id=operation_id,
            semantic_key=semantic_key,
            request_id=getattr(agent, '_llm_ar_request_id', None),
        )
        conn.commit()
        return operation_id, contract
    except Exception:
        conn.rollback()
        raise
    finally:
        conn.close()


def _claim(agent, operation_id, tool_call_id, lease_seconds):
    conn = connect()
    now = time.time()
    try:
        conn.execute('BEGIN IMMEDIATE')
        row = conn.execute('''SELECT o.*,d.* FROM operations o JOIN operation_dispatch d USING(operation_id)
            WHERE o.operation_id=?''',(operation_id,)).fetchone()
        if row['result_json'] is not None:
            result = json.loads(row['result_json'])['value']
            conn.commit()
            return None, result
        if row['status'] == 'RUNNING' and (row['lease_until'] or 0) <= now:
            # The dispatch record was durable BEFORE calling the tool. Missing
            # results are not negative evidence. Never steal and reissue it.
            result = _outcome(operation_id, 'UNKNOWN_OUTCOME', reason='DISPATCH_LEASE_EXPIRED')
            conn.execute("UPDATE operations SET status='UNKNOWN_OUTCOME',current_epoch=current_epoch+1,updated_at=? WHERE operation_id=?",(now,operation_id))
            conn.execute('''UPDATE operation_dispatch SET dispatch_epoch=dispatch_epoch+1,
                lease_owner=NULL,result_json=? WHERE operation_id=?''',(canonical({'value':result}),operation_id))
            conn.commit()
            return None,result
        if row['status'] != 'PENDING' or row['dispatched_at'] is not None:
            conn.commit()
            return None,_outcome(operation_id, row['status'], reason='OPERATION_ALREADY_DISPATCHED')
        owner = uuid.uuid4().hex
        changed = conn.execute("UPDATE operations SET status='RUNNING',updated_at=? WHERE operation_id=? AND status='PENDING'",(now,operation_id))
        if changed.rowcount != 1:
            raise OperationError('OPERATION_CLAIM_CONFLICT')
        conn.execute('''UPDATE operation_dispatch SET lease_owner=?,lease_until=?,dispatched_at=?
            WHERE operation_id=?''',(owner,now+lease_seconds,now,operation_id))
        conn.commit()
        return DispatchContext(operation_id,row['idempotency_key'],agent._llm_ar_committed_attempt_id,
                               tool_call_id,row['tool_name'],row['input_hash'],owner,row['current_epoch']),None
    except Exception:
        conn.rollback()
        raise
    finally:
        conn.close()


def _finish(context, state, result):
    encoded = canonical({'value':result})
    conn = connect()
    try:
        conn.execute('BEGIN IMMEDIATE')
        changed = conn.execute('''UPDATE operation_dispatch SET result_json=?,completed_at=?
            WHERE operation_id=? AND lease_owner=? AND dispatch_epoch=? AND lease_until>?
              AND result_json IS NULL AND EXISTS(SELECT 1 FROM operations o
                  WHERE o.operation_id=operation_dispatch.operation_id AND o.status='RUNNING'
                    AND o.current_epoch=?)''',
            (encoded,time.time(),context.operation_id,context.lease_owner,context.epoch,time.time(),context.epoch))
        if changed.rowcount != 1:
            conn.rollback()
            return _outcome(context.operation_id,'UNKNOWN_OUTCOME',reason='STALE_WORKER_RESULT_REJECTED')
        conn.execute('UPDATE operations SET status=?,updated_at=? WHERE operation_id=?',
                     (state,time.time(),context.operation_id))
        if state in {'UNKNOWN_OUTCOME','CANCEL_UNCERTAIN','RECONCILING','RECONCILING_DELAYED'}:
            contract = contract_for(context.tool_name)
            guarantee = contract.side_effect_guarantee.value
            if not guarantee.startswith('READBACK_'):
                guarantee = 'READBACK_PASSIVE'
            schedule(context.operation_id,guarantee,
                     intervals=(0,) if guarantee == 'READBACK_IMMEDIATE' else contract.probe_schedule_seconds,
                     ttl_seconds=contract.reconciliation_ttl_seconds,conn=conn)
        conn.commit()
        return result
    except Exception:
        conn.rollback()
        raise
    finally:
        conn.close()


def timeout_outcome(operation_id, contract, error):
    """Persist uncertainty and schedule bounded readback."""
    g = contract.side_effect_guarantee
    state = ('RECONCILING_DELAYED' if g in {SideEffectGuarantee.READBACK_DELAYED,SideEffectGuarantee.READBACK_PASSIVE}
             else 'RECONCILING' if g is SideEffectGuarantee.READBACK_IMMEDIATE else 'UNKNOWN_OUTCOME')
    result = _outcome(operation_id,state,error=str(error),side_effect_guarantee=g.value)
    context = current_dispatch()
    if context:
        result = _finish(context,state,result)
        if json.loads(result).get('reason') == 'STALE_WORKER_RESULT_REJECTED':
            return result
    if operation_id and state.startswith('RECONCILING'):
        schedule(operation_id,g,intervals=(0,) if state == 'RECONCILING' else contract.probe_schedule_seconds,
                 ttl_seconds=contract.reconciliation_ttl_seconds,
                 callback_key=f'callback:{operation_id}' if g is SideEffectGuarantee.READBACK_PASSIVE else None)
    return result


def execute_tool_with_contract(agent: Any, tool_name: str, execute: Callable[[], Any], *,
                               task_id='', tool_call_id='', function_args=None,
                               allow_untracked=False, lease_seconds=3600,
                               parent_operation_id: str | None = None,
                               child_input_hash: str | None = None) -> Any:
    if allow_untracked and not getattr(agent,'_llm_ar_committed_attempt_id',None):
        # Explicit trusted library/test opt-in; no runtime call site sets this.
        return execute()
    if not isinstance(lease_seconds,(int,float)) or not 0 < lease_seconds <= 86400:
        raise OperationError('INVALID_OPERATION_LEASE')
    operation_id,contract = prepare_operation(
        agent, tool_name, task_id=task_id, tool_call_id=tool_call_id,
        function_args=function_args, parent_operation_id=parent_operation_id,
        child_input_hash=child_input_hash)
    context,replay = _claim(agent,operation_id,tool_call_id,lease_seconds)
    if context is None:
        return replay
    token = _context.set(context)
    try:
        try:
            result = execute()
        except BaseException as exc:
            if isinstance(exc,TimeoutError) or 'timeout' in type(exc).__name__.lower():
                return timeout_outcome(operation_id,contract,exc)
            state = 'CANCEL_UNCERTAIN' if isinstance(exc,(KeyboardInterrupt,SystemExit)) else 'UNKNOWN_OUTCOME'
            _finish(context,state,_outcome(operation_id,state,error=str(exc)))
            raise
        native = result
        if isinstance(native, str):
            try:
                native = json.loads(native)
            except (ValueError, TypeError):
                native = None
        if isinstance(native, dict) and native.get('execution_outcome') in {'UNKNOWN_OUTCOME','CANCEL_UNCERTAIN'}:
            state = native['execution_outcome']
            return _finish(context,state,_outcome(operation_id,state,native_result=result,
                           reason='NATIVE_EXECUTION_UNCERTAIN'))
        # A returned error is still a known dispatch result, not task success.
        # Replaying it cannot produce a second side effect.
        try:
            return _finish(context,'EXECUTED',result)
        except (TypeError,ValueError):
            return _finish(context,'UNKNOWN_OUTCOME',_outcome(operation_id,'UNKNOWN_OUTCOME',reason='RESULT_NOT_SERIALIZABLE'))
    finally:
        _context.reset(token)


def execute_child_tool_with_contract(agent: Any, tool_name: str, execute: Callable[[], Any], *,
                                     tool_call_id: str, function_args=None,
                                     lease_seconds=3600) -> Any:
    """Create a nested child operation under the current parent dispatch.

    Nested tools that are not in the model plan still get their own durable
    operation row, linked to the parent. Committed attempt evidence is never
    rewritten; a fresh PolicyGrant is issued for the child tool+hash instead.
    """
    parent = current_dispatch()
    if parent is None:
        raise OperationError('CHILD_OPERATION_REQUIRES_PARENT')
    from .policy_grant import issue_grants_for_report
    from .task_kernel import principal_for_session
    session_id = str(getattr(agent, 'session_id', '') or '')
    attempt = _committed_attempt(agent, tool_call_id)
    args = function_args if function_args is not None else {}
    input_hash = digest(args)
    conn = connect()
    try:
        conn.execute('BEGIN IMMEDIATE')
        row = conn.execute(
            '''SELECT v.report_json FROM model_attempts a
               JOIN attempt_validations v ON v.attempt_id=a.attempt_id
               WHERE a.attempt_id=? AND a.state='COMMITTED' AND a.session_id=?''',
            (attempt, session_id),
        ).fetchone()
        if row is None:
            raise OperationError('COMMITTED_VALIDATION_REQUIRED')
        report = json.loads(row['report_json'])
        scope = str(report.get('operation_scope') or attempt)
        # Grant only — do not mutate the immutable committed validation report.
        child_report = {
            'schema_valid': True,
            'policy_valid': True,
            'validator': 'phase3-child-grant',
            'calls': [{'tool_call_id': tool_call_id, 'tool_name': tool_name, 'input_hash': input_hash}],
        }
        issue_grants_for_report(
            conn,
            principal=principal_for_session(session_id),
            scope=scope,
            attempt_id=attempt,
            report=child_report,
        )
        conn.commit()
    except Exception:
        conn.rollback()
        raise
    finally:
        conn.close()
    return execute_tool_with_contract(
        agent,
        tool_name,
        execute,
        tool_call_id=tool_call_id,
        function_args=args,
        lease_seconds=lease_seconds,
        parent_operation_id=parent.operation_id,
        child_input_hash=input_hash,
    )
