## 0.3 - Custom endpoint output-budget / HTTP 413 compatibility

- Generic `custom` OpenAI-compatible endpoints no longer inherit a forced `max_tokens=65536`; when the user has not configured `model.max_tokens`, the server owns its safe/default response budget.
- Positively detected Ollama keeps the historical 65,536 floor to avoid tiny `num_predict` defaults.
- HTTP 413 classification now distinguishes response/output-budget rejection from genuine request/context payload overflow.
- vMLX-style `safe_cap=N` output-budget errors retry the same turn with a bounded one-shot output cap and do not compress or mutate the session.
- Genuine payload/context 413 behavior remains compression-first.
- Preferred pairing: Universal MLX Server Terminal Stable Core v2.1.5 or later; server-side Metal clamping remains a second safety layer.

## 0.2.9-r2 - Unified CLI, packaging convergence, and review boundaries

- Added the public `hermes ar` command tree for install, repair, A/R/vision configuration, embedding, vector status/sync/rebuild, verification, and uninstall.
- Reduced `LLM_AR.command` to a Finder-compatible thin shell dispatching to `hermes ar menu`.
- Removed `setup.py`; `pyproject.toml` and `uv.lock` are now the only Python dependency/build metadata sources.
- Consolidated extras to ten profiles and made `uv sync --extra all --locked` fail closed.
- Added offline pyproject/lock/skill-data verification and Doctor source-tree checks.
- Added architecture boundaries and began compatibility-safe CLI/state decomposition.
- Added depth-3 tree, cloc-compatible statistics, module summary, review index, and regenerated SHA-256 inventory.
- Kept the 0.2.9 vision-owner/fail-closed loop closure unchanged.
- Deferred Web/TUI repository splitting until API, WebSocket, image-build, and integration-test gates exist.

## 0.2.9 - Vision ownership and loop closure

- Added a real multimodal transport probe for LLM A and LLM R capability attestation.
- Made LLM A the sole live vision owner; a verified A sees original pixels directly.
- Removed implicit LLM R vision fallback and blocked unverified routing instead of repeatedly calling `vision_analyze`.
- Added an optional, separately verified `auxiliary.vision` fallback for text-only A.
- Hid `vision_analyze` on a turn where A already has a native image.
- Prevented LLM R event compression from turning unresolved image placeholders into new open loops.
- Kept one root `.command` entrypoint and moved the standalone embedding launcher under `tools/`.

# LLM A.R. Changelog

## 0.2.8 - Repair/Update topology recovery and storage-pressure closure

- Fixes Repair/Update rejecting a valid 0.2.7 deployment after an older cleanup quarantined the former global install record.
- Moves the current control-plane record to `/Library/Application Support/HermesAgent/LLM-AR-State`.
- Recovers topology from current, previous, or quarantined protected manifests; when those are unavailable, cross-checks the protected LLM-AR tree, exact Gateway LaunchAgent and Runtime config.
- Keeps Runtime, Workspace, Telegram, Primary SQL, model and embedding settings separate from the replaceable program tree.
- Adds live-volume storage pressure policy with SOFT 70%, HARD 85% and EMERGENCY 95%, resolved into byte thresholds using `statvfs`.
- Adds a bounded physically allocated AUTHORITATIVE reserve, released at HARD/EMERGENCY before a user-message transaction retry.
- Defers Vector Rebuild at SOFT and blocks background Memory Promotion, Vector Rebuild and Vector Sync at HARD.
- Adds an idempotent durable Memory Promotion queue and Gateway recovery drain.
- Keeps user message, request and Transactional Outbox in one Primary SQL transaction.
- Keeps embedding and vector retrieval optional; verified embedding still builds a validated shadow generation and atomically activates it.
- Package version is 0.2.8; Hermes base remains 0.18.2.

## 0.2.6 - Unified command menu, LLM A/R naming, embedding setup, and complete uninstall

