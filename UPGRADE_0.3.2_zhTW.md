# 0.3.2 檢查、升級與回復

本包是完整原始碼，解壓縮後的資料夾名稱為
`hermes-agent-2026.7.7.2-LLM-AR-0.3.2`。不要把它覆蓋解壓到原 0.3.1 資料夾。

## 先檢查，不變動現有安裝

1. 開啟 `README_AR_FIRST.txt`、版本說明與五階段計畫。
2. macOS Terminal 切換到解壓縮的資料夾後，驗證檔案：

   ```bash
   shasum -a 256 -c SHA256SUMS.txt
   ```

3. 若電腦上已有 Hermes 完整開發依賴，在本專案使用其 venv 執行：

   ```bash
   bash scripts/run_tests.sh tests/ar/test_v031_reliability.py tests/ar/test_v032_recovery.py -q
   ```

4. 本包另附不需模型或 pytest 的本機驗收入口：

   ```bash
   python3 tools/verify_phase2_offline.py
   ```

   它需要 Python 3.11+、本專案原有 PyYAML；所有資料測試使用暫存 HERMES_HOME，
   不啟動模型、不呼叫外部 API、不修改正式資料。缺依賴會回 BLOCKED，不自動安裝。
   執行完成會直接在 Terminal 顯示每項測試與總結。

## 在 Mac 試用時

本次沒有執行真實 Mac 安裝／更新；這一步請以你的檢查結果為準。
若僅要審閱，停在上節即可。

1. 停止舊 Agent、Gateway 和會寫入同一 Runtime 的背景工作。
2. 保留原 0.3.1 ZIP 與原安裝位置。備份「實際 RuntimeRoot」的 state.db、memories、
   設定與引用的 raw artifacts，不能只備份新原始碼，也不能只複製 live state.db 而忽略 WAL。
   既有 `hermes backup -o <備份zip路徑>` 使用 SQLite backup API；執行前確認它顯示的來源
   就是實際 RuntimeRoot（自訂 Runtime/profile 不符時不要套用預設位置）。
3. 若需要單獨的 SQLite 一致性快照，可用標準 Python backup API。以下兩個路徑必須替換：

   ```python
   import sqlite3
   from pathlib import Path
   source = Path("/實際/RuntimeRoot/state.db")
   destination = Path("/你的/備份/state-before-0.3.2.db")
   if not source.is_file() or destination.exists():
       raise RuntimeError("來源不存在或備份已存在；停止")
   with sqlite3.connect(source.resolve().as_uri() + "?mode=ro", uri=True) as src:
       with sqlite3.connect(destination) as dst:
           src.backup(dst)
   ```

4. 開啟新資料夾的 `LLM_AR.command`，選「2. 修復／更新」。使用原有受保護安裝流程；
   請不要直接用 cp 覆蓋受保護安裝或用系統 root 身份執行 Agent。
5. 新 runtime 第一次開啟 DB 時，追加 6 張 Phase 2 表、終態 guard trigger 與 Phase 2 major=1 標記；保留既有資料。
   不要同時讓 0.3.1 與 0.3.2 寫同一份 DB。
6. 確認選單顯示 0.3.2。先在测试用 Runtime/profile 做少量模型 smoke：
   普通對話、讀檔、一次測試檔案寫入、兩筆測試記憶與定點替換／移除；
   若使用 Telegram／並行工具，分別確認回覆與工具結果正常。
7. 將成功訊息或錯誤摘要直接貼回即可。確認此版 OK 後再進 Phase 3。

## 回復條件

若出現不相容工具 schema、middleware 引數被擋、runtime 入口失敗，先停止新寫入。
保留錯誤與 operation 證據，恢復 0.3.1 程式及升級前「同一組」DB／記憶檔／設定／artifact snapshot，
再用原 0.3.1 啟動流程驗證。單換回舊程式不是資料庫降版；不要以刪表當作完整 rollback。
備份之後的新資料需先另外保存；外部已送出／已寫入的效果不會因還原而撤销，須確認後處理。

若顯示 `UNKNOWN_OUTCOME`、`CANCEL_UNCERTAIN` 或 `RECONCILING`，請先看
`PHASE2_RECOVERY_GUIDE_zhTW.md`。worker 只核對結果、不重送操作。
請在同 OS 使用者與同 Runtime/profile 下執行；沒有可信 adapter 時會保持未決並在 TTL 升級。
本包沒有自動安裝／啟用常駐 worker。測試 `reconcile run` 成功後，才考慮前景 `--watch`。

注意兩項 API 行為變更：park_job 不接受任意 checkpoint payload 或巢狀呼叫者交易；
沒有 release evidence 時會變 BLOCKED_USER，而非自動 PARKED。詳見操作指南。

Mac smoke 建議先做：離線 73 項驗收、一般對話、一次讀／寫測試檔案、取消或逾時後確認
completed=false 與 reconcile status 記錄，再核對現有記憶功能。請直接貼 Terminal 摘要即可。
