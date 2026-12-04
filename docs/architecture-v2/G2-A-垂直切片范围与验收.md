# G2-A 垂直切片范围与验收（提案，待授权）

> 状态：**提案 / 待 ChatGPT 裁定与 G2 授权**。本文件不构成实施授权。
> 依据：G1 设计冻结包（数据模型/接口/迁移路线）+ 当前真实系统状态。
> 原则：先证明一条完整链路，再扩模块；不引入未论证的基础设施。

---

## 1. 目标（一句话）

用**一份真实中文 PDF** 跑通「入库 → 解析 → 结构化入库 → 人工复核 → 检索 → 带引用简报」，并证明每个环节可追溯、可重试、不丢原文。

**这是 G2 的最小价值切片，不是 A–E 全量实施。**

---

## 2. 前置条件（缺一不可）

1. WorkBuddy 复核通过、ChatGPT 裁定 G1 设计冻结；
2. 单独签发 **G2-A 授权**（本文件不自动生效）；
3. 迁移 **023 与 020 分别审批**（应用 023→020，回滚 020→023）；
4. 持久开发库变更需单独授权；迁移测试先在临时集群完成；
5. A1/N1 仍不可用；本切片只用 **P1（CC BY 4.0）**。

---

## 3. 范围（In Scope）

### 3.1 链路

```
P1.pdf（+ 同一文件副本用于去重验证）
  → ingest：sources / source_files / source_external_ids（最小）
  → parse：parsing_runs（pymupdf）
  → persist：documents / chunks（ranges、obj_type、structure_status）
  → review：review_items（生成 + 人工 accept/reject 1 条）
  → retrieve：LIKE 词法检索（chunks.body），按 source 过滤
  → brief：模板生成 Markdown/JSON 证据简报（含 page/ranges 引用）
```

### 3.2 只使用已冻结设计中的最小子集

| 组件 | 使用 | 不使用 |
|---|---|---|
| 迁移 | 023（task_runs/task_profiles）、020（source_files/parsing_runs/documents/chunks 新列/review_items） | 021、022、024 |
| 检索 | `LIKE` + 结构过滤（page/obj_type） | pgvector / embedding / HNSW（022 未启动） |
| 模型 | 无模型调用（简报为确定性模板） | gateway/budget/egress（C 批再启用） |
| 任务 | CLI 同步执行，记录 task_runs | worker 队列/并发调度（D 批） |
| 交互 | CLI + artifacts | API/Web（D 批） |
| 知识 | 不写 knowledge_units | 知识本体/claims/conclusions（B/C） |

### 3.3 明确不做

- 不做 C1-2B、不改解析规则、不引入 Docling/OCR；
- 不做多文档批量导入/多领域；
- 不做 Web UI、不做多用户、不做权限体系；
- 不建完整知识本体、不做研究报告生成（LLM）；
- 不启动 021/022/024，不做 embedding 选型结论；
- 不自动进入 B 批。

---

## 4. 迁移与数据边界

| 项 | 内容 |
|---|---|
| 迁移文件 | `023_task_model.sql`、`020_source_structure.sql` + 各自回滚工件 |
| 应用顺序 | **023 → 020**（020 的 `parsing_runs.task_id` 依赖 023） |
| 回滚顺序 | **020 → 023** |
| 授权 | 两个迁移分别审批、分别执行、分别记录指纹 |
| 预检 | 023：无；020：`documents` 必须可回填 `source_file_id`（当前 0 行） |
| 回滚恢复 | 按数据模型 §9 C1–C3 预检；不兼容则中止，不假成功 |
| 预期指纹变化 | 是（新增表/列/约束）；记录 before/after，属预期变化 |
| 禁止 | 修改 001–018 历史迁移；修改冻结证据；在未授权时写持久库 |

---

## 5. 接口（实现按《接口与任务契约》最小子集）