- Adds one primary Finder entry point: `LLM_AR.command`.
- Main menu provides Install, Repair, LLM A/R model setup, embedding model setup, framework verification, and Uninstall.
- Product-facing title is now **LLM A.R.**; internal `llm_ar` identifiers and the legacy B transport remain compatible.
- Adds verified OpenAI-compatible embedding endpoint configuration.
- Uninstall can export memory data first, then removes protected code, venv dependencies, Runtime data, Workspace, launchd artifacts, shell PATH blocks, reports, and global installer state.
- Package version is 0.2.6.

## 0.2.6 — Background event Small Context controller

- Replaces periodic synchronous event compression with a single-flight daemon B controller for normal turns.
- Uses immutable event snapshots with session, generation, exchange-count, source-token and SHA-256 guards.
- Commits a completed B result only when the snapshot is still an unchanged prefix of the live transcript; stale work is discarded.
- Prevents unbounded background queues and duplicate foreground B requests.
- Adds provider response adaptation for empty `content` with JSON in `output_text`, `reasoning_content`, `reasoning`, `analysis`, or SDK extra fields.
- Prefers structured JSON and a no-thinking request profile, then falls back to plain Chat Completions and bounded repair retries.
- Raises planner/summary output budgets and adds B timeout, failure backoff, safe-context fraction and maximum-lag controls.
- Protects complete tool-call/result rounds from event-boundary splits.
- Preserves constraints, open loops and current state unless B explicitly resolves or supersedes validated item IDs.
- Keeps parallel Event Capsules and forbids summary-of-summary event generation.
- Retains Hermes permanent memory, recall, the 0.1.9 hierarchical tool-context schemas, and repairable Protected Runtime installation.
- Supports both repair/update of interrupted older installations and fresh Mac installation from the same archive.

## 0.1.9 Hotfix1 — Protected Runtime parent traversal repair

- Fixes fresh installs where `umask 077` created `/Library/Application Support/HermesAgent` as `root:wheel 0700`.
- Repairs the dedicated default parent to `root:wheel 0755`, clears a stale ACL/immutable flag on that parent only, and keeps the LLM A.R. program tree root-owned and non-writable by the Runtime user.
- Verifies parent-directory traversal before staging and again before the final Runtime read/execute checks.
- Improves the failure message for custom protected-install parents that the Runtime account cannot traverse.

## 0.1.9 — Hierarchical tool context for long-running A/R agents

- Preserves the existing user-conversation/event compression behavior.
- Adds B-controlled compression for oversized individual tool results.
- Adds soft B decision thresholds and deterministic hard force thresholds.
- Adds chunk -> recursive reduce for results that cannot safely fit in one B request.
- Archives complete raw tool output before any in-context replacement.
- Adds incremental checkpoints for many tool rounds inside one active user task.
- Keeps the latest tool rounds raw and prevents orphan tool-call/tool-result pairs.
- Adds `ar_context_search` and `ar_context_expand` so A can retrieve archived evidence on demand.
- Validates immutable task SHA, source round IDs, evidence references, status, and structured JSON.
- Adds one JSON repair retry and deterministic fallback without dropping history.
- Prevents B from declaring the whole task completed; final completion remains owned by A plus deterministic verification.
- Keeps synthetic tool summaries/checkpoints out of Hermes permanent-memory re-ingestion while preserving real messages.
- Adds UTF-8-safe bounded artifact expansion, traversal-safe references, private atomic storage, and full v0.1.9 regressions.

## 0.1.8 — Telegram dependency closure and official A/R roles

- Corrected the second model role name from the accidental V typo to official B throughout code, UI, prompts, docs, and generated config.
- Reads legacy V CLI/env/preset/config inputs only for migration; new output uses B and `b_context_length`.
- A and B now resolve, validate, save, and remain pending independently, including different hosts and ports.
- Removed bundled personal LAN IPs and absolute model paths from presets.
- Protected installer installs the locked `messaging` extra before permissions are sealed.
- Installation and Doctor validate Telegram SDK 22.6 and construct a TelegramAdapter offline.
- Protected Runtime disables lazy dependency mutation; missing messaging dependencies are repaired by the administrator installer.
- Model pending state is explicit JSON and is never reported as a successful endpoint validation.

# LLM A.R. Fusion 0.1 Changelog

Base: Universe Agent `2026.7.7.2` / package `0.18.2`.

## Added

