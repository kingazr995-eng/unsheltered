# G2-A 垂直切片范围与验收（v1.1 修订稿）

> 状态：**提案 v1.1 / 待 WorkBuddy 针对性复核 + ChatGPT 裁定；未获 G2 实施授权。**
> 前序：G1 设计冻结包（数据模型/接口/迁移路线）；G1-R2-F1 修正已提交（`7b7243c`，待复核）。
> 本稿只补齐工程契约，**不扩大范围、不改动 G1 已冻结的架构决定**。
> 依据：ChatGPT 对 G2-A 提案的裁定（2026-12-04）。

---

## 0. v1.1 修订记录（逐项对应裁定）

| # | 裁定要求 | 本稿落实位置 |
|---|---|---|
| 1 | current 版本定义必须按 `source_file` | §3.2、§9.3、§10 T06/T07 |
| 2 | ranges 坐标语义必须明确 | §4 定位规范 |
| 3 | Blob 与数据库事务一致性 | §5 Blob 一致性协议 |
| 4 | 幂等与重试语义分层 | §6 幂等/重试矩阵 |
| 5 | review_items 复核对象明确 | §7 复核对象与边界 |
| 6 | 改为 Evidence Brief 并收紧验收 | §8 证据简报规范 |
| 7 | 迁移回滚覆盖兼容/不兼容两种结果 | §9.4 迁移验收 |
| 8 | 测试矩阵按风险定义，不凑数 | §10 测试矩阵 |

**未改动**：目标、范围边界（§1–§3）、不做事项、A1/N1 阻断、B–E 不启动。

---

## 1. 目标

用**一份真实中文 PDF（P1，CC BY 4.0）** 跑通：

```
入库 → 解析 → 结构化入库 → 人工复核 → LIKE 检索 → Evidence Brief（带可验证引用）
```

证明每个环节可追溯、可重试、不丢原文；这是证据链路验证，不是研究能力验证。

---

## 2. 前置条件（缺一不可）

1. G1-R2-F1（`7b7243c`）通过 WorkBuddy 单点复核；
2. ChatGPT 对 G1 作出最终冻结裁定；
3. 单独签发 **G2-A 实施授权**（含授权范围与持久库边界）；
4. 迁移 **023 与 020 分别审批**；持久开发库执行另需单独授权；
5. 所有迁移测试先在临时 PostgreSQL 集群完成；
6. A1/N1 仍不可用；本切片只用 P1（CC BY 4.0）。

---

## 3. 范围

### 3.1 链路（In Scope）

```
P1.pdf（+ 同一文件副本，用于去重验证）
  → ingest：sources / source_files（最小元数据）
  → parse：parsing_runs（pymupdf）+ 规范化页文本（内容寻址）
  → persist：documents / chunks（obj_type/structure_status/page_start/ranges）
  → review：review_items（生成 + 人工 accept/reject 1 条真实项）
  → retrieve：LIKE 词法检索（chunks.body）
  → brief：模板生成 Evidence Brief（Markdown/JSON）+ 自动引用校验
```

### 3.2 版本与 current（按 G1-R2 冻结定义）

- `source_file` = 原始文件身份；`document` = 解析版本；
- 同一 `source_file` 可对应多个 `documents`；`version` 按 `(source_file_id, version)` 递增；
- **同一 `source_file_id` 下最多一个 `is_current=true`**；不同 `source_file_id` 可各自拥有 current document；
- `source` 级"当前版本"是 API 派生概念（按 `source_files.role` 优先级），**不是数据库唯一约束**；
- 重解析：新 key/新 run → 新 document 版本；旧版本保留，旧 current 置 false；不物理删除。

### 3.3 明确不做

- 不启动 021 / 022 / 024；无 embedding、无向量检索；
- 无 LLM 调用、无预算/egress（C 批再启用）；
- 无 Web/API、无 worker 队列、无多用户；
- 不重启 PDF 解析专项、不改 C1-2A 规则、不引入 Docling/OCR；
- 不写 `knowledge_units`、不做知识本体/claims/conclusions；
- 不进入 B 批。

### 3.4 G1 冻结约束不得删减

