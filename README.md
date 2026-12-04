# Universe Agent ☤

> **Universe Agent（UA）** 是以 **LLM A.R.**（目前版本 0.3.4）為核心的 AI 助理框架。LLM A.R. 採 A/R 雙模型架構：**A** 是主要的 agent，負責對話與執行工具；**R** 在背景整理 A 的長上下文，減輕長時間工作的負擔。R 是可選的外接接口，只有 A 也能完整運作。UA 同時保留常用的聊天平台與桌面 app，指令為 `universe`。文件以繁體中文為主。

> **LLM A.R. 0.3.4（Ops Hardening）**：新增常駐 reconcile worker（預設 user LaunchAgent，免 sudo）、外部 idempotency ledger、readback／release adapter，以及「未量測就不宣稱通過」的遠端容量規則。逐項說明見 [RELEASE_NOTES_0.3.4_zhTW.md](RELEASE_NOTES_0.3.4_zhTW.md)，升級步驟見 [UPGRADE_0.3.4_zhTW.md](UPGRADE_0.3.4_zhTW.md)。

<p align="center">
  <a href="https://github.com/OkazakinoACE/Universe-Agent"><img src="https://img.shields.io/badge/Repo-Universe--Agent-2F6FED?style=for-the-badge" alt="Universe Agent 倉庫"></a>
  <a href="LICENSE"><img src="https://img.shields.io/badge/License-PolyForm%20Noncommercial%201.2.0-663399?style=for-the-badge" alt="License: PolyForm Noncommercial 1.2.0"></a>
  <a href="LICENSING_zh.md"><img src="https://img.shields.io/badge/%E6%8E%88%E6%AC%8A%E8%AA%AA%E6%98%8E-%E4%B8%AD%E6%96%87-888888?style=for-the-badge" alt="中文授權說明"></a>
</p>

**一個會自我改進的 AI agent。** 它會從經驗中建立技能、在使用中改進技能、主動提醒自己留下知識、搜尋自己的過往對話，並跨 session 建立對使用者的理解。可以在 $5 的 VPS、GPU 叢集，或閒時幾乎不花錢的 serverless 環境上跑；不綁死在你的筆電上——它在雲端 VM 工作時，你也能從 Telegram 跟它說話。

模型隨你選——OpenRouter、OpenAI、自架 endpoint 與多家 provider 都能接。用 `universe model` 切換，不用改程式，不會被鎖住。

<table>
<tr><td><b>真正的終端介面</b></td><td>完整 TUI：多行編輯、斜線指令自動補全、對話歷史、中斷並改向（interrupt-and-redirect）、串流工具輸出。</td></tr>
<tr><td><b>住在你所在的地方</b></td><td>Telegram、Discord、Slack、WhatsApp、Signal、Email 與 CLI——全部由同一個 gateway 程序提供。語音訊息轉錄、跨平台對話連續性。</td></tr>
<tr><td><b>封閉的學習迴路</b></td><td>由 agent 自主管理的記憶與定期提醒；複雜任務後自動建立技能；技能在使用中自我改進；FTS5 對話搜尋搭配 LLM 摘要做跨 session 回憶；相容於 agentskills.io 的開放標準。</td></tr>
<tr><td><b>排程自動化</b></td><td>內建 cron 排程，結果可投递到任何平台。每日報告、夜間備份、每週稽核——都用自然語言描述，無人值守執行。</td></tr>
<tr><td><b>委派與平行</b></td><td>派出彼此隔離的 subagent 平行工作；寫 Python 指令碼透過 RPC 呼叫工具，把多步驟流程收斂成單一步。</td></tr>
<tr><td><b>不只跑在你的筆電上</b></td><td>六種 terminal 後端——local、Docker、SSH、Singularity、Modal、Daytona。Modal 與 Daytona 提供 serverless 持久化：閒置時休眠、需要時喚醒，中間幾乎不花錢。</td></tr>
<tr><td><b>研究就緒</b></td><td>批次軌跡產生、軌跡壓縮，供下一世代 tool-calling 模型訓練使用。</td></tr>
</table>

---

## 快速安裝

### Linux、macOS、WSL2、Termux

```bash
curl -fsSL https://raw.githubusercontent.com/OkazakinoACE/Universe-Agent/main/scripts/install.sh | bash
```

