# 第三方授權聲明（THIRD PARTY NOTICES）

Universe Agent（UA）由 Jimmy Yang 開發；UA 自己的程式與修改依
**PolyForm Noncommercial License 1.2.0**（見 `LICENSE`，
Required Notice: Copyright (c) 2026 Jimmy Yang）。
本檔案列出專案內含、適用各自授權的部分。

## 1. Hermes Agent（Nous Research）— MIT

本專案大量程式碼源自 **Hermes Agent 0.18.2（upstream hermes-agent-2026.7.7.2）**，
Copyright (c) 2025 Nous Research，依下列 MIT 授權（全文一字不改）使用：

```
MIT License

Copyright (c) 2025 Nous Research

Permission is hereby granted, free of charge, to any person obtaining a copy
of this software and associated documentation files (the "Software"), to deal
in the Software without restriction, including without limitation the rights
to use, copy, modify, merge, publish, distribute, sublicense, and/or sell
copies of the Software, and to permit persons to whom the Software is
furnished to do so, subject to the following conditions:

The above copyright notice and this permission notice shall be included in all
copies or substantial portions of the Software.

THE SOFTWARE IS PROVIDED "AS IS", WITHOUT WARRANTY OF ANY KIND, EXPRESS OR
IMPLIED, INCLUDING BUT NOT LIMITED TO THE WARRANTIES OF MERCHANTABILITY,
FITNESS FOR A PARTICULAR PURPOSE AND NONINFRINGEMENT. IN NO EVENT SHALL THE
AUTHORS OR COPYRIGHT HOLDERS BE LIABLE FOR ANY CLAIM, DAMAGES OR OTHER
LIABILITY, WHETHER IN AN ACTION OF CONTRACT, TORT OR OTHERWISE, ARISING FROM,
OUT OF OR IN CONNECTION WITH THE SOFTWARE OR THE USE OR OTHER DEALINGS IN THE
SOFTWARE.
```

適用範圍（兩類，完整清單見下方附錄與 `授權與出處盤點.md`）：
- **上游原樣**（5,975 檔）：整個檔案適用 MIT。
- **上游經修改**（123 檔）：上游原文部分適用 MIT；Jimmy Yang 的修改部分
  （合計 +2,083／−2,435 行）適用 PolyForm Noncommercial 1.2.0。

## 2. 其他內含第三方

| 路徑 | 授權 | 版權人 | 原授權檔 |
|---|---|---|---|
| `skills/creative/humanizer/` | MIT | Siqi Chen | `skills/creative/humanizer/LICENSE` |
| `plugins/hermes-achievements/` | MIT | Hermes Achievements contributors | `plugins/hermes-achievements/LICENSE` |
| `plugins/security-guidance/` | Apache-2.0（源自 Anthropic claude-plugins-official） | Anthropic, PBC. | `plugins/security-guidance/LICENSE`＋`NOTICE`（保留原位） |
| `skills/productivity/powerpoint/` | **Anthropic 限制式授權，已於 2026-11-25 移出開發庫**，不進公開版。替代品是 `skills/productivity/ua-slides/`（Jimmy Yang，從零撰寫）。原件備份在本機 ua-backup，不在這個庫。 |
各檔授權全文以原檔為準（上表「原授權檔」）。上游技能目錄（skills/、
optional-skills/ 其餘檔案）屬「上游原樣」類，適用 MIT。

## 3. 依賴套件

`pyproject.toml`／`uv.lock`／`package.json`／`package-lock.json` 的依賴套件
（.venv、node_modules）各自適用其上游授權，不在本聲明逐列範圍；
發佈時另以套件授權工具產生清單。

## 附錄 A：適用 PolyForm Noncommercial 1.2.0（Jimmy Yang）的路徑

整目錄適用（目錄內全部檔案）：

- `llm_ar/`（28 檔）
- `hermes_state_core/`（2 檔）
- `universe_bridge/`（14 檔）
- `release_evidence/`（18 檔）
- `plugins/context_engine/llm_ar/`（Jimmy 寫的 LLM-AR context engine 插件）

其餘新增檔案（109 檔，含 AR_*/LLM_AR_* 文件、tools/、hermes_cli/、agent/ 新增檔、universe_bridge 測試、本盤點與授權檔等）：

