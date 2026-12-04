# LLM A.R. 0.3 升級重點

可直接由 0.2.9 的設定延續使用。既有 `model.max_tokens` 若有明確設定，0.3 會尊重；未設定時，generic custom OpenAI-compatible endpoint 不再被框架硬塞 65536。

建議搭配 Universal MLX Server Terminal Stable Core v2.1.5 或更新版本。
