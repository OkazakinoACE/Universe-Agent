"""Phase 1 acceptance; stdlib unittest also permits an offline diagnostic run."""
import json
import os
import tempfile
import unittest
from types import SimpleNamespace
from unittest.mock import patch

from llm_ar.db import connect
from llm_ar.runtime_guard import stage_and_commit, AttemptCommitError
from llm_ar.tool_gateway import execute_tool_with_contract


def message(arguments='{"value":1}', name='test_write', call_id='call-1'):
    return SimpleNamespace(content=None, tool_calls=[SimpleNamespace(
        id=call_id, type='function', function=SimpleNamespace(name=name, arguments=arguments))])


def agent_for(attempt='attempt-1'):
    return SimpleNamespace(session_id='session-1', model='fake-local',
        _llm_ar_attempt_id=attempt, _current_turn_id='turn-1',
        valid_tool_names={'test_write'}, tools=[{'type':'function','function':{
            'name':'test_write','parameters':{'type':'object','properties':{
                'value':{'type':'integer'}},'required':['value'],'additionalProperties':False}}}])


class ReliabilityAcceptance(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.env = patch.dict(os.environ, {'HERMES_HOME':self.tmp.name})
        self.env.start()
    def tearDown(self):
        self.env.stop()
        self.tmp.cleanup()

    def test_repeat_delivery_executes_once(self):
        agent = agent_for()
        stage_and_commit(agent, message(), 'tool_calls')
        calls = []
        for _ in range(10):
            result = execute_tool_with_contract(agent, 'test_write',
                lambda: calls.append(1) or '{"success":true}', tool_call_id='call-1')
            self.assertEqual(result, '{"success":true}')
        self.assertEqual(len(calls), 1)

    def test_invalid_json_cannot_commit(self):
        agent = agent_for()
        with self.assertRaises(AttemptCommitError):
            stage_and_commit(agent, message('{'), 'tool_calls')

    def test_memory_entries_do_not_overwrite_or_gain_user_trust(self):
        from tools.memory_tool import MemoryStore, memory_tool
        from llm_ar.memory import BitemporalMemoryStore
        store = MemoryStore()
        for text in ['First independent note', 'Second independent note']:
            self.assertTrue(json.loads(memory_tool(action='add',content=text,store=store))['success'])
        db = connect()
        try:
            rows = BitemporalMemoryStore(db).hard_scope_current(predicate='entry')
            self.assertEqual({row['value'] for row in rows}, {'First independent note','Second independent note'})
            self.assertTrue(all(row['trust_level'] != 'USER_ASSERTED' for row in rows))
        finally:
            db.close()


class ExtendedAcceptance(unittest.TestCase):
    setUp = ReliabilityAcceptance.setUp
    tearDown = ReliabilityAcceptance.tearDown
    def committed(self, attempt='attempt-1', args='{"value":1}'):
        agent = agent_for(attempt)
        stage_and_commit(agent,message(args),'tool_calls')
        return agent

    def read_rows(self, sql, params=()):
        db=connect()
        try:
            return [dict(r) for r in db.execute(sql,params)]
        finally:
            db.close()

    def test_same_key_changed_payload_conflicts(self):
        from llm_ar.tool_gateway import OperationError
        first=self.committed()
        execute_tool_with_contract(first,'test_write',lambda:'first',tool_call_id='call-1',function_args={'value':1})
        second=self.committed('attempt-2','{"value":2}')
        with self.assertRaisesRegex(OperationError,'IDEMPOTENCY_CONFLICT'):
            execute_tool_with_contract(second,'test_write',lambda:self.fail('second write'),tool_call_id='call-1',function_args={'value':2})

    def test_same_call_different_attempt_replays(self):
        first=self.committed()
        execute_tool_with_contract(first,'test_write',lambda:{'receipt':'r-1'},tool_call_id='call-1',function_args={'value':1})
        second=self.committed('attempt-2')
        result=execute_tool_with_contract(second,'test_write',lambda:self.fail('second write'),tool_call_id='call-1',function_args={'value':1})
        self.assertEqual(result,{'receipt':'r-1'})

    def test_restart_uses_committed_scope(self):
        first=self.committed()
        execute_tool_with_contract(first,'test_write',lambda:'receipt',tool_call_id='call-1')
        restarted=agent_for()
        restarted._current_turn_id='different-after-restart'
        restarted._llm_ar_committed_attempt_id='attempt-1'
        result=execute_tool_with_contract(restarted,'test_write',lambda:self.fail('reissued'),tool_call_id='call-1')
        self.assertEqual(result,'receipt')

    def test_two_workers_and_no_database_lock_during_tool(self):
        import concurrent.futures
        import threading
        agent=self.committed()
        entered=threading.Event(); release=threading.Event(); calls=[]
        def write():
            calls.append(1); entered.set()
            if not release.wait(5): raise AssertionError('release timeout')
            return 'written'
        with concurrent.futures.ThreadPoolExecutor(max_workers=2) as pool:
            one=pool.submit(execute_tool_with_contract,agent,'test_write',write,tool_call_id='call-1')
            self.assertTrue(entered.wait(5))
            try:
                two=pool.submit(execute_tool_with_contract,agent,'test_write',write,tool_call_id='call-1')
                self.assertEqual(json.loads(two.result(timeout=5))['status'],'RUNNING')
                db=connect()
                try:
                    db.execute('BEGIN IMMEDIATE')
                    db.execute("INSERT INTO state_meta VALUES('during-tool','yes')")
                    db.commit()
                finally: db.close()
            finally: release.set()
            self.assertEqual(one.result(timeout=5),'written')
        self.assertEqual(len(calls),1)

    def test_crash_after_external_write_does_not_resend(self):
        import subprocess,sys
        from pathlib import Path
        agent=self.committed()
        code="""from types import SimpleNamespace
from pathlib import Path
import os
from llm_ar.tool_gateway import execute_tool_with_contract
agent=SimpleNamespace(session_id='session-1',_llm_ar_committed_attempt_id='attempt-1')
def write():
    Path(os.environ['HERMES_HOME'],'external_receipt').write_text('sent')
    os._exit(17)
execute_tool_with_contract(agent,'test_write',write,tool_call_id='call-1')
"""
        proc=subprocess.run([sys.executable,'-c',code],capture_output=True,text=True,timeout=10)
        self.assertEqual(proc.returncode,17,proc.stderr)
        self.assertEqual(Path(self.tmp.name,'external_receipt').read_text(),'sent')
        db=connect()
        try: db.execute('UPDATE operation_dispatch SET lease_until=0')
        finally: db.close()
        result=json.loads(execute_tool_with_contract(agent,'test_write',lambda:self.fail('resent'),tool_call_id='call-1'))
        self.assertEqual(result['status'],'UNKNOWN_OUTCOME')
        self.assertFalse(result['automatic_retry_allowed'])

    def test_stale_epoch_cannot_commit(self):
        from llm_ar.tool_gateway import current_dispatch
        agent=self.committed()
        def write():
            context=current_dispatch(); db=connect()
            try: db.execute('UPDATE operations SET current_epoch=current_epoch+1 WHERE operation_id=?',(context.operation_id,))
            finally: db.close()
            return 'not-authoritative'
        result=json.loads(execute_tool_with_contract(agent,'test_write',write,tool_call_id='call-1'))
        self.assertEqual(result['reason'],'STALE_WORKER_RESULT_REJECTED')
        self.assertIsNone(self.read_rows('SELECT result_json FROM operation_dispatch')[0]['result_json'])

    def test_timeout_result_replayed_without_resending(self):
        agent=self.committed(); calls=[]
        def timeout(): calls.append(1); raise TimeoutError('unknown receipt')
        for _ in range(2):
            result=json.loads(execute_tool_with_contract(agent,'test_write',timeout,tool_call_id='call-1'))
            self.assertEqual(result['status'],'UNKNOWN_OUTCOME')
            self.assertFalse(result['automatic_retry_allowed'])
        self.assertEqual(calls,[1])

    def test_cancel_remains_uncertain(self):
        agent=self.committed()
        def cancel(): raise KeyboardInterrupt()
        with self.assertRaises(KeyboardInterrupt):
            execute_tool_with_contract(agent,'test_write',cancel,tool_call_id='call-1')
        result=json.loads(execute_tool_with_contract(agent,'test_write',lambda:self.fail('reissued'),tool_call_id='call-1'))
        self.assertEqual(result['status'],'CANCEL_UNCERTAIN')

    def test_untracked_calls_require_explicit_opt_in(self):
        from llm_ar.tool_gateway import OperationError
        agent=agent_for()
        with self.assertRaisesRegex(OperationError,'UNTRACKED_DISPATCH_BLOCKED'):
            execute_tool_with_contract(agent,'test_write',lambda:self.fail('untracked write'))
        self.assertEqual(execute_tool_with_contract(agent,'test_write',lambda:'trusted direct test',allow_untracked=True),'trusted direct test')

    def test_execution_middleware_cannot_mutate_claim(self):
        from llm_ar.tool_gateway import assert_dispatch_arguments,OperationError
        agent=self.committed()
        def middleware():
            assert_dispatch_arguments('test_write',{'value':2})
            self.fail('mutated write ran')
        with self.assertRaisesRegex(OperationError,'INPUT_CHANGED'):
            execute_tool_with_contract(agent,'test_write',middleware,tool_call_id='call-1',function_args={'value':1})

    def test_actual_payload_bound_to_commit(self):
        from llm_ar.tool_gateway import OperationError
        agent=self.committed()
        with self.assertRaisesRegex(OperationError,'COMMITTED_INPUT_MISMATCH'):
            execute_tool_with_contract(agent,'test_write',lambda:self.fail('mutated write'),tool_call_id='call-1',function_args={'value':2})

    def test_invalid_schema_cases_have_no_commit(self):
        values=['[]','{"value":"one"}','{}','{"value":true}',
                '{"value":1,"value":2}','{"value":NaN}','{"value":1,"extra":2}']
        for i,args in enumerate(values):
            with self.subTest(args=args):
                agent=agent_for(f'invalid-{i}')
                with self.assertRaises(AttemptCommitError):
                    stage_and_commit(agent,message(args),'tool_calls',schema_valid=True,policy_valid=True)
                rows=self.read_rows('SELECT state FROM model_attempts WHERE attempt_id=?',(f'invalid-{i}',))
                self.assertEqual(rows[0]['state'],'ABORTED_PROTOCOL')
                self.assertIsNone(agent._llm_ar_committed_attempt_id)
        self.assertEqual(self.read_rows('SELECT * FROM operations'),[])

    def test_policy_denial_is_recorded(self):
        agent=agent_for();agent.valid_tool_names=set()
        with self.assertRaises(AttemptCommitError): stage_and_commit(agent,message(),'tool_calls')
        report=json.loads(self.read_rows('SELECT report_json FROM attempt_validations')[0]['report_json'])
        self.assertFalse(report['policy_valid']);self.assertTrue(report['schema_valid'])
        self.assertIn('TOOL_NOT_ALLOWED',report['policy_errors'][0])

    def test_guardrail_denial_is_recorded(self):
        agent=agent_for()
        agent._tool_guardrails=SimpleNamespace(before_call=lambda *a:SimpleNamespace(allows_execution=False,code='explicit-deny'))
        with self.assertRaises(AttemptCommitError): stage_and_commit(agent,message(),'tool_calls')
        report=json.loads(self.read_rows('SELECT report_json FROM attempt_validations')[0]['report_json'])
        self.assertIn('explicit-deny',report['policy_errors'][0])

    def test_duplicate_call_ids_rejected(self):
        msg=message();msg.tool_calls.append(msg.tool_calls[0])
        with self.assertRaises(AttemptCommitError): stage_and_commit(agent_for(),msg,'tool_calls')

    def test_terminal_attempt_not_rewritten(self):
        agent=self.committed()
        with self.assertRaises(AttemptCommitError): stage_and_commit(agent,message('{"value":2}'),'tool_calls')
        self.assertEqual(self.read_rows('SELECT state FROM model_attempts')[0]['state'],'COMMITTED')
        self.assertIsNone(agent._llm_ar_committed_attempt_id)

    def test_truncated_tool_but_plain_text_partial(self):
        with self.assertRaises(AttemptCommitError): stage_and_commit(agent_for(),message(),'length')
        agent=agent_for('text-1')
        stage_and_commit(agent,SimpleNamespace(content='partial answer',tool_calls=None),'length')
        report=json.loads(self.read_rows('SELECT report_json FROM attempt_validations WHERE attempt_id=?',('text-1',))[0]['report_json'])
        self.assertTrue(report['partial'])

    def test_unsupported_schema_does_not_pass_via_not(self):
        agent=agent_for()
        agent.tools[0]['function']['parameters']={'not':{'format':'custom'}}
        with self.assertRaises(AttemptCommitError): stage_and_commit(agent,message(),'tool_calls')

    def test_deferred_tool_binding(self):
        agent=agent_for()
        bridge={'name':'tool_call','parameters':{'type':'object','required':['name','arguments'],
                'properties':{'name':{'type':'string'},'arguments':{}}}}
        agent.tools=[{'type':'function','function':bridge}];agent.valid_tool_names={'tool_call'}
        msg=message('{"name":"mcp_write","arguments":{"value":1}}',name='tool_call')
        schema={'type':'object','properties':{'value':{'type':'integer'}},'required':['value']}
        stage_and_commit(agent,msg,'tool_calls',deferred_schemas={'mcp_write':schema})
        self.assertEqual(execute_tool_with_contract(agent,'mcp_write',lambda:'receipt',tool_call_id='call-1',function_args={'value':1}),'receipt')

    def test_memory_replace_preserves_identity_and_other_target(self):
        from tools.memory_tool import MemoryStore,memory_tool
        store=MemoryStore()
        for target,text in [('memory','Alpha note'),('memory','Beta note'),('user','Alpha note')]:
            memory_tool(action='add',target=target,content=text,store=store)
        old=self.read_rows("SELECT * FROM memory_claims WHERE value_json=? AND subject LIKE 'memory:memory:%'",('"Alpha note"',))[0]
        result=json.loads(memory_tool(action='replace',old_text='Alpha',content='Alpha note improved',store=store))
        self.assertTrue(result['llm_ar_temporal_sync']['success'])
        rows=self.read_rows("SELECT * FROM memory_claims WHERE status='ACTIVE'")
        self.assertEqual(len(rows),3)
        replacement=next(r for r in rows if json.loads(r['value_json'])=='Alpha note improved')
        self.assertEqual(replacement['subject'],old['subject'])
        self.assertEqual(self.read_rows('SELECT status FROM memory_claims WHERE claim_id=?',(old['claim_id'],))[0]['status'],'SUPERSEDED')
        memory_tool(action='remove',old_text='Alpha',store=store)
        values=[json.loads(r['value_json']) for r in self.read_rows("SELECT * FROM memory_claims WHERE status='ACTIVE'")]
        self.assertCountEqual(values,['Alpha note','Beta note'])

    def test_memory_batch_and_approval_share_sync(self):
        from tools.memory_tool import MemoryStore,memory_tool,apply_memory_pending
        store=MemoryStore()
        result=json.loads(memory_tool(operations=[{'action':'add','content':'One note'},
            {'action':'add','content':'Two note'},{'action':'replace','old_text':'One','content':'One revised'}],store=store))
        self.assertEqual(result['llm_ar_temporal_sync']['status'],'SYNCED')
        result=apply_memory_pending({'action':'remove','target':'memory','old_text':'Two'},store)
        self.assertEqual(result['llm_ar_temporal_sync']['status'],'SYNCED')
        values=[json.loads(r['value_json']) for r in self.read_rows("SELECT * FROM memory_claims WHERE status='ACTIVE'")]
        self.assertEqual(values,['One revised'])

    def test_memory_duplicate_and_readd_do_not_erase_changed_entry(self):
        from tools.memory_tool import MemoryStore,memory_tool
        store=MemoryStore()
        for _ in range(2): memory_tool(action='add',content='Original note',store=store)
        self.assertEqual(len(self.read_rows('SELECT * FROM memory_claims')),1)
        memory_tool(action='replace',old_text='Original',content='Revised note',store=store)
        memory_tool(action='add',content='Original note',store=store)
        self.assertEqual(len(self.read_rows("SELECT * FROM memory_claims WHERE status='ACTIVE'")),2)

    def test_memory_sql_failure_does_not_claim_full_sync(self):
        from tools.memory_tool import MemoryStore,memory_tool
        store=MemoryStore()
        with patch('llm_ar.memory_mirror.mirror_changes',side_effect=RuntimeError('disk unavailable')):
            result=json.loads(memory_tool(action='add',content='Written note',store=store))
        self.assertTrue(result['success']) # native Markdown result
        self.assertFalse(result['done'])
        self.assertEqual(result['llm_ar_temporal_sync']['status'],'SYNC_FAILED')

    def test_memory_batch_sql_rollback_is_atomic(self):
        from tools.memory_tool import MemoryStore,memory_tool
        from llm_ar.memory import BitemporalMemoryStore
        real=BitemporalMemoryStore.promote
        def promote(store,**kw):
            if kw['value']=='Second note': raise RuntimeError('second insert failed')
            return real(store,**kw)
        with patch.object(BitemporalMemoryStore,'promote',promote):
            result=json.loads(memory_tool(operations=[{'action':'add','content':'First note'},
                {'action':'add','content':'Second note'}],store=MemoryStore()))
        self.assertFalse(result['llm_ar_temporal_sync']['success'])
        self.assertEqual(self.read_rows('SELECT * FROM memory_claims'),[])
        self.assertEqual(self.read_rows('SELECT * FROM outbox_events'),[])

    def test_memory_runtime_source_is_traceable_without_trust_upgrade(self):
        from tools.memory_tool import MemoryStore,memory_tool,MEMORY_SCHEMA
        agent=agent_for();agent.valid_tool_names={'memory'};agent.tools=[{'type':'function','function':MEMORY_SCHEMA}]
        args={'action':'add','target':'memory','content':'A useful model conclusion'}
        stage_and_commit(agent,message(json.dumps(args),name='memory'),'tool_calls')
        result=execute_tool_with_contract(agent,'memory',lambda:memory_tool(**args,store=MemoryStore()),tool_call_id='call-1',function_args=args)
        self.assertTrue(json.loads(result)['llm_ar_temporal_sync']['success'])
        row=self.read_rows('SELECT * FROM memory_claims')[0]
        self.assertEqual(row['trust_level'],'LOW');self.assertEqual(row['derived_from_untrusted'],1)
        self.assertIn('operation:',row['source_ref']);self.assertIn('attempt-1',row['source_ref'])

    def test_frozen_memory_prompt_is_unchanged(self):
        from tools.memory_tool import MemoryStore,memory_tool
        store=MemoryStore();store.load_from_disk()
        before=store.format_for_system_prompt('memory')
        memory_tool(action='add',content='New durable note',store=store)
        self.assertEqual(store.format_for_system_prompt('memory'),before)

    def test_unknown_schema_major_refused(self):
        import sqlite3
        db=connect()
        db.execute("UPDATE state_meta SET value='2' WHERE key='llm_ar_reliability_schema_version'");db.close()
        with self.assertRaises(sqlite3.DatabaseError): connect()

    def test_context_local_profile_isolation(self):
        from hermes_constants import set_hermes_home_override,reset_hermes_home_override
        from pathlib import Path
        other=Path(self.tmp.name)/'second-profile'
        token=set_hermes_home_override(other)
        try:
            agent=self.committed()
            execute_tool_with_contract(agent,'test_write',lambda:'other',tool_call_id='call-1')
        finally: reset_hermes_home_override(token)
        self.assertTrue((other/'state.db').exists())
        self.assertEqual(self.read_rows('SELECT * FROM operations'),[])


    def test_same_text_memory_remove_retracts_one_entry(self):
        from tools.memory_tool import MemoryStore,memory_tool
        store=MemoryStore()
        memory_tool(action='add',content='First note',store=store)
        memory_tool(action='add',content='Second note',store=store)
        memory_tool(action='replace',old_text='First',content='Second note',store=store)
        memory_tool(action='remove',old_text='Second',store=store)
        self.assertEqual(len(self.read_rows("SELECT * FROM memory_claims WHERE status='ACTIVE'")),1)

    def test_runtime_wiring_passes_arguments_and_validates_before_emit(self):
        import ast
        from pathlib import Path
        root=Path(__file__).resolve().parents[2]
        count=0
        for name in ['agent/tool_executor.py','agent/agent_runtime_helpers.py']:
            tree=ast.parse((root/name).read_text(encoding='utf-8'))
            for node in ast.walk(tree):
                if isinstance(node,ast.Call) and isinstance(node.func,ast.Name) and node.func.id=='execute_tool_with_contract':
                    count+=1
                    self.assertIn('function_args',{kw.arg for kw in node.keywords})
                    self.assertNotIn('allow_untracked',{kw.arg for kw in node.keywords})
        self.assertGreater(count,0)
        source=(root/'agent/conversation_loop.py').read_text(encoding='utf-8')
        self.assertNotIn('schema_valid=True, policy_valid=True',source)
        self.assertLess(source.index('commit_model_response(agent, assistant_message, finish_reason)'),
                        source.index('agent._emit_interim_assistant_message(assistant_msg)'))

    def test_partial_validation_reaches_turn_result(self):
        import ast
        from pathlib import Path
        tree=ast.parse((Path(__file__).resolve().parents[2]/'agent/turn_finalizer.py').read_text(encoding='utf-8'))
        fn=next(n for n in tree.body if isinstance(n,ast.FunctionDef) and n.name=='finalize_turn')
        names={'normal_text_response','validation_partial','completed'}
        nodes=[n for n in fn.body if isinstance(n,ast.Assign) and isinstance(n.targets[0],ast.Name) and n.targets[0].id in names]
        namespace={'agent':SimpleNamespace(_llm_ar_last_validation_report={'partial':True},max_iterations=10),
                   '_turn_exit_reason':'text_response(finish_reason=length)','final_response':'truncated',
                   'failed':False,'api_call_count':1,'reliability':{'verified':True}}
        exec(compile(ast.Module(body=nodes,type_ignores=[]),'finalizer-status','exec'),namespace)
        self.assertFalse(namespace['completed']);self.assertTrue(namespace['validation_partial'])

    def test_installer_manifest_checks_accept_current_version(self):
        import subprocess,sys,re
        from pathlib import Path
        from llm_ar.contracts import ARCHITECTURE_VERSION
        root=Path(__file__).resolve().parents[2]
        source=(root/'tools/install_protected_macos.sh').read_text(encoding='utf-8')
        manifest=Path(self.tmp.name)/'manifest.json'
        snippets=re.findall(r"<<'PY_TRUST(?:_TEST)?_MANIFEST'[^\n]*\n(.*?)\nPY_TRUST(?:_TEST)?_MANIFEST",source,re.S)
        self.assertTrue(snippets)
        for version,accepted in [(ARCHITECTURE_VERSION,True),('0.3',True),('unexpected',False)]:
            manifest.write_text(json.dumps({'architecture_name':'LLM A.R.','architecture_version':version}),encoding='utf-8')
            for snippet in snippets:
                result=subprocess.run([sys.executable,'-',str(manifest)],input=snippet,capture_output=True,text=True,timeout=5)
                self.assertEqual(result.returncode==0,accepted)


if __name__ == "__main__":
    unittest.main(verbosity=2)
