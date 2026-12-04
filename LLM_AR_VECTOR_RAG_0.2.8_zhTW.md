# LLM A.R. 0.3.4：選用式 Vector RAG 完整閉環

## 核心原則

Embedding 與向量索引仍是**選用功能**。未設定 embedding 時，LLM A.R. 只使用 Primary SQL、`memory_current` 與既有 FTS，安裝、模型路由、Telegram 與記憶真值都可正常運作。

一旦使用者完成 embedding 設定，0.2.8 會在同一次受控操作中：

1. 實際呼叫 OpenAI-compatible `/v1/embeddings` 驗證模型、維度及回傳格式。
2. 將已驗證的 profile 寫入 `config.yaml`。
3. 從 Primary SQL 建立影子向量 generation。
4. 索引目前有效的 `memory_current` Claim 與可檢索訊息。
5. 驗證維度、向量 norm、來源存在性與 watermark。
6. 驗證成功後原子切換為 ACTIVE；失敗時還原舊設定並保留舊 generation。

向量資料庫是可刪除、可重建的衍生索引，不是記憶真值來源。

## 資料位置

預設位置：

```text
~/.hermes/vector/llm_ar_vector.db
```

Primary SQL 仍為：

```text
~/.hermes/state.db
```

向量資料庫不保存 API key、Telegram Token、可重用 Credential 或權威任務狀態。

## 建立與管理

從主選單執行：

```text
4. 設定 embedding 模型（自動建立初始向量資料庫）
5. 向量 RAG 狀態／同步／重建
```

也可使用：

```bash
python tools/configure_embedding.py --status
python tools/configure_embedding.py --sync
python tools/configure_embedding.py --rebuild
```

## 索引閉環

Primary SQL 的記憶與訊息變更會在同一交易中寫入 Outbox。背景 worker 週期性消費下列事件：

- `memory.claim.promoted`
- `memory.claim.superseded`
- `memory.claim.retracted`
- `memory.claim.expired`
- `message.index.upsert`
- `message.index.delete`

每個 generation 保存 `index_generation` 與 `source_watermark`。單筆來源重建時先完成 embedding，再在向量 sidecar 內以單一交易替換，避免先刪除後因 endpoint 失敗造成缺口。失敗事件進入 dead-letter，watermark 不會越過失敗事件，舊投影仍可使用。

## 查詢閉環

查詢不是單純 `Vector Top-K → 注入模型`，而是：

1. 建立 tenant、user、session 與信任邊界。
2. 對向量候選做 SQL Hard Scope Revalidation。
3. 只接受 `memory_current` 中 ACTIVE、未 supersede、未過期且符合 Trust/Scope 的 Claim。
4. 合併 SQL lexical overlay 與向量分數。
5. 訊息候選回到 SQL 驗證仍存在、未 compact、未停用，並排除目前 session 與隱藏來源。
6. 寫入不含原文與秘密的 retrieval trace。

索引延遲、損毀或 embedding endpoint 不可用時，自動降級為 SQL + FTS；Primary SQL 不受影響。

## Embedding 更換

模型、Endpoint、維度或 profile 變更會產生新的 profile hash。系統不在 ACTIVE generation 上就地改寫，而是建立新的影子 generation，驗證後原子切換，舊 generation 先標為 RETIRED 供回復與查核。

## 重建與恢復

Vector DB 可由 Primary SQL 全量重建。刪除向量 sidecar 不會刪除記憶真值；重新執行「設定 embedding」或「重建」即可恢復。重建期間既有 ACTIVE generation 繼續服務，直到新 generation 驗證通過。