- `plugins/context_engine/llm_ar/`
  - Hermes-native event controller.
  - B Stage 1 selects the earliest single completed event.
  - B Stage 2 receives only the controller-approved raw event.
  - Strict JSON/source-range validation and fail-open behavior.
  - Parallel Event Capsules; no summary-of-summary chain.
  - Active State for constraints, open loops, and current state.
  - Five-event soft checkpoint and 100K/60K warm-token high/low water marks.
- `agent/ar_bridge.py`
  - Keeps synthetic controller messages out of Hermes permanent-memory ingestion.
- `Enable_LLM_AR.command` and `tools/enable_llm_ar.py`
  - Backup-first config merger.
- `Run_LLM_AR_Self_Test.command`.
- Traditional Chinese fusion guide and config example.
- Thirty-nine LLM A.R.-specific tests in the current 0.1.8 package.

## Hermes core integration patches

- `agent/agent_init.py`
  - Engines declaring `requires_in_place=True` automatically preserve one logical session.
- `agent/conversation_loop.py`
  - Removes `_ar_*` internal fields before model API calls.
- `agent/conversation_compression.py`
  - Hermes memory hooks receive real transcript messages, excluding synthetic controller capsules.
- `run_agent.py`
  - Per-turn memory providers receive the same sanitized transcript view.

## Intentionally unchanged

- Hermes Memory Provider selection and implementation.
- Hermes permanent memory storage.
- Hermes recall/prefetch injection.
- Hermes main model A request path, tool loop, system prompt, and prompt cache policy.

## 0.1.1 — Fresh macOS installer

- Added `Install_Hermes_LLM_AR.command` for Macs with no existing Hermes or Python environment.
- Installer provisions managed uv, Python 3.11, an isolated venv, core Hermes dependencies, config, PATH shim, logs, backups, and rollback.
- Added `Configure_LLM_AR.command`, `Start_Hermes_LLM_AR.command`, and `Doctor_Hermes_LLM_AR.command`.
- `Enable_LLM_AR.command` now uses the Hermes venv instead of system Python.
- Added A model configuration and canonical `model.default` handling.
- Added `/models` auto-detection for local A/R OpenAI-compatible servers.
- Install reports are written to `~/Documents/Hermes_LLM_AR_Reports`.

## 0.1.2 — Validated model identity separation

- Split exact API model identifiers from optional friendly display names.
- Added `model.display_name` and `auxiliary.compression.display_name`; neither is sent to model servers.
- Replaced blind `/v1/models` acceptance with a real `/v1/chat/completions` validation before config write.
- Failed validation leaves the existing config untouched and creates no backup noise.
- Added repair command for 0.1.1 configs that stored a nickname as the API model ID.
- Added endpoint validation to Doctor.
- Hermes status bar shows the friendly A display name only while the active API model still matches the configured model; fallback models show their real identities.
- Added deferred model setup for installs performed before A/R servers are available.

## 0.1.3 — One-click LAN auto configuration

- Removed model-path and model-name questions from the normal setup flow.
- Added automatic A/R pair discovery for ports 8766 and 8767.
- Added a validated preset for the current example-server LAN server profile.
- Added `/health` and `/v1/models` candidate extraction, followed by real Chat API validation.
- Added fast reachability preflight so an offline LAN host does not stall installation.
- Installer no longer fails or rolls back merely because A/R servers are temporarily offline; model setup is deferred instead.
- `Configure_LLM_AR.command` is now one-click and non-interactive.
- Added `Configure_LLM_AR_Advanced.command` for unusual future server changes.
- Base URL parsing now extracts URLs from pasted labels and multiline text and catches `InvalidURL` cleanly.
- Existing config is still written only after both A and B pass actual `/v1/chat/completions` probes.

## 0.1.7 — Repairable Protected Runtime and safe privilege drop

