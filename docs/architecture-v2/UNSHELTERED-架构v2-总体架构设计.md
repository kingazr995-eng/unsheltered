# UNSHELTERED 总体架构 v2 · 总体架构设计

> 阶段：G1｜设计冻结
> 输入材料基线：`cea8be6`（`docs/48` 现状盘点）
> 设计包版本：`f38f9c2`（G1 原始）→ `4c9fddd`（G1-R1）→ 本轮 G1-R2
> 输入：`docs/48-UNSHELTERED-架构v2-现状盘点与C1-2A冻结基线.md`
> 性质：设计文档，**不含实现**；数据库变更均需后续迁移授权。
> 配套文档：数据模型（02）、接口与任务（03）、15 项决策（04）、迁移与路线（05）、冻结评审（06）。

---

## 1. 设计目标与原则

### 1.1 目标

从"一个能解析 PDF 的实验系统"升级为**能长期积累资料、组织知识、开展研究并生产内容**的系统。衡量标准是端到端场景（见 §8），不是表数量或功能清单。

### 1.2 五条原则

1. **三层边界不可跨越**：Raw 不可变；Structured 可重建、带版本；Knowledge 必须可回溯到 Structured/Raw。
2. **不确定就标不确定**：沿用 C1-2A 的 `structure_status` 与 `review_required` 机制，不允许强行归类。
3. **先契约后实现**：模块之间只通过文档化的接口与数据结构耦合，不共享数据库表写权限。
4. **渐进迁移**：不重建现有表；所有 schema 变更 forward-only + 回滚工件。
5. **预算与审计内建**：模型调用必须记账、受预算门禁；关键动作必须可审计。

### 1.3 非目标（本期明确不做）

- 不做 PDF 解析专项继续优化（C1-2A 已冻结）；
- 不处理 A1/N1（文件与书面许可未就绪）；
- 不引入 Agent 框架/外部队列/微服务；
- 不做多租户与公网部署；
- 不重建现有 36 张表。

---

## 2. 分层结构

```
┌─────────────────────────────────────────────────────────────┐
│ 交互层 (M7)   API / Web：资料、检索、知识、复核、研究、成本      │
├─────────────────────────────────────────────────────────────┤
│ 任务层 (M6)   task_runs / worker：ingest→parse→extract→index │
│               →research→produce，状态机 + 重试 + 幂等          │
├─────────────────────────────────────────────────────────────┤
│ 服务层        ingest / parse / structure / knowledge /        │
│               retrieval / model / ops（纯 Python，可测试）     │
├─────────────────────────────────────────────────────────────┤
│ 数据层        Raw: sources+source_files+blob                  │
│               Structured: parsing_runs→documents→chunks       │
│               Knowledge: knowledge_units/evidence/relations   │
│               Ops: model_calls/budget/audit/task_runs         │
└─────────────────────────────────────────────────────────────┘
```

**关键约束**：Web 不直接连数据库；任务层不直接写知识表（经服务层）；解析器不直接写 DB（经 `parse.persist_parse` 入库，`structure` 服务负责导出与复核视图）。

---

## 3. 三层数据边界（M2 核心）

| 层 | 实体 | 是否可变 | 入库 | 说明 |
|---|---|---|---|---|
| **Raw** | `sources`、`source_external_ids`、`source_files`、`rights_records`、`managed_storage` blob | 不可变（除元数据修正，留审计） | 是（blob 本身在文件系统） | 原始文件、来源、许可、采集信息 |
| **Structured** | `parsing_runs`、`documents`、`chunks`、`review_items` | 版本化，不覆盖旧版本 | 是 | 章节/段落/表格/页眉页脚/偏移/解析器版本/异常项 |
| **Knowledge** | `knowledge_units`、`knowledge_evidence`、`relations`、claims/conclusions/research_reports | 追加 + 版本，不物理覆盖 | 是 | 概念/事实/论点/证据/推论；必须引用 Structured 或 Raw 定位 |

**派生文件**（parse evidence：raw/normalized/chunks JSON）：以内容寻址方式存 `managed_storage`，由 `parsing_runs.evidence_manifest`（jsonb，文件→sha256）索引；**可重建，不视为数据库唯一真相**。

---

## 4. 八个模块的设计要点

