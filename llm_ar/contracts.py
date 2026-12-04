from __future__ import annotations
from dataclasses import dataclass, field
from enum import Enum
from typing import Any, Callable, Mapping, Optional

ARCHITECTURE_NAME = "LLM A.R."
ARCHITECTURE_VERSION = "0.3.4"
SCHEMA_VERSION = "llm-ar/0.3.4"

class TerminalState(str, Enum):
    COMPLETED = "COMPLETED"
    BLOCKED_USER = "BLOCKED_USER"
    FAILED_FINAL = "FAILED_FINAL"
    FAILED_WITH_RESIDUAL_EFFECTS = "FAILED_WITH_RESIDUAL_EFFECTS"
    CANCELLED = "CANCELLED"
    UNKNOWN_OUTCOME = "UNKNOWN_OUTCOME"
    CANCEL_UNCERTAIN = "CANCEL_UNCERTAIN"

class ParkState(str, Enum):
    PARKING = "PARKING"
    PARKED = "PARKED"
    RECONCILING = "RECONCILING"
    RECONCILING_DELAYED = "RECONCILING_DELAYED"
    RESUMING = "RESUMING"

class SideEffectGuarantee(str, Enum):
    CAS_SUPPORTED = "CAS_SUPPORTED"
    IDEMPOTENCY_KEY = "IDEMPOTENCY_KEY"
    READBACK_IMMEDIATE = "READBACK_IMMEDIATE"
    READBACK_DELAYED = "READBACK_DELAYED"
    READBACK_PASSIVE = "READBACK_PASSIVE"
    NON_FENCED_EXTERNAL = "NON_FENCED_EXTERNAL"

class AttemptState(str, Enum):
    QUEUED = "QUEUED"
    ADMITTED = "ADMITTED"
    PREFILL = "PREFILL"
    DECODE = "DECODE"
    STAGED = "STAGED"
    COMMITTED = "COMMITTED"
    ABORTED_RESOURCE = "ABORTED_RESOURCE"
    ABORTED_PROTOCOL = "ABORTED_PROTOCOL"
    ABORTED_POLICY = "ABORTED_POLICY"

class TrustLevel(str, Enum):
    UNTRUSTED = "UNTRUSTED"
    LOW = "LOW"
    MEDIUM = "MEDIUM"
    TRUSTED = "TRUSTED"
    USER_ASSERTED = "USER_ASSERTED"
    AUTHORITATIVE = "AUTHORITATIVE"

TRUST_SCORE = {
    TrustLevel.UNTRUSTED.value: 0.20,
    TrustLevel.LOW.value: 0.35,
    TrustLevel.MEDIUM.value: 0.60,
    TrustLevel.TRUSTED.value: 0.80,
    TrustLevel.USER_ASSERTED.value: 1.00,
    TrustLevel.AUTHORITATIVE.value: 1.00,
}

@dataclass(frozen=True)
class ToolContract:
    name: str
    side_effect_guarantee: SideEffectGuarantee
    fast_path_eligible: bool = False
    output_schema_is_strong: bool = False
    contract_version: str = SCHEMA_VERSION
    readback_probe: Optional[str] = None
    probe_schedule_seconds: tuple[int, ...] = (30, 300, 900)
    callback_ttl_seconds: int = 300
    reconciliation_ttl_seconds: int = 3600

    def validate(self) -> None:
        if self.fast_path_eligible and not self.output_schema_is_strong:
            raise ValueError(f"{self.name}: fast path requires a strong output schema")
        if self.side_effect_guarantee in {
            SideEffectGuarantee.READBACK_IMMEDIATE,
            SideEffectGuarantee.READBACK_DELAYED,
        } and not self.readback_probe:
            raise ValueError(f"{self.name}: read-back guarantee requires readback_probe")

@dataclass(frozen=True)
class EvidenceEnvelope:
    operation_id: str
    attempt_id: str
    native_status: Mapping[str, Any]
    narrative: str = ""
    artifact_refs: tuple[str, ...] = ()
    provenance: tuple[Mapping[str, Any], ...] = ()

    def as_dict(self) -> dict[str, Any]:
        return {
            "operation_id": self.operation_id,
            "attempt_id": self.attempt_id,
            "native_status": dict(self.native_status),
            "narrative": self.narrative,
            "artifact_refs": list(self.artifact_refs),
            "provenance": list(self.provenance),
        }