| 步骤 | CLI（建议） | 输入 | 输出 |
|---|---|---|---|
| 入库 | `unsheltered ingest --file P1.pdf --meta ...` | 文件 + 元数据 | source_id / source_file_id / sha256 |
| 解析 | `unsheltered parse --source-file <id>` | source_file_id | parsing_run_id / document_id / chunks 数 |
| 复核 | `unsheltered review list/decide` | document_id / review_id | status + audit |
| 检索 | `unsheltered search --query "..."` | query + filters | hits（chunk/page/ranges/score） |
| 简报 | `unsheltered brief --query "..." --out brief.md` | query | 带引用简报 |

失败语义：入库失败不留孤儿 blob；解析失败不产生 document；persist 幂等；检索无结果返回空而非报错；简报引用必须可回切原文。

---

## 6. 验收标准（全部通过才算完成）

### 场景 1：入库与去重
1. `source_files.sha256` 等于 P1 实际哈希；blob 0444、内容一致；
2. 同一文件第二次 ingest 返回同一 `source_file_id`，不产生重复 blob/行；
3. `audit_log` 有对应登记与去重记录。

### 场景 2：结构化与追溯
4. `parsing_runs.status=succeeded`；`documents` 的 `parsing_run_id`/`source_file_id`/`file_sha256` 与 source_files 一致（复合外键不报错）；
5. `chunks` 非空，`ranges` 全部满足 `原文[slice] == chunk.text`（全量校验，非抽样）；
6. `obj_type/structure_status` 正确写入；页眉/页码不出现在正文 chunk；
7. 重跑 parse 产生新版本，旧版本保留，`is_current` 按 source_file 唯一。

### 场景 3：复核
8. 存在 `review_items`（至少 1 条）；accept/reject 后状态与 `reviewed_at` 正确，写审计；
9. 复核操作不修改原始 chunks。

### 场景 4：检索与引用
10. 查询返回 ≥1 条命中，含 source/document/page/ranges；
11. 每条命中可从 ranges 回切到原文，100% 可验证；
12. 无命中时返回空结果，不报错。

### 场景 5：简报
13. 简报 ≥3 条引用，每条含 source_id/page/ranges/quote；
14. 所有引用由脚本自动校验可回切（校验失败即验收失败）。

### 场景 6：失败与恢复
15. 解析中途失败：无 `documents`/`chunks` 残留，`parsing_runs=failed`，可重试且不重复；
16. 同一任务重复执行幂等（task_runs.idempotency_key）；
17. 迁移 023→020 在临时集群通过；020→023 回滚通过（预检路径含"不兼容则中止"）。

### 通用
18. 既有 418 测试不退化；新增测试覆盖上述 1–17；
19. 无 A1/N1、无 021/022/024、无模型调用；
20. 交付报告含实际运行证据、哈希、before/after 指纹、失败项如实披露。

---

## 7. 交付物

1. 代码 commit（仅本切片范围）；
2. 迁移文件 023/020 + 回滚工件；
3. 新增测试与运行结果；
4. 运行证据（artifacts manifest、DB 行数、指纹变化）；
5. `docs/` 下的 G2-A 交付报告（含证据分级）；
6. 明确"未进入 B 批"的边界声明。

---

## 8. 时间与停止条件

- 预估 2–3 周（含迁移空跑、测试、真实样本跑通）；
- **停止条件**：任一验收项失败且 2 次修复无效 → 停止并报告，不扩大范围；
- 完成即停，等待 G2-A 验收；**不自动进入 B 批**。

---

## 9. 风险与已知限制

1. P1 单样本，不能外推中文 PDF 普遍能力（沿用 C1-2A 冻结结论）；
2. `documents` 约束替换/复合外键需真实迁移验证；当前 0 行降低风险但不等于零；
3. LIKE 检索仅验证链路，不代表检索质量（B 批再评）；
4. 简报为模板生成，不代表研究能力（C 批再评）；
5. 持久库写入需单独授权；测试优先临时集群。

---

## 10. 授权边界声明

> 本文件是 **G2-A 范围提案**，不代表 G1 已无条件通过，不代表 G2 或 A 批获得授权，也不代表 020/023 迁移已获执行授权。
>
> 需 ChatGPT 裁定并经独立审计后，方可进入实施。