- Fixed the target-Mac `getcwd: cannot access parent directories: Permission denied` failure by ensuring every Runtime-user command and permission probe leaves the administrator-owned ZIP/Downloads cwd, starts privilege drop from `/`, and enters the approved Workspace before executing Python or shell tools.
- Kept protected code root-owned and read/execute-only to Runtime; no `chmod 777`, Runtime ownership of code, or temporary broad permission workaround was introduced.
- Added repair/update and fresh-install convergence in one ZIP. A trustworthy prior topology is reused; absent or untrusted state enters clean-install mode.
- Added recursive managed-tree repair for Runtime and Workspace ownership, modes, stale deny ACLs, and immutable flags without following symlinks outside the managed roots.
- Added root-only package-integrity verification with `SHA256SUMS.txt`, dangerous-path rejection, state/manifest trust checks, and quarantine of unsafe state or manifest symlinks.
- Added an atomic install lock, staging/backup activation, persistent rollback evidence, and rerun recovery that reconciles actual install/backup/stage state instead of trusting a possibly stale phase marker alone.
- Added rollback coverage for protected code, manifest, Runtime launcher, `.zprofile`, desktop launcher, and model configuration state.
- Hardened administrator repair, Doctor, configure, ACL, reconfigure, and uninstall paths to use the same safe Runtime cwd and destructive-path guards.
- Converted the legacy single-user fresh installer into a compatibility wrapper for the protected installer, removing an alternate writable-code installation path.
- Protected Runtime regressions at that release: 19 passed. Complete LLM A.R. suite at that release: 39 passed.

## 0.1.6 — Portable macOS permission probes and full Runtime rollback

- Fixed the real target-Mac installer failure `sudo: /usr/bin/test: command not found`.
- Removed every project-owned dependency on a fixed `/usr/bin/test` path. Runtime permission probes now execute the POSIX `test` builtin through `/bin/sh`, preserving paths that contain spaces or non-ASCII characters.
- Applied the same portable probe logic to the protected installer, administrator status/repair workflow, and sensitive-path ACL verifier.
- Added Runtime artifact transaction rollback: a failed install now restores the previous Runtime launcher, `.zprofile`, and desktop launcher in addition to restoring the protected code tree and global topology manifest.
- A failed 0.1.5 installation can be repaired by running the 0.1.6 installer directly; stale Runtime entry points are safely replaced on success.
- Installation and administrator destructive confirmations now accept only the exact uppercase value `YES`.
- Added regressions for the absent `/usr/bin/test` path, paths containing spaces, and post-Runtime failure rollback.
- Relevant Hermes/LLM-AR regression suite: 191 passed; LLM A.R. suite: 33 passed; Protected Runtime suite: 13 passed.

## 0.1.5 — LLM A.R. rename, macOS Bash 3.2 shell fix, and Protected Runtime

- Renamed the complete customization layer from the accidental `先前誤用的舊名稱` name to `LLM A.R.`.
- Renamed the context engine, controller bridge, configuration keys, launchers, tools, reports, global state directory, tests, and documentation to `llm_ar` / `LLM A.R.`.
- Fixed the Protected Runtime installer crash at the installation-plan stage on macOS Bash 3.2. Shell variables immediately followed by Traditional Chinese or full-width punctuation now use explicit `${...}` parameter boundaries.
- Added a regression test that rejects every custom shell line containing an unbraced `$VARIABLE` immediately before non-ASCII text, preventing this bug class from returning.
- Added an administrator-selectable protected installation directory.
- The source tree, managed Python, venv, and executable entry point are owned by root and are read/execute-only to the Runtime user.
- Added a selectable Standard User Runtime account with independent `HERMES_HOME` and Workspace paths.
- Installer rejects administrator Runtime accounts by default and rejects protected code paths inside the Runtime home.
- Added a global topology manifest at `/Library/Application Support/HermesLLMAR/install.plist`.
- Added `Manage_Hermes_LLM_AR.command` for changing the Runtime account, protected install directory, Runtime root, Workspace, permission repair, Doctor, and uninstall.
- Added `Configure_Hermes_Path_Policy.command` for explicit macOS ACL deny rules on sensitive directories and Workspace ownership verification.
- Added Runtime-session launch guards so GUI/browser automation is started only from the configured Runtime user's login session.
- Preserved 0.1.3 EasyLAN A/R auto-discovery and validation.
- Runtime launcher blocks `hermes update`; protected code updates must be performed by the administrator with a new signed/package ZIP.
- Install rollback now restores both the protected code tree and the prior global topology manifest.
