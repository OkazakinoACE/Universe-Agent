from __future__ import annotations

"""Embedding profile and OpenAI-compatible embedding client for LLM A.R.

The API key is intentionally excluded from fingerprints, logs, vector metadata,
and retrieval traces.  Model/profile changes create a new vector index generation
instead of mutating an active generation in place.
"""

from dataclasses import dataclass
import hashlib
import json
from pathlib import Path
import urllib.error
import urllib.request
from typing import Any, Iterable, Mapping, Sequence

import yaml


class EmbeddingError(RuntimeError):
    """Raised when an embedding endpoint cannot provide a valid vector."""


def normalize_base_url(url: str) -> str:
    value = str(url or "").strip().rstrip("/")
    if not value:
        raise EmbeddingError("embedding base_url is empty")
    if not value.startswith(("http://", "https://")):
        value = "http://" + value
    return value if value.endswith("/v1") else value + "/v1"


@dataclass(frozen=True)
class EmbeddingProfile:
    name: str
    provider: str
    base_url: str
    model: str
    dimensions: int
    api_key: str = ""
    timeout_seconds: float = 30.0
    batch_size: int = 32
    max_input_chars: int = 24000

    def __post_init__(self) -> None:
        if not self.name:
            raise EmbeddingError("embedding profile name is empty")
        if self.provider != "openai_compatible":
            raise EmbeddingError(f"unsupported embedding provider: {self.provider}")
        if not self.model:
            raise EmbeddingError("embedding model id is empty")
        if int(self.dimensions) <= 0:
            raise EmbeddingError("embedding dimensions must be positive")
        if int(self.batch_size) <= 0:
            raise EmbeddingError("embedding batch_size must be positive")
        if int(self.max_input_chars) < 256:
            raise EmbeddingError("embedding max_input_chars is too small")

    @property
    def fingerprint(self) -> str:
        payload = {
            "name": self.name,
            "provider": self.provider,
            "base_url": normalize_base_url(self.base_url),
            "model": self.model,
            "dimensions": int(self.dimensions),
            "batch_size": int(self.batch_size),
            "max_input_chars": int(self.max_input_chars),
            "schema": "llm-ar.embedding-profile.v0.2.8",
        }
        raw = json.dumps(payload, sort_keys=True, separators=(",", ":")).encode("utf-8")
        return hashlib.sha256(raw).hexdigest()

    def safe_metadata(self) -> dict[str, Any]:
        return {
            "name": self.name,
            "provider": self.provider,
            "base_url": normalize_base_url(self.base_url),
            "model": self.model,
            "dimensions": int(self.dimensions),
            "batch_size": int(self.batch_size),
            "max_input_chars": int(self.max_input_chars),
            "profile_hash": self.fingerprint,
            "api_key_set": bool(self.api_key),
            "schema": "llm-ar.embedding-profile.v0.2.8",
        }

    @classmethod
    def from_mapping(cls, name: str, row: Mapping[str, Any]) -> "EmbeddingProfile":
        return cls(
            name=name,
            provider=str(row.get("provider") or "openai_compatible"),
            base_url=normalize_base_url(str(row.get("base_url") or "")),
            model=str(row.get("model") or ""),
            dimensions=int(row.get("dimensions") or 0),
            api_key=str(row.get("api_key") or ""),
            timeout_seconds=float(row.get("timeout_seconds") or row.get("timeout") or 30.0),
            batch_size=int(row.get("batch_size") or 32),
            max_input_chars=int(row.get("max_input_chars") or 24000),
        )


def load_embedding_profile(config_path: str | Path, profile_name: str | None = None) -> EmbeddingProfile | None:
    path = Path(config_path).expanduser()
    if not path.exists():
        return None
    data = yaml.safe_load(path.read_text(encoding="utf-8")) or {}
    configured_name = (
        profile_name
        or (((data.get("context") or {}).get("llm_ar") or {}).get("embedding_profile"))
        or ((data.get("vector_rag") or {}).get("embedding_profile"))
        or "default"
    )
    row = ((data.get("embedding") or {}).get(configured_name) or {})
    if not row or not row.get("verified"):
        return None
    return EmbeddingProfile.from_mapping(str(configured_name), row)


class OpenAICompatibleEmbedder:
    def __init__(self, profile: EmbeddingProfile):
        self.profile = profile

    def _request(self, inputs: Sequence[str]) -> list[list[float]]:
        if not inputs:
            return []
        safe_inputs = [str(text or "")[: self.profile.max_input_chars] for text in inputs]
        payload = json.dumps(
            {"model": self.profile.model, "input": safe_inputs if len(safe_inputs) > 1 else safe_inputs[0]},
            ensure_ascii=False,
        ).encode("utf-8")
        headers = {"Content-Type": "application/json"}
        if self.profile.api_key:
            headers["Authorization"] = "Bearer " + self.profile.api_key
        req = urllib.request.Request(
            normalize_base_url(self.profile.base_url).rstrip("/") + "/embeddings",
            data=payload,
            headers=headers,
            method="POST",
        )
        try:
            with urllib.request.urlopen(req, timeout=self.profile.timeout_seconds) as response:
                body = json.load(response)
        except urllib.error.HTTPError as exc:
            raise EmbeddingError(f"embedding HTTP {exc.code}") from exc
        except urllib.error.URLError as exc:
            raise EmbeddingError(f"embedding endpoint unavailable: {exc.reason}") from exc
        except TimeoutError as exc:
            raise EmbeddingError("embedding endpoint timed out") from exc
        except Exception as exc:
            raise EmbeddingError(f"embedding request failed: {type(exc).__name__}: {exc}") from exc

        rows = body.get("data") if isinstance(body, dict) else None
        if not isinstance(rows, list) or not rows:
            raise EmbeddingError("embedding response does not contain data")
        ordered = sorted(rows, key=lambda item: int(item.get("index", 0)))
        vectors: list[list[float]] = []
        for item in ordered:
            vector = item.get("embedding") if isinstance(item, dict) else None
            if not isinstance(vector, list) or len(vector) != self.profile.dimensions:
                actual = len(vector) if isinstance(vector, list) else 0
                raise EmbeddingError(
                    f"embedding dimensions mismatch: expected {self.profile.dimensions}, got {actual}"
                )
            try:
                vectors.append([float(value) for value in vector])
            except (TypeError, ValueError) as exc:
                raise EmbeddingError("embedding response contains a non-numeric value") from exc
        if len(vectors) != len(safe_inputs):
            raise EmbeddingError(
                f"embedding response count mismatch: expected {len(safe_inputs)}, got {len(vectors)}"
            )
        return vectors

    def embed_texts(self, texts: Sequence[str]) -> list[list[float]]:
        values = [str(text or "") for text in texts]
        if not values:
            return []
        results: list[list[float]] = []
        size = max(1, self.profile.batch_size)
        for start in range(0, len(values), size):
            batch = values[start : start + size]
            try:
                results.extend(self._request(batch))
            except EmbeddingError:
                # Some OpenAI-compatible servers accept only a single string.
                # Fall back deterministically without changing ordering.
                if len(batch) == 1:
                    raise
                for text in batch:
                    results.extend(self._request([text]))
        return results

    def probe(self, text: str = "LLM A.R. 0.3.4 embedding validation") -> int:
        vectors = self.embed_texts([text])
        if len(vectors) != 1:
            raise EmbeddingError("embedding probe returned an unexpected count")
        return len(vectors[0])
