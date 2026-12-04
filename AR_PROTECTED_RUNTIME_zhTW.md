# LLM A.R. 0.3.4：可修復 Protected Runtime

0.2.8 使用同一個 ZIP 同時處理兩種情況：

- **受污染／半安裝的 Mac**：修復舊安裝器留下的受管理權限與未完成交易，再重新部署。
- **全新 Mac**：建立乾淨的 root 保護程式區、Standard User Runtime 與 Workspace。

主要入口：

```text
LLM_AR.command
```

所有操作均由這個統一入口選單進行；舊啟動器只保留在 `tools/legacy_launchers` 作升級相容，不再放在套件根目錄。

## 0.2.8 延續修復的 Protected Runtime 問題

舊流程在切換成 Runtime 帳號時，可能仍繼承管理員位於 Downloads 解壓目錄的目前工作路徑。Runtime 帳號無法穿越該管理員目錄時，Shell 或 Python 會先出現：

```text
getcwd: cannot access parent directories: Permission denied
```

後續的套件匯入、Loader 或權限錯誤可能只是連鎖誤判。0.2.8 對所有 Runtime 身分的命令與路徑探測都採用以下流程：

1. 先在管理員程序中離開來源解壓目錄並切到 `/`。
2. 再切換成 Runtime Standard User。
3. 明確設定 `HOME`、`HERMES_HOME`、`HERMES_WORKSPACE`。
4. 進入受管理的 Workspace 後才啟動真正命令。

因此不需要、也不會為了解決這個問題而放寬受保護程式權限。

## Telegram Gateway 依賴修復

0.2.8 不再把 Telegram 套件留到 Runtime 啟動後才嘗試安裝。Protected Runtime 的 venv 由 root 保護，Runtime 本來就不應該寫入，因此舊版 lazy-install 在此拓撲下會天然失敗。

新的安裝／修復流程會：

- 在程式權限鎖定前，以管理員權限安裝鎖定的 `messaging` extra。
- 明確驗證 `python-telegram-bot[webhooks]` 版本為 22.6。
- 離線建立 `TelegramAdapter`，確認不是只有套件名稱存在。
- 在 root 鎖定後，再以 Runtime 身分重做同一組匯入與 Adapter 驗證。
- 將 Protected Runtime 與新產生的 launchd Gateway 設為禁止修改 venv 的模式。
- 若修復前已有 Hermes Gateway 正在 launchd 中執行，成功安裝後會自動 `kickstart -k`，避免舊 PID 持續使用殘缺環境。

因此不需要手動執行 `ensurepip`、`sudo pip install`，也不應把 venv 改成 Runtime 可寫。

## LLM A／LLM R 模型正式命名與獨立設定

第二個模型的產品名稱是 **LLM R**，對應設計書中的可延後語意工作器。為了相容 0.2.0 與更早版本，內部仍可讀取舊 B/V 參數與 `auxiliary.compression` 路徑；新選單、狀態與顯示只使用 LLM R。

LLM A 與 LLM R 現在會獨立：

- 探測、Chat API 驗證、儲存與待設定狀態分開處理。
- 可使用不同主機、不同 port 與不同 API key。
- `/v1/models` 為空時，仍會從 `/health` 取得候選 model ID；最後一定以 `/v1/chat/completions` 實測為準。
- A 成功而 B 離線時，A 會保留，不會被 B 的失敗拖累；反向亦同。
- ZIP 不再內建個人 LAN IP 或 `/Users/...` 模型路徑。
- 可使用 `LLM_AR.command` 的「設定模型」，再選擇 LLM A 或 LLM R 單獨設定其中一個角色。

待設定狀態會寫入 `~/.hermes/.ar_model_setup_status.json`，Doctor 會明確顯示 `PENDING`／`WARN`，不再把尚未設定偽裝成模型驗證通過。

## 安全拓撲

```text
管理員／root 擁有
└── /Library/Application Support/HermesAgent/LLM-AR   （預設，可自訂）
    ├── Hermes 原始碼
    ├── Python 3.11
    ├── venv
    └── bin/hermes-protected

Standard User：hermes_agent（名稱可自訂）
├── ~/.hermes                 設定、密鑰、記憶、Sessions、Logs
├── ~/HermesWorkspace         Agent 可自由讀寫的工作區
└── ~/.hermes/bin/hermes      啟動受保護程式的入口
```

受保護程式維持 `root:wheel`，Runtime 只有讀取與執行權，不能寫入程式目錄。Python 原始碼必須可讀才能直接執行，因此這是「唯讀執行隔離」，不是程式碼加密。

## 受污染 Mac 的修復行為

