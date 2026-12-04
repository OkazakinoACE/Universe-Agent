# LLM A.R. 0.3.3 — Phase 3

基於已確認的 0.3.2，完成五階段計畫中的 Phase 3（PDF p.6–8、12、14、16／AR-005）。
這是可檢查的第三階段交付；不代表 Phase 4+、1.0 或目標 Mac 的正式驗收完成。

## 本版修改

- **Task/Step 穩定身份**：同 session／scope／tool／input hash 形成 semantic key；
  新 `tool_call_id` 對同一邏輯動作重放既有 operation，不再另建副作用。
  同一 call-id 改 payload 仍回 `IDEMPOTENCY_CONFLICT`（雙索引：call-id alias + semantic step）。
- **完整 PolicyGrant**：`stage_and_commit` 對通過驗證的每次呼叫發放
  principal + approved input hash + scope 的 ACTIVE grant；dispatch 無匹配 grant 則拒收。
- **單一記憶寫入者**：`MemoryAuthority` 以 writer lease 串行化 entry 寫入；
  `memory_mirror` 改走此權威路徑，不再平行直寫。
- **舊記憶回填**：`backfill_legacy_memory` 先備份、比對既有投影再遷移；
  歷史 USER_ASSERTED／AUTHORITATIVE 旗標一律降為 LOW，不重新授信。
- **巢狀子操作**：`execute_child_tool_with_contract` 在父 dispatch 下建立 child operation
  與 `operation_children` 連結；只發放 child grant，**不改寫**已提交的 attempt_validations。
- Schema：新增 Phase 3 表（task_steps、operation_call_aliases、policy_grants、
  operation_children、memory_writer_leases、memory_backfill_runs）；major=`1`。
- 版本／選單／安裝文字更新為 0.3.3。沿用依賴與上游授權。

## 驗證

| 驗證 | 結果 | 範圍 |
|---|---|---|
| 官方 pytest `tests/ar` | PASS，212 項／18 檔 | `bash scripts/run_tests.sh tests/ar -q` |
| Phase 3 契約單元 | PASS，6 項 | `tests/ar/test_v033_phase3.py`：semantic replay、call-id 衝突、PolicyGrant、MemoryAuthority／backfill、child ops |
| 完整 Agent/Gateway/真實模型 | NOT_RUN | 未連接目標服務 |
| 外部 idempotency／常駐 reconcile daemon | 延後 Phase 4+／ops | 本 slice 刻意未做 |

## 相容性與界線

Phase 3 表為加法；舊 Phase 1/2 列保留。未知 Phase 3 major 拒絕開啟。
舊程式不可與新程式共寫 DB；回復須用升級前備份。

本版**不**包含：自動安裝常駐 reconcile daemon、外部 idempotency adapter、
完整 JSON Schema dialect、遠端 GPU 預留、目標 Mac 全量 e2e。
那些屬 Phase 4+／ops hardening（AA-6），需本 slice 穩固後再開始。

## 下一階段

等待使用者確認 0.3.3／AA-5 後，才開始 AA-6 ops hardening
（reconcile daemon／external idempotency）。
