# LLM A.R. 0.3.4 — Ops Hardening（AA-6）

基於已確認的 0.3.3／Phase 3，完成本機可營運的 reconcile／adapter 硬化。
**這不是**原路線圖 Phase 4（ContextManifest／A/R 預算／AR-006）；該產品階段仍待後續。

## 本版修改

- **常駐 reconcile worker**：`hermes ar reconcile service …`
  - 預設 **user LaunchAgent**（免 sudo），適合本機快速 Runtime／首跑路徑
  - `dry-run`／`status`／`install`／`uninstall`
  - system LaunchDaemon：只 **stage + 印出 sudo 指令**，不互動輸入密碼
  - 選單第 9 項可操作；見 `README_AR_FIRST.txt`
- **外部 idempotency**：`llm_ar/external_idempotency.py` SQL ledger +
  `Idempotency-Key` header 助手；不發明第三方 API
- **Readback／release adapters**：內建 `status_file_v1`；
  `file_handle_v1`／`marker_file_v1` 釋放；缺 adapter 仍留 residual（不假成功）
- **遠端容量**：`remote_capacity` 預設 **NOT_MEASURED**、`hard_reservation=false`；
  無配置 adapter 時不宣稱 GPU 預留 PASS
- Schema：`external_idempotency_keys` + `llm_ar_ops_schema_version=1`

## 驗證

| 驗證 | 結果 | 範圍 |
|---|---|---|
| 官方 pytest `tests/ar` | PASS，218 項／19 檔 | `bash scripts/run_tests.sh tests/ar -q` |
| Ops 契約單元 | PASS，6 項 | `tests/ar/test_v034_ops_hardening.py`；service dry-run ok=true |
| 真實模型／受保護安裝 E2E | NOT_RUN／BLOCKED | 需金鑰與（受保護路徑）sudo |
| ContextManifest／AR-006 | 未開始 | 非本 slice |

## 相容性與界線

加法 schema；舊列保留。未知 ops major 拒開。
LaunchDaemon 需使用者自行執行一次 sudo；本程序不會互動提權。
完整 JSON Schema dialect、目標 Mac 全量 e2e、ContextManifest 仍未完成。