### Windows（原生，PowerShell）

> 原生 Windows 不需要 WSL 就能跑：CLI、gateway、TUI 與工具都原生可用。想改用 WSL2 的話，上面那行 Linux 指令也適用。發現 bug 請開 [Issue](https://github.com/OkazakinoACE/Universe-Agent/issues)。

在 PowerShell 執行：

```powershell
iex (irm https://raw.githubusercontent.com/OkazakinoACE/Universe-Agent/main/scripts/install.ps1)
```

安裝程式會處理全部相依：uv、Python 3.11、Node.js、ripgrep、ffmpeg，以及**可攜版 Git Bash**（MinGit 解壓到 `%LOCALAPPDATA%\hermes\git`，不需管理員權限，也不與系統 Git 互相干擾）。若你已安裝 Git，安裝程式會偵測並沿用。

> **Android / Termux：** 手動安裝路徑的說明見 `AR_FRESH_MAC_INSTALL_zhTW.md` 與 `scripts/install.sh` 的用法說明；Termux 與其他平台使用同一份經審核的 `uv.lock` 與 `all` profile，相依不相容時會直接失敗，不會退回未驗證的 profile。
>
> **Windows：** 原生安裝放在 `%LOCALAPPDATA%\hermes`；WSL2 與 Linux 一樣裝在 `~/.hermes`。

安裝完成後：

```bash
source ~/.bashrc    # 重新載入 shell（或 source ~/.zshrc）
universe            # 開始對話
```

> 倉庫公開推送之前，上面兩個網址會回 404，這是預期狀態（倉庫網址見下方「作者與來源」）。

### 疑難排解：防毒軟體把 `uv.exe` 標成惡意程式

防毒軟體（Bitdefender、Windows Defender 等）隔離 `uv.exe` 時，這是**誤報**。該檔是 Astral 的 `uv`（Rust 寫的 Python 套件管理器），本專案用它管理 Python 環境；ML 引擎常把未簽章、會下載套件的 Rust 執行檔判為可疑。

- 在防毒軟體裡把**資料夾**加入白名單（例如 `%LOCALAPPDATA%\hermes\bin`），不要白名單單一檔案雜湊——`uv` 會隨版本更新，雜湊每個版本都變。
- 想自己驗證檔案來源，可比對 Astral 官方 release 的 attestation 與檔案雜湊（`gh attestation verify`）。

---

## 開始使用

```bash
universe              # 互動式 CLI——開始對話
universe model        # 選擇 LLM provider 與模型
universe tools        # 設定啟用哪些工具
universe config set   # 設定單一設定值
universe gateway      # 啟動訊息 gateway（Telegram、Discord 等）
universe setup        # 完整設定精靈（一次設定全部）
universe claw migrate # 從 OpenClaw 移轉（原本用 OpenClaw 的話）
universe update       # 更新到最新版
universe doctor       # 診斷問題
universe ar menu      # LLM A.R. 的安裝／設定／驗證選單
```

`hermes` 是指令別名，兩者指向同一支程式。

📖 文件見下方「文件」章節。

---

## LLM A.R. 0.3.4

A/R 分工（與 `AR_FUSION_zhTW.md` 一致）：

- **A 模型**：正常的主模型（`model:` 設定），負責回答使用者、使用工具、執行 agent 工作。
- **R 模型**：走 `auxiliary.compression` 設定。它只做兩件事——選出最早的一個已完成事件，並只讀控制器核准的原始事件範圍、產生 Event Capsule。R 不會收到後方未核准的對話，也不會用舊 Event Capsule 產生摘要的摘要。`auxiliary.compression` 的 provider／model 留空時沿用主模型，所以**只有 A 也能完整運作**。

0.3.4 新增（AA-6 ops 硬化）：

- **常駐 reconcile worker**：`universe ar reconcile service` 的 `dry-run`／`status`／`install`／`uninstall`。預設 **user LaunchAgent**（免 sudo）；system LaunchDaemon 只 stage 並印出 sudo 指令，程式本身不會互動要求密碼。選單第 9 項可直接操作。
- **外部 idempotency**：`llm_ar/external_idempotency.py` 的 SQL ledger 與 `Idempotency-Key` header 助手。
- **Readback／release adapters**：內建 `status_file_v1`，以及 `file_handle_v1`／`marker_file_v1` 釋放。缺少 adapter 時仍留 residual，不會假成功。
- **遠端容量**：`remote_capacity` 預設 `NOT_MEASURED`、`hard_reservation=false`；沒有配置 adapter 時不宣稱 GPU 預留通過。
- **Schema**：新增 `external_idempotency_keys`，`llm_ar_ops_schema_version=1`。屬加法 schema，舊列保留；未知 ops major 版本拒絕開啟。
- **視覺歸屬**：A 擁有即時影像理解；具備視覺能力的模型直接收到像素，R 絕不作為隱含的影像退回路徑；純文字 A 模型可選配獨立的 `auxiliary.vision` 後端（見 [VISION_ROUTING_0.2.9_zhTW.md](VISION_ROUTING_0.2.9_zhTW.md)）。

設定範例見 `LLM_AR_CONFIG_EXAMPLE.yaml`；受保護安裝模型見 [AR_PROTECTED_RUNTIME_zhTW.md](AR_PROTECTED_RUNTIME_zhTW.md)，全新 Mac 安裝見 [AR_FRESH_MAC_INSTALL_zhTW.md](AR_FRESH_MAC_INSTALL_zhTW.md)。

---

## 1.2.0 新增功能

- **ask_supervisor 外掛**：提供 `ask_supervisor` 與相容名稱 `ask_claude` 兩個工具，一律打向**使用者自己設定**的後端，不預設任何特定模型供應商。後端未設定時回「目前沒有督導」，零網路請求；log 只記 kind、時間、字數與後端名稱，不含金鑰。
- **自動督導 watchdog**（`hermes_cli/auto_supervisor.py`）：預設 **OFF**。`supervisor.model` 留空時完全不呼叫任何模型（零網路、零成本）；設定後 gateway 依 `supervisor` 區塊的頻率上限輪讀任務狀態檔（`STATE:` 第一行），只在 WAITING_REVIEW／blocked 狀態發出審查請求。
- **安全中止檢查點**（`gateway/interrupt.py`）：督導發起的 interrupt 在回合檢查點安全停止，不會在工具執行中途硬切。
- **local_r 轉接器**（`universe_bridge/adapters/local_r.py`）：連本地 OpenAI 相容 R 端點的介面已就緒，**預設關閉**（`enabled=False`）；停用時在任何網路 I/O 之前即丟出，行為等同不存在。本專案不會替你啟動模型伺服器。

---

## CLI 與訊息平台快速對照

UA 有兩個入口：執行 `universe` 開啟終端 UI，或執行 gateway 後從 Telegram、Discord、Slack、WhatsApp、Signal、Email 跟它說話。進入對話後，許多斜線指令在兩個介面通用。

| 動作 | CLI | 訊息平台 |
| --- | --- | --- |
| 開始對話 | `universe` | 執行 `universe gateway setup` + `universe gateway start`，然後傳訊息給 bot |
| 全新對話 | `/new` 或 `/reset` | `/new` 或 `/reset` |
| 換模型 | `/model [provider:model]` | `/model [provider:model]` |
| 設定人設 | `/personality [name]` | `/personality [name]` |
| 重試／復原上一輪 | `/retry`、`/undo` | `/retry`、`/undo` |
| 壓縮上下文／看用量 | `/compress`、`/usage`、`/insights [--days N]` | `/compress`、`/usage`、`/insights [days]` |
| 瀏覽技能 | `/skills` 或 `/<skill-name>` | `/<skill-name>` |
| 中斷目前工作 | `Ctrl+C` 或傳新訊息 | `/stop` 或傳新訊息 |
| 平台狀態 | `/platforms` | `/status`、`/sethome` |

---

## 文件

本專案以倉庫內的文件為準，沒有另設的網站文件區：

| 主題 | 位置 |
| --- | --- |
| 快速安裝與上手 | 本檔上方兩節 |
| LLM A.R. 架構邊界 | [ARCHITECTURE.md](ARCHITECTURE.md) |
| A/R 上下文融合設計 | [AR_FUSION_zhTW.md](AR_FUSION_zhTW.md) |
| 事件上下文（0.2.6／0.2.8） | [AR_EVENT_CONTEXT_V026_zhTW.md](AR_EVENT_CONTEXT_V026_zhTW.md)、[AR_EVENT_CONTEXT_V028_zhTW.md](AR_EVENT_CONTEXT_V028_zhTW.md) |
| 工具契約 | [AR_TOOL_CONTRACTS.json](AR_TOOL_CONTRACTS.json) |
| 視覺路由 | [VISION_ROUTING_0.2.9_zhTW.md](VISION_ROUTING_0.2.9_zhTW.md) |
| 受保護執行環境 | [AR_PROTECTED_RUNTIME_zhTW.md](AR_PROTECTED_RUNTIME_zhTW.md) |
| 全新 Mac 安裝 | [AR_FRESH_MAC_INSTALL_zhTW.md](AR_FRESH_MAC_INSTALL_zhTW.md) |
| LLM A.R. 設定範例 | [LLM_AR_CONFIG_EXAMPLE.yaml](LLM_AR_CONFIG_EXAMPLE.yaml) |
| 版本變更紀錄 | [AR_CHANGELOG.md](AR_CHANGELOG.md) |
| 安全性與回報流程 | [SECURITY.md](SECURITY.md) |
| 參與開發 | [CONTRIBUTING.md](CONTRIBUTING.md) |
| 桌面 app | [apps/desktop/README.md](apps/desktop/README.md) |
| 開發者指南（含貢獻準則） | [AGENTS.md](AGENTS.md) |

---

## 從 OpenClaw 移轉

原本使用 OpenClaw 的話，可以自動匯入設定、記憶、技能與 API 金鑰。

**首次安裝時：** 設定精靈（`universe setup`）會自動偵測 `~/.openclaw` 並詢問是否移轉。

**安裝後隨時：**

```bash
universe claw migrate              # 互動式移轉（完整 preset）
universe claw migrate --dry-run    # 預覽會移轉什麼
universe claw migrate --preset user-data   # 不含秘密的移轉
universe claw migrate --overwrite  # 覆寫衝突項目
```

會匯入的內容：SOUL.md 人設檔、MEMORY.md 與 USER.md 的記憶條目、使用者建立的技能（放到 `~/.hermes/skills/openclaw-imports/`）、指令白名單、訊息平台設定、白名單內的 API 金鑰、TTS 素材，以及工作區說明（AGENTS.md，搭配 `--workspace-target`）。

完整選項見 `universe claw migrate --help`，或用 `openclaw-migration` 技能執行有 agent 引導、含 dry-run 預覽的移轉。

---

## 作者與來源

UA 的原創部分（LLM A.R. 架構、universe_bridge、universe CLI、ua-slides 技能等）由 Jimmy Yang 設計與撰寫。UA 建立於 Hermes Agent（Nous Research，MIT）之上，上游程式碼的版權與授權保留原樣，詳見 [THIRD_PARTY_NOTICES.md](THIRD_PARTY_NOTICES.md)。

公開倉庫為 <https://github.com/OkazakinoACE/Universe-Agent>；安裝與更新來源都指向這個倉庫（見上方「快速安裝」）。倉庫公開推送前，這些連結是無效連結，屬預期狀態。

---

## 一起參與

歡迎貢獻！開發環境設定、程式碼風格與 PR 流程見 [CONTRIBUTING.md](CONTRIBUTING.md)。

---

## 社群

- 💬 [Discussions](https://github.com/OkazakinoACE/Universe-Agent/discussions) — 提問、展示專案、分享技能
- 🐛 [Issues](https://github.com/OkazakinoACE/Universe-Agent/issues)
- 📚 [Skills Hub](https://agentskills.io) — 技能共享標準

---

## 授權

Universe Agent 的原創部分採 **PolyForm Noncommercial 1.2.0**，屬 source-available，只允許非商用；商用需另行書面授權。源自 Hermes Agent 的部分保留 **MIT**（Copyright (c) 2025 Nous Research）。完整內容見 [LICENSE](LICENSE) 與 [THIRD_PARTY_NOTICES.md](THIRD_PARTY_NOTICES.md)。

中文摘要見 [LICENSING_zh.md](LICENSING_zh.md)（非正式法律意見，具效力的文字以 `LICENSE` 英文全文為準）；上游 MIT 原文見 [LICENSES/MIT-Nous-Research.txt](LICENSES/MIT-Nous-Research.txt)。
