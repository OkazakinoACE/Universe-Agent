"""Local RAM admission evidence. A snapshot never reserves remote GPU memory."""
from __future__ import annotations

import math
import os
import time
import uuid
from dataclasses import asdict, dataclass
from urllib.parse import urlsplit


@dataclass(frozen=True)
class PhysicalDispatchToken:
    token_id: str
    issued_at: float
    expires_at: float
    available_bytes: int
    reserved_bytes: int  # historical field: an admission estimate, not a hard reservation
    guarantee: str = 'LOCAL_RAM_SNAPSHOT'
    measurement_scope: str = 'LOCAL_HOST_RAM'
    model_location: str = 'UNDETERMINED'
    remote_capacity_status: str = 'NOT_MEASURED'
    hard_reservation: bool = False

    def valid(self) -> bool:
        return (self.issued_at <= time.time() < self.expires_at and
                0 <= self.reserved_bytes <= self.available_bytes)

    def evidence(self):
        return asdict(self)


def model_location(base_url):
    try:
        host = urlsplit(str(base_url or '')).hostname
    except ValueError:
        host = None
    if host in {'127.0.0.1', 'localhost', '::1'}:
        return 'LOCAL_LOOPBACK'
    return 'REMOTE_ENDPOINT' if host else 'UNDETERMINED'


def probe_and_reserve(required_bytes: int, *, ttl_seconds=5, headroom_ratio=.20,
                      target_location='UNDETERMINED', base_url=None) -> PhysicalDispatchToken:
    if type(required_bytes) is not int or required_bytes < 0:
        raise ValueError('required_bytes must be a nonnegative integer')
    if (type(ttl_seconds) not in (float, int) or not math.isfinite(ttl_seconds) or not 0 < ttl_seconds <= 60
            or type(headroom_ratio) not in (float, int) or not math.isfinite(headroom_ratio)
            or not 0 <= headroom_ratio < 1):
        raise ValueError('invalid capacity TTL or headroom')
    if target_location not in {'LOCAL_LOOPBACK', 'REMOTE_ENDPOINT', 'UNDETERMINED'}:
        raise ValueError('invalid model location')
    available = 0
    try:
        import psutil
        available = int(psutil.virtual_memory().available * (1-headroom_ratio))
    except Exception:
        try:
            available = int(os.sysconf('SC_AVPHYS_PAGES') * os.sysconf('SC_PAGE_SIZE') * (1-headroom_ratio))
        except (OSError, ValueError, AttributeError):
            pass
    now = time.time()
    remote_status = 'NOT_MEASURED'
    hard = False
    if target_location == 'REMOTE_ENDPOINT':
        from .remote_capacity import probe_remote_capacity
        evidence = probe_remote_capacity(base_url=base_url, required_bytes=required_bytes)
        remote_status = (
            evidence.status if evidence.status not in {'NOT_APPLICABLE'} else 'NOT_MEASURED'
        )
        hard = bool(evidence.hard_reservation and evidence.status == 'MEASURED')
    token = PhysicalDispatchToken(
        str(uuid.uuid4()), now, now + ttl_seconds, available, required_bytes,
        model_location=target_location,
        remote_capacity_status=remote_status,
        hard_reservation=hard,
    )
    if not token.valid():
        raise MemoryError(f'local RAM admission denied: required={required_bytes}, available={available}')
    return token
