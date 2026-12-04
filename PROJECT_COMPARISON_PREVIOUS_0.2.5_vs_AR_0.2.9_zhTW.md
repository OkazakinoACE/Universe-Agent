# 舊版 0.2.5 與 LLM A.R. 0.3.4 專案比較

比較基準為實際壓縮檔內容，忽略 cache、`.pyc`、`.DS_Store` 與校驗檔：舊版 0.2.5 有 6,225 個檔案，LLM A.R. 0.3.4 原始專案有 6,240 個；共同檔案中 6,155 個相同、23 個修改，另新增 62 個、移除 47 個。

## 舊版 0.2.5 優點

- 結構較小，主要聚焦雙模型事件式 Context 與 Protected Runtime，理解與維護成本較低。
- 已有統一管理選單、安裝／修復／模型設定／Embedding／驗證／完整解除安裝。
- A／B 模型分工與分層工具摘要已具雛形，部署路徑較直接。

## 舊版 0.2.5 缺點

- 名稱與角色語意較模糊，B／V 歷史相容字樣增加認知負擔。
- 與設計書 v1.5 的單一 Primary、Outbox、六類副作用、Bitemporal、DAG Park、Resource Ledger、Physical Dispatch、Storage Pressure 等契約尚未完整程式化。
- 記憶與向量索引的資格、watermark、read-your-writes 與降級路徑較薄。
- 視覺能力沒有獨立的「實測能力證明＋唯一 Owner＋Fail-closed」契約。

## LLM A.R. 0.3.4／0.2.9 優點

- 新增 `llm_ar/` 控制面、狀態 Schema、資料庫、記憶、資源帳本、工具契約、物理容量、對帳、Storage Pressure、Embedding 與 Vector RAG 模組。
- 更貼近設計書 v1.5：SQL／Outbox、Minimal Bitemporal、Trust inheritance、Attempt Commit、Residual Effects、DAG Park、Delayed／Passive reconciliation 都有明確實作位置。
- Vector RAG 支援 shadow generation、atomic cutover、source watermark、SQL hard-scope revalidation、read-your-writes overlay 與 lexical fallback。
- Repair／Update、Protected Runtime、Runtime Python 隔離與磁碟壓力保留區更完整。
- 0.2.9 新增視覺 Owner 契約、真正多模態探測、專用 fallback、R 隔離與防重複工具路由。

## LLM A.R. 缺點與代價

- 檔案與狀態機明顯增加，測試與營運成本高於 舊版雙模型架構。
- 0.2.8 同時保留上游 Hermes 的通用視覺工具與 A/R 路由，但沒有把角色權限收斂，導致 A、R、vision tool 三者都可能被視為可處理圖片。
- 0.2.8 對自訂模型只做文字探測，能力 metadata 不完整；未知能力走 text fallback，是本次迴圈的直接起點。
- 大量相容層仍保留內部 B 命名，雖然使用者介面已顯示 R；後續可逐步清理，但不宜在同一版破壞既有 Schema。

## 0.2.9 優化方向

本版選擇「保留 0.2.8 的工業級閉環功能，但收斂視覺控制面」：A 擁有即時圖片；R 只處理已完成的文字語意；專用視覺模型是明確、可驗證、可替換的 fallback；未知狀態直接 BLOCKED。這比讓多個模型競爭同一張圖片更符合單一 Controller、有限重試、客觀能力證據與明確終態的設計。