找到可信任、root 擁有且不可被一般使用者修改的既有 `install.plist` 時，安裝器會沿用原本 Runtime 帳號與路徑，進入修復／更新模式。

在明確選定的 Runtime root 與 Workspace 內，預設會：

- 修復所有 entry 的 Runtime owner/group。
- 將目錄正規化為 Runtime 私有可寫權限。
- 將一般檔案正規化為 Runtime 可讀寫、其他帳號不可存取，並保留原有可執行位元。
- 不追蹤樹內符號連結到外部目標。
- 清除舊錯誤程式可能留下的 deny ACL 或 user/system immutable flags。

此修復只作用於你選定的受管理 Runtime 與 Workspace，不會遞迴修改整個 `/Users`、整顆外接磁碟或其他私人資料夾。

若 Runtime root 或 Workspace 本身是符號連結，安裝器會拒絕自動修復，避免追蹤到未預期位置。請直接選擇實際目錄路徑。

## 不可信舊狀態的處理

以下狀態不會被拿來決定搬移或刪除路徑：

- 全域狀態目錄本身是符號連結。
- `install.plist` 是符號連結。
- `install.plist` 或其目錄不是 root 擁有，或可被 group/other 寫入。
- 中斷交易紀錄不是可信任的 root 唯讀檔案。

安裝器會封存可疑連結或紀錄，再以使用者本次選擇／安全預設值建立新的可信任狀態。它不會追蹤可疑連結去刪除目標。

## 可重跑交易與突然中止復原

0.2.8 不是直接覆寫現有程式，而是：

1. 取得原子安裝鎖，避免兩個安裝器同時執行。
2. 把新來源複製到獨立 staging 目錄。
3. 將既有程式原子搬到同層 backup。
4. 啟用新程式並建立 Python／venv／依賴。
5. 以 root-only 持久 rollback 區保存舊 manifest、Runtime launcher、`.zprofile`、桌面 launcher 與模型設定狀態。
6. 完成 Runtime 實測與 Doctor 後才提交交易。

若一般錯誤發生，當次程序會立刻還原。若斷電或被強制終止，下次重跑會同時檢查交易階段與實際 `install`／`backup`／`stage` 是否存在，優先恢復先前可用版本；不會只依靠可能尚未寫完的一行階段文字。

## 安裝前準備

1. 使用管理員帳號登入 macOS。
2. 建立一個 Standard User，例如 `hermes_agent`。
3. 不要勾選「允許此使用者管理這部電腦」。
4. 若 Workspace 位於外接磁碟，使用 APFS 或 Journaled HFS+，並啟用檔案擁有權。

## 安裝／修復

雙擊：

```text
LLM_AR.command
```

預設路徑：

```text
受保護程式：/Library/Application Support/HermesAgent/LLM-AR
Runtime：/Users/<runtime_user>/.hermes
Workspace：/Users/<runtime_user>/HermesWorkspace
```

安裝器會先核對 `SHA256SUMS.txt`，再要求管理員授權。它會拒絕過度寬廣或危險的破壞性路徑，也會拒絕把受保護程式放進 Runtime 家目錄。

若 LLM A／LLM R Server 暫時離線，模型設定可安全延後；這不應破壞程式安裝交易。

## 執行

GUI、瀏覽器自動化與 Terminal 工具應在 Runtime 使用者自己的登入工作階段中執行：

```bash
hermes
```

安裝器也會嘗試建立 Runtime 桌面入口：

```text
Start_Hermes_LLM_AR.command
```

## 管理

管理員可雙擊：

```text
LLM_AR.command
```

可查看拓撲、重新部署、修復權限／ACL／旗標、執行 Doctor 或移除。所有刪除操作會先驗證路徑不過度寬廣，並要求精確的大寫 `YES`。

全域紀錄位於：

```text
/Library/Application Support/HermesLLMAR/install.plist
```

## 敏感資料夾 ACL

`Configure_Hermes_Path_Policy.command` 只對你明確指定的敏感資料夾加入 Runtime named-user deny ACL，不會清除該敏感資料夾的其他既有 ACL。

注意：重新執行 0.2.8 安裝器時，受管理的 Runtime root 與 Workspace 會被正規化；敏感資料夾應放在這兩個受管理樹之外。

## 安全邊界

- Runtime 帳號必須維持 Standard User。
- 不把管理員密碼、sudo 權限或管理員 Session 交給 Agent。
- 管理員與 root 永遠能修改系統；本設計隔離的是未取得管理員權限的 Runtime。
- 此 ZIP 未經 Apple Developer ID 簽署或公證時，macOS 可能要求使用 Finder「右鍵 → 打開」確認本機腳本。
