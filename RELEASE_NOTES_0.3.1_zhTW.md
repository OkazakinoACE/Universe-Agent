# LLM A.R. 0.3.1 — Phase 1

基底：hermes-agent-2026.7.7.2 / Hermes package 0.18.2 / LLM A.R. 0.3。
交付：2026-09-11。原 ZIP SHA-256 與 PDF p.2 一致：
`5d837afef95145c5e3b925255be767809054eee5d41626d2608d3e77dfab8524`。
完整五階段計畫見 `PHASE_ROADMAP_zhTW.md`。

## 已修改

1. **工具執行去重**：同一 scope＋tool_call_id 以短 SQLite 交易取得 lease，先寫 dispatch 證據再呼叫工具。
   保存實際結果，同 key 同參數直接重放；改參數回 `IDEMPOTENCY_CONFLICT`。
   lease／epoch 不符不能覆寫結果。工具執行不佔 SQLite 寫交易。
2. **逾時與崩潰**：不把「SQL 沒有結果」當作「外部沒有執行」。同 key 重送不再次呼叫工具。
   非確定結果保留 `UNKNOWN_OUTCOME`，取消保留 `CANCEL_UNCERTAIN`。
   六類 guarantee 仍保留，但本版一律不自動重試外部寫入；readback worker 在 Phase 2。
   lease 預設一小時；過期以相同 operation 重送時轉為未知，不搶回重寫。
3. **提交驗證**：移除 conversation_loop 兩處固定 True；驗證完整 JSON object、重複鍵、工具 ID、
   session 工具範圍、必填欄位、型別／enum／常用局部 schema、finish reason、既有 repeat guard。
   SQL 保存有版本、schema/input hash 與拒絕原因的 report；拒絕時清除舊 committed 指標。
   attempt 一旦終止不可覆寫。純文字輸出被截斷時保留 `partial=true`、`completed=false`。
4. **完整入口接線**：循序的普通／quiet 工具、內建工具 middleware 及並行 invoke_tool 均傳入實際參數。
   deferred Tool Search 由 Hermes adapter 驗證 underlying tool 與 scope。
   execution middleware 在 claim 後改參數會拒絕，不能悄悄改寫已綁定輸入。
5. **記憶來源與身份**：每個獨立 entry 有自己的 subject/entry ID；replace 沿用該身份、remove 定點撤回。
   單筆、batch、核准後操作共用鏡像路徑；同 target 批次 SQL 與 outbox 同交易。
   模型工具來源保存 operation/attempt/tool_call 引用，信任為 LOW；無可驗證來源為 UNTRUSTED。
   不再因寫入 target=user 或通過核准就自動授予 USER_ASSERTED。
   中途写入仍不變動 frozen system prompt。
6. **版本與相容檢查**：manifest、CLI 選單、安裝器 manifest version 及顯示改為 0.3.1。
   修正安裝復原只接受 0.2.x、驗證器寫死 0.2.9 的既有錯誤。
   llm_ar DB 路徑改用既有 `get_hermes_home()`，支援 context-local profile。

## 資料與 API

- 保留原 `state.db`、原資料表與舊 base schema version `0.2.8`。
- 增加 `attempt_validations`、`operation_dispatch` 兩張表；
  `state_meta.llm_ar_reliability_schema_version=1`。未知新 major 明確拒收。
- 新欄位不會刪除或回填使用者舊記憶、歷史對話；不自动重播旧操作。
- `execute_tool_with_contract` 的正式 runtime 呼叫必須有已提交驗證與 tool_call_id。
  可信 library/test 的直接调用需明確 `allow_untracked=True`；正式 runtime 沒有設定它。
- `schema_valid=True/policy_valid=True` 舊參數仍可傳入，但不能跳過真實驗證；False 可否決。
- `function_args` 與提交時的 input hash 必須一致。
  修改引數的 middleware 需要移到明確驗證之前，或在後續版本建立重新授權的 adapter。
- 既有 contract 宣稱 `IDEMPOTENCY_KEY` 並不代表外部 API 已支援或真的收到 key。
  本版提供 `current_dispatch()` 給可信 adapter 取 key，但未宣稱已替任意外部 API 接入 idempotency。
- `EXECUTED` 表示一次呼叫已有返回值，不代表外部 side effect 已驗證，更不代表整體任務完成。

## 驗證結果

| 項目 | 狀態 | 證據 |
|---|---|---|
| 原版最小重現 | PASS | `release_evidence/baseline_reproduction.txt`；原版三個驗收斷言都失敗，確認問題 |
| Phase 1 本機驗收 | PASS | `release_evidence/phase1_acceptance.txt`；35 項測試，包括臨時 SQLite、真實記憶檔、worker 競爭、子程序崩潰 |
| CLI bootstrap help／選單版號 | PASS | `release_evidence/cli_bootstrap_help.txt`、`cli_menu.txt`；沒有啟動模型 |
| 原 0.3 schema 增量遷移 | PASS | `release_evidence/build_checks.json`；使用原版 schema 建庫，舊資料保持一致 |
| 核心邊界 | PASS | `release_evidence/architecture_boundary.txt`；嚴格核心 0 新 UI import，舊 agent backlog 184 |
| lock/package metadata | PASS | `release_evidence/lock_metadata.txt`；pyproject.toml、uv.lock 都維持原位元內容 |
| 修改檔案語法與 ZIP integrity | PASS | `release_evidence/build_checks.json` 與 `SHA256SUMS.txt` |
| 專案標準 pytest runner | BLOCKED | `release_evidence/canonical_pytest.txt`；環境沒有 pytest，下載連線失敗，沒有 pytest 測試被執行 |
| 完整 CLI／並行／訊息端模型 E2E、原有全量回歸 | NOT_RUN | 所需完整 runtime dependencies／模型服務未提供；入口接線目前有 AST 檢查，不能替代 E2E |
| 目標 Mac 真實模型、安裝／升級／還原 | NOT_RUN | 需要目標 Mac 檢查 |

35 項驗收中，入口接線、finalizer flag 與安裝器 heredoc 是原碼片段／靜態驗證；
操作與記憶案例走真實模組、檔案與 SQLite。沒有以 mock 模型測試冒充真實模型。
這是待使用者檢查的階段包，不標示 Stable、商用就緒、所有 P0/P1 已結案。

## 下一步

先按 `UPGRADE_0.3.1_zhTW.md` 檢查此包。使用者確認 OK 後才開始 Phase 2。
Phase 2 會使已記錄的 reconciliation 成為可執行的結果確認流程；
Phase 3 才完成 Task/Step 身份、完整 PolicyGrant 與 SQL memory 單一 writer。
