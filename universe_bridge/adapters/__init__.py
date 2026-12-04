"""Adapter registry: name -> class. W2: mock / agy / gemini_web. UA2: local_r."""
from .mock import MockAdapter
from .agy import AgyAdapter
from .gemini_web import GeminiWebAdapter
from .local_r import LocalRAdapter

REGISTRY = {
    "mock": MockAdapter,
    "agy": AgyAdapter,
    "gemini_web": GeminiWebAdapter,
    "local_r": LocalRAdapter,
}


def make_adapter(name, cfg=None):
    cls = REGISTRY.get(name)
    if cls is None:
        raise KeyError(f"unknown adapter: {name}")
    return cls(cfg or {})