- `.env`
- `ARCHITECTURE.md`
- `AR_CHANGELOG.md`
- `AR_EVENT_CONTEXT_V026_zhTW.md`
- `AR_EVENT_CONTEXT_V028_zhTW.md`
- `AR_FRESH_MAC_INSTALL_zhTW.md`
- `AR_FUSION_zhTW.md`
- `AR_HIERARCHICAL_TOOL_CONTEXT_zhTW.md`
- `AR_PROTECTED_RUNTIME_zhTW.md`
- `AR_TOOL_CONTRACTS.json`
- `CLOC.txt`
- `EXTRAS_CONSOLIDATION_0.2.9.md`
- `HOTFIX_0.2.8_INSTALL_PACKAGE_IMPORT_zhTW.md`
- `HOTFIX_0.2.9_MACOS_SYSTEM_PYTHON_zhTW.md`
- `LLM_AR.command`
- `LLM_AR_CONFIG_EXAMPLE.yaml`
- `LLM_AR_MANIFEST.json`
- `LLM_AR_SERVER_PRESETS.json`
- `LLM_AR_V15_COMPLIANCE.md`
- `LLM_AR_VECTOR_RAG_0.2.8_zhTW.md`
- `LLM_AR_VERSION.txt`
- `MIT授權清單.md`
- `MODULE_SUMMARY.txt`
- `OFFLINE_REVIEW_INDEX.md`
- `PHASE1_CHANGED_FILES.json`
- `PHASE1_SOURCE_CHANGES.diff`
- `PHASE2_CHANGED_FILES.json`
- `PHASE2_RECOVERY_GUIDE_zhTW.md`
- `PHASE2_SOURCE_CHANGES.diff`
- `PHASE_ROADMAP_zhTW.md`
- `PROJECT_COMPARISON_PREVIOUS_0.2.5_vs_AR_0.2.9_zhTW.md`
- `README_AR_FIRST.txt`
- `RELEASE_NOTES_0.2.6_zhTW.txt`
- `RELEASE_NOTES_0.2.8_zhTW.txt`
- `RELEASE_NOTES_0.2.9_CLI_UNIFIED_zhTW.md`
- `RELEASE_NOTES_0.2.9_zhTW.txt`
- `RELEASE_NOTES_0.3.1_zhTW.md`
- `RELEASE_NOTES_0.3.2_zhTW.md`
- `RELEASE_NOTES_0.3.3_zhTW.md`
- `RELEASE_NOTES_0.3.4_zhTW.md`
- `RELEASE_NOTES_0.3_zhTW.txt`
- `TEST_RESULTS.txt`
- `TREE_L3.txt`
- `UPGRADE_0.2.6_zhTW.md`
- `UPGRADE_0.2.8_zhTW.md`
- `UPGRADE_0.2.9_zhTW.md`
- `UPGRADE_0.3.1_zhTW.md`
- `UPGRADE_0.3.2_zhTW.md`
- `UPGRADE_0.3.3_zhTW.md`
- `UPGRADE_0.3.4_zhTW.md`
- `UPGRADE_0.3_zhTW.md`
- `VISION_ROUTING_0.2.9_zhTW.md`
- `agent/ar_bridge.py`
- `agent/ar_validation.py`
- `bin/hermes-protected`
- `hermes_cli/ar_commands.py`
- `hermes_cli/bridge_commands.py`
- `hermes_cli/chat/__init__.py`
- `hermes_cli/chat/formatting.py`
- `hermes_cli/packaging_checks.py`
- `plugins/context_engine/llm_ar/__init__.py`
- `plugins/context_engine/llm_ar/controller.py`
- `plugins/context_engine/llm_ar/hierarchical.py`
- `plugins/context_engine/llm_ar/plugin.yaml`
- `plugins/context_engine/llm_ar/response_adapter.py`
- `test_durations.json`
- `tests/ar/fixtures/phase1_schema.sql`
- `tests/ar/test_ar_cli_unified_029.py`
- `tests/ar/test_ar_engine.py`
- `tests/ar/test_integration_contract.py`
- `tests/ar/test_model_identity_configurator.py`
- `tests/ar/test_protected_layout_v016.py`
- `tests/ar/test_v018_ab_telegram_contract.py`
- `tests/ar/test_v019_hierarchical_tool_context.py`
- `tests/ar/test_v020_background_event_controller.py`
- `tests/ar/test_v026_unified_menu.py`
- `tests/ar/test_v026_v15_contracts.py`
- `tests/ar/test_v028_repair_pressure.py`
- `tests/ar/test_v028_vector_rag_closure.py`
- `tests/ar/test_v029_macos_system_python_launcher_hotfix.py`
- `tests/ar/test_v029_vision_closure.py`
- `tests/ar/test_v030_custom_endpoint_compat.py`
- `tests/ar/test_v031_reliability.py`
- `tests/ar/test_v032_recovery.py`
- `tests/ar/test_v033_phase3.py`
- `tests/ar/test_v034_ops_hardening.py`
- `tests/bridge/test_w1.py`
- `tools/BGE-M3_Embedding_Server.command`
- `tools/admin_manage_llm_ar.sh`
- `tools/ar_reconciliation.py`
- `tools/check_architecture_boundaries.py`
- `tools/configure_embedding.py`
- `tools/configure_embedding.sh`
- `tools/configure_llm_ar.py`
- `tools/configure_llm_ar.sh`
- `tools/configure_path_policy_macos.sh`
- `tools/configure_vision.py`
- `tools/configure_vision.sh`
- `tools/doctor_llm_ar.sh`
- `tools/enable_llm_ar.py`
- `tools/generate_offline_review_artifacts.py`
- `tools/install_fresh_macos.sh`
- `tools/install_protected_macos.sh`
- `tools/protected_layout_lib.sh`
- `tools/uninstall_llm_ar.sh`
- `tools/verify_llm_ar.sh`
- `tools/verify_phase1_offline.py`
- `tools/verify_phase2_offline.py`
- `tools/verify_pyproject_lock.py`

