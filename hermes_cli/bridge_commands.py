"""``universe bridge`` subcommand: serve / status / pause / resume.

Runs the universe_bridge OpenAI-compatible proxy (web/CLI LLM subscription
bridge) on 127.0.0.1.  Config comes from ``$HERMES_HOME/bridge.json``
(override with ``UNIVERSE_BRIDGE_CONFIG``).  Designed to be kept alive by
launchd (``serve`` in the foreground) and poked by the other verbs.
"""
import argparse
import json
import sys
import urllib.request

from universe_bridge.config import load_config


def _base_url(cfg):
    return f"http://{cfg['host']}:{cfg['port']}"


def _http_post(url, body=None):
    data = json.dumps(body or {}).encode("utf-8")
    req = urllib.request.Request(url, data=data, method="POST",
                                 headers={"Content-Type": "application/json"})
    with urllib.request.urlopen(req, timeout=10) as resp:
        return json.loads(resp.read().decode("utf-8"))


def _http_get(url):
    with urllib.request.urlopen(url, timeout=10) as resp:
        return json.loads(resp.read().decode("utf-8"))


def _cmd_serve(args):
    """Run the bridge in the foreground (launchd KeepAlive entry point)."""
    from universe_bridge.bridge_main import main
    return main(["--config", args.config] if args.config else [])


def _cmd_status(args):
    cfg = load_config(args.config)
    try:
        health = _http_get(_base_url(cfg) + "/health")
    except OSError:
        print(f"bridge not reachable at {_base_url(cfg)}")
        return 1
    print(json.dumps(health, ensure_ascii=False, indent=2))
    return 0


def _cmd_pause(args):
    cfg = load_config(args.config)
    try:
        health = _http_post(_base_url(cfg) + "/admin/pause", {"reason": args.reason})
    except OSError as e:
        print(f"bridge not reachable at {_base_url(cfg)}: {e}")
        return 1
    print(json.dumps(health, ensure_ascii=False, indent=2))
    return 0


def _cmd_resume(args):
    cfg = load_config(args.config)
    try:
        health = _http_post(_base_url(cfg) + "/admin/resume")
    except OSError as e:
        print(f"bridge not reachable at {_base_url(cfg)}: {e}")
        return 1
    print(json.dumps(health, ensure_ascii=False, indent=2))
    return 0


def register_bridge_parser(subparsers: argparse._SubParsersAction) -> argparse.ArgumentParser:
    """Register the ``universe bridge`` parser tree and return its parser."""
    parser = subparsers.add_parser(
        "bridge",
        help="Serve an OpenAI-compatible API over web/CLI LLM subscriptions (R backend)",
        description="Run and control the universe-bridge proxy on 127.0.0.1 "
                    "(config: $HERMES_HOME/bridge.json).",
    )
    parser.add_argument("--config", default=None,
                        help="Path to bridge.json (default: $HERMES_HOME/bridge.json)")
    actions = parser.add_subparsers(dest="bridge_action")

    serve = actions.add_parser("serve", help="Run the bridge server in the foreground")
    serve.set_defaults(func=_cmd_serve)

    status = actions.add_parser("status", help="Show bridge health")
    status.set_defaults(func=_cmd_status)

    pause = actions.add_parser("pause", help="Pause the bridge (e.g. sign-in wall)")
    pause.add_argument("--reason", default="manual")
    pause.set_defaults(func=_cmd_pause)

    resume = actions.add_parser("resume", help="Resume the bridge")
    resume.set_defaults(func=_cmd_resume)

    parser.set_defaults(func=lambda a: parser.print_help())
    return parser
