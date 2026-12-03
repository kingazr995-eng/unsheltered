# 真实 API 冒烟测试报告

> 执行时间：2026-12-03 14:00 (Asia/Shanghai)
> 结论：**NOT_EXECUTED（未执行）** —— 本机不存在可用的 API Key。
> 按任务约束「API Key 仅从本机安全配置读取」，我没有伪造、没有让他人代跑、没有改从别处取 Key。

---

## 1. 为什么不执行

`[CMD]` 只检查存在性，不读取值：

| 检查位置 | 结果 |
|---|---|
| 环境变量 `DEEPSEEK_API_KEY` | **未设置** |
| 环境变量 `UNSHELTERED_MODEL` | 未设置 |
| `~/projects/unsheltered/.env` | **不存在** |
| `~/.env`、`~/.config/unsheltered/.env`、`~/.deepseek` | 不存在 |
| `~/.zshrc` / `~/.bashrc` / `~/.zprofile` / `~/.profile` | 未出现该变量名 |

**没有可读取的密钥 → 无法发起真实请求。**

---

## 2. 九项报告（逐项标注未执行）

| # | 项目 | 结果 |
|---|---|---|
| 1 | 是否成功认证 | **未执行** |
| 2 | 实际使用的模型 ID | 未执行（配置里是 `deepseek-flash`，但没有真实响应可核对） |
| 3 | HTTP 状态码 | 未执行 |
| 4 | 响应结构是否符合预期 | 未执行 |
| 5 | 输入 / 输出 Token 数 | 未执行 |
| 6 | 调用耗时 | 未执行 |
| 7 | 估算费用与价格版本 | 未执行（价格版本已入库为 `2026-12-official-docs`，但没有真实 usage 可计算） |
| 8 | Ledger 中对应记录 | **无**（`[DB] SELECT count(*) FROM model_calls → 0`） |
| 9 | 是否产生未预期的重试 | 未执行（Batch 1 无重试代码；若执行，物理请求数应为 1） |

**没有一项可以填真实数字，因此全部标"未执行"，不填占位值冒充结果。**

---

## 3. 已经准备好的部分（可验证的准备工作）

### 3.1 冒烟脚本

`scripts/smoke_deepseek.py` —— 严格一次调用，代码内强制：

- `UNSHELTERED_SMOKE_APPROVED=yes` 才允许运行（防误跑花钱）；
- `max_tokens` 硬上限 16；
- 只调用一次 `gateway.call()`，Batch 1 无重试逻辑 → 物理请求数必为 1；
- 只打印脱敏元数据（request_id、状态、HTTP 码、tokens、耗时、估算费用），**不打印正文、不打印 Key**；
- 缺少 Key 时干净退出，不发请求。

### 3.2 守卫实测（这两条是真实执行的）

```
$ python3 scripts/smoke_deepseek.py
未授权：请先 export UNSHELTERED_SMOKE_APPROVED=yes
注意：这会发起一次真实的付费 API 调用。
exit=2

$ UNSHELTERED_SMOKE_APPROVED=yes python3 scripts/smoke_deepseek.py
密钥不可用：环境变量 DEEPSEEK_API_KEY 未设置（供应商 deepseek 的密钥缺失）
请把 DEEPSEEK_API_KEY 写入项目根 .env（已被 .gitignore 排除），再重试。
exit=2
```

### 3.3 副作用确认

`[DB] SELECT count(*) FROM model_calls → 0`
`[DB] SELECT count(*) FROM model_attempts → 0`

两次守卫都没有写入任何记录，也没有任何网络请求。

---

## 4. 解除阻塞的两条路径（任选其一）

### 路径 A：你把 Key 放进本机安全位置，我来跑

```bash
cd ~/projects/unsheltered
printf 'DEEPSEEK_API_KEY=你的Key\n' > .env     # .env 已在 .gitignore 中
chmod 600 .env
```

然后告诉我，我执行：

```bash
UNSHELTERED_SMOKE_APPROVED=yes python3 scripts/smoke_deepseek.py
```

预期：1 次 HTTP、`max_tokens=16`、花费 < $0.00001、账本 1 行 `success`。

### 路径 B：你自己跑，把输出贴回来

同上准备 `.env`，然后执行上面那条命令。输出里不含 Key，可以整段贴。

---

## 5. 需要你确认的一点

`.env` 里出现真实 Key 后，**该文件必须保持不被 git 跟踪**。
当前 `.gitignore` 已有 `.env` 与 `*.env` 规则（`[CMD] cat .gitignore` 可核对），
但请在写入后执行一次 `git status --short` 确认它没有出现在未跟踪列表里。

---

## 6. 这次没验证到的风险（保持 NOT_VERIFIED）

| 风险 | 说明 |
|---|---|
| 真实端点契约 | 请求/响应结构只在 FakeTransport 上验证过；官方字段名、`usage` 是否含 `prompt_cache_hit_tokens` 等均未实证 |
| 认证方式 | `Authorization: Bearer` 是行业惯例，未用真 Key 验证 |
| 真实错误体结构 | 只按文档假设 `{"error":{"message":...}}`，未实证 |
| 真实计费 | 估算公式未与真实账单对账 |
| 真实延迟分布 | 超时参数（读 120s / 总 180s）未按真实网络调优 |

这些在没有 Key 的情况下**无法消除**，不应在后续报告中写成"已验证"。
