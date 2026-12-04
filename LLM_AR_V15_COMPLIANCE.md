# LLM A.R. 0.3.4 — v1.5 架構落地對照

本檔是程式碼層的可查核索引。它不以文件宣稱代替測試；每一列均指向實作與驗收。

| v1.5 核心契約 | 0.2.8 實作位置 | 驗收重點 |
|---|---|---|
| 單一權威寫入、Persist-before-process、Transactional Outbox | `hermes_state.py`, `llm_ar/control_plane.py`, `llm_ar/state_schema.py` | User message、request、outbox 同交易；Inbox 去重 |
| 六類副作用保證、禁止盲目重放 | `AR_TOOL_CONTRACTS.json`, `tools/registry.py`, `llm_ar/tool_gateway.py` | Timeout 依契約進 RECONCILING/DELAYED/UNKNOWN；NON_FENCED 不自動重送 |
| 梯度唯讀對帳與被動回調 | `llm_ar/reconciliation.py`, `reconciliations` table | 30s/5m/15m 探針、TTL 升級、callback key 去重 |
| 七大終態與已知殘留不可被一般失敗掩蓋 | `llm_ar/contracts.py`, `llm_ar/control_plane.py`, `residual_effects` table/triggers | `FAILED_WITH_RESIDUAL_EFFECTS` 必須有殘留帳本；未清理前不可隱藏 |
| Minimal Bitemporal、Current Projection、Hard Scope Gate | `llm_ar/memory.py`, `tools/memory_tool.py`, `memory_claims`, `memory_current` | valid/system time、supersession、ACTIVE/current 前置過濾 |
| Trust inheritance 與 provenance 不洗白 | `trajectory_compressor.py`, `llm_ar/memory.py` | UNTRUSTED 衍生物保留 lineage，轉換不得提升信任 |
| Logical/Physical 雙層准入與 Attempt Commit Barrier | `llm_ar/physical_capacity.py`, `llm_ar/runtime_guard.py`, `run_agent.py`, `agent/conversation_loop.py` | ADMISSION→PREFILL→DECODE→COMMIT；未 COMMIT 不可建 Tool Operation |
| UNKNOWN 子圖停泊與資源釋放 | `llm_ar/control_plane.py`, `llm_ar/resource_ledger.py`, `tools/checkpoint_manager.py` | PARKING/PARKED checkpoint；Resource Ledger 枚舉與釋放 |
| 選用式 Vector RAG、Shadow Generation、Watermark、Hard Scope Revalidation | `llm_ar/embedding.py`, `llm_ar/vector_schema.py`, `llm_ar/vector_index.py`, `tools/configure_embedding.py` | 未設定 embedding 不建庫；設定後初建、原子切換、Outbox 增量同步、SQL+FTS 降級 |
| Volume 高低水位與十級資源仲裁 | `llm_ar/storage_pressure.py`, `hermes_state.py`, `llm_ar/memory.py`, `gateway/run.py` | SOFT 70%、HARD 85%；實際 Volume byte limit；HARD 阻斷背景 Promotion/Index，保護 User Message + Request + Outbox |
| 升級既有安裝與拓撲復原 | `LLM_AR.command`, `tools/install_protected_macos.sh`, `tools/protected_layout_lib.sh` | 第 2 項「修復／更新」；目前／前版／隔離 manifest 或 Gateway 拓撲復原；保留 Runtime/Workspace |

## 驗收命令

```bash
./tools/verify_llm_ar.sh
pytest -q tests/ar
```

## 不可破壞原則

1. 未提交的模型串流、OOM 片段或 Schema 失敗輸出不能驅動工具。
2. 不能證明外部副作用未執行，就不能以新 operation 盲目重發。
3. 被取代、失效、衝突或低信任記憶不能在排序前通過 Current Hard Scope Gate。
4. PARKED Job 不持有 Worker/GPU slot、短效憑證或無期限程序鎖。
5. 修復／更新失敗時，既有 Runtime/Workspace 不被刪除。
6. HARD 磁碟壓力時，背景 Memory Promotion、Vector Rebuild 與 Vector Sync 不得與 AUTHORITATIVE Lane 競爭；User Message、Request、Outbox 必須保持同交易。
7. 完全滿碟、唯讀 Volume 或硬體故障不得被宣稱為可 100% 寫入；必須清楚回報有限 reserve 與失敗邊界。

## 0.2.8 Vector RAG 驗收重點

1. 未設定 embedding 時，`configure_embedding.py --status` 回報 DISABLED 且不建立向量 sidecar。
2. 設定 embedding 時，endpoint probe、初始 generation、來源驗證與原子切換必須全部成功；任何失敗都還原舊 config。
3. `memory.claim.promoted/superseded/retracted/expired` 與 `message.index.upsert/delete` 透過 Outbox 收斂。
4. 向量候選在注入前必須回 Primary SQL 驗證 Current、Scope、Trust、有效期及 supersession。
5. Active generation 保存 profile hash、source watermark 與 lag；profile 變更只能以新影子 generation 切換。
6. Vector DB 或 embedding endpoint 故障時，查詢降級為 SQL + FTS，不能影響 Primary SQL 真值。
