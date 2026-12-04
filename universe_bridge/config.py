"""Load bridge.json with defaults (stdlib only).

Config location (in order): explicit ``path`` arg, ``UNIVERSE_BRIDGE_CONFIG``
env var, ``$HERMES_HOME/bridge.json`` (via hermes_constants when available),
else ``~/.hermes/bridge.json``.  No personal paths are hardcoded.
"""
import json
import os


def default_config_path():
    env = os.environ.get("UNIVERSE_BRIDGE_CONFIG")
    if env:
        return env
    try:
        from hermes_constants import get_hermes_home
        return str(get_hermes_home() / "bridge.json")
    except Exception:
        return os.path.join(os.path.expanduser("~"), ".hermes", "bridge.json")


DEFAULTS = {
    "host": "127.0.0.1",
    "port": 8790,
    "min_interval_s": 15,
    "daily_cap": 300,
    "request_timeout_s": 180,
    "queue_wait_limit_s": 150,
    "input_max_chars": 6000,
    "max_repairs": 2,
    "adapter_order": ["mock"],
    "adapter_cfg": {},
    "model_prefs": ["快速", "Fast", "Flash"],
    "fallback_base_url": None,
    "json_marker": ["<<<JSON", "JSON>>>"],
    "mask_rules": [],
    "models": [{"id": "bridge/mock", "object": "model", "owned_by": "universe-bridge"}],
}


class Config(dict):
    """Dict with attribute access; missing keys fall back to DEFAULTS."""

    def __getattr__(self, key):
        try:
            return self[key]
        except KeyError:
            return DEFAULTS[key]

    def get(self, key, default=None):
        if key in self:
            return self[key]
        return DEFAULTS.get(key, default)


def load_config(path=None):
    if path is None:
        path = default_config_path()
    data = {}
    if os.path.exists(path):
        with open(path, "r", encoding="utf-8") as f:
            data = json.load(f)
    cfg = Config(data)
    for k, v in DEFAULTS.items():
        cfg.setdefault(k, v)
    return cfg
