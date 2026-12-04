# LLM A.R.：全新 Mac 安裝（受保護 Runtime）

> **先讀根目錄 `README_AR_FIRST.txt`。**  
> 若只想先跑通對話、暫時不要管理員密碼：用 `hermes ar local-setup`（本機 venv）。  
> 本文說明的是正式 **受保護 Runtime** 路徑。

這個 ZIP 與修復受污染 Mac 使用的是同一套安裝器。全新電腦沒有舊拓撲時，安裝器會自動走「全新安裝」模式，不需要另外下載不同版本。

## 最短流程

1. 使用管理員帳號登入 macOS。
2. 在「系統設定 → 使用者與群組」建立一個 **Standard User**，例如 `hermes_agent`，不要給它管理員權限。
3. 解壓縮 ZIP 到本機磁碟。
4. 雙擊 `LLM_AR.command`（或 `./hermes ar menu`），選「2. 受保護安裝」。
5. 選擇 Runtime 帳號、受保護程式位置、Runtime 資料位置與 Workspace。
6. 安裝完成後切換登入 Runtime 帳號。
7. 開啟 Terminal，執行 `hermes`。

`LLM_AR.command` 是相容入口，會執行相同的管理選單。

## 預設分離

```text
程式、Python 與 venv（root:wheel）：
/Library/Application Support/HermesAgent/LLM-AR

Runtime 設定、密鑰、記憶與 Logs（Standard User）：
/Users/<runtime_user>/.hermes

Workspace（Standard User）：
/Users/<runtime_user>/HermesWorkspace
```

Runtime 可以讀取與執行程式，但不能修改、替換或刪除受保護程式。安裝器不會用 `chmod 777` 或把程式改成 Runtime 所有，來換取暫時安裝成功。

若 Workspace 放在外接磁碟，請使用 APFS 或 Journaled HFS+，並確認 Finder「取得資訊」沒有勾選「忽略此卷宗的擁有權」。

完整安全、修復與中斷復原說明請閱讀 `LLM_AR_PROTECTED_RUNTIME_zhTW.md`。
