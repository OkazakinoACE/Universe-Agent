# 升級至 LLM A.R. 0.2.6

1. 解壓本 ZIP。
2. 雙擊 `LLM_AR.command`。
3. 曾安裝 0.2.5 或更早版本者，選擇 **2. 修復／更新**。
4. 安裝器讀取既有 Runtime 使用者、Runtime 資料根與 Workspace，將新程式安裝到 LLM A.R. 目錄。
5. 新版本完成安裝、Schema 初始化與驗證後，舊程式與舊安裝紀錄才會移到中性回復點；更新中途失敗不會先破壞舊安裝。
6. 返回選單執行 **5. 驗證框架**。

## 保留內容

- Runtime 設定、記憶資料庫、工作階段與日誌
- Workspace 使用者檔案
- 已選定的 Runtime 標準帳號

## 更新內容

- 受保護程式碼與 Python 環境
- LLM A.R. 0.2.6 狀態 Schema
- 六類工具副作用契約
- Bitemporal Memory / Current Projection
- Attempt Commit Barrier、DAG Park 與 Resource Ledger
