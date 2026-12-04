# 升級至 LLM A.R. 0.3.4

1. 解壓縮完整 ZIP。
2. 雙擊 `LLM_AR.command`。
3. 已安裝 0.2.7 或更早相容版本者，選擇 **2. 修復／更新**。
4. 0.2.8 會交叉驗證既有受保護程式、Runtime Gateway、Runtime config，以及目前／前版／隔離區 manifest；即使舊管理紀錄曾被隔離，也不應再要求改選全新安裝。
5. 安裝器保留 Runtime、Workspace、Telegram、Primary SQL 記憶、模型及 embedding 設定，只更新程式與必要 Schema。
6. 完成後執行 **6. 驗證框架**。

## 儲存壓力設定

0.2.8 會在 `config.yaml` 建立 `storage_pressure`：

- SOFT：70%
- HARD：85%
- EMERGENCY：95%
- byte limit 由 Runtime 所在實際 Volume 容量解析，不使用固定磁碟大小假設。
- SOFT 延後 Vector Rebuild 並縮小同步批次。
- HARD 阻斷背景 Memory Promotion、Vector Rebuild 與 Vector Sync，釋放 AUTHORITATIVE reserve，優先保護 User Message + Request + Outbox 的 Primary SQL 交易。
- 延後的 Memory Promotion 以 idempotency queue 保存，壓力回復後自動排空。

## Embedding 與 Vector RAG

- 未設定 embedding：不建立 Vector DB，SQL/FTS 路徑維持可用。
- 設定 embedding：選擇 **4. 設定 embedding 模型**；Endpoint 與維度驗證成功後才建立初始 shadow generation。
- SOFT／HARD 壓力不允許初始建立或重建；設定流程會還原舊 config，不留下半啟用狀態。
- Vector DB 是 Primary SQL 的衍生索引，可重建，不取代 `state.db`。

詳細說明：`LLM_AR_VECTOR_RAG_0.2.8_zhTW.md`、`RELEASE_NOTES_0.2.8_zhTW.txt`。