### M1 资料模型
- 统一实体：`sources`（作品级）+ `source_files`（文件级）+ `source_external_ids`（标识级）。
- 通用字段：title/authors/year/language/access/rights/discipline/status/`metadata`(JSONB 类型专属)。
- 类型专属：书籍 page_count/isbn；论文 doi/url；视频 duration_seconds；数据 metadata.format。
- 去重：文件级 sha256 唯一；作品级按归一化外部 ID（DOI/ISBN/URL）匹配，冲突进 `review_items`。
- 详见《数据模型与关系设计》§2。

### M2 结构模型
- `parsing_runs`（一次解析尝试）→ `documents`（一次成功/部分成功的解析版本，1:1）→ `chunks`（结构对象）。
- `chunks` 新增：`obj_type`、`level`、`ranges`(jsonb 多区间)、`structure_status`、`table_data`(jsonb)；保留 `kind` 兼容旧消费方。
- `review_items` 持久化 C1-2A 的 `review_required.json`。
- 重新解析产生新 `documents.version`，旧版本保留；知识引用旧 chunk 时标记 `stale`。
- 详见《数据模型》§3。

### M3 知识模型
- 复用既有 6 类 `knowledge_kind` + 7 类 `relation_kind` + `knowledge_evidence`（stance：supports/refutes/context）。
- 最小必填：`statement`、`provenance`、`source_id`、(`chunk_id` 或 `locator`+`quote`)、`review_state`。
- AI 推断：`provenance='ai'` + `review_state='ai_extracted'`（已有 M1 守卫）；人工确认后 `reviewed/approved`。
- 不新增 Concept/Fact/Entity 独立表；用 `knowledge_units.kind` + `relations.kind` 表达，避免过早本体化。
- 详见《数据模型》§4。

### M4 检索
- 向量：`chunks.embedding`（新）与 `knowledge_units.embedding`（既有），pgvector HNSW。
- 词法：**`pg_trgm` 与 `zhparser` 当前不可用**（实测 `pg_available_extensions` 仅 vector）→ MVP 用"精确子串 LIKE + 向量 RRF 融合"，不假装有中文全文索引；后续 ops 批可评估安装 contrib。
- 重排：MVP 不做 cross-encoder；研究任务可选 LLM rerank，受预算门禁。
- 过滤：source_kind/年份/discipline/access；结果返回 document+chunks.ranges+source 定位。
- 详见《接口与任务契约》§6。

### M5 模型层
- 在 gateway 之上增加 `task_profiles`（任务→供应商/模型/参数/预算/prompt_key）。
- 预算：调用前 `budget_reservations` 预留，调用后 settle；超限返回 `budget_blocked`（已有 call_status）。
- 输出：prompt_versions.params 内 JSON Schema；gateway 调后经 `validated_outputs` 校验。
- 供应商不写死：`providers/` 适配，业务只依赖 `model.call(task, payload)`。
- 详见《接口与任务契约》§5。

### M6 任务编排
- **DB 队列**：`task_runs`（状态机 + 幂等键 + 重试 + heartbeat）+ CLI worker `FOR UPDATE SKIP LOCKED`；不引入 Redis/Celery。
- 任务类型：ingest/parse/extract/index/research/produce/backup/reindex。
- 失败语义：可重试错误→requeue（指数退避）；不可重试→failed；需人工→needs_review。
- 详见《接口与任务契约》§4。

### M7 交互
- FastAPI（JSON API）+ 轻量 Web；单用户本地部署，token+cookie；角色 admin/reviewer/viewer。
- 页面/接口覆盖：导入、资料列表/详情、解析状态、复核、检索、知识对象、证据链、研究任务、成本、健康。
- Web 只调 API；API 只调服务层。
- 详见《接口与任务契约》§7。

### M8 运维
- 备份 = PG dump + blob（NAS_ROOT）+ manifest + 一致性校验 + 恢复演练。
- 权限：`unsheltered_app`（最小权限）/`unsheltered_migrator` 分离，E 批落地。
- 审计扩展：parse/extract/index/review/api 动作统一写 `audit_log`。
- 出境检查：服务层 egress guard（access=restricted 禁外部模型）。
- 详见《接口与任务契约》§8。

---

## 5. 模块依赖（无循环）

