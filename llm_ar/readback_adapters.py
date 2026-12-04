"""Bounded signed-receipt readback. No arbitrary imports or network destinations."""
from __future__ import annotations

import hashlib
import hmac
import json
import math
import os
import re
import stat
import time

from .validation import parse_arguments
from .reconciliation import ProbeResult


def verify_receipt(payload, signature, operation, binding):
    ref = binding.get('credential_ref') or ''
    if not re.fullmatch(r'env:[A-Za-z_][A-Za-z_0-9]*', ref):
        raise ValueError('a bound credential reference is required')
    secret = os.environ.get(ref[4:], '')
    if len(secret.encode()) < 32:
        raise ValueError('receipt signing secret unavailable or too short')
    if not isinstance(signature, str) or not hmac.compare_digest(
            hmac.new(secret.encode(), payload, hashlib.sha256).hexdigest(), signature):
        raise ValueError('receipt authentication failed')
    body = parse_arguments(payload.decode('utf-8'))
    if (body.get('operation_id') != operation['operation_id'] or
            body.get('input_hash') != operation.get('input_hash') or
            not operation.get('input_hash') or body.get('source_id') != binding['source_id']):
        raise ValueError('receipt identity mismatch')
    stamp = body.get('observed_at')
    if isinstance(stamp, bool) or not isinstance(stamp, (int, float)) or not math.isfinite(stamp):
        raise ValueError('invalid receipt time')
    age = time.time() - stamp
    if age < -5 or age > binding['callback_ttl_seconds']:
        raise ValueError('receipt freshness check failed')
    if body.get('outcome') == 'APPLIED' and 'result' not in body:
        raise ValueError('applied receipt requires native result')
    evidence = body.get('evidence')
    if not isinstance(evidence, dict) or not evidence:
        raise ValueError('receipt evidence required')
    evidence = dict(evidence, source_id=binding['source_id'], receipt_hash=hashlib.sha256(payload).hexdigest(),
                    external_resource_id=body.get('external_resource_id'), receipt_observed_at=stamp)
    return ProbeResult(body.get('outcome'), evidence, body.get('result')).validate()


class SignedReceiptAdapter:
    """Reads a trusted service's signed receipt file, never executes the action.

    File format: {"payload": "<exact JSON text>", "signature": "<HMAC SHA256>"}.
    A missing file is PENDING, never evidence of absence of the original effect.
    """
    def probe(self, operation, binding):
        context = json.loads(binding['context_json'])
        path = context.get('receipt_path')
        if not isinstance(path, str) or not os.path.isabs(path):
            raise ValueError('absolute receipt_path required')
        try:
            fd = os.open(path, os.O_RDONLY | os.O_NONBLOCK | getattr(os, 'O_NOFOLLOW', 0))
        except FileNotFoundError:
            return ProbeResult('PENDING', {'reason': 'RECEIPT_NOT_YET_AVAILABLE'})
        try:
            info = os.fstat(fd)
            if not stat.S_ISREG(info.st_mode) or info.st_size > 1024 * 1024:
                raise ValueError('receipt must be a bounded regular file')
            with os.fdopen(fd, 'rb', closefd=False) as stream:
                raw = stream.read(1024 * 1024 + 1)
            if len(raw) > 1024 * 1024:
                raise ValueError('receipt too large')
        finally:
            os.close(fd)
        wrapper = parse_arguments(raw.decode('utf-8'))
        return verify_receipt(wrapper['payload'].encode('utf-8'), wrapper['signature'], operation, binding)


class StatusFileReadbackAdapter:
    """Probe a trusted absolute JSON status file written by an external executor.

    Expected file body: {"outcome":"APPLIED|NOT_APPLIED|PENDING|UNKNOWN", "evidence":{...},
    "result": optional, "input_hash": must match operation when present}.
    Missing file ⇒ PENDING. Never treats absence as definitive NOT_APPLIED unless
    the file explicitly sets definitive_absence.
    """

    ADAPTER_ID = "status_file_v1"

    def probe(self, operation, binding):
        context = json.loads(binding['context_json'])
        path = context.get('status_path')
        if not isinstance(path, str) or not os.path.isabs(path):
            raise ValueError('absolute status_path required')
        try:
            fd = os.open(path, os.O_RDONLY | os.O_NONBLOCK | getattr(os, 'O_NOFOLLOW', 0))
        except FileNotFoundError:
            return ProbeResult('PENDING', {'reason': 'STATUS_FILE_NOT_YET_AVAILABLE',
                                           'adapter': self.ADAPTER_ID})
        try:
            info = os.fstat(fd)
            if not stat.S_ISREG(info.st_mode) or info.st_size > 1024 * 1024:
                raise ValueError('status file must be a bounded regular file')
            with os.fdopen(fd, 'rb', closefd=False) as stream:
                raw = stream.read(1024 * 1024 + 1)
            if len(raw) > 1024 * 1024:
                raise ValueError('status file too large')
        finally:
            os.close(fd)
        body = parse_arguments(raw.decode('utf-8'))
        if body.get('input_hash') not in (None, operation.get('input_hash')):
            raise ValueError('status file input_hash mismatch')
        evidence = dict(body.get('evidence') or {}, adapter=self.ADAPTER_ID, status_path=path)
        return ProbeResult(body.get('outcome') or 'UNKNOWN', evidence, body.get('result')).validate()


def default_readback_adapters() -> dict:
    """Built-in trusted adapters. No dynamic import of operator plugins."""
    return {
        'signed_receipt_v1': SignedReceiptAdapter(),
        StatusFileReadbackAdapter.ADAPTER_ID: StatusFileReadbackAdapter(),
    }
