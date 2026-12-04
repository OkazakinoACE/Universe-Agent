# Python extras consolidation — 0.2.9

`pyproject.toml` now exposes ten supported install profiles:

1. `dev`
2. `providers`
3. `search`
4. `media`
5. `messaging`
6. `messaging-cn`
7. `cloud-sandbox`
8. `memory`
9. `runtime`
10. `all` (curated default used by the verified lockfile installer)

Legacy names map as follows:

- `dingtalk`, `feishu` → `messaging-cn`
- `modal`, `daytona` → `cloud-sandbox`
- `anthropic`, `bedrock`, `vertex`, `azure-identity`, `mistral`, `nemo-relay` → `providers`
- `exa`, `firecrawl`, `parallel-web` → `search`
- `fal`, `edge-tts`, `tts-premium`, `voice`, `vision`, `youtube` → `media`
- `slack`, `matrix`, `wecom`, `teams`, `sms`, `homeassistant` → `messaging`
- `hindsight`, `honcho`, `supermemory`, `mem0` → `memory`
- `cli`, `mcp`, `computer-use`, `acp`, `google`, `web`, `pty`, `cron` → `runtime`
- `termux`, `termux-all` → `all`

The installer no longer falls back from `uv sync --locked` to an unverified resolver. A missing or stale lock fails with a direct `uv lock --upgrade` instruction.
