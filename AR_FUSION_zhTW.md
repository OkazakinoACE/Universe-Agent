# LLM A.R. 融合版 0.2.8

這個版本保留 Universe Agent 原生的永久記憶、Memory Provider、每輪同步、背景預取與 recall 注入，只替換上下文事件控制器。


## 全新 Mac 安裝

不需要先安裝 Universe Agent 或 Python。解壓縮後直接雙擊：

```text
LLM_AR.command
```

安裝器會建立 Hermes 專用 Python 3.11 環境、安裝核心依賴、啟用 LLM A.R.，並設定 LLM A／LLM R Server。詳細說明見 `LLM_AR_FRESH_MAC_INSTALL_zhTW.md`。

## 模型分工

- **A 模型**：Hermes 正常的主模型，由 `model:` 設定。回答使用者、使用工具和執行 Agent 工作。
- **LLM R 模型**：Hermes 的 `auxiliary.compression` 模型。它只做兩件事：
  1. 選出最早的一個已完成事件。
  2. 只讀控制器核准的原始事件範圍並產生 Event Capsule。

B 不會收到後方未核准的對話，也不會用舊 Event Capsule 產生摘要的摘要。

## 記憶如何融合

壓縮前，Hermes 原本的 `conversation_compression` 仍會：

1. 呼叫 Memory Provider 的 `on_pre_compress()`。
2. 對尚未改寫的完整原始 transcript 執行 `commit_memory_session()`。
3. 讓 Hermes 原生記憶 Provider 保存永久記憶。
4. 後續由 Hermes 原生 `prefetch()` / recall 注入相關記憶。

LLM A.R. 不建立第二套永久記憶資料庫。

## config.yaml

將以下內容合併到 `~/.hermes/config.yaml`：

```yaml
context:
  engine: llm_ar
  llm_ar:
    trigger_threshold: 0.55
    emergency_threshold: 0.90
    protect_last_exchanges: 2
    scan_after_exchanges: 8
    scan_interval_exchanges: 3
    min_event_exchanges: 2
    plan_confidence: 0.65
    b_context_length: 1000000
    plan_max_tokens: 900
    summary_max_tokens: 4096

    # 五個 Event 是軟檢查點，不會機械式刪除。
    warm_event_soft_limit: 5

    # Event Capsule 合計達 100K 才強制移走舊 Capsule。
    # 被移走的內容仍在 Hermes 永久記憶中，可由原生 recall 找回。
    warm_token_high_water: 100000
    warm_token_low_water: 60000
    retain_latest_warm_events: 1

compression:
  enabled: true
  in_place: true

# LLM R 模型。model 必須是 Server 真正接受的 API ID，不是暱稱。
auxiliary:
  compression:
    provider: custom
    model: /server/path/to/v-model
    display_name: 長上下文 B
    base_url: http://127.0.0.1:8767/v1
    context_length: 1000000
    timeout: 300
```

A 模型照 Hermes 原本方式設定，例如：

```yaml
model:
  provider: custom
  default: /server/path/to/a-model
  model: /server/path/to/a-model
  display_name: 我的 A 模型
  base_url: http://127.0.0.1:8766/v1
  context_length: 262144
```

API Key 等秘密仍依 Hermes 原本規則放在 `~/.hermes/.env`，不要寫入 config.yaml。

## 重要行為

- 每次只壓縮最早的一個完整事件。
- Stage 2 只接收核准事件的完整原文。
- B 輸出解析、來源 ID 或欄位驗證失敗時，全部原文保留。
- Active constraints、open loops 和 current state 會形成固定的 Active State 區塊。
- Event Capsule 超過 100K 高水位後，才移走最舊 Capsule至 60K 低水位。
- 長期記憶保存和回溯由目前啟用的 Hermes Memory Provider 負責。

## 驗證

```bash
python -m pytest -q tests/llm_ar
```


## 0.1.2 模型識別保護與 0.1.3 自動設定

`display_name` 只供畫面顯示；API request 永遠使用 `model.default` 或 `auxiliary.compression.model`。設定器會在寫入前實際執行 Chat API smoke test，不再盲目信任 `/v1/models` 的顯示值。


### 0.1.3 省心設定

一般安裝與修復不再要求手動輸入 model_path。`LLM_AR.command 的「設定模型」` 會自動辨識目前的 8766/8767 Server 組合，驗證成功後才寫入設定；只有完全更換 Server 架構時才需要使用 Advanced 工具。


## 0.1.9 A/R 分層工具上下文

0.2.8 保留原本使用者對話／完成事件的 LLM A.R. 壓縮，並在其前方加入長任務專用兩層處理：單次工具結果壓縮與多輪任務 checkpoint。原始輸出永久保留在 session-scoped private artifact store，A 只在需要時透過 `ar_context_search`／`ar_context_expand` 取回。soft 門檻允許 B pass-through，hard 門檻強制壓縮；B JSON 失敗時不刪除原始歷史。詳細內容見 `LLM_AR_HIERARCHICAL_TOOL_CONTEXT_zhTW.md`。


## 0.1.8 Repairable Protected Runtime

0.1.8 保留 LLM A.R. 的 LLM A／LLM R 路由與 Hermes 原生記憶，並重做 macOS Protected Runtime 安裝交易：所有降權命令使用安全 Workspace cwd；同一 ZIP 可修復受污染／半安裝 Mac，也可在全新 Mac 建立乾淨安裝；加入可信任 manifest 判定、受管理權限／ACL／旗標修復、原子安裝鎖、持久 rollback 與中斷後復原。詳細內容見 `LLM_AR_PROTECTED_RUNTIME_zhTW.md`。

## 0.1.6 Protected Runtime 帳號隔離

0.1.6 保留 0.1.3 的 EasyLAN LLM A／LLM R 自動辨識，並新增 root 擁有的唯讀程式區、Standard User Runtime、可自訂 Workspace、管理工具與敏感路徑 ACL。詳細內容見 `LLM_AR_PROTECTED_RUNTIME_zhTW.md`。