Raw 不可变、哈希一致性（复合外键）、版本唯一性、迁移恢复约束**不得为缩小 A 批而删除**；A 批只实现其必要子集。

---

## 4. 定位规范（ranges 坐标语义）

### 4.1 定位对象

| 对象 | 含义 | 是否可变 |
|---|---|---|
| 原始 PDF | `source_files` 指向的原始文件 | 不可变 |
| 页面规范化文本 | 每个 `parsing_run` 由解析器提取并规范化后的逐页文本（`normalized.json`） | 不可变（按 run 版本） |
| `ranges` | 在**该解析版本的规范化页文本**中的字符区间 | 随版本 |
| `chunk.text` | 由 ranges 切出的文本内容 | 随版本 |

### 4.2 坐标标准（全系统统一）

1. **字符索引**：Python `str` 的 Unicode 码点索引（不是字节偏移、不是 UTF-16、不是 PDF 字节）；
2. **区间**：左闭右开 `[start, end)`；
3. **页码**：从 **1** 开始的物理页序号（PDF 页序），不是印刷页码；
4. **多区间 chunk**：ranges 为 `[[s1,e1],[s2,e2],...]`；chunk.text 等于各区间切片以 `"\n"` 连接；
5. **解析器独立**：不同解析器/不同 run 各有独立规范化文本；`chunks.ranges` 只对其所属 `document`（即其 `parsing_run`）的规范化文本有效；
6. **绑定证据**：`parsing_runs.evidence_manifest` 记录规范化文本文件及其 sha256；校验时按 manifest 取对应版本文本。

### 4.3 必须成立的不变量

```
normalized_page_text[start:end] == chunk.text        （单区间）
"\n".join(normalized_page_text[s:e] for s,e in ranges) == chunk.text   （多区间）
```

### 4.4 引用回溯

引用必须能回到**原始 PDF 的页码与对应文本**：

- 引用字段：`source_id / source_file_sha256 / document_id / page_start / ranges / quote`；
- CLI/脚本按 `document → parsing_run → evidence_manifest` 取该版本规范化文本，验证 quote；
- PDF 页码由 `page_start` 给出，人工可按页查看原始 PDF；
- **不以 PDF 字节偏移作为定位**；不把"DB 两字段相等"当作定位正确的证明。

---

## 5. Blob 一致性协议（文件系统 ≠ 数据库事务）

### 5.1 写入协议

1. 读取源文件，计算 `sha256`（流式），同时得到 size；
2. 写入同目录临时文件 `<sha>.tmp.<pid>`；`fsync`；校验临时文件哈希；
3. `chmod 0444`；**原子 rename** 到 `managed_storage/<sha[:2]>/<sha>`；
4. 若目标已存在且哈希一致：复用，不覆盖；
5. 执行 DB 事务：插入 `source_files` 行；**DB 提交成功才视为正式入库**；
6. 任一失败：删除临时文件；已存在的正式 blob 不删除（内容寻址可复用）。

### 5.2 一致性边界

- 文件系统与 PostgreSQL **无跨系统原子事务**；
- 已知窗口：blob 已 rename、DB 提交失败 → 产生孤儿 blob；
- 正常失败路径：补偿清理临时文件；孤儿由一致性巡检识别，**A 批不自动删除**，报告后人工处理；
- `0444` 只是降低误改概率，**不是不可变性唯一保障**；不可变性由内容哈希 + 审计 + 只读存储策略共同保证。

### 5.3 读取与校验

- 入库时重算哈希并与 `source_files.sha256` 比对；
- 巡检/恢复时重算 blob 哈希；不一致即报错，禁止当作正常数据使用。

---

## 6. 幂等与重试矩阵（分层，不混为一谈）

| 操作 | 标识 | 预期行为 |
|---|---|---|
| 同一 PDF 重复 ingest | `source_files.sha256` | 返回同一 `source_file_id`；不重复写 blob/行；写审计 |
| 同一 `idempotency_key` 重复提交 | task_runs.idempotency_key | 返回原任务结果；不产生新 run/document |
| **新 key 主动重新 parse** | 新 idempotency_key | **允许**生成新解析版本（新 parsing_run/document）；不得被幂等逻辑阻止 |
| 失败任务重试 | 同一 key | 可重试；不遗留半成品 document/chunks；parsing_run 记 failed 后可新建 attempt |
| 已完成任务再次执行 | 同一 key | 返回原结果，不重复写 |
| 已完成任务要求重解析 | 新 key | 新建版本；旧版本保留；current 切换到新版本 |

