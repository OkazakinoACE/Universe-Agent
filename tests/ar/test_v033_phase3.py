"""Phase 3 acceptance: Task/Step identity, PolicyGrant, memory authority, child ops."""
from __future__ import annotations

import json
import os
import tempfile
import unittest
from types import SimpleNamespace
from unittest.mock import patch

from llm_ar.db import connect
from llm_ar.runtime_guard import stage_and_commit
from llm_ar.tool_gateway import (
    execute_child_tool_with_contract,
    execute_tool_with_contract,
    OperationError,
)


def message(arguments='{"value":1}', name='test_write', call_id='call-1'):
    return SimpleNamespace(
        content=None,
        tool_calls=[
            SimpleNamespace(
                id=call_id,
                type='function',
                function=SimpleNamespace(name=name, arguments=arguments),
            )
        ],
    )


def agent_for(attempt='attempt-1'):
    return SimpleNamespace(
        session_id='session-1',
        model='fake-local',
        _llm_ar_attempt_id=attempt,
        _current_turn_id='turn-1',
        valid_tool_names={'test_write', 'nested_write'},
        tools=[
            {
                'type': 'function',
                'function': {
                    'name': 'test_write',
                    'parameters': {
                        'type': 'object',
                        'properties': {'value': {'type': 'integer'}},
                        'required': ['value'],
                        'additionalProperties': False,
                    },
                },
            },
            {
                'type': 'function',
                'function': {
                    'name': 'nested_write',
                    'parameters': {
                        'type': 'object',
                        'properties': {'value': {'type': 'integer'}},
                        'required': ['value'],
                        'additionalProperties': False,
                    },
                },
            },
        ],
    )


class Phase3Acceptance(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.env = patch.dict(os.environ, {'HERMES_HOME': self.tmp.name})
        self.env.start()

    def tearDown(self):
        self.env.stop()
        self.tmp.cleanup()

    def committed(self, attempt='attempt-1', args='{"value":1}', call_id='call-1', name='test_write'):
        agent = agent_for(attempt)
        stage_and_commit(agent, message(args, name=name, call_id=call_id), 'tool_calls')
        return agent

    def test_phase3_schema_marker(self):
        conn = connect()
        try:
            row = conn.execute(
                "SELECT value FROM state_meta WHERE key='llm_ar_phase3_schema_version'"
            ).fetchone()
            self.assertEqual(str(row['value']), '1')
        finally:
            conn.close()

    def test_same_payload_new_tool_call_id_replays(self):
        first = self.committed(call_id='call-A')
        calls = []
        execute_tool_with_contract(
            first,
            'test_write',
            lambda: calls.append(1) or '{"ok":true}',
            tool_call_id='call-A',
            function_args={'value': 1},
        )
        second = self.committed('attempt-2', call_id='call-B')
        result = execute_tool_with_contract(
            second,
            'test_write',
            lambda: self.fail('must replay'),
            tool_call_id='call-B',
            function_args={'value': 1},
        )
        self.assertEqual(result, '{"ok":true}')
        self.assertEqual(len(calls), 1)

    def test_same_call_id_changed_payload_still_conflicts(self):
        first = self.committed()
        execute_tool_with_contract(
            first,
            'test_write',
            lambda: 'first',
            tool_call_id='call-1',
            function_args={'value': 1},
        )
        second = self.committed('attempt-2', '{"value":2}')
        with self.assertRaisesRegex(OperationError, 'IDEMPOTENCY_CONFLICT'):
            execute_tool_with_contract(
                second,
                'test_write',
                lambda: self.fail('second write'),
                tool_call_id='call-1',
                function_args={'value': 2},
            )

    def test_policy_grant_required_and_issued_on_commit(self):
        agent = self.committed()
        conn = connect()
        try:
            rows = conn.execute('SELECT * FROM policy_grants WHERE status=?', ('ACTIVE',)).fetchall()
            self.assertGreaterEqual(len(rows), 1)
            self.assertEqual(rows[0]['tool_name'], 'test_write')
            self.assertTrue(str(rows[0]['principal']).startswith('session:'))
        finally:
            conn.close()
        # Revoke grants → dispatch must fail closed.
        conn = connect()
        try:
            conn.execute("UPDATE policy_grants SET status='REVOKED'")
            conn.commit()
        finally:
            conn.close()
        with self.assertRaisesRegex(OperationError, 'POLICY_GRANT'):
            execute_tool_with_contract(
                agent,
                'test_write',
                lambda: 'x',
                tool_call_id='call-1',
                function_args={'value': 1},
            )

    def test_child_operation_links_to_parent(self):
        parent_agent = self.committed()
        nested_calls = []

        def parent_body():
            return execute_child_tool_with_contract(
                parent_agent,
                'nested_write',
                lambda: nested_calls.append(1) or '{"child":true}',
                tool_call_id='child-1',
                function_args={'value': 9},
            )

        outer = execute_tool_with_contract(
            parent_agent,
            'test_write',
            parent_body,
            tool_call_id='call-1',
            function_args={'value': 1},
        )
        self.assertEqual(json.loads(outer)['child'], True)
        self.assertEqual(nested_calls, [1])
        conn = connect()
        try:
            children = conn.execute('SELECT * FROM operation_children').fetchall()
            self.assertEqual(len(children), 1)
            parent = conn.execute(
                'SELECT operation_id FROM operations WHERE tool_name=?',
                ('test_write',),
            ).fetchone()
            child = conn.execute(
                'SELECT operation_id FROM operations WHERE tool_name=?',
                ('nested_write',),
            ).fetchone()
            self.assertEqual(children[0]['parent_operation_id'], parent['operation_id'])
            self.assertEqual(children[0]['child_operation_id'], child['operation_id'])
        finally:
            conn.close()

    def test_memory_authority_is_single_writer_and_backfill_keeps_low_trust(self):
        from llm_ar.memory_authority import MemoryAuthority, backfill_legacy_memory

        authority = MemoryAuthority()
        cid = authority.write_entry(
            target='MEMORY.md',
            subject='memory:MEMORY.md:demo',
            value='phase3 note',
            source_ref='test',
            trust_level='LOW',
        )
        self.assertTrue(cid)
        report = backfill_legacy_memory(
            entries=[
                {'text': 'legacy one', 'legacy_trust': 'USER_ASSERTED'},
                {'text': 'phase3 note', 'legacy_trust': 'AUTHORITATIVE'},
            ],
            target='MEMORY.md',
            backup_dir=self.tmp.name,
        )
        self.assertTrue(report['success'])
        self.assertEqual(report['migrated'], 1)
        self.assertEqual(report['skipped'], 1)
        conn = connect()
        try:
            rows = conn.execute(
                """SELECT c.trust_level,c.value_json FROM memory_claims c
                   WHERE c.predicate='entry' AND c.status='ACTIVE'"""
            ).fetchall()
            self.assertTrue(all(r['trust_level'] == 'LOW' for r in rows))
            values = {json.loads(r['value_json']) for r in rows}
            self.assertIn('legacy one', values)
            self.assertIn('phase3 note', values)
            runs = conn.execute('SELECT status FROM memory_backfill_runs').fetchall()
            self.assertEqual(runs[0]['status'], 'COMPLETED')
        finally:
            conn.close()


if __name__ == '__main__':
    unittest.main()
