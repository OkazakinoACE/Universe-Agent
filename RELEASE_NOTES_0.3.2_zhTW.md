# LLM A.R. 0.3.2 — Phase 2

基於已確認的 0.3.1，完成五階段計畫中的 Phase 2（PDF p.4、9、15–16／AR-004）。
這是可檢查的第二階段交付；不代表全部 M1/P0、1.0 或目標 Mac 的正式驗收完成。

## 本版修改

- **結果核對 worker**：消費 due record 前取得 lease/epoch；查回 I/O 在交易外。
  過期 lease、被新 worker 接替、operation epoch 已變的結果不可覆寫新狀態。
  可恢復外部執行後、DB 回寫前的崩潰，以及尚未建立核對排程的未知結果。
- **證據與 TTL**：保存每次 probe、下一次時間、核對結果；耗盡探測次數仍會在 TTL 到期升級。
  沒有 adapter、查回失敗、只有 404、未見 receipt 都不等於「未執行」。
- **Readback/callback**：提供有界 signed-receipt 檔案 adapter 與可信 Python adapter 介面。
  HMAC callback 綁定來源、operation、input hash、時間窗；event ID 去重，重複 ID 不同內容拒收。
  確認 APPLIED 才更新重放結果；確定 NOT_APPLIED 也不自動重送，需重新審查授權。
- **資源釋放**：先提交 checkpoint 與釋放意圖，再執行 release callback。
  不再以 RELEASE_ON_PARK／TTL_ONLY／DROP_HANDLE 字串推定已釋放。
  缺 adapter、釋放失敗、逾 lease 或程序崩潰會留下 residual 與負責人，job 進 BLOCKED_USER。
  重複 park 不再重做外部釋放；worker 會回收過期的 RELEASING 紀錄。
- **Checkpoint**：驗證允許的欄位與 reference 格式後才寫入；拒絕任意 payload、巢狀 credential、
  URL 憑證及常见明文 key 模式。只保存 credential reference；不再無條件寫 credential_free=1。
- **容量證據**：模型 admission 保存本機 RAM 快照、模型位置、估算需求與 TTL。
  遠端呼叫只估計本機請求緩衝區；明示遠端容量 NOT_MEASURED、hard_reservation=false。
- **正式路徑補強**：terminal 的受追蹤執行遇到傳輸例外時停止內部盲重試；原生逾時／取消結果
  會進入核對，而不是 EXECUTED。回合 finalizer 查詢當回合未決操作，阻止 completed=true，
  並附上未確認狀態提示。cleanup_errors 也會讓最終 result.completed=false。
- 新增 `hermes ar reconcile` CLI；版本、選單與安裝文字更新為 0.3.2。沿用依賴與上游授權。

## 驗證

| 驗證 | 結果 | 範圍 |
|---|---|---|
| 離線驗收與回歸 | PASS，73 項 | Phase 1 的 35 項＋Phase 2 的 38 項 |
| 雙 worker 與實際 SQLite 寫入 | PASS | 同一 lease 不重複 probe；adapter I/O 不持有 DB 交易 |
| 子程序在外部寫入後崩潰 | PASS | CLI worker 讀 signed receipt，重放不再寫入 |
| 子程序在釋放後崩潰 | PASS | 過期後保留 residual，不自動重做釋放 |
| 延遲／passive callback／TTL／過期結果 | PASS | 受控本機服務、檔案與 HMAC；不是商用外部服務驗收 |
| 0.3.1 schema 升級 | PASS | 舊 job/operation/reconciliation 保留，新增 lease metadata |
| 核心 import 邊界、lock metadata、語法 | PASS | 核心跨 UI import=0；既有 legacy backlog 184 不變 |
| 官方 pytest runner | BLOCKED | 缺 pytest，兩個測試檔均未開始收集；未假稱全套通過 |
| 完整 Agent/Gateway/Telegram/真實模型 | NOT_RUN | 未連接目標服務 |
| Mac 安裝／常駐 worker 部署／還原演練 | NOT_RUN | 需在你的測試 Runtime 驗證 |

可重現入口：`python3 tools/verify_phase2_offline.py`。
原始輸出位於 `release_evidence/phase2/`；檔案差異見 `PHASE2_CHANGED_FILES.json` 與 `PHASE2_SOURCE_CHANGES.diff`。
terminal 重試與 finalizer 的測試執行從正式檔案抽取的 AST 片段；完整 runtime imports 尚受依賴限制。

## 相容性與界線

新增 6 張輔助表、1 個 job terminal trigger 與 Phase 2 major=1 標記，舊資料不刪除。
保留 reliability major=1 與既有 base schema 0.2.8；未知 Phase 2 major 拒絕開啟。
舊程式不可與新程式共寫 DB；回復要使用升級前的一致性備份，不能只換 Python 檔。

`park_job` 的 checkpoint 改為明確的 reference-only 欄位契約，舊任意字典可能被拒絕；
呼叫者須依操作指南調整。任意文字／秘密放進 artifact 的內容，不在此 checkpoint 格式檢查的範圍；
可信呼叫者仍須確保 reference 指向正確的 secret store 或受控 artifact。

內附 adapter 能讀取由受信服務簽署的 receipt，**不會自動替所有 Hermes 工具產生 receipt**。
原 AR_TOOL_CONTRACTS.json 中 verify_terminal、verify_memory 等名稱不會被當成已存在的實作。
沒有已驗證讀回來源時，本版會顯示未決並到期升級；不能靠 LLM 自己寫「成功」當證據。
不新增任意網路 callback server、不自動安裝 LaunchDaemon、不改模型啟停設定。

外部 idempotency key adapters、通用遠端 GPU 預留、release residual 的供應商專屬清理，
以及對各種第三方 terminal backend 的完整端到端驗證，仍須配合實際服務實作。
本版提供單次與前景 watch worker；第三方 Python adapter 必須自行限制 I/O 時間。
內建 receipt reader 限大小、拒絕 FIFO/symlink，適用受控本機一般檔案。

Phase 3 才處理 Task/Step 穩定身份、完整 PolicyGrant、統一 writer 與 SQL 記憶權威遷移。
若模型重新產生新 tool_call_id，仍不保證語意層去重；內層子工具仍屬父 operation。
completed=false 能約束 controller 結果，不能撤回先前已串流給使用者的模型文字。
Phase 2 完成交付後等待使用者確認，不繼續 Phase 3。