**明确反模式**：不允许为了"幂等"而拒绝用户主动重解析；重解析通过**新 key** 表达，而不是复用旧 key 强行覆盖。

---

## 7. review_items 复核对象与边界

### 7.1 复核对象（必须真实）

从 P1 实际解析结果中选取**一条已存在的 `review_required` 项**（优先 `unresolved_text` 类），完成：

生成 → CLI 列出 → 人工 accept/reject → 审计 → 再次查询可见状态变化。

不允许用人工构造的假条目替代真实项。

### 7.2 边界

- accept/reject **只修改 `review_items` 的状态/复核人/时间/备注**；
- **不修改 chunks**、不修改 parsing_run 结果、不删除原始解析产物；
- 决策人、时间、理由可追溯（review_items + audit_log）；
- 原始解析结果（artifacts + manifest）保持可恢复；
- 解析复核项 ≠ 知识证据复核（后者属 B 批 `knowledge_evidence_reviews`）。

---

## 8. Evidence Brief 规范（非"研究报告"）

### 8.1 定位

本阶段不使用 LLM、不做多文档综合，产物命名为 **Evidence Brief（证据简报）**，证明引用链路，不代表 AI 研究能力。

### 8.2 最低内容

- 查询语句与过滤条件；
- 命中表：`source_id / document_id / page_start / ranges / quote`；
- 至少 **3 条引用**；
- 每条 quote 必须等于对应规范化页文本切片（自动校验）。

### 8.3 相关性要求

- 引用必须来自该查询的 **top-5 命中**（按检索排序），且至少 3 个不同 chunk；
- 不允许随机抽样或为凑数选取无关 chunk；
- 无命中时如实输出空结果，不伪造引用。

### 8.4 自动校验

校验脚本逐条执行：

1. 字段齐全；
2. `quote == normalized_page_text[start:end]`（多区间按 §4.3）；
3. 引用页面/区间存在；
4. 引用属于 top-5 命中集合；
5. 任一失败 → 简报验收失败。

---

## 9. 迁移与回滚验收

### 9.1 应用

- 临时集群：**023 → 020**（020 的 `parsing_runs.task_id` 依赖 023）；
- 023 与 020 的 SQL 文件分别验收、分别授权、分别记录指纹；
- 结构断言：新表/列/约束存在；`documents` 复合外键、per-file current 索引、per-file version 唯一、018 全局唯一已按 §9 生命周期替换；
- 持久开发库执行需单独授权。

### 9.2 正常回滚（兼容数据）

- **020 → 023**；
- 断言：020 新增对象移除；C1–C3 按预检恢复；`task_runs/task_profiles` 保留；结构与"023 + 回滚前业务数据"一致；
- 回滚脚本可重复执行（IF EXISTS + 存在性检查），不产生重复 DROP。

### 9.3 不兼容回滚（必须验证中止路径）

- 人工构造：同一 `file_sha256` 存在多个历史版本（使 018 全局唯一无法恢复）；
- 执行 020 回滚；
- 断言：
  1. 回滚**中止**并明确报错（数据不兼容）；
  2. **无部分恢复状态**（不出现半套约束）；
  3. 数据库仍处于回滚前状态；
  4. 错误信息包含冲突行数与原因。
- 实现要求：预检在 DDL 之前完成；DDL 在事务中执行（PostgreSQL 事务性 DDL）。

### 9.4 所有测试在临时集群

- 不使用持久开发库做迁移测试；
- 临时集群销毁前保留结构/行数/指纹证据。

---

## 10. 测试矩阵（按风险定义，不凑数）

