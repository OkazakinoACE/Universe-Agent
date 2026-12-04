"""Foreground entry point: python -m universe_bridge.serve

Loads $HERMES_HOME/bridge.json (or UNIVERSE_BRIDGE_CONFIG) and runs the
OpenAI-compatible proxy until terminated.  This is the launchd KeepAlive
entry point (see ~/.local/bin/universe-bridge-launch).
"""
from universe_bridge.bridge_main import main

if __name__ == "__main__":
    raise SystemExit(main())
