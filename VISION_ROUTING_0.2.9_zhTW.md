# LLM A.R. 0.3.4 視覺路由閉環

## 問題根因

0.2.8 的文字模型探測只送出純文字 `OK`，沒有真正送圖片。因此自訂／本地 LLM A 即使具有視覺能力，也常被判定為「未知」。`auto` 路由對未知能力一律走文字流程，先執行 `vision_analyze`。當分析失敗時，Gateway 又把「請再呼叫 vision_analyze」放回 Prompt；模型看到相同路徑後再次呼叫工具，形成迴圈。

另一個衝突是角色邊界不完整：LLM R 的模型可能本身具視覺能力，但 R 的責任是事件切分、摘要與記憶整理。舊路由只要看到 `auxiliary.vision`，就可能把 R 或與 R 相同的端點當成視覺後端。圖片在 A、工具與 R 之間反覆被描述，卻沒有單一 Owner 與終止條件。

R 的事件序列化只保留 `[image attachment]`，不包含像素。若原始圖片輪尚未由 A 產生完整文字結論，R 可能把這個 placeholder 寫成新的 open loop，之後又要求重新查看圖片。

## 0.2.9 決策表

| LLM A 能力 | 專用視覺模型 | 路由 | 行為 |
|---|---|---|---|
| 探測通過 | 不論有無 | `native` | 原圖直接交給 A；本輪隱藏 `vision_analyze`。 |
| 明確無視覺 | 已驗證且與 R 不同 | `text` | 專用模型只分析一次，文字結果交給 A。 |
| 無視覺／未知 | 未設定 | `blocked` | 不呼叫工具、不交給 R，只回一個可操作的設定提示。 |
| 未知 | 把 R 重複填成 vision | `blocked` | 除非明確開啟 `allow_r_fallback`，否則視為非專用。 |

## 新能力契約

`tools/configure_llm_ar.py` 會傳送一張 1×1 PNG 到 `/v1/chat/completions`，以實際多模態 content parts 驗證傳輸。結果寫入：

- `model.supports_vision`
- `model.vision_capability`
- `auxiliary.compression.supports_vision`（只作能力紀錄，不授予路由權）
- `context.llm_ar.vision_policy`

`tools/configure_vision.py` 只在多模態探測通過後才寫入 `auxiliary.vision`，並標記 `dedicated: true`。

## 角色不變量

1. LLM A 是即時視覺 Owner。
2. LLM R 不接收原始像素，也不建立「重新看圖」的 open loop。
3. 原圖已在 A 的當前 turn 時，不暴露同一張圖的 `vision_analyze` 工具。
4. 專用視覺失敗時同一 turn 不自動重試。
5. 能力未知且沒有專用模型時 Fail-closed，而不是猜測與循環。
