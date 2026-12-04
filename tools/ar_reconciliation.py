#!/usr/bin/env python3
# ua-tool-license: PolyForm-Noncommercial-1.2.0
# Copyright (c) 2026 Jimmy Yang。本工具由 Jimmy Yang 編寫，納入 Universe Agent。授權：PolyForm Noncommercial 1.2.0。
"""Operate the existing profile's reconciliation queue without model/tool calls."""
from __future__ import annotations

import argparse
import json
from pathlib import Path
import sys
import time

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from llm_ar.db import connect
from llm_ar.reconciliation import ReconciliationWorker, bind_readback
from llm_ar.resource_ledger import recover_releases
from llm_ar.validation import parse_arguments


def status(conn):
    return {
        'reconciliations': [dict(r) for r in conn.execute('''SELECT reconciliation_id,operation_id,state,
            probe_count,max_probes,next_probe_at,escalation_at,resolution FROM reconciliations ORDER BY created_at''')],
        'uncertain_operations': conn.execute("SELECT COUNT(*) FROM operations WHERE status NOT IN ('EXECUTED','RECONCILED','CONFIRMED_NOT_EXECUTED')").fetchone()[0],
        'unresolved_resources': conn.execute("SELECT COUNT(*) FROM resource_ledgers WHERE status IN ('RELEASING','FAILED_RELEASE')").fetchone()[0],
        'unresolved_residuals': conn.execute("SELECT COUNT(*) FROM residual_effects WHERE resolution_state <> 'CLEARED'").fetchone()[0],
        'automatic_retry_allowed': False,
    }


def _service_main(argv):
    from llm_ar.ops_service import dry_run, install, status as service_status, uninstall
    parser = argparse.ArgumentParser(description='Install/verify the durable Mac reconcile worker')
    parser.add_argument('service_action', choices=['dry-run', 'install', 'uninstall', 'status'])
    parser.add_argument('--scope', choices=['user', 'system'], default='user')
    parser.add_argument('--interval', type=float, default=5)
    parser.add_argument('--write-only', action='store_true',
                        help='Stage system LaunchDaemon plist without invoking sudo')
    parser.add_argument('--no-apply', action='store_true',
                        help='Write user LaunchAgent plist without launchctl bootstrap')
    args = parser.parse_args(argv)
    if args.service_action == 'dry-run':
        report = dry_run(scope=args.scope, interval=args.interval)
    elif args.service_action == 'install':
        report = install(scope=args.scope, interval=args.interval,
                         write_only=args.write_only, apply=not args.no_apply)
    elif args.service_action == 'uninstall':
        report = uninstall(scope=args.scope)
    else:
        report = service_status(scope=args.scope)
    print(json.dumps(report, ensure_ascii=False, sort_keys=True), flush=True)
    if report.get('status') in {'ERROR', 'APPLY_FAILED', 'REMOVE_FAILED'}:
        return 2
    if report.get('status') == 'NEEDS_USER_SUDO':
        return 3
    if args.service_action == 'dry-run' and not report.get('ok', True):
        return 2
    return 0


def main(argv=None):
    argv = list(sys.argv[1:] if argv is None else argv)
    if argv and argv[0] == 'service':
        return _service_main(argv[1:])
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('action', choices=['status', 'run', 'bind', 'callback', 'service'])
    parser.add_argument('--watch', action='store_true')
    parser.add_argument('--interval', type=float, default=5)
    parser.add_argument('--limit', type=int, default=100)
    parser.add_argument('--operation-id')
    parser.add_argument('--spec', type=Path)
    parser.add_argument('--receipt', type=Path)
    args = parser.parse_args(argv)
    if not 0.1 <= args.interval <= 60:
        parser.error('interval must be between 0.1 and 60 seconds')
    conn = connect()
    worker = ReconciliationWorker(conn)
    try:
        if args.action == 'bind':
            if not args.spec or not args.operation_id:
                parser.error('bind requires --spec and --operation-id')
            spec = parse_arguments(args.spec.read_text())
            allowed = {'signed_receipt_v1', 'status_file_v1'}
            if spec.get('adapter_id') not in allowed:
                raise ValueError(
                    'CLI supports signed_receipt_v1 or status_file_v1; '
                    'use trusted Python adapters for other services'
                )
            bind_readback(args.operation_id, conn=conn, **spec)
            print(json.dumps({'status': 'READBACK_BOUND', 'operation_id': args.operation_id}))
            return 0
        if args.action == 'callback':
            if not args.receipt:
                parser.error('callback requires --receipt')
            if args.receipt.stat().st_size > 1024 * 1024:
                raise ValueError('receipt too large')
            wrapper = parse_arguments(args.receipt.read_text())
            print(json.dumps({'status': worker.accept_callback(wrapper['payload'].encode(), wrapper['signature'])}))
            return 0
        while True:
            if args.action == 'run':
                recovered = recover_releases(conn)
                results = worker.run_once(limit=args.limit)
            else:
                recovered, results = 0, []
            report = status(conn)
            report.update(probes=results, expired_releases=recovered)
            print(json.dumps(report, ensure_ascii=False, sort_keys=True), flush=True)
            if args.action != 'run' or not args.watch:
                return 3 if any(report[k] for k in ('uncertain_operations','unresolved_resources','unresolved_residuals')) else 0
            time.sleep(args.interval)
    except KeyboardInterrupt:
        return 130
    except Exception as exc:
        # Do not expose credentials or raw transport errors in diagnostics.
        print(json.dumps({'status': 'ERROR', 'error_type': type(exc).__name__, 'message': str(exc) if isinstance(exc, ValueError) else 'Inspect local state and adapter configuration.'}), file=sys.stderr)
        return 2
    finally:
        conn.close()


if __name__ == '__main__':
    raise SystemExit(main())