| 编号 | 场景 | 输入 | 预期结果 | 证据 |
|---|---|---|---|---|
| T01 | 首次入库 | P1.pdf | 成功创建 source/source_file；sha 一致 | DB + blob 哈希 |
| T02 | 重复入库（同文件副本） | 同一 sha256 | 返回同一 source_file_id；无重复行/blob | DB |
| T03 | Blob 写入失败补偿 | 模拟 tmp/rename 失败 | 无正式 blob；无 DB 行；可重试 | 文件系统 + DB |
| T04 | 解析成功 | source_file_id | parsing_run=succeeded；document 生成 | DB |
| T05 | ranges 全量校验 | 全部 chunks | 100% 满足 §4.3 | 自动脚本 |
| T06 | 新 key 重解析 | 新 idempotency_key | 新 document/version；旧版本保留 | DB |
| T07 | current 粒度 | 同 source 两个 source_files | 各自最多一个 current；互不影响 | DB 唯一索引 |
| T08 | 解析失败 | 损坏/不可解析输入 | 无 document/chunks；run=failed；可重试 | DB |
| T09 | 同 key 重复提交 | 已完成 task | 返回原结果，不新增版本 | DB |
| T10 | review 生成 | 解析结果 | review_items 含真实 review_required 项 | DB |
| T11 | review accept/reject | review_id | 状态/时间/人/理由正确；chunks 未变；审计 | DB + audit |
| T12 | 检索命中 | 关键词 | 命中含 page/ranges；可回切 | 自动校验 |
| T13 | 检索无命中 | 不存在词 | 空结果，不报错 | CLI 输出 |
| T14 | Evidence Brief 引用 | 查询 | ≥3 条 top-5 引用；字段齐全 | Brief + 校验脚本 |
| T15 | Brief 引用造假检测 | 篡改 quote | 校验失败（负向测试） | 校验脚本 |
| T16 | 迁移 023→020 | 临时集群 | 成功；结构断言通过 | 迁移日志 + 结构查询 |
| T17 | 回滚 020→023（兼容） | 兼容数据 | 成功；C1–C3 恢复；结构断言 | 迁移日志 + 结构查询 |
| T18 | 回滚 020→023（不兼容） | 构造重复哈希 | 中止；无部分状态；错误含原因 | 迁移日志 + 结构查询 |
| T19 | 既有回归 | 全量测试 | 418 不退化；新增测试通过 | pytest |
| T20 | 边界 | 全程 | 无 A1/N1、无 021/022/024、无模型调用 | 审计清单 |

> 实际数量以风险覆盖为准；如新增风险（如并发 ingest）可追加 T21+，不为"凑 20"拆分低价值用例。

---

## 11. 交付物

1. 代码 commit（仅本切片范围）；
2. 迁移 023/020 + 回滚工件；
3. 新增测试与运行结果；
4. 运行证据（artifacts manifest、DB 行数、迁移前后指纹）；
5. G2-A 交付报告（含证据分级、失败项如实披露）；
6. 边界声明（未进入 B 批、未启动 021/022/024、未处理 A1/N1）。

---

## 12. 时间与停止条件

- 预估 2–3 周（含迁移空跑、测试、真实样本跑通）；
- **停止条件**：任一验收项失败且 2 次修复无效 → 停止报告，不扩范围；
- 完成即停，等待 G2-A 验收；不自动进入 B 批。

---

## 13. 风险与已知限制

1. P1 单样本，不能外推中文 PDF 普遍能力；
2. 复合外键/约束替换/回滚恢复需真实迁移验证（当前 documents 0 行降低但不消除风险）；
3. Blob 与 DB 无跨系统事务，孤儿只能巡检识别（A 批不自动删除）；
4. LIKE 检索仅验证链路，不代表检索质量；
5. Evidence Brief 为模板生成，不代表研究能力；
6. 持久库写入需单独授权。

---

## 14. 授权与复核顺序

1. WorkBuddy 复核 G1-R2-F1（单点）；
2. ChatGPT 最终裁定 G1 冻结；
3. WorkBuddy 对本 v1.1 做针对性复核（迁移依赖、验收矩阵、失败语义、数据安全）；
4. ChatGPT 裁定 G2-A 范围；
5. 单独签发 G2-A 实施授权；
6. 023、020 迁移分别验收/审批（持久库另行授权）。

> 本文件是 **G2-A v1.1 范围提案**，不代表 G1 已无条件通过，不代表 G2 或 A 批获得授权，也不代表 020/023 迁移已获执行授权。
