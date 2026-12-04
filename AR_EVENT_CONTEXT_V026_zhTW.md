# LLM A.R. 0.2.6：背景事件式 Small Context

## 目標

LLM A.R. 只改造 Hermes 第一層工作上下文，不取代 Hermes 永久記憶。完整原始 transcript 仍由 Hermes 保存；送給 A 的 Small Context 則由 LLM A.R. 動態編譯：

```text
Active State
+ 最近 Warm Event Capsules
+ Hermes Recall 找回的相關記憶
+ 尚未結束事件的原始訊息
+ 最新使用者訊息
```

例如 M1～M27 被判定為一個已完成事件，A 下一輪看到的是 Event 1 Capsule 加 M28～M30 原文，而不是重新載入三十輪。

## 控制器不變條件

1. B Stage 1 每次只能選最早的一個完整事件。
2. B Stage 2 只能看到控制器核准的原始 Snapshot。
3. 未選訊息不經 B 重寫。
4. Capsule 不可成為下一個 Capsule 的摘要來源。
5. Tool call、tool result 與 continuation 不可被拆成孤立半輪。
6. 所有 B 結果都必須通過 JSON、來源範圍、SHA 與生命週期驗證。
7. 失敗時保留原文，不以不可信摘要取代歷史。

## 背景單工控制器

一般對話到達掃描條件時，控制器建立不可變 Snapshot，交給一條 daemon worker。每個 engine 同時最多一個 B 工作；後續新訊息只合併到 live transcript，不會建立無限 Queue。

Snapshot 包含：

- session ID
- controller generation
- candidate exchange count
- raw exchange count
- candidate SHA-256
- source token estimate
- job ID

B 完成後不會立刻盲目覆寫上下文。下一個安全點會重新比較 live transcript：只有 Snapshot 仍是未變更前綴、session 與 generation 相符、落後量未超過設定值時才提交。否則結果標記 stale 並丟棄。

手動 `/compress` 或接近硬水位時可等待既有單工工作；不會再啟動第二個重複 B 請求。

## B 回覆相容層

本機 OpenAI-compatible Server 可能把文字放在不同欄位。0.2.6 依序檢查：

- message.content
- message.output_text / text
- message.reasoning_content
- message.reasoning
- message.analysis
- provider model_extra
- response-level output_text / content / text

這些欄位只用於嚴格 JSON 驗證，不會把 B 的私有推理送給 A。

請求優先使用 JSON Schema／structured response，並嘗試關閉 thinking。若 Server 不支援額外參數，控制器會退回普通 Chat Completions，再進行有限次 JSON 修復。所有嘗試失敗仍 fail-open。

## Active State 防遺失

Event JSON 可包含 constraints、open_loops、current_state、decisions 與 preferences。舊 Active State 不會因 B 在新摘要中省略就消失；只有 B 明確回傳 `resolved_item_ids` 或 `superseded_item_ids`，且來源驗證通過時才能移除。

## Warm／Long-term 視圖

- 五個 Warm Events 是軟檢查點，不會機械式刪除。
- Warm Capsule 約達 100K Token 時，依設定降至約 60K。
- 被移出 Small Context 的事件仍在 Hermes 永久記憶／Recall 中，不代表刪除原始資料。

## 預設關鍵設定

```yaml
context:
  engine: llm_ar
  llm_ar:
    scan_after_exchanges: 4
    scan_interval_exchanges: 1
    protect_last_exchanges: 2
    plan_max_tokens: 2048
    summary_max_tokens: 8192
    b_json_repair_attempts: 2
    b_request_timeout: 300
    b_structured_output: true
    b_disable_thinking: true
    background_enabled: true
    background_wait_seconds: 180
    background_failure_backoff_seconds: 20
    background_max_lag_exchanges: 24
    warm_event_soft_limit: 5
    warm_token_high_water: 100000
    warm_token_low_water: 60000
```

`background_enabled` 代表 B 可預先處理，但不是無限背景吞吐。單工、Snapshot 版本驗證與 backoff 是用來防止競爭、重複壓縮與失敗風暴。
