# 升級至 LLM A.R. 0.3.3（Phase 3）

## 適用

從 0.3.2（或已確認的 0.3.1／0.3.2 相容安裝）升級到 Phase 3 可靠度契約。

## 變更摘要

- 語意 exactly-once：同邏輯 tool＋input 跨新 `tool_call_id` 重放
- PolicyGrant：principal＋approved input hash
- MemoryAuthority 單一 writer＋legacy 回填（不升信）
- 巢狀 child operations（不改寫 committed attempt）

## 步驟

1. 停止進行中的 agent／gateway 工作。
2. 備份 `~/.hermes/state.db`（或 profile 對應路徑）與 `config.yaml`／`.env`。
3. 以既有保護安裝／`hermes ar` → 修復／更新，或本機 venv 更新原始碼後重啟。
4. 開啟 DB 時會自動套用 Phase 3 表（major=1）；未知 major 會拒開。
5. 驗證：`bash scripts/run_tests.sh tests/ar -q`（開發機）或 `hermes ar` → 驗證框架。

## 回填（可選）

若需把舊 Markdown／legacy entry 投影進 SQL：

```python
from llm_ar.memory_authority import backfill_legacy_memory
backfill_legacy_memory(entries=[{"text": "...", "legacy_trust": "USER_ASSERTED"}], backup_dir="/path/to/backup")
```

歷史高信任旗標會被強制為 LOW。

## 回復

還原升級前的一致性備份（DB＋同版程式），不可只換 Python 檔而留下新表／新 major。

## 刻意未含

常駐 reconcile daemon、外部 idempotency adapters → AA-6／Phase 4+。
