import json, sqlite3, time
import pytest
from llm_ar.state_schema import ensure_ar_schema
from llm_ar.contracts import SideEffectGuarantee, TerminalState
from llm_ar.control_plane import ControlPlane, ControlPlaneError
from llm_ar.memory import BitemporalMemoryStore
from llm_ar.runtime_guard import stage_and_commit, assert_agent_attempt_committed

def db():
 c=sqlite3.connect(':memory:'); c.row_factory=sqlite3.Row; c.execute('PRAGMA foreign_keys=ON'); ensure_ar_schema(c); return c

def test_persist_request_and_outbox_atomic():
 c=db(); cp=ControlPlane(c); rid=cp.persist_request(session_id='s',message_id=1,content_hash='h')
 assert c.execute('select state from requests where request_id=?',(rid,)).fetchone()[0]=='PERSISTED'
 assert c.execute('select count(*) from outbox_events').fetchone()[0]==1

def test_inbox_dedup():
 cp=ControlPlane(db()); assert cp.inbox_once('x','e'); assert not cp.inbox_once('x','e')

def test_residual_terminal_cannot_be_hidden():
 c=db(); cp=ControlPlane(c); jid=cp.create_job('g')
 cp.transition_job(jid,TerminalState.FAILED_FINAL)
 c.execute("update jobs set state='PERSISTED' where job_id=?",(jid,)); c.commit()
 aid='a'; c.execute("insert into model_attempts(attempt_id,state,schema_valid,policy_valid) values(?,?,1,1)",(aid,'COMMITTED')); c.commit()
 op=cp.create_operation(tool_name='t',guarantee=SideEffectGuarantee.NON_FENCED_EXTERNAL,model_attempt_id=aid,job_id=jid)
 cp.record_residual(job_id=jid,operation_id=op,effect_type='FAILED_COMPENSATION',description='x',owner='ops')
 with pytest.raises(ControlPlaneError): cp.transition_job(jid,TerminalState.FAILED_FINAL)
 cp.transition_job(jid,TerminalState.FAILED_WITH_RESIDUAL_EFFECTS)

def test_bitemporal_supersession_hard_scope():
 c=db(); m=BitemporalMemoryStore(c); a=m.promote(subject='db',predicate='scheme',value='A'); b=m.promote(subject='db',predicate='scheme',value='B')
 rows=m.hard_scope_current(subject='db',predicate='scheme'); assert [r['value'] for r in rows]==['B']
 assert c.execute('select status,superseded_by from memory_claims where claim_id=?',(a,)).fetchone()['status']=='SUPERSEDED'

def test_untrusted_transform_cannot_wash_trust():
 c=db(); m=BitemporalMemoryStore(c); cid=m.promote(subject='web',predicate='fact',value='x',trust_level='UNTRUSTED',derived_from_untrusted=True,transformation_trust=.8,lineage_chain=[{'source':'web'}])
 r=c.execute('select trust_score,derived_from_untrusted from memory_claims where claim_id=?',(cid,)).fetchone(); assert r['trust_score']<=.2 and r['derived_from_untrusted']==1

def test_operation_requires_committed_attempt():
 c=db(); cp=ControlPlane(c); c.execute("insert into model_attempts(attempt_id,state) values('a','STAGED')")
 with pytest.raises(sqlite3.IntegrityError): cp.create_operation(tool_name='t',guarantee='NON_FENCED_EXTERNAL',model_attempt_id='a')

def test_phase_aware_attempt_reuses_admitted_attempt(tmp_path, monkeypatch):
 import types
 import llm_ar.runtime_guard as rg
 from llm_ar.physical_capacity import PhysicalDispatchToken
 monkeypatch.setenv('HERMES_HOME',str(tmp_path))
 monkeypatch.setattr(rg,'probe_and_reserve',lambda *a,**k: PhysicalDispatchToken('dispatch',time.time(),time.time()+30,10**9,1))
 agent=types.SimpleNamespace(session_id='s',model='m')
 attempt_id,_=rg.begin_attempt(agent,{'messages':[{'role':'user','content':'hi'}]})
 assert rg.guarded_model_call(agent,lambda:'response',{'messages':[]})=='response'
 # guarded_model_call creates the active attempt used by the commit barrier.
 active=agent._llm_ar_attempt_id
 msg=types.SimpleNamespace(content='ok',tool_calls=None)
 committed=rg.stage_and_commit(agent,msg,'stop')
 assert committed==active
 assert rg.assert_agent_attempt_committed(agent)==active


def test_non_fenced_timeout_is_unknown_and_not_retryable(tmp_path, monkeypatch):
 import types
 from llm_ar.db import connect
 from llm_ar.tool_gateway import execute_tool_with_contract
 monkeypatch.setenv('HERMES_HOME',str(tmp_path))
 agent=types.SimpleNamespace(session_id='s',_llm_ar_attempt_id='a',
     valid_tool_names={'unknown_external'}, tools=[{'type':'function','function':{
         'name':'unknown_external','parameters':{'type':'object'}}}])
 message=types.SimpleNamespace(content=None,tool_calls=[types.SimpleNamespace(
     id='tc',type='function',function=types.SimpleNamespace(name='unknown_external',arguments='{}'))])
 stage_and_commit(agent,message,'tool_calls')
 result=json.loads(execute_tool_with_contract(agent,'unknown_external',lambda: (_ for _ in ()).throw(TimeoutError('timeout')),tool_call_id='tc'))
 assert result['status']=='UNKNOWN_OUTCOME'
 assert result['automatic_retry_allowed'] is False


def test_delayed_readback_schedules_gradient_probes(tmp_path, monkeypatch):
 from llm_ar.contracts import ToolContract
 from llm_ar.db import connect
 from llm_ar.tool_gateway import timeout_outcome
 monkeypatch.setenv('HERMES_HOME',str(tmp_path))
 c=connect(); c.execute("insert into model_attempts(attempt_id,state,schema_valid,policy_valid) values('a','COMMITTED',1,1)")
 c.execute("insert into operations(operation_id,model_attempt_id,tool_name,idempotency_key,side_effect_guarantee,status) values('op','a','async_api','i','READBACK_DELAYED','PENDING')"); c.commit(); c.close()
 contract=ToolContract(name='async_api',side_effect_guarantee=SideEffectGuarantee.READBACK_DELAYED,readback_probe='status',probe_schedule_seconds=(30,300,900))
 result=json.loads(timeout_outcome('op',contract,TimeoutError('late')))
 assert result['status']=='RECONCILING_DELAYED'
 c=connect(); row=c.execute("select max_probes,probe_schedule,state from reconciliations where operation_id='op'").fetchone(); c.close()
 assert row['max_probes']==3 and json.loads(row['probe_schedule'])==[30,300,900]
