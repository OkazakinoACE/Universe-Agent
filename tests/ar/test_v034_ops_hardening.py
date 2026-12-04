"""AA-6 ops hardening: durable service plan, external idempotency, adapters, remote capacity."""
from __future__ import annotations

import json
import os
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from llm_ar.db import connect
from llm_ar.external_idempotency import (
    ExternalIdempotencyError,
    SqlExternalIdempotencyStore,
    begin_for_operation,
    http_idempotency_headers,
)
from llm_ar.ops_service import build_service_plan, dry_run, render_plist
from llm_ar.physical_capacity import probe_and_reserve
from llm_ar.reconciliation import ReconciliationWorker, bind_readback, schedule
from llm_ar.release_adapters import FileHandleReleaseAdapter, default_release_fn
from llm_ar.remote_capacity import probe_remote_capacity
from llm_ar.control_plane import ControlPlane


class OpsHardeningTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.env = patch.dict(os.environ, {"HERMES_HOME": self.tmp.name})
        self.env.start()

    def tearDown(self):
        self.env.stop()
        self.tmp.cleanup()

    def test_ops_schema_marker(self):
        conn = connect()
        try:
            row = conn.execute(
                "SELECT value FROM state_meta WHERE key='llm_ar_ops_schema_version'"
            ).fetchone()
            self.assertEqual(str(row["value"]), "1")
        finally:
            conn.close()

    def test_service_dry_run_and_plist_are_user_scoped(self):
        report = dry_run(scope="user", interval=5)
        self.assertIn(report["status"], {"DRY_RUN"})
        self.assertTrue(report["checks"]["python_exists"])
        self.assertTrue(report["checks"]["worker_script_exists"])
        plan = build_service_plan(scope="user")
        self.assertFalse(plan.requires_sudo)
        self.assertIn("LaunchAgents", str(plan.plist_path))
        plist = render_plist(plan)
        self.assertIn(plan.label, plist)
        self.assertIn("ar_reconciliation.py", plist)
        self.assertIn("--watch", plist)
        system = dry_run(scope="system")
        self.assertTrue(system["plan"]["requires_sudo"])
        self.assertIn("sudo", system["user_step_if_system"])

    def test_external_idempotency_conflict_and_headers(self):
        store = SqlExternalIdempotencyStore()
        try:
            store.begin("k1", payload_hash="h1")
            again = store.begin("k1", payload_hash="h1")
            self.assertEqual(again.status, "IN_FLIGHT")
            with self.assertRaises(ExternalIdempotencyError):
                store.begin("k1", payload_hash="h2")
            done = store.complete("k1", result={"ok": True})
            self.assertEqual(done.status, "COMPLETED")
            self.assertEqual(store.complete("k1", result={"ok": True}).status, "COMPLETED")
            with self.assertRaises(ExternalIdempotencyError):
                store.complete("k1", result={"ok": False})
        finally:
            store.close()
        self.assertEqual(http_idempotency_headers("abc")["Idempotency-Key"], "abc")
        key, rec = begin_for_operation("op-1", "tool", "hash-1")
        self.assertTrue(key.startswith("llm-ar-ext:"))
        self.assertEqual(rec.payload_hash, "hash-1")

    def test_file_release_adapter_and_default_lookup(self):
        handle = Path(self.tmp.name) / "held.txt"
        handle.write_text("x", encoding="utf-8")
        ok, evidence = FileHandleReleaseAdapter(allow_root=self.tmp.name).release(
            {"handle": str(handle), "resource_id": "r1", "resource_type": "file"}
        )
        self.assertTrue(ok)
        self.assertFalse(handle.exists())
        self.assertEqual(evidence["adapter"], "file_handle_v1")
        missing = default_release_fn({"resource_type": "unknown-cloud-gpu", "handle": "x"})
        self.assertFalse(missing[0])
        self.assertEqual(missing[1]["reason"], "RELEASE_ADAPTER_REQUIRED")

    def test_status_file_readback_adapter(self):
        conn = connect()
        cp = ControlPlane(conn)
        try:
            op = cp.create_operation(
                tool_name="test_external",
                guarantee="READBACK_DELAYED",
                model_attempt_id=None,
            )
            conn.execute(
                "UPDATE operations SET status='UNKNOWN_OUTCOME' WHERE operation_id=?",
                (op,),
            )
            conn.execute(
                "INSERT INTO operation_dispatch(operation_id,input_hash,contract_hash) VALUES(?,?,?)",
                (op, "input-hash", "contract-hash"),
            )
            schedule(op, "READBACK_DELAYED", intervals=(0,), ttl_seconds=60, conn=conn)
            status_path = Path(self.tmp.name) / "status.json"
            status_path.write_text(
                json.dumps(
                    {
                        "outcome": "APPLIED",
                        "input_hash": "input-hash",
                        "evidence": {"probe": "status-file"},
                        "result": {"n": 1},
                    }
                ),
                encoding="utf-8",
            )
            bind_readback(
                op,
                adapter_id="status_file_v1",
                source_id="local-status",
                context={"status_path": str(status_path)},
                conn=conn,
            )
            worker = ReconciliationWorker(conn)
            outcomes = worker.run_once(limit=10)
            self.assertTrue(any(o["outcome"] == "APPLIED" for o in outcomes))
            row = conn.execute(
                "SELECT status FROM operations WHERE operation_id=?", (op,)
            ).fetchone()
            self.assertEqual(row["status"], "RECONCILED")
        finally:
            conn.close()

    def test_remote_capacity_is_not_measured_without_adapter(self):
        evidence = probe_remote_capacity(
            base_url="https://api.example.com/v1", required_bytes=1024
        )
        self.assertEqual(evidence.status, "NOT_MEASURED")
        self.assertFalse(evidence.hard_reservation)
        token = probe_and_reserve(
            1024 * 1024,
            target_location="REMOTE_ENDPOINT",
            base_url="https://api.example.com/v1",
            ttl_seconds=5,
        )
        self.assertEqual(token.remote_capacity_status, "NOT_MEASURED")
        self.assertFalse(token.hard_reservation)
        # Never claim PASS measurement in evidence.
        self.assertNotEqual(token.remote_capacity_status, "MEASURED")


if __name__ == "__main__":
    unittest.main()
