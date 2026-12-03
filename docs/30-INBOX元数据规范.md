# INBOX 元数据规范（JSONB 应用层约定）

> 版本：v1　生效：2026-12-03
> **数据库无法约束 JSONB 的键拼写**——这里钉死精确拼写与取值，代码常量与测试必须与本文逐字一致。
> 相关代码：`src/unsheltered/inbox.py`（`LANGUAGE_STATUS` / `AUTHORS_STATUS` 常量），
> 测试：`tests/test_inbox.py`。

---

## 1. `sources.metadata` 的键

| 键（精确拼写） | 类型 | 写入方 | 含义 | 取值 |
|---|---|---|---|---|
| `inbox_sha256` | string | `inbox.ingest` | 登记时文件的 SHA-256 | 64 位小写十六进制 |
| `inbox_size` | number | `inbox.ingest` | 登记时文件字节数 | 非负整数 |
| `language_status` | string | `inbox.ingest` | 语言字段的可信来源 | `declared` / `unknown` / `not_applicable` |
| `authors_status` | string | `inbox.ingest` | 作者字段的可信来源 | `declared` / `unknown` / `none` |

### 1.1 `language_status` 三个取值

| 值 | 含义 | 对应 `sources.language` |
|---|---|---|
| `declared` | 调用方明确给出语言 | 给出的值（`zh/en/bo/other`） |
| `unknown` | **未提供**，不得虚构 | 强制落 `other` |
| `not_applicable` | 该来源没有语言属性（如纯数据集） | 落 `other` |

> 禁止把"未知"写成 `zh`。`sources_language_check` 也不接受 `und`（已实证被拒）。
> 未知的唯一合法表达是 `language='other'` + `language_status='unknown'`。

### 1.2 `authors_status` 三个取值

| 值 | 含义 | 对应 `sources.authors` |
|---|---|---|
| `declared` | 调用方给出作者 | 非空数组 |
| `unknown` | 未提供作者（**不等于**"确认无作者"） | 空数组 `{}` |
| `none` | 明确声明无作者（佚名/机构发布） | 空数组 `{}` |

> `sources.authors` 是 `NOT NULL DEFAULT '{}'`，无法用 NULL 表达未知；
> 因此"未知"与"确认无"只能靠 `authors_status` 区分。

---

## 2. 拼写纪律

- 键名**全小写 + 下划线**，复数形式只用于 `authors`；
- 不允许缩写（`lang_status`、`author_status` ❌）；
- 新增键必须：① 改本文件；② 在 `inbox.py` 加常量；③ 加测试断言；
- 历史数据不回填改键（键名变更 = 新键，旧键保留并标注弃用）。

---

## 3. 校验位置

| 层 | 能做什么 | 不能做什么 |
|---|---|---|
| 数据库 | `CHECK` 约束（枚举/格式/长度），`UNIQUE` | 约束 JSONB 键名与取值组合 |
| 应用层（`inbox.ingest`） | 写对键、状态由输入推导 | 阻止未来代码写错键 |
| 测试 | 断言写入的键与取值 | 发现绕过测试的新路径 |

因此本文件是**唯一的事实来源**；代码与本文件不一致时，以本文件为准并修正代码。

---

## 4. 示例

```json
{
  "inbox_sha256": "c46339a2c5035d9ca4ccddb796b849fc0613b24984353851b73d8c2a4f213782",
  "inbox_size": 524288,
  "language_status": "declared",
  "authors_status": "declared"
}
```

未知语言的登记：

```json
{"inbox_sha256": "…", "inbox_size": 1024, "language_status": "unknown", "authors_status": "unknown"}
```
