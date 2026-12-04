# LLM A.R. 0.3.4：A/R 分層工具上下文

## 目標

使用者對話維持既有 LLM A.R. event compression。當同一個使用者任務內發生大量 tool call/result 循環時，不再把所有原始工具輸出永久塞回 A 的 context，而採用：

```text
使用者任務（不可變）
  → A 規劃一個有界工具動作
  → 工具執行
  → 原始結果先寫入 private artifact store
  → 規則判斷 context 壓力
      ├─ 小結果：原樣交給 A
      ├─ soft：B 判斷 compress / pass_through
      └─ hard：強制 B 壓縮；失敗則 deterministic fallback
  → 多輪後由 B 建立 incremental task checkpoint
  → A 讀取 checkpoint、最近原始輪次與按需檢索結果
```

## 與既有對話壓縮的關係

0.1.9 沒有取消原本的使用者對話／完成事件壓縮。執行順序是：

1. 壓縮單次超長工具結果。
2. 壓縮同一 active user task 中較舊的完整工具輪次。
3. 再執行既有跨使用者 exchange 的 event compression。

因此工具循環的暫態工作史與使用者長期對話不會被混成一種摘要。

## 單次工具結果壓縮

預設值：

- `tool_result_soft_tokens: 8000`：交給 B 判斷。
- `tool_result_hard_tokens: 20000`：必須壓縮。
- `tool_line_trigger: 1200`：行數過多時也評估。
- `tool_repetition_trigger: 0.35`：重複 log 比率過高時也評估。
- `tool_chunk_tokens: 32000`：更大的原始結果切 chunk，再 recursive reduce。

所有替換都遵守「raw first」：原始輸出先原子寫入、flush、fsync，成功後才改寫送往 A 的 tool message。

B 輸出必須符合 `llm_ar.tool_result.v0.1.9`，並保留：

- tool name、tool_call_id
- status
- key facts
- errors / warnings
- counts
- artifact paths（只接受能在原文找到的路徑）
- raw ref / SHA-256 / chars / lines / token estimate
- exit code（存在時）

非零 exit code 不得被 B 改寫成 success。

## 多輪任務 checkpoint

同一使用者訊息之後，只有完整閉合的 assistant tool call + tool result 才算一輪。預設：

- `checkpoint_after_tool_rounds: 6`：soft checkpoint 評估。
- `checkpoint_force_after_tool_rounds: 12`：強制 checkpoint。
- `protect_last_tool_rounds: 2`：最近輪次保持原始形態。

B 只能輸出 `in_progress` 或 `blocked`，不得自行標示整個任務 completed。checkpoint 必須：

- 維持原始使用者任務 SHA-256。
- 精確對應被壓縮的 round IDs。
- 只引用已知 raw/summary/checkpoint evidence refs。
- 保存 completed、verified facts、failed attempts、current state、next actions、blockers。
- 不拆散 tool call 與 tool result。

soft checkpoint 驗證失敗時，live message list 保持不變；hard checkpoint 失敗時建立明確的 blocked fallback，並保留所有 raw refs。

## A 按需取回

LLM A.R. context engine 對 A 暴露：

### `ar_context_search`

搜尋本 session 的 raw、summary、checkpoint index，返回 bounded results 與 reference。

### `ar_context_expand`

依 reference、offset、max_chars 讀取 bounded excerpt。reference 僅接受目前 session 的 `llm_ar://raw|summary|checkpoint/...`，拒絕路徑穿越。

這兩個 retrieval tool 的輸出不會再被當成一般大型工具結果遞迴壓縮。

## B 回覆失敗策略

1. 嚴格要求單一 JSON object。
2. 可從 code fence／前後雜訊中擷取第一個 JSON object。
3. 驗證 schema 與內容。
4. 最多做一次 JSON repair retry。
5. soft 壓力失敗：不動 live history。
6. hard 壓力失敗：保留 raw，建立 deterministic fallback。

因此壓縮失敗不等於訊息遺失；未驗證摘要也不會成為可信事實。

## 儲存與記憶隔離

預設 store：`~/.hermes/ar_context/<session-id>/`。

- 目錄嘗試設為 `0700`。
- 檔案嘗試設為 `0600`。
- 原子寫入＋fsync。
- raw、summary、checkpoint、state 分區。
- Hermes memory hook 在 compaction 前看到真實 transcript。
- synthetic tool capsule/checkpoint 不會被重複寫入 permanent memory。

## 驗證範圍

套件測試涵蓋長工具輸出、soft pass-through、hard fallback、JSON repair、chunk/reduce、多輪 checkpoint、不可變任務、證據引用、最近輪次保護、無 orphan pair、retrieval、UTF-8 offset、reference traversal、memory bridge 與既有 conversation compression 相容性。