```
M1 资料 ──→ M2 结构 ──→ M3 知识
   │            │           │
   └──────→ M6 任务 ←── M5 模型
                 │
                 ├──→ M4 检索（依赖 M1/M2/M3 的索引字段）
                 └──→ M7 交互（只经服务层）
M8 运维横切（备份/权限/审计/成本）
```

**禁止**：M3 反向写 M2；M4 反向写 M1；M7 绕过服务层；M5 业务化（不得在 gateway 内写业务逻辑）。

---

## 6. 关键状态机

| 实体 | 状态 |
|---|---|
| `parsing_runs.status` | queued → running → succeeded / partial / failed / canceled |
| `documents.status` | pending / parsed / partial / failed / **needs_review**（新增） |
| `chunks.structure_status` | confirmed / provisional / unresolved / review_required |
| `review_items.status` | pending / accepted / rejected / resolved |
| `task_runs.status` | queued → running → succeeded / partial / failed / canceled / needs_review |
| `knowledge_units.review_state` | draft / ai_extracted / reviewed / approved / rejected（既有） |

**不可逆规则**：approved → rejected 必须留 revision；Raw 层任何删除禁止（`deleted_at` 仅对元数据）。

---

## 7. 接口总览（详见 03）

| 调用方 → 被调用方 | 接口 |
|---|---|
| 任务层 → 服务层 | `ingest.*` / `parse.*` / `structure.*` / `knowledge.*` / `retrieval.*` / `model.*` / `ops.*` |
| 服务层 → gateway | `model.call(task_profile, messages, ...)` |
| Web → API | REST `/api/v1/*`（§7） |
| worker → 任务层 | `jobs.claim()` / `jobs.complete()` / `jobs.fail()` |

---

## 8. 端到端场景（架构最终约束）

1. **资料入库**：书/论文/新闻/报告/表格/视频 → 识别、去重、原始保存、元数据归一、解析任务、状态。
2. **结构化与追溯**：章节/段落/表格、原文定位、解析版本、异常复核入口、回到原始材料。
3. **跨资料检索**：研究问题 → 多类型资料、段落/表格/视频时间段、来源、定位、过滤比较。
4. **知识抽取**：概念/事实/论点/证据、原文与 AI 推断隔离、跨资料关联、冲突标记、证据链。
5. **研究报告**：拆解问题、检索、观点比较、证据不足识别、事实/推论/未知区分、带定位报告。
6. **故障恢复**：解析失败/模型失败/任务中断/重启 → 不重复写入、不丢原始、可恢复或明确失败、可追溯、备份可恢复。

每个场景的验收条件见《迁移与实施路线图》§6。

---

## 9. 与现有系统的兼容性

| 现有资产 | v2 处理 |
|---|---|
| `sources`(22 列) | 保留，新增 `published_at`/`collected_at`；`file_path` 标记 legacy |
| `documents` | 语义收窄为"解析版本"，新增 `parsing_run_id`/`source_file_id`；`parser` CHECK 扩展；current 唯一粒度改为 per source_file（需迁移） |
| `chunks` | 新增 5 列，`kind` 保留；迁移后新旧字段并存，逐步切换 |
| `knowledge_units` | 新增 `chunk_id`/`stale`/`merged_into`/`version` |
| `model_calls`/预算/账本 | 保留，新增 `task_id`/`budget_reservation_id` 关联 |
| `inbox`/内容寻址 | 保留，作为 ingest 的底层 |
| `env/control` 解析链 | 保留为 parse 服务的执行器，产物经 `parse.persist_parse` 入库（`structure` 负责导出/复核） |
| `assets` | **不是**原始文件表（视频脚本资产），不改造为 Raw 存储（差异记录见 06） |

---

## 10. 设计风险（摘要）

1. 三层边界若被实现阶段绕过，会重演"AI 总结覆盖原文"；靠服务层接口与测试约束。
2. `chunks.kind` 与 `obj_type` 并存有双写期，需一次性切换计划。
3. 中文词法检索能力受扩展限制，MVP 检索质量依赖向量 + 精确匹配。
4. 单机 DB 队列的吞吐上限；当前规模足够，超过时再评估外部队列。
5. 迁移批次多，需严格 forward-only + 回滚工件 + 每批验证。
