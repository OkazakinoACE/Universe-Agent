from __future__ import annotations
import hashlib, json, sqlite3, time, uuid
from contextlib import contextmanager
from typing import Any, Iterable, Mapping
from .contracts import SCHEMA_VERSION, SideEffectGuarantee, TerminalState
from .db import connect

class ControlPlaneError(RuntimeError): pass

class ControlPlane:
    def __init__(self, conn: sqlite3.Connection | None = None, db_path=None):
        self.conn = conn or connect(db_path)

    @contextmanager
    def tx(self):
        nested = bool(self.conn.in_transaction)
        savepoint = f'ar_sp_{uuid.uuid4().hex}' if nested else None
        if nested:
            self.conn.execute(f'SAVEPOINT {savepoint}')
        else:
            self.conn.execute('BEGIN IMMEDIATE')
        try:
            yield self.conn
        except Exception:
            if nested:
                self.conn.execute(f'ROLLBACK TO {savepoint}')
                self.conn.execute(f'RELEASE {savepoint}')
            else:
                self.conn.rollback()
            raise
        else:
            if nested:
                self.conn.execute(f'RELEASE {savepoint}')
            else:
                self.conn.commit()

    @staticmethod
    def _json(value: Any) -> str:
        return json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(',',':'))

    def persist_request(self, *, session_id: str, message_id: int, content_hash: str, deadline: float | None = None, cost_budget: float | None = None) -> str:
        request_id = str(uuid.uuid5(uuid.NAMESPACE_URL, f'llm-ar:{session_id}:{message_id}'))
        idem = f'{session_id}:{message_id}'
        event_id = str(uuid.uuid5(uuid.NAMESPACE_URL, f'llm-ar-outbox:{request_id}:persisted'))
        payload = {'request_id':request_id,'session_id':session_id,'message_id':message_id,'content_hash':content_hash}
        with self.tx() as c:
            c.execute("INSERT OR IGNORE INTO requests(request_id,session_id,message_id,idempotency_key,state,deadline,cost_budget) VALUES(?,?,?,?,?,?,?)",
                      (request_id,session_id,message_id,idem,'PERSISTED',deadline,cost_budget))
            c.execute("INSERT OR IGNORE INTO outbox_events(event_id,topic,aggregate_id,payload,schema_version) VALUES(?,?,?,?,?)",
                      (event_id,'agent.request.persisted',request_id,self._json(payload),SCHEMA_VERSION))
        return request_id

    def claim_outbox(self, owner: str, *, limit: int=100, lease_seconds: int=30) -> list[dict[str,Any]]:
        now=time.time(); until=now+lease_seconds
        with self.tx() as c:
            rows=c.execute("SELECT event_id FROM outbox_events WHERE published_at IS NULL AND (lease_until IS NULL OR lease_until<?) ORDER BY created_at LIMIT ?",(now,limit)).fetchall()
            ids=[r['event_id'] for r in rows]
            for event_id in ids:
                c.execute("UPDATE outbox_events SET lease_owner=?,lease_until=?,publish_attempts=publish_attempts+1 WHERE event_id=? AND published_at IS NULL AND (lease_until IS NULL OR lease_until<?)",(owner,until,event_id,now))
            if not ids:return []
            q=','.join('?'*len(ids))
            return [dict(r) for r in c.execute(f"SELECT * FROM outbox_events WHERE event_id IN ({q}) AND lease_owner=?",(*ids,owner))]

    def mark_published(self,event_id:str,owner:str)->bool:
        with self.tx() as c:
            cur=c.execute("UPDATE outbox_events SET published_at=?,lease_owner=NULL,lease_until=NULL WHERE event_id=? AND lease_owner=? AND published_at IS NULL",(time.time(),event_id,owner))
            return cur.rowcount==1

    def inbox_once(self,consumer:str,event_id:str,result:Any=None)->bool:
        digest=hashlib.sha256(self._json(result).encode()).hexdigest() if result is not None else None
        with self.tx() as c:
            cur=c.execute("INSERT OR IGNORE INTO inbox_dedup(consumer,event_id,result_hash) VALUES(?,?,?)",(consumer,event_id,digest))
            return cur.rowcount==1

    def create_job(self,goal:str,request_id:str|None=None,deadline:float|None=None,max_steps:int|None=None)->str:
        job_id=str(uuid.uuid4())
        with self.tx() as c:
            c.execute("INSERT INTO jobs(job_id,request_id,goal,state,deadline,max_steps) VALUES(?,?,?,?,?,?)",(job_id,request_id,goal,'PERSISTED',deadline,max_steps))
        return job_id

    def create_operation(self, *, tool_name:str, guarantee:SideEffectGuarantee|str, model_attempt_id:str|None, request_id:str|None=None, job_id:str|None=None, risk_class:str='LOW', idempotency_key:str|None=None)->str:
        op=str(uuid.uuid4()); g=SideEffectGuarantee(guarantee).value; idem=idempotency_key or op
        with self.tx() as c:
            c.execute("INSERT INTO operations(operation_id,request_id,job_id,model_attempt_id,tool_name,idempotency_key,side_effect_guarantee,risk_class,status) VALUES(?,?,?,?,?,?,?,?,?)",
                      (op,request_id,job_id,model_attempt_id,tool_name,idem,g,risk_class,'PENDING'))
        return op

    def record_residual(self, *, job_id:str, operation_id:str, effect_type:str, description:str, owner:str, external_resource_id:str|None=None, cleanup_deadline:float|None=None)->str:
        rid=str(uuid.uuid4())
        with self.tx() as c:
            c.execute("INSERT INTO residual_effects(residual_id,job_id,operation_id,effect_type,external_resource_id,description,owner,cleanup_deadline) VALUES(?,?,?,?,?,?,?,?)",
                      (rid,job_id,operation_id,effect_type,external_resource_id,description,owner,cleanup_deadline))
        return rid

    def transition_job(self,job_id:str,new_state:TerminalState|str,*,expected_version:int|None=None,worker_epoch:int|None=None,verifier_pass:bool=False,evidence:Mapping[str,Any]|None=None)->None:
        state=TerminalState(new_state).value
        with self.tx() as c:
            row=c.execute("SELECT version,current_fencing_epoch FROM jobs WHERE job_id=?",(job_id,)).fetchone()
            if not row: raise ControlPlaneError('unknown job')
            if expected_version is not None and row['version']!=expected_version: raise ControlPlaneError('CAS version mismatch')
            if worker_epoch is not None and row['current_fencing_epoch']!=worker_epoch: raise ControlPlaneError('stale fencing epoch')
            if state==TerminalState.FAILED_FINAL.value:
                unresolved=c.execute("SELECT COUNT(*) n FROM residual_effects WHERE job_id=? AND resolution_state IN ('UNRESOLVED','IN_PROGRESS')",(job_id,)).fetchone()['n']
                if unresolved: raise ControlPlaneError('FAILED_FINAL cannot hide residual effects')
            c.execute("UPDATE jobs SET state=?,version=version+1,verifier_pass=?,completion_evidence=?,updated_at=? WHERE job_id=?",
                      (state,1 if verifier_pass else 0,self._json(evidence) if evidence else None,time.time(),job_id))

    def park_job(self,job_id:str,checkpoint_payload:Mapping[str,Any],release_fn=None,*,lease_seconds=30)->str:
        from .resource_ledger import park_job
        return park_job(self,job_id,checkpoint_payload,release_fn,lease_seconds=lease_seconds)
