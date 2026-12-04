"""Checkpoint payloads are reference-only; arbitrary text cannot carry secrets."""
from __future__ import annotations

import re
from collections.abc import Mapping
from .validation import canonical

_ID = re.compile(r'[A-Za-z0-9][A-Za-z0-9_.:/-]{0,255}\Z')
_FIELDS = {'schema_version', 'step', 'cursor', 'state', 'completed_operation_ids',
           'artifact_refs', 'credential_refs'}


def validate_checkpoint(payload):
    if not isinstance(payload, Mapping) or set(payload) - _FIELDS:
        raise ValueError('checkpoint accepts only declared state and reference fields')
    if payload.get('schema_version', 1) != 1 or isinstance(payload.get('schema_version'), bool):
        raise ValueError('unsupported checkpoint schema')
    if 'cursor' in payload and (type(payload['cursor']) is not int or payload['cursor'] < 0):
        raise ValueError('checkpoint cursor must be a nonnegative integer')
    if 'state' in payload and payload['state'] not in {'PERSISTED', 'RUNNING', 'PARKING', 'PARKED', 'BLOCKED_USER'}:
        raise ValueError('invalid checkpoint state')
    if 'step' in payload and (not isinstance(payload['step'], str) or not _ID.fullmatch(payload['step'])):
        raise ValueError('checkpoint step must be an identifier')
    for key in ('completed_operation_ids', 'artifact_refs', 'credential_refs'):
        values = payload.get(key, [])
        if not isinstance(values, list) or len(values) > 10000:
            raise ValueError('checkpoint references must be a bounded list')
        for value in values:
            if not isinstance(value, str) or not _ID.fullmatch(value):
                raise ValueError('invalid checkpoint reference')
            if key == 'artifact_refs' and not value.startswith('artifact:'):
                raise ValueError('artifact_refs requires artifact: identifiers')
            if key == 'credential_refs' and not (re.fullmatch(r'env:[A-Za-z_][A-Za-z_0-9]*', value)
                                                  or value.startswith('secret://')):
                raise ValueError('credentials must be references, never values')
    # Defense in depth for common credentials placed into identifier fields.
    raw = canonical(payload)
    if re.search(r'(?i)(?:sk-[a-z0-9_-]{12,}|AKIA[A-Z0-9]{16}|-----BEGIN|Bearer\s|[?&](?:token|key|secret)=)', raw):
        raise ValueError('credential-like checkpoint content rejected')
    if len(raw.encode()) > 1024 * 1024:
        raise ValueError('checkpoint too large')
    return raw
