# 升級至 LLM A.R. 0.3.4（Ops Hardening／AA-6）

## 適用

從 0.3.3（Phase 3）升級到常駐 reconcile／外部 adapter 硬化。

## 步驟

1. 停止前景 `hermes ar reconcile run --watch`（若有）。
2. 備份 `state.db` 與設定。
3. 更新原始碼／受保護 Runtime 後重啟程序；開啟 DB 會套用 ops schema major=1。
4. （建議）安裝常駐 worker：

```bash
hermes ar reconcile service dry-run
hermes ar reconcile service install          # user LaunchAgent，免 sudo
hermes ar reconcile service status
```

5. 驗證：`bash scripts/run_tests.sh tests/ar -q`

## System LaunchDaemon（可選，需一次 sudo）

```bash
hermes ar reconcile service install --scope system --write-only
# 依輸出執行 sudo cp … 與 sudo launchctl bootstrap system …
```

本工具不會互動輸入密碼。

## 回復

還原升級前 DB＋同版程式；必要時 `hermes ar reconcile service uninstall`。
