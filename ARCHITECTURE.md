# Universe Agent / LLM A.R. Architecture Boundary

## 1. Repository layers

### Core

- `agent/`: model orchestration, tool planning, execution-facing contracts, prompt and turn lifecycle.
- `llm_ar/`: LLM A.R. control-plane contracts, durable state transitions, memory, reconciliation, vector RAG, physical capacity, and pressure governance.
- `hermes_state.py` + `hermes_state_core/`: compatibility facade and decomposed state schema internals.
- `tools/`: deterministic tools and guarded runtime operators. Privileged macOS scripts remain implementation details behind `hermes ar`.

### Interfaces

- `hermes_cli/` and compatibility `cli.py`: terminal commands and interactive UI.
- `gateway/`, `tui_gateway/`, `web/`, `ui-tui/`, `apps/`: API, WebSocket, dashboard, TUI, and desktop consumers.

### Extensions

- `skills/`, `optional-skills/`: declarative/user-facing capabilities.
- `plugins/`: runtime extension adapters loaded through registries.
- `providers/`: provider implementations behind core provider contracts.

## 2. Dependency direction

```text
interfaces  ───────► core APIs/contracts
extensions  ───────► core extension contracts
core        ──X───► interface implementation modules
```

Rules for new code:

1. `llm_ar/` and `hermes_state_core/` must not import `hermes_cli`, `gateway`, `tui_gateway`, `web`, or `apps`.
2. Interfaces may call core APIs but must not be imported back by LLM A.R.
3. Extensions are discovered through registry/contract boundaries; direct imports from core into a concrete UI are forbidden.
4. Privileged install/uninstall behavior is invoked through `hermes ar`; shell scripts are not public CLI APIs.
5. Cross-layer data is passed as typed contracts or JSON/schema records, not by importing UI state objects.

`tools/check_architecture_boundaries.py` enforces the strict LLM A.R. rule. The older `agent/` tree still has historical interface coupling and is treated as a measured migration backlog rather than silently declared clean.

## 3. CLI and state decomposition status

The 0.2.9 CLI-unified delivery begins safe decomposition without breaking import compatibility:

- `hermes_cli/ar_commands.py`: unified LLM A.R. command tree.
- `hermes_cli/chat/formatting.py`: pure display/reasoning sanitization extracted from `cli.py`.
- `hermes_state_core/schema.py`: canonical SQLite schema constants extracted from `hermes_state.py`.
- `cli.py` and `hermes_state.py` remain compatibility facades while larger method groups are migrated incrementally.

The next safe extraction order is:

1. `cli.py`: render → input/attachments → session → command handlers.
2. `hermes_state.py`: schema (done) → migrations → persistence repositories → session facade.
3. Add contract tests before each extraction; do not combine a file move with semantic changes.

## 4. Repository split decision

This delivery intentionally does **not** split `hermes-web` or `hermes-tui` into separate repositories. The current `docker-compose.yml` and Docker build still share one `hermes-agent` image between gateway/dashboard paths. A repository split must first produce:

- a stable OpenAI-compatible gateway API;
- a versioned WebSocket event contract;
- separate image build definitions;
- integration tests proving interface repos consume only those contracts.

Until those gates pass, the monorepo keeps atomic compatibility and offline delivery.
