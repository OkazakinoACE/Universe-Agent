# LLM A.R. 0.3.4 — CLI Unified / Packaging Convergence

本檔記錄 0.2.9 Vision Closure 之後的同版本交付修訂。架構版本仍為 **0.2.9**；交付修訂標記為 `cli-unified-r3-macos-python-bootstrap`。


## macOS System Python 啟動 Hotfix

- 修正 Finder 雙擊 `LLM_AR.command` 時，系統 Python 3.9 在匯入完整 `hermes_cli.main` 階段因 `str | None` 立即求值而崩潰。
- ZIP 根目錄 `hermes` 現在對 `hermes ar ...` 做 bootstrap-safe 早期分流，直接載入 stdlib-only 的 `hermes_cli.ar_commands`，不先載入完整 Hermes CLI。
- 安裝器仍會以 `uv` 安裝受管理的 Python 3.11；完整非 AR CLI 仍維持 Python 3.11+ 契約。
- `LLM_AR.command` 即使遇到解壓工具遺失 `hermes` executable bit，也會優先以本地 `python3 hermes ar menu` 啟動，不會誤用舊版全域 Hermes。
- `hermes ar --help` 的 usage 已修正，不再顯示重複的 `hermes ar ar`。

## P0：統一 CLI 入口

```text
hermes ar install
hermes ar repair
hermes ar configure --role A|R|vision
hermes ar embedding setup
hermes ar vector status|sync|rebuild
hermes ar vision-status
hermes ar verify
hermes ar uninstall
```

- 新增 `hermes_cli/ar_commands.py`，複用 Hermes 既有 argparse/dispatch。
- `LLM_AR.command` 僅保留 macOS Finder 雙擊薄殼，呼叫 `hermes ar menu`。
- 薄殼優先使用 ZIP／安裝目錄旁的 `hermes`，避免舊全域 CLI 遮蔽新 `ar` 命令。
- `tools/configure_vision.sh` 僅為 `configure_vision.py` 的相容 wrapper。

## P1：Python 打包單軌

- `pyproject.toml` + `uv.lock` 是唯一 Python 依賴與 build metadata 來源。
- 移除 `setup.py`；`skills/`、`optional-skills/` 由 `pyproject.toml` declarative data-files 收錄。
- extras 收斂為 10 個：`dev`、`providers`、`search`、`media`、`messaging`、`messaging-cn`、`cloud-sandbox`、`memory`、`runtime`、`all`。
- `setup-hermes.sh`、`scripts/install.sh`、`scripts/install.ps1` 與 source-tree `hermes update` 都只接受 `uv sync --extra all --locked`。缺少／過期 lockfile 會 fail-closed 並提示 `uv lock --upgrade`，不再回退至未驗證 resolver、partial extras 或 pip。沒有可信 source checkout + `uv.lock` 的 PyPI in-place update 也會拒絕執行。
- 新增 `tools/verify_pyproject_lock.py`；Doctor 新增 Packaging Source Tree 檢查。

## P2：專案邊界與安全拆分起點

- 新增 `ARCHITECTURE.md`，定義 core／interfaces／extensions 邊界。
- 新增 `tools/check_architecture_boundaries.py`，禁止 `llm_ar/`、`hermes_state_core/` 反向 import 介面實作。
- `cli.py` 的純格式化／reasoning sanitization 移至 `hermes_cli/chat/formatting.py`。
- `hermes_state.py` 的 schema 常數移至 `hermes_state_core/schema.py`。
- 兩個大型檔案目前仍為相容 façade；沒有冒險一次完成 16K／6K 行全拆分。
- Web/TUI repo 拆分暫緩，因 `docker-compose` 仍共用 `hermes-agent` image；必須先完成 Gateway API、WebSocket schema、獨立 image 與 integration tests。

## P3：離線交付

新增 `TREE_L3.txt`、`CLOC.txt`、`MODULE_SUMMARY.txt`、`OFFLINE_REVIEW_INDEX.md`、`SHA256SUMS.txt`，以及可重建這些檔案的 `tools/generate_offline_review_artifacts.py`。

## 保留的 0.2.9 視覺閉環

- LLM A 是即時視覺唯一 Owner。
- A 通過 multimodal transport probe 時直接接收原圖。
- A 無視覺時只允許獨立、已驗證的 vision fallback。
- LLM R 不作隱式 vision fallback；無合格 provider 時 fail-closed，不形成 `vision_analyze` 迴圈。

## 交付驗證

- 乾淨 staging tree：`SHA256SUMS.txt` 6,259 個檔案全數通過。
- `tests/ar`：126 passed（包含 macOS System Python 啟動回歸測試）。
- 打包／安裝器回歸：31 passed。
- locked update policy：4 passed（包含拒絕無 lock context 的 PyPI in-place update）。
- `uv build --no-build-isolation`：sdist 與 wheel 建置成功。
- 最終 ZIP 會在建立後重新解壓並重跑 checksum、CLI 與架構測試。

## 本環境限制

- 離線環境無法對 registry 執行全新 `uv lock --upgrade`；本地 editable package 的 lock metadata 已同步並由 verifier 檢查。
- `uv build --no-build-isolation` 已成功建立 sdist 與 wheel；兩者只作離線建置驗證，不放入最終 ZIP。
- macOS sudo／APFS ACL／LaunchAgent 與真實 A/R/vision/embedding 端點仍需目標 Mac 實機驗證。
