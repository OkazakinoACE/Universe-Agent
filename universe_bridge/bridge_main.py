"""Shared serve loop: used by `universe bridge serve` and `-m universe_bridge.serve`."""
import sys

from .config import load_config
from .masker import Masker
from .engine import Engine
from .http_server import make_server


def main(argv=None):
    argv = sys.argv[1:] if argv is None else argv
    config_path = None
    if argv and argv[0] == "--config" and len(argv) > 1:
        config_path = argv[1]
    cfg = load_config(config_path)
    masker = Masker(cfg.get("mask_rules") or None)
    engine = Engine(cfg).start()
    httpd, t = make_server(cfg, engine, masker)
    print(f"universe-bridge listening on http://{cfg['host']}:{cfg['port']} "
          f"(adapters={cfg['adapter_order']})", file=sys.stderr, flush=True)
    t.start()
    try:
        t.join()
    except KeyboardInterrupt:
        pass
    finally:
        httpd.shutdown()
        engine.stop()
    return 0
