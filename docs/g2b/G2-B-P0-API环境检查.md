# G2-B-P0 API 环境检查记录

> 检查时间：2026-12-05　基线：`53e80a0`
> 原则：**不读取、不输出、不提交真实密钥**；仅报告变量名与是否设置。

---

## 1. 配置机制

- 配置加载：`src/unsheltered/config.py` 自动读取仓库根 `.env`（不覆盖已存在的环境变量）；
- 模型配置：`config/models.yaml`（唯一权威来源；业务代码不写死模型名）；
- 密钥：`config/models.yaml` 只写**环境变量名** `api_key_env: DEEPSEEK_API_KEY`；
- CLI `config` 只打印“密钥=已设置/未设置”，不打印值；
- `.gitignore`：`.env` 被 `*.env` 忽略，`.env.example` 反向放行。

## 2. `.env.example` 与代码/实际变量对照

| 变量 | `.env.example` | 代码使用 | 结论 |
|---|---|---|---|
| `DEEPSEEK_API_KEY` | 有 | `modelconfig.ProviderConfig.api_key` | 一致 |
| `UNSHELTERED_MODEL` | 有 | `modelconfig` 覆盖选择（需在 models.yaml 声明） | 一致 |
| `UNSHELTERED_MODEL_PROVIDER` | **无** | `modelconfig:142` 支持 | **示例缺失** |
| `UNSHELTERED_MODELS_CONFIG` | **无** | `cli.py` 读取（默认 `config/models.yaml`） | **示例缺失** |
| `UNSHELTERED_STORAGE_DIR` | **无** | `cli.py`（G2-A ingest/verify-blobs） | **示例缺失** |
| `UNSHELTERED_RAW_RESPONSE_KEY` | 有 | **代码中未找到使用点** | 示例为预留，当前不生效 |
| `RAW_RESPONSE_RETENTION_DAYS` | 有 | **代码中未找到使用点** | 同上 |
| `DEEPSEEK_MODEL` | 有（标注已弃用） | 设置即报错（防静默无效） | 一致 |

> 结论：核心密钥变量一致；示例文件缺少 3 个实际使用的变量，2 个预留变量当前不生效。建议 B-1 前补齐示例（不涉及密钥）。

## 3. 当前环境状态（实测）

- `DEEPSEEK_API_KEY`：**未设置**；
- `UNSHELTERED_DEEPSEEK_API_KEY`：未设置（非配置变量，仅检查）；
- `PYTHONPATH=src ... config` 输出：`密钥(DEEPSEEK_API_KEY)=未设置`、模型 `deepseek/deepseek-flash`、预算 日 $2/月 $30（block）；
- 未进行任何真实 API 调用（无密钥、且会产生费用）。

## 4. 本地安全配置方法

```bash
cd ~/projects/unsheltered
cp .env.example .env
chmod 600 .env
# 编辑 .env：只填 DEEPSEEK_API_KEY=...（不要 echo 到终端历史）
PYTHONPATH=src .venv/bin/python -m unsheltered config | tail -5
# 期望看到：密钥(DEEPSEEK_API_KEY)=已设置（只显示状态，不回显）
```

要求：
- `.env` 永不提交（`.gitignore` 已覆盖）；不要写入 `.env.example`；
- 不要把密钥写进命令行参数、日志、报告、聊天；
- 如需临时导出，使用 `set +o history` / 安全凭据管理器；
- 轮换或泄漏时立即在平台撤销并更新 `.env`。

## 5. 调用、错误与超时机制（配置/代码实测）

| 项 | 配置/实现 |
|---|---|
| 基础地址 | `https://api.deepseek.com`（仅 https，禁止重定向） |
| 超时 | connect 5s / read 120s / total 180s |
| 重试 | 最多 3 次（含首次），base 500ms、max 8000ms、full jitter；硬上限 5 |
| 并发/QPS | 4 / 2 |
| 错误分类 | `INVALID_REQUEST/AUTHENTICATION_FAILED/INSUFFICIENT_BALANCE/RATE_LIMITED/PROVIDER_SERVER_ERROR/PROVIDER_UNAVAILABLE/GATEWAY_TIMEOUT/CONNECTION_ERROR/RESPONSE_INVALID/OUTCOME_UNKNOWN/MODEL_IDENTITY_MISMATCH` |
| unknown outcome | read_timeout、connection_reset_after_send（决定是否重试/标记未知） |
| 幂等 | `request_id` + `idempotency_key` + 请求指纹；账本记录 |
| 预算 | `models.yaml` 有 daily/monthly/on_exceed 配置；**代码中未发现 budget_reservations 实际扣减逻辑** → 当前预算只是配置，不构成硬门禁 |

## 6. 未验证 / 风险

- **NOT VERIFIED**：真实 API 调用（无密钥；且需费用与授权）；
- 预算未实际执行：在 B-2 前若需自动调用，必须先确认是否接受“配置有、代码未扣减”的现状，或补最小预算门禁（超出本轮范围，需另行授权）；
- `.env.example` 缺 3 个变量，可能导致本地配置困惑（建议 B-1 前补文档/示例）。

## 7. 结论

API 配置机制可用，密钥安全边界明确；当前无密钥，自动抽取不可用。
需裁定：提供密钥并允许真实调用，或采用人工/AI 辅助抽取（显式标记 provenance）。
