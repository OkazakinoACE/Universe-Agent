"""Phase 2 behavior tests: real SQLite, files, worker threads and process crashes."""
from __future__ import annotations

import hashlib
import hmac
import json
import os
from pathlib import Path
import sqlite3
import subprocess
import sys
import tempfile
import threading
import time
import unittest
from types import SimpleNamespace
from unittest.mock import patch

from llm_ar.control_plane import ControlPlane, ControlPlaneError
from llm_ar.db import connect
from llm_ar.reconciliation import ReconciliationWorker, ProbeResult, schedule, bind_readback, due
from llm_ar.resource_ledger import register, recover_releases
from llm_ar.validation import canonical
from llm_ar.runtime_guard import stage_and_commit
from llm_ar.tool_gateway import execute_tool_with_contract, prepare_operation
from tests.ar.test_v031_reliability import agent_for, message


class RecoveryTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.env = patch.dict(os.environ, {'HERMES_HOME': self.tmp.name, 'AR_TEST_RECEIPT_SECRET': 's' * 40})
        self.env.start()
        self.c = connect()
        self.cp = ControlPlane(self.c)

    def tearDown(self):
        self.c.close()
        self.env.stop()
        self.tmp.cleanup()

    def operation(self, guarantee='READBACK_DELAYED', *, job=None, intervals=(0, 0), ttl=60):
        op = self.cp.create_operation(tool_name='test_external', guarantee=guarantee,
                                     model_attempt_id=None, job_id=job)
        self.c.execute("UPDATE operations SET status='UNKNOWN_OUTCOME' WHERE operation_id=?", (op,))
        self.c.execute('INSERT INTO operation_dispatch(operation_id,input_hash,contract_hash) VALUES(?,?,?)', (op, 'input-hash', 'contract-hash'))
        rid = schedule(op, guarantee, intervals=intervals, ttl_seconds=ttl, conn=self.c)
        return op, rid

    def bind(self, op, adapter='test', context=None):
        bind_readback(op, adapter_id=adapter, source_id='service-1', context=context,
                      credential_ref='env:AR_TEST_RECEIPT_SECRET', conn=self.c)

    def row(self, table, key, value):
        return dict(self.c.execute(f'SELECT * FROM {table} WHERE {key}=?', (value,)).fetchone())

    def envelope(self, op, *, event='event-1', outcome='APPLIED', **extra):
        body = dict(operation_id=op, input_hash='input-hash', source_id='service-1', event_id=event,
                    observed_at=time.time(), outcome=outcome, result={'receipt': 'external-1'},
                    evidence={'receipt_id': 'external-1'})
        body.update(extra)
        payload = canonical(body).encode()
        signature = hmac.new(os.environ['AR_TEST_RECEIPT_SECRET'].encode(), payload, hashlib.sha256).hexdigest()
        return payload, signature

    def test_schedule_is_idempotent_without_extending_ttl(self):
        op, rid = self.operation()
        before = self.row('reconciliations','reconciliation_id',rid)
        self.assertEqual(rid, schedule(op,'READBACK_DELAYED', ttl_seconds=9000, conn=self.c))
        self.assertEqual(before, self.row('reconciliations','reconciliation_id',rid))

    def test_schedule_participates_in_caller_transaction(self):
        op = self.cp.create_operation(tool_name='x',guarantee='READBACK_DELAYED',model_attempt_id=None)
        with self.assertRaises(RuntimeError):
            with self.cp.tx():
                schedule(op, 'READBACK_DELAYED', conn=self.c)
                raise RuntimeError('rollback')
        self.assertEqual(0,self.c.execute('SELECT count(*) FROM reconciliations').fetchone()[0])

    def test_pending_exhaustion_still_escalates_after_ttl(self):
        op,rid=self.operation(intervals=(0,))
        self.bind(op)
        adapter=SimpleNamespace(probe=lambda *a: ProbeResult('PENDING',{'receipt':'pending'}))
        worker=ReconciliationWorker(self.c,adapters={'test':adapter})
        self.assertEqual('PENDING',worker.run_once()[0]['outcome'])
        self.assertEqual([],worker.run_once())
        self.c.execute('UPDATE reconciliations SET escalation_at=? WHERE reconciliation_id=?',(time.time()-1,rid))
        self.assertEqual(1,len(due(conn=self.c)))
        self.assertEqual('ESCALATED',worker.run_once()[0]['outcome'])
        self.assertEqual('UNKNOWN_OUTCOME',self.row('operations','operation_id',op)['status'])

    def test_applied_probe_updates_replay_and_never_calls_tool(self):
        op,rid=self.operation();self.bind(op)
        worker=ReconciliationWorker(self.c,adapters={'test':SimpleNamespace(probe=lambda *a:ProbeResult('APPLIED',{'receipt':'ok'},'native result'))})
        self.assertEqual('APPLIED',worker.run_once()[0]['outcome'])
        self.assertEqual('RECONCILED',self.row('operations','operation_id',op)['status'])
        result=json.loads(json.loads(self.row('operation_dispatch','operation_id',op)['result_json'])['value'])
        self.assertEqual('native result',result['result'])
        self.assertFalse(result['automatic_retry_allowed'])

    def test_definitive_negative_does_not_auto_reissue(self):
        op,rid=self.operation();self.bind(op)
        worker=ReconciliationWorker(self.c,adapters={'test':SimpleNamespace(probe=lambda *a:ProbeResult('NOT_APPLIED',{'definitive_absence':True}))})
        self.assertEqual('NOT_APPLIED',worker.run_once()[0]['outcome'])
        self.assertEqual('CONFIRMED_NOT_EXECUTED',self.row('operations','operation_id',op)['status'])

    def test_weak_negative_is_unknown(self):
        op,rid=self.operation();self.bind(op)
        worker=ReconciliationWorker(self.c,adapters={'test':SimpleNamespace(probe=lambda *a:ProbeResult('NOT_APPLIED',{'http_status':404}))})
        self.assertEqual('UNKNOWN',worker.run_once()[0]['outcome'])
        self.assertNotEqual('RESOLVED',self.row('reconciliations','reconciliation_id',rid)['state'])

    def test_missing_adapter_is_not_success(self):
        op,rid=self.operation()
        self.assertEqual('UNKNOWN',ReconciliationWorker(self.c).run_once()[0]['outcome'])
        self.assertIn('UNAVAILABLE',self.row('reconciliations','reconciliation_id',rid)['evidence'])

    def test_two_workers_only_one_probe_and_no_sql_lock_during_io(self):
        op,rid=self.operation();self.bind(op)
        entered,release=threading.Event(),threading.Event();calls=[];errors=[]
        def probe(*args):
            calls.append(1);entered.set()
            if not release.wait(5):raise RuntimeError('test timeout')
            return ProbeResult('APPLIED',{'receipt':'once'})
        def run():
            worker=ReconciliationWorker(adapters={'test':SimpleNamespace(probe=probe)})
            try:worker.run_once()
            except Exception as exc:errors.append(exc)
            finally:worker.close()
        thread=threading.Thread(target=run);thread.start()
        try:
            self.assertTrue(entered.wait(5))
            self.cp.create_job('write while readback in progress')
            other=ReconciliationWorker(self.c,adapters={'test':SimpleNamespace(probe=probe)})
            self.assertEqual([],other.run_once())
        finally:
            release.set();thread.join(5)
        self.assertFalse(errors);self.assertEqual([1],calls)

    def test_stale_probe_lease_rejects_late_result(self):
        op,rid=self.operation();worker=ReconciliationWorker(self.c)
        row=worker.claim(rid)
        self.c.execute('UPDATE reconciliation_runtime SET lease_until=0 WHERE reconciliation_id=?',(rid,))
        self.assertEqual('STALE_PROBE',worker._settle(row,ProbeResult('APPLIED',{'receipt':'late'})))
        self.assertEqual('UNKNOWN_OUTCOME',self.row('operations','operation_id',op)['status'])

    def test_new_worker_epoch_rejects_old_result(self):
        op,rid=self.operation();w1=ReconciliationWorker(self.c);row=w1.claim(rid)
        self.c.execute('UPDATE reconciliation_runtime SET lease_until=0 WHERE reconciliation_id=?',(rid,))
        w2=ReconciliationWorker(self.c);new=w2.claim(rid)
        self.assertIsNotNone(new)
        self.assertEqual('STALE_PROBE',w1._settle(row,ProbeResult('APPLIED',{'receipt':'old'})))
        self.assertEqual('APPLIED',w2._settle(new,ProbeResult('APPLIED',{'receipt':'new'})))

    def test_operation_epoch_change_prevents_overwrite(self):
        op,rid=self.operation();worker=ReconciliationWorker(self.c);row=worker.claim(rid)
        self.c.execute('UPDATE operations SET current_epoch=current_epoch+1 WHERE operation_id=?',(op,))
        self.assertEqual('STALE_OPERATION',worker._settle(row,ProbeResult('APPLIED',{'receipt':'old'})))
        self.assertEqual('UNKNOWN_OUTCOME',self.row('operations','operation_id',op)['status'])

    def test_callback_auth_dedup_and_conflicting_event(self):
        op,rid=self.operation('READBACK_PASSIVE');self.bind(op)
        worker=ReconciliationWorker(self.c);payload,sig=self.envelope(op,outcome='PENDING')
        with self.assertRaises(ValueError):worker.accept_callback(payload,'bad')
        self.assertEqual(0,self.c.execute('SELECT count(*) FROM reconciliation_callbacks').fetchone()[0])
        self.assertEqual('PENDING',worker.accept_callback(payload,sig))
        self.assertEqual('DUPLICATE',worker.accept_callback(payload,sig))
        altered,signature=self.envelope(op,outcome='APPLIED')
        with self.assertRaisesRegex(ValueError,'CONFLICT'):worker.accept_callback(altered,signature)
        applied,signature=self.envelope(op,event='event-2')
        self.assertEqual('APPLIED',worker.accept_callback(applied,signature))
        self.assertEqual('DUPLICATE',worker.accept_callback(applied,signature))

    def test_callback_rejects_wrong_identity_old_time_and_ttl(self):
        op,rid=self.operation('READBACK_PASSIVE');self.bind(op);worker=ReconciliationWorker(self.c)
        for extra in ({'source_id':'other'},{'input_hash':'different'},{'observed_at':time.time()-1000},{'observed_at':time.time()+1000}):
            with self.subTest(extra=extra),self.assertRaises(ValueError):worker.accept_callback(*self.envelope(op,**extra))
        self.c.execute('UPDATE reconciliations SET escalation_at=0 WHERE reconciliation_id=?',(rid,))
        with self.assertRaises(ValueError):worker.accept_callback(*self.envelope(op))

    def test_callback_preempts_and_fences_inflight_probe(self):
        op,rid=self.operation();self.bind(op);worker=ReconciliationWorker(self.c);row=worker.claim(rid)
        self.assertEqual('APPLIED',worker.accept_callback(*self.envelope(op)))
        self.assertEqual('STALE_PROBE',worker._settle(row,ProbeResult('NOT_APPLIED',{'definitive_absence':True})))

    def test_signed_receipt_file_delayed_readback(self):
        op,rid=self.operation(intervals=(0,0,0));path=Path(self.tmp.name)/'receipt.json'
        self.bind(op,'signed_receipt_v1',{'receipt_path':str(path)})
        worker=ReconciliationWorker(self.c)
        self.assertEqual('PENDING',worker.run_once()[0]['outcome'])
        payload,sig=self.envelope(op)
        path.write_text(canonical({'payload':payload.decode(),'signature':sig}))
        self.assertEqual('APPLIED',worker.run_once()[0]['outcome'])

    def test_receipt_fifo_is_rejected_without_blocking(self):
        if not hasattr(os,'mkfifo'):self.skipTest('POSIX only')
        op,rid=self.operation();path=Path(self.tmp.name)/'fifo';os.mkfifo(path)
        self.bind(op,'signed_receipt_v1',{'receipt_path':str(path)})
        self.assertEqual('UNKNOWN',ReconciliationWorker(self.c).run_once()[0]['outcome'])

    def test_binding_cannot_be_changed(self):
        op,rid=self.operation();self.bind(op)
        self.bind(op)
        with self.assertRaises(ValueError):self.bind(op,'different')

    def test_ttl_records_residual_and_blocks_completion(self):
        job=self.cp.create_job('external');op,rid=self.operation(job=job)
        self.c.execute('UPDATE reconciliations SET escalation_at=0 WHERE reconciliation_id=?',(rid,))
        ReconciliationWorker(self.c).run_once()
        self.assertEqual(1,self.c.execute('SELECT count(*) FROM residual_effects WHERE job_id=?',(job,)).fetchone()[0])
        with self.assertRaises(sqlite3.IntegrityError):self.cp.transition_job(job,'COMPLETED',verifier_pass=True,evidence={'test':True})

    def test_crash_after_effect_recovers_via_cli_without_repeat(self):
        agent=agent_for();stage_and_commit(agent,message(),'tool_calls')
        op,_=prepare_operation(agent,'test_write',tool_call_id='call-1')
        effect=Path(self.tmp.name)/'effect';receipt=Path(self.tmp.name)/'receipt'
        self.bind(op,'signed_receipt_v1',{'receipt_path':str(receipt)})
        script='''import os,json,time,hmac,hashlib
from pathlib import Path
from tests.ar.test_v031_reliability import agent_for
from llm_ar.tool_gateway import execute_tool_with_contract,current_dispatch
from llm_ar.validation import canonical
agent=agent_for();agent._llm_ar_committed_attempt_id='attempt-1'
def effect():
 c=current_dispatch()
 Path(os.environ['HERMES_HOME'],'effect').write_text('one write')
 p=canonical(dict(operation_id=c.operation_id,input_hash=c.input_hash,source_id='service-1',event_id='crash-receipt',observed_at=time.time(),outcome='APPLIED',evidence={'receipt':'actual file write'},result='written'))
 sig=hmac.new(os.environ['AR_TEST_RECEIPT_SECRET'].encode(),p.encode(),hashlib.sha256).hexdigest()
 Path(os.environ['HERMES_HOME'],'receipt').write_text(canonical({'payload':p,'signature':sig}))
 os._exit(17)
execute_tool_with_contract(agent,'test_write',effect,tool_call_id='call-1')
'''
        result=subprocess.run([sys.executable,'-c',script],capture_output=True,text=True)
        self.assertEqual(17,result.returncode,result.stderr)
        self.c.execute('UPDATE operation_dispatch SET lease_until=0 WHERE operation_id=?',(op,))
        ReconciliationWorker(self.c).recover()
        self.c.execute('UPDATE reconciliations SET next_probe_at=0 WHERE operation_id=?',(op,))
        result=subprocess.run([sys.executable,'tools/ar_reconciliation.py','run'],capture_output=True,text=True)
        self.assertEqual(0,result.returncode,result.stderr+result.stdout)
        replay=json.loads(execute_tool_with_contract(agent,'test_write',lambda:self.fail('duplicate write'),tool_call_id='call-1'))
        self.assertEqual('RECONCILED',replay['status']);self.assertEqual('one write',effect.read_text())

    def test_cancel_schedules_reconciliation_atomically(self):
        agent=agent_for();stage_and_commit(agent,message(),'tool_calls')
        with self.assertRaises(KeyboardInterrupt):
            execute_tool_with_contract(agent,'test_write',lambda:(_ for _ in ()).throw(KeyboardInterrupt()),tool_call_id='call-1')
        op=self.c.execute('SELECT * FROM operations').fetchone()
        self.assertEqual('CANCEL_UNCERTAIN',op['status'])
        self.assertEqual(1,self.c.execute('SELECT count(*) FROM reconciliations').fetchone()[0])

    def test_release_outside_transaction_and_checkpoint_precedes_effect(self):
        job=self.cp.create_job('park');path=Path(self.tmp.name)/'resource';path.write_text('held')
        rid=register(job,'file',str(path),conn=self.c)
        def release(resource):
            other=connect()
            try:
                self.assertEqual(1,other.execute('SELECT count(*) FROM checkpoints').fetchone()[0])
                ControlPlane(other).create_job('concurrent SQL writer')
            finally:other.close()
            path.unlink()
            return True,{'file_absent':not path.exists()}
        checkpoint=self.cp.park_job(job,{'step':'step-1','credential_refs':['env:API_KEY']},release)
        self.assertFalse(path.exists());self.assertEqual('PARKED',self.row('jobs','job_id',job)['state'])
        self.assertEqual('RELEASED',self.row('resource_ledgers','resource_id',rid)['status'])
        self.assertEqual(checkpoint,self.cp.park_job(job,{'step':'step-1','credential_refs':['env:API_KEY']},lambda r:self.fail('repeat release')))

    def test_no_release_adapter_never_claims_released(self):
        for policy in ('RELEASE_ON_PARK','TTL_ONLY','DROP_HANDLE'):
            job=self.cp.create_job(policy);rid=register(job,'test','handle',release_policy=policy,expires_at=0,conn=self.c)
            self.cp.park_job(job,{'step':'s'})
            self.assertEqual('FAILED_RELEASE',self.row('resource_ledgers','resource_id',rid)['status'])
            self.assertEqual('BLOCKED_USER',self.row('jobs','job_id',job)['state'])
        self.assertEqual(3,self.c.execute('SELECT count(*) FROM residual_effects').fetchone()[0])

    def test_failed_release_and_late_release_keep_residual(self):
        for callback in (lambda r: (False,{'error':'not released'}),lambda r: (True,{})):
            job=self.cp.create_job('failed');register(job,'test','handle',conn=self.c)
            self.cp.park_job(job,{},callback)
            self.assertEqual('BLOCKED_USER',self.row('jobs','job_id',job)['state'])
        job=self.cp.create_job('late');rid=register(job,'test','h',conn=self.c)
        def late(r):
            self.c.execute('UPDATE resource_releases SET lease_until=0 WHERE resource_id=?',(rid,))
            recover_releases(self.c)
            return True,{'receipt':'too late'}
        self.cp.park_job(job,{},late)
        self.assertEqual('FAILED_RELEASE',self.row('resource_ledgers','resource_id',rid)['status'])

    def test_release_crash_recovery_does_not_repeat_external_release(self):
        job=self.cp.create_job('crash');path=Path(self.tmp.name)/'held';path.write_text('held')
        rid=register(job,'file',str(path),conn=self.c)
        script='''import os
from pathlib import Path
from llm_ar.control_plane import ControlPlane
cp=ControlPlane()
def release(r):
 Path(r['handle']).unlink()
 os._exit(19)
cp.park_job(%r,{'step':'s'},release)
''' % job
        result=subprocess.run([sys.executable,'-c',script],capture_output=True,text=True)
        self.assertEqual(19,result.returncode,result.stderr)
        self.assertFalse(path.exists())
        self.c.execute('UPDATE resource_releases SET lease_until=0 WHERE resource_id=?',(rid,))
        self.assertEqual(1,recover_releases(self.c))
        self.assertEqual(0,recover_releases(self.c))
        self.assertEqual('BLOCKED_USER',self.row('jobs','job_id',job)['state'])
        self.cp.park_job(job,{'step':'s'},lambda r:self.fail('release repeated'))

    def test_nested_park_rejected_before_io(self):
        job=self.cp.create_job('nested')
        with self.cp.tx(),self.assertRaises(ControlPlaneError):self.cp.park_job(job,{},lambda r:self.fail())
        self.assertEqual(0,self.c.execute('SELECT count(*) FROM checkpoints').fetchone()[0])

    def test_checkpoint_rejects_credentials_without_persisting(self):
        job=self.cp.create_job('secrets')
        for payload in ({'api_key':'sensitive'},{'nested':{'token':'secret'}},{'step':'Bearer token'},
                        {'credential_refs':['literal-secret']},{'artifact_refs':['https://user:password@host']},
                        {'step':'sk-'+'x'*30},{'cursor':True}):
            with self.subTest(payload=payload),self.assertRaises(ValueError):self.cp.park_job(job,payload)
        self.assertEqual(0,self.c.execute('SELECT count(*) FROM checkpoints').fetchone()[0])
        self.assertEqual('PERSISTED',self.row('jobs','job_id',job)['state'])

    def test_no_resources_parks_and_resource_acquisition_is_fenced(self):
        job=self.cp.create_job('no resources')
        self.cp.park_job(job,{'cursor':2,'artifact_refs':['artifact:abc'],'completed_operation_ids':['operation-1']})
        self.assertEqual('PARKED',self.row('jobs','job_id',job)['state'])
        with self.assertRaises(ControlPlaneError):register(job,'test','new',conn=self.c)

    def test_clean_terminal_states_reject_unknown_work(self):
        job=self.cp.create_job('work');self.operation(job=job)
        for state in ('COMPLETED','FAILED_FINAL','CANCELLED'):
            with self.subTest(state=state),self.assertRaises(sqlite3.IntegrityError):
                self.cp.transition_job(job,state,verifier_pass=True,evidence={'acceptance':'yes'})

    def test_capacity_remote_is_local_client_evidence_only(self):
        from llm_ar.runtime_guard import begin_attempt
        agent=SimpleNamespace(session_id='remote',model='fake',base_url='https://user:secret@example.invalid/v1')
        attempt,token=begin_attempt(agent,{'messages':[]})
        evidence=json.loads(self.row('capacity_evidence','attempt_id',attempt)['evidence_json'])
        self.assertEqual('REMOTE_ENDPOINT',evidence['model_location'])
        self.assertEqual('LOCAL_HOST_RAM',evidence['measurement_scope'])
        self.assertEqual('NOT_MEASURED',evidence['remote_capacity_status'])
        self.assertFalse(evidence['hard_reservation'])
        self.assertNotIn('secret',canonical(evidence))
        self.assertLess(token.reserved_bytes,256*1024*1024)

    def test_capacity_validates_negative_values_and_location(self):
        from llm_ar.physical_capacity import probe_and_reserve,model_location
        for required in (-1,True):
            with self.assertRaises(ValueError):probe_and_reserve(required)
        for ttl in (0,float('nan'),float('inf')):
            with self.assertRaises(ValueError):probe_and_reserve(0,ttl_seconds=ttl)
        self.assertEqual('LOCAL_LOOPBACK',model_location('http://127.0.0.1:8000/v1'))
        self.assertEqual('REMOTE_ENDPOINT',model_location('http://127.0.0.1.attacker.invalid'))

    def test_phase1_database_additive_upgrade(self):
        from llm_ar.state_schema import ensure_ar_schema
        c=sqlite3.connect(':memory:');c.row_factory=sqlite3.Row
        try:
            c.executescript((Path(__file__).parent/'fixtures/phase1_schema.sql').read_text())
            c.execute("INSERT INTO jobs(job_id,goal,state) VALUES('old','preserve me','PARKED')")
            c.execute("INSERT INTO operations(operation_id,tool_name,idempotency_key,side_effect_guarantee,status) VALUES('old-op','t','old','READBACK_PASSIVE','UNKNOWN_OUTCOME')")
            c.execute("INSERT INTO reconciliations(reconciliation_id,operation_id,probe_type,state,probe_schedule,max_probes,next_probe_at,escalation_at) VALUES('old-r','old-op','READBACK_PASSIVE','RECONCILING_DELAYED','[0]',1,0,9999999999)")
            c.commit();before=dict(c.execute('SELECT * FROM jobs').fetchone())
            ensure_ar_schema(c);ReconciliationWorker(c).recover()
            self.assertEqual(before,dict(c.execute('SELECT * FROM jobs').fetchone()))
            self.assertEqual(1,c.execute('SELECT count(*) FROM reconciliation_runtime').fetchone()[0])
        finally:c.close()

    def test_cli_entry_and_empty_status(self):
        result=subprocess.run([sys.executable,'-m','hermes_cli.ar_commands','reconcile','status'],capture_output=True,text=True)
        self.assertEqual(0,result.returncode,result.stderr)
        self.assertFalse(json.loads(result.stdout)['automatic_retry_allowed'])

    def test_turn_completion_rejects_uncertainty_and_clears_after_readback(self):
        from llm_ar.completion_guard import turn_reliability
        agent=agent_for();stage_and_commit(agent,message(),'tool_calls')
        execute_tool_with_contract(agent,'test_write',lambda:(_ for _ in ()).throw(TimeoutError()),tool_call_id='call-1')
        self.assertFalse(turn_reliability(agent)['verified'])
        op=self.c.execute('SELECT operation_id FROM operations').fetchone()[0]
        self.bind(op)
        self.c.execute('UPDATE reconciliations SET next_probe_at=0 WHERE operation_id=?',(op,))
        worker=ReconciliationWorker(self.c,adapters={'test':SimpleNamespace(probe=lambda *a:ProbeResult('APPLIED',{'receipt':'yes'},'ok'))})
        worker.run_once()
        self.assertTrue(turn_reliability(agent)['verified'])

    def test_finalizer_uses_real_durable_guard(self):
        import ast
        agent=agent_for();agent.max_iterations=10
        stage_and_commit(agent,message(),'tool_calls')
        execute_tool_with_contract(agent,'test_write',lambda:(_ for _ in ()).throw(TimeoutError()),tool_call_id='call-1')
        tree=ast.parse((Path(__file__).resolve().parents[2]/'agent/turn_finalizer.py').read_text())
        fn=next(n for n in tree.body if isinstance(n,ast.FunctionDef) and n.name=='finalize_turn')
        start=next(i for i,n in enumerate(fn.body) if isinstance(n,ast.Assign) and isinstance(n.targets[0],ast.Name) and n.targets[0].id=='normal_text_response')
        end=next(i for i,n in enumerate(fn.body) if isinstance(n,ast.Assign) and isinstance(n.targets[0],ast.Name) and n.targets[0].id=='completed')
        namespace=dict(agent=agent,turn_id='turn-1',final_response='Done',failed=False,api_call_count=1,_turn_exit_reason='text_response(stop)')
        exec(compile(ast.Module(body=fn.body[start:end+1],type_ignores=[]),'finalizer-guard','exec'),namespace)
        self.assertFalse(namespace['completed'])
        self.assertIn('unverified',namespace['final_response'])

    def test_unknown_phase2_schema_rejected(self):
        from llm_ar.state_schema import ensure_ar_schema
        self.c.execute("UPDATE state_meta SET value='999' WHERE key='llm_ar_phase2_schema_version'")
        with self.assertRaises(sqlite3.DatabaseError):ensure_ar_schema(self.c)

    def test_worker_refuses_caller_transaction(self):
        with self.cp.tx(),self.assertRaises(RuntimeError):ReconciliationWorker(self.c).run_once()

    def test_native_timeout_result_is_not_marked_executed(self):
        agent=agent_for();stage_and_commit(agent,message(),'tool_calls')
        native=canonical({'execution_outcome':'UNKNOWN_OUTCOME','exit_code':124,'output':'partial'})
        result=json.loads(execute_tool_with_contract(agent,'test_write',lambda:native,tool_call_id='call-1'))
        self.assertEqual('UNKNOWN_OUTCOME',result['status'])
        self.assertEqual(native,result['native_result'])
        self.assertEqual(1,self.c.execute('SELECT count(*) FROM reconciliations').fetchone()[0])

    def test_terminal_transport_exception_does_not_retry_claimed_command(self):
        import ast
        from llm_ar.tool_gateway import _context,DispatchContext
        tree=ast.parse((Path(__file__).resolve().parents[2]/'tools/terminal_tool.py').read_text())
        loops=[n for n in ast.walk(tree) if isinstance(n,ast.While) and 'retry_count <= max_retries' in ast.unparse(n.test)]
        self.assertEqual(1,len(loops))
        # Execute the actual foreground retry loop with a backend that writes then
        # raises. No copies of the retry implementation are used in this test.
        statements=[*ast.parse('retry_count=0').body,loops[0],ast.Return(value=ast.Name(id='result',ctx=ast.Load()))]
        fn=ast.FunctionDef(name='run',args=ast.arguments(posonlyargs=[],args=[],kwonlyargs=[],kw_defaults=[],defaults=[]),body=statements,decorator_list=[])
        tree=ast.fix_missing_locations(ast.Module(body=[fn],type_ignores=[]))
        writes=[]
        def execute(*a,**k):
            writes.append('external write')
            raise ConnectionError('connection lost after write')
        ns=dict(retry_count=0,max_retries=3,_resolve_command_cwd=lambda **kw:None,
                workdir=None,env=SimpleNamespace(execute=execute),cwd=None,effective_timeout=30,
                command='write',json=json)
        exec(compile(tree,'actual-terminal-retry-loop','exec'),ns)
        token=_context.set(DispatchContext('op','key','attempt','call','terminal','hash','owner',1))
        try:result=json.loads(ns['run']())
        finally:_context.reset(token)
        self.assertEqual(['external write'],writes)
        self.assertEqual('UNKNOWN_OUTCOME',result['execution_outcome'])


if __name__=='__main__':unittest.main()
