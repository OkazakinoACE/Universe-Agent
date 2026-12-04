"""Remote / GPU capacity probing — honest NOT_MEASURED unless a real adapter exists.

This module never invents vendor reservation APIs. A configured adapter may
return measured bytes; otherwise evidence stays NOT_MEASURED with
hard_reservation=false.
"""
from __future__ import annotations

import os
from dataclasses import asdict, dataclass
from typing import Any, Protocol
from urllib.parse import urlsplit


@dataclass(frozen=True)
class RemoteCapacityEvidence:
    status: str  # NOT_MEASURED | MEASURED | UNAVAILABLE
    model_location: str
    base_host: str | None
    available_bytes: int | None
    hard_reservation: bool
    adapter_id: str | None
    detail: str

    def as_dict(self) -> dict[str, Any]:
        return asdict(self)


class RemoteCapacityAdapter(Protocol):
    def probe(self, *, base_url: str | None, required_bytes: int) -> RemoteCapacityEvidence: ...


_ADAPTERS: dict[str, RemoteCapacityAdapter] = {}


def register_remote_capacity_adapter(adapter_id: str, adapter: RemoteCapacityAdapter) -> None:
    if not adapter_id:
        raise ValueError("adapter_id required")
    _ADAPTERS[adapter_id] = adapter


def _host(base_url: str | None) -> str | None:
    try:
        return urlsplit(str(base_url or "")).hostname
    except ValueError:
        return None


def probe_remote_capacity(*, base_url: str | None, required_bytes: int = 0) -> RemoteCapacityEvidence:
    host = _host(base_url)
    location = "REMOTE_ENDPOINT" if host and host not in {"127.0.0.1", "localhost", "::1"} else (
        "LOCAL_LOOPBACK" if host else "UNDETERMINED"
    )
    if location != "REMOTE_ENDPOINT":
        return RemoteCapacityEvidence(
            status="NOT_APPLICABLE",
            model_location=location,
            base_host=host,
            available_bytes=None,
            hard_reservation=False,
            adapter_id=None,
            detail="remote probe skipped for non-remote endpoints",
        )
    adapter_id = os.environ.get("LLM_AR_REMOTE_CAPACITY_ADAPTER", "").strip()
    adapter = _ADAPTERS.get(adapter_id) if adapter_id else None
    if adapter is None:
        return RemoteCapacityEvidence(
            status="NOT_MEASURED",
            model_location=location,
            base_host=host,
            available_bytes=None,
            hard_reservation=False,
            adapter_id=adapter_id or None,
            detail="no remote capacity adapter configured; refuse to invent GPU reservation APIs",
        )
    evidence = adapter.probe(base_url=base_url, required_bytes=required_bytes)
    if evidence.hard_reservation and evidence.status != "MEASURED":
        # Never claim a hard reservation without a measured probe.
        return RemoteCapacityEvidence(
            status=evidence.status,
            model_location=evidence.model_location,
            base_host=evidence.base_host,
            available_bytes=evidence.available_bytes,
            hard_reservation=False,
            adapter_id=evidence.adapter_id,
            detail="hard_reservation cleared because status is not MEASURED",
        )
    return evidence


class StaticNotMeasuredAdapter:
    """Explicit stub used in tests; still honest about measurement."""

    ADAPTER_ID = "static_not_measured_v1"

    def probe(self, *, base_url: str | None, required_bytes: int) -> RemoteCapacityEvidence:
        return RemoteCapacityEvidence(
            status="NOT_MEASURED",
            model_location="REMOTE_ENDPOINT",
            base_host=_host(base_url),
            available_bytes=None,
            hard_reservation=False,
            adapter_id=self.ADAPTER_ID,
            detail="static stub; no vendor API called",
        )


register_remote_capacity_adapter(StaticNotMeasuredAdapter.ADAPTER_ID, StaticNotMeasuredAdapter())
