# LLM A.R. 0.3.4 安裝封裝修復

本修復不變更架構版本；架構版本仍為 **0.2.8**。

## 修復內容

安裝日誌在「解析 Runtime Volume 磁碟壓力配額」階段出現：

```text
ModuleNotFoundError: No module named 'llm_ar'
```

實際原因不是該階段使用裸的系統 Python。安裝器已經呼叫受保護安裝樹中的 `venv/bin/python`；真正缺口是 `pyproject.toml` 的 setuptools package discovery 未包含頂層 `llm_ar` package。先前的 Context Engine smoke test只載入 `plugins.context_engine.llm_ar`，因此沒有及早揭露頂層 package 遺漏。

本修復：

1. 將 `llm_ar` 與 `llm_ar.*` 納入 setuptools package discovery。
2. 安裝依賴後立即以 venv Python 直接 import `llm_ar.storage_pressure`。
3. Runtime 帳號 smoke test 同樣直接 import 頂層 `llm_ar` package。
4. Runtime Python 執行清除繼承的 `PYTHONPATH`／`PYTHONHOME`，並設定 `PYTHONNOUSERSITE=1`。
5. 新增 wheel 內容與隔離安裝 import 回歸驗證。

LLM A／LLM R 尚未設定的兩行訊息仍只是提示，不是安裝失敗原因。