> 新增類共 171 檔；机器可讀清單＝`provenance_files.csv` 的 `category=new_jimmy`。

## 附錄 B：上游經修改檔案（原文部分 MIT、Jimmy 修改部分 PolyForm，共 123 檔）

- `.gitignore`
- `LICENSE`
- `README.es.md`
- `README.md`
- `README.ur-pk.md`
- `README.zh-CN.md`
- `acp_registry/agent.json`
- `agent/agent_init.py`
- `agent/agent_runtime_helpers.py`
- `agent/chat_completion_helpers.py`
- `agent/conversation_compression.py`
- `agent/conversation_loop.py`
- `agent/error_classifier.py`
- `agent/image_routing.py`
- `agent/model_metadata.py`
- `agent/prompt_builder.py`
- `agent/tool_executor.py`
- `agent/transports/chat_completions.py`
- `agent/turn_finalizer.py`
- `agent/turn_retry_state.py`
- `cli.py`
- `constraints-termux.txt`
- `gateway/run.py`
- `hermes`
- `hermes_cli/__init__.py`
- `hermes_cli/_parser.py`
- `hermes_cli/banner.py`
- `hermes_cli/default_soul.py`
- `hermes_cli/doctor.py`
- `hermes_cli/gateway.py`
- `hermes_cli/main.py`
- `hermes_cli/pty_bridge.py`
- `hermes_cli/runtime_provider.py`
- `hermes_cli/status.py`
- `hermes_state.py`
- `model_tools.py`
- `package-lock.json`
- `plugins/model-providers/custom/__init__.py`
- `plugins/platforms/feishu/adapter.py`
- `plugins/platforms/slack/adapter.py`
- `plugins/platforms/wecom/adapter.py`
- `pyproject.toml`
- `run_agent.py`
- `scripts/install.ps1`
- `scripts/install.sh`
- `scripts/release.py`
- `setup-hermes.sh`
- `skills/productivity/google-workspace/scripts/setup.py`
- `tests/acp/test_registry_manifest.py`
- `tests/agent/test_bedrock_integration.py`
- `tests/agent/test_error_classifier.py`
- `tests/agent/test_turn_retry_state.py`
- `tests/hermes_cli/test_cmd_update.py`
- `tests/hermes_cli/test_doctor.py`
- `tests/hermes_cli/test_psutil_android_extract.py`
- `tests/hermes_cli/test_setup_hermes_script.py`
- `tests/hermes_cli/test_update_autostash.py`
- `tests/scripts/test_release_acp_registry.py`
- `tests/skills/test_fetch_transcript.py`
- `tests/test_install_ps1_native_stderr_eap.py`
- `tests/test_packaging_metadata.py`
- `tests/test_project_metadata.py`
- `tests/test_termux_all_extra_compat.py`
- `tools/checkpoint_manager.py`
- `tools/environments/base.py`
- `tools/mcp_tool.py`
- `tools/memory_tool.py`
- `tools/registry.py`
- `tools/session_search_tool.py`
- `tools/terminal_tool.py`
- `tools/tts_tool.py`
- `tools/voice_mode.py`
- `trajectory_compressor.py`
- `tui_gateway/server.py`
- `uv.lock`
- `website/docs/developer-guide/acp-internals.md`
- `website/docs/developer-guide/contributing.md`
- `website/docs/getting-started/quickstart.md`
- `website/docs/getting-started/termux.md`
- `website/docs/getting-started/updating.md`
- `website/docs/guides/aws-bedrock.md`
- `website/docs/guides/google-vertex.md`
- `website/docs/guides/use-mcp-with-hermes.md`
- `website/docs/guides/use-voice-mode-with-hermes.md`
- `website/docs/integrations/providers.md`
- `website/docs/reference/cli-commands.md`
- `website/docs/reference/faq.md`
- `website/docs/user-guide/configuration.md`
- `website/docs/user-guide/features/acp.md`
- `website/docs/user-guide/features/mcp.md`
- `website/docs/user-guide/features/tts.md`
- `website/docs/user-guide/features/voice-mode.md`
- `website/docs/user-guide/features/web-dashboard.md`
- `website/docs/user-guide/messaging/dingtalk.md`
- `website/docs/user-guide/messaging/matrix.md`
- `website/docs/user-guide/messaging/sms.md`
- `website/docs/user-guide/messaging/teams.md`
- `website/docs/user-guide/messaging/weixin.md`
- `website/docs/user-guide/skills/bundled/media/media-heartmula.md`
- `website/i18n/zh-Hans/docusaurus-plugin-content-docs/current/developer-guide/acp-internals.md`
- `website/i18n/zh-Hans/docusaurus-plugin-content-docs/current/developer-guide/contributing.md`
- `website/i18n/zh-Hans/docusaurus-plugin-content-docs/current/getting-started/installation.md`
- `website/i18n/zh-Hans/docusaurus-plugin-content-docs/current/getting-started/quickstart.md`
- `website/i18n/zh-Hans/docusaurus-plugin-content-docs/current/getting-started/termux.md`
- `website/i18n/zh-Hans/docusaurus-plugin-content-docs/current/getting-started/updating.md`
- `website/i18n/zh-Hans/docusaurus-plugin-content-docs/current/guides/aws-bedrock.md`
- `website/i18n/zh-Hans/docusaurus-plugin-content-docs/current/guides/use-mcp-with-hermes.md`
- `website/i18n/zh-Hans/docusaurus-plugin-content-docs/current/guides/use-voice-mode-with-hermes.md`
- `website/i18n/zh-Hans/docusaurus-plugin-content-docs/current/reference/cli-commands.md`
- `website/i18n/zh-Hans/docusaurus-plugin-content-docs/current/reference/faq.md`
- `website/i18n/zh-Hans/docusaurus-plugin-content-docs/current/user-guide/configuration.md`
- `website/i18n/zh-Hans/docusaurus-plugin-content-docs/current/user-guide/docker.md`
- `website/i18n/zh-Hans/docusaurus-plugin-content-docs/current/user-guide/features/acp.md`
- `website/i18n/zh-Hans/docusaurus-plugin-content-docs/current/user-guide/features/mcp.md`
- `website/i18n/zh-Hans/docusaurus-plugin-content-docs/current/user-guide/features/tts.md`
- `website/i18n/zh-Hans/docusaurus-plugin-content-docs/current/user-guide/features/voice-mode.md`
- `website/i18n/zh-Hans/docusaurus-plugin-content-docs/current/user-guide/features/web-dashboard.md`
- `website/i18n/zh-Hans/docusaurus-plugin-content-docs/current/user-guide/messaging/dingtalk.md`
- `website/i18n/zh-Hans/docusaurus-plugin-content-docs/current/user-guide/messaging/matrix.md`
- `website/i18n/zh-Hans/docusaurus-plugin-content-docs/current/user-guide/messaging/sms.md`
- `website/i18n/zh-Hans/docusaurus-plugin-content-docs/current/user-guide/messaging/weixin.md`
- `website/i18n/zh-Hans/docusaurus-plugin-content-docs/current/user-guide/skills/bundled/media/media-heartmula.md`
- `website/package-lock.json`
