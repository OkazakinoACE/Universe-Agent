# LLM A.R. 0.3.4 macOS System Python 啟動修正

## 問題

`LLM_AR.command` 原本先執行 ZIP 根目錄的 `hermes`。該啟動器立即匯入
`hermes_cli.main`，而完整 Hermes CLI 依專案契約使用 Python 3.11+ 語法。
部分 macOS 上的 `python3` 仍是 Python 3.9；匯入時會立即計算
`str | None` 型別註記，因此在選單尚未顯示前就出現：

```text
TypeError: unsupported operand type(s) for |: 'type' and 'NoneType'
```

這不是 LLM A.R. 安裝失敗，而是「安裝前啟動器」錯誤地先載入了完整 CLI。

## 修正

1. ZIP 根目錄 `hermes` 現在先檢查第一個參數。
2. `hermes ar ...` 直接進入僅使用 Python 標準函式庫的
   `hermes_cli.ar_commands`，不再匯入完整 `hermes_cli.main`。
3. 安裝流程仍會透過 `uv` 安裝並使用受管理的 Python 3.11。
4. 非 `ar` 的完整 Hermes CLI 若在 Python 3.11 以下啟動，現在會顯示清楚的
   版本需求，不再丟出難以理解的 TypeError。
5. `hermes_cli.main` 加入延遲型別註記，作為額外的匯入防護；正式執行需求仍為
   Python 3.11+。

## 使用

Finder 雙擊：

```text
LLM_AR.command
```

終端機：

```bash
./hermes ar menu
./hermes ar install
```
