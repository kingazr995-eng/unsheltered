# UNSHELTERED 总体架构 v2 · 15 项设计决策记录

> 阶段：G1｜设计冻结
> 输入材料基线：`cea8be6`；设计包版本：`f38f9c2`（G1 原始）→ `4c9fddd`（G1-R1）→ 本轮 G1-R2
> 原始编号与原文保留自 `docs/48` §6，不改写问题；决策状态：**已决策 / 待验证 / 可延后**。
> 本轮只决策，不执行迁移、不写业务代码。

---

## 1. 决策总表

| # | 原始问题（docs/48 原文，保留） | 涉及模块 | 推荐方案 | 冻结状态 |
|---|---|---|---|---|
| 1 | 统一资料类型的枚举与最小必填集；视频/数据如何进 `sources`。 | M1 | 沿用 `source_kind` 6 类 + `metadata` JSONB 类型专属 + `source_external_ids`；最小必填按类型校验 | **已决策** |
| 2 | Raw / Structured / Knowledge 三层的**存取边界**：哪些入库、哪些只留 artifacts、哪些可重建。 | M2/M3 | Raw=文件+来源+许可入库；Structured=结构对象入库、解析原始输出存内容寻址 artifacts 可重建；Knowledge=对象+证据链入库 | **已决策** |
| 3 | Structured 对象类型（chapter/section/subsection/table/footnote/header/image）与数据库映射是否现在就统一，还是先落 artifacts。 | M2 | 现在就统一入库：`chunks.obj_type/level/ranges/structure_status/table_data`；artifacts 并存作证据 | **已决策** |
| 4 | 解析运行追溯选型：`parsing_runs` 独立表 + `chunks.parsing_run_id`（A）/ 复用 document 版本（B）/ 仅 document 关联（C）。 | M2 | **A 的变体**：独立 `parsing_runs` + `documents.parsing_run_id`（1:1）；chunks 经 documents 关联，避免直接加 chunks 外键 | **已决策** |
| 5 | `chunks` 是否扩展 `kind`（table/subsection）与 `structure_status`、`ranges` 字段——需迁移审批。 | M2 | 扩展：新增 `obj_type/level/ranges/structure_status/table_data`；`kind` 保持不变作兼容 | **已决策（迁移待批）** |
| 6 | 知识模型的本体与最小必填；AI 推断与人工确认的隔离字段。 | M3 | 复用 `knowledge_units`(6 类)+`relations`(7 类)+`knowledge_evidence`；不新增本体表；加 `chunk_id/stale/merged_into/version` | **已决策** |
| 7 | 检索方案：pgvector 维度/索引类型、全文方案、混合重排、过滤与权限。 | M4 | pgvector HNSW + 精确 LIKE 词法 + RRF 融合；中文全文因无 pg_trgm/zhparser 暂缺；重排默认关 | **待验证**（扩展可用性/embedding 模型/维度） |
| 8 | 模型预算：`budget_reservations` 如何与 `model_calls` 联动；超限行为。 | M5 | 调前 reserve、调后 settle；`model_calls.budget_reservation_id`；超限 `budget_blocked` 不发起调用 | **已决策** |
| 9 | 任务编排选型（DB 队列 / 外部队列 / 文件驱动）与幂等键设计。 | M6 | DB 队列 `task_runs` + CLI worker `FOR UPDATE SKIP LOCKED`；幂等键 `type:key:input_sha` | **已决策** |
| 10 | API/Web 最小可用范围与鉴权方式。 | M7 | FastAPI JSON API + 轻量 Web；本地单用户 token→cookie；角色 admin/reviewer/viewer | **已决策（D 批实施）** |
| 11 | 数据库角色与 GRANT（`docs/23` 设计未实施）的落地时点。 | M8 | `unsheltered_app` / `unsheltered_migrator` 分离；**E 批**落地 | **可延后**（G2 结束前必须） |
| 12 | blob 备份与恢复策略（与 DB dump 的一致性）。 | M8 | PG dump + blob rsync + manifest(sha256) + 一致性校验 + 恢复演练；E 批自动化 | **可延后**（数据积累前必须） |
| 13 | 审计覆盖范围扩展（解析/抽取/检索）。 | M8 | 服务层统一写 `audit_log`，动作命名见数据模型 §5.4；随各批生效 | **已决策** |
| 14 | 资料出境检查的应用层落点。 | M5/M8 | `model.call` 内 egress guard：`access=restricted` 禁止外部 provider；A/B 起生效 | **已决策** |
| 15 | 真实材料准入（版权/许可门禁）与 review_required 的人工复核流程。 | M1/M7 | `rights_license`+`rights_records` 门禁；`review_items` 表 + API 复核；导出 JSON 兼容 | **已决策（流程）；A1/N1 待授权** |

---

## 2. 逐项决策

### 决策 1｜资料类型与最小必填

- **现状**：`source_kind` 已含 book/paper/report/video/news/data；`sources` 有 isbn/doi/url/duration/page_count/metadata；无统一外部 ID 表；`file_path` 为单文件。
- **候选**：A. 只用 `sources` + JSONB；B. 拆 6 张类型表；C. 统一 `sources` + `source_external_ids` + `source_files`。
- **推荐 C**。理由：类型专属字段差异大但通用字段稳定；拆表会导致跨类型检索困难；外部 ID 需要唯一约束，JSONB 无法表达。
- **代价**：新增 2 表；ingest 服务需按类型校验。
- **依赖**：无。

### 决策 2｜三层存取边界

- **现状**：C1-2A 产物在 artifacts，DB 中 documents/chunks 为空；知识表空。
- **候选**：A. 全部入库（含解析原始 JSON）；B. 全部只留 artifacts；C. 结构对象入库、解析原始输出存内容寻址 artifacts。
- **推荐 C**。理由：结构对象要检索/引用/复核；原始解析输出大且可重建，入库会撑大 DB 并阻碍多解析器版本。
- **代价**：需要 evidence_manifest 索引与一致性校验。
- **依赖**：决策 4/5。

### 决策 3｜Structured 对象类型统一

- **现状**：C1-2A 输出已含 obj_type/level/ranges/structure_status/table_data（artifacts）；DB `chunks` 只有 kind/body/char/page/locator。
- **候选**：A. 先落 artifacts，后续再统一；B. 现在统一入库。
- **推荐 B**。理由：知识证据要引用结构对象；先 artifacts 后再迁移会二次改造证据链。
- **代价**：迁移 020 加 5 列；双写期。
- **依赖**：2、4、5。

### 决策 4｜解析运行追溯

- **现状**：`documents` 有 parser/parser_version/version/is_current；无 parsing_runs；chunks 无 run 关联。
- **候选**：A. `parsing_runs` + `chunks.parsing_run_id`；B. 复用 document 版本；C. 仅 document 关联。
- **推荐 A 变体**：`parsing_runs` 独立表 + `documents.parsing_run_id`（1:1），chunks 经 documents 关联。
- **理由**：run 记录尝试（含失败），document 只记录成功/部分成功版本；chunks 加外键会造成大量冗余且解析产物已是 document 级。
- **代价**：documents 加 `parsing_run_id`/`source_file_id` + 新表；重解析生成新版本。
- **粒度（审计整改 AUD-02B）**：`documents.version` 与 `is_current` 均按 **source_file** 维度；source 级"当前版本"由 API 派生，不设数据库唯一约束。
- **依赖**：5。

### 决策 5｜chunks 扩展

- **现状**：kind CHECK 仅 chapter/section/paragraph；无 ranges/结构状态/表格数据/embedding。
- **候选**：A. 扩 kind 枚举；B. 新增 obj_type 维度，kind 保留；C. 新表 structured_objects。
- **推荐 B**。理由：kind 被旧消费方使用；obj_type 表达角色更准确；新表会让 chunks 与结构对象分裂。
- **代价**：迁移 020；双写期映射表（见数据模型 §3.3）。
- **依赖**：2、4。

### 决策 6｜知识本体与最小必填

- **现状**：`knowledge_units` 19 列（kind 6 类、provenance、review_state、locator、quote、embedding）；`relations` 7 类；`knowledge_evidence` 含 chunk_id/stance/locator/quote。
- **候选**：A. 新建 Concept/Fact/Entity/Inference 表；B. 复用现有表 + 加列；C. 图数据库。
- **推荐 B**。理由：6 类 kind + 7 类 relation 已覆盖 MVP；图数据库引入维护成本且当前单机；先验证本体使用频率。
- **代价**：knowledge_units 加 4 列；证据校验在服务层。
- **依赖**：2、3。

### 决策 7｜检索方案

- **现状**：pgvector 已装；`knowledge_units.embedding` 有；`chunks` 无 embedding；**pg_trgm/zhparser 不可用**（实测）。
- **候选**：A. 纯向量；B. 向量 + 精确 LIKE；C. 引入外部搜索引擎（ES/Meilisearch）。
- **推荐 B（MVP）**：向量 HNSW + 精确子串 + RRF；中文全文索引暂缺，作为已知限制；后续 ops 批可评估安装 contrib。
- **待验证**：embedding 模型与维度（当前 `knowledge_units.embedding` 已为 `vector(1024)`，`chunks.embedding` 需与之对齐或独立空间）、中文分词方案、HNSW 参数。
- **阻断条件（审计整改）**：embedding 模型与维度必须在 **022 启动前**以书面决策定稿；定稿前**禁止启动 022 迁移与任何向量结构实施**（含 `chunks.embedding` 列/HNSW 索引）。若模型维度不等于现有 1024，022 需同时包含 `knowledge_units.embedding` 的类型调整方案（当前该表 0 行，风险低）。
- **代价**：chunks 加 embedding 列 + 索引；检索质量部分受限。
- **依赖**：3、5。

### 决策 8｜预算联动

- **现状**：`budget_periods`（cap/reserved/spent）、`budget_reservations`（held/consumed/released）、`model_calls` 有 cost；无关联。
- **候选**：A. 事后统计；B. 调前预留+调后结算。
- **推荐 B**。理由：避免超支；`budget_blocked` 枚举已存在。
- **代价**：model_calls 加 1 列；gateway 增加预算钩子。
- **依赖**：9（task_id 归属）。

### 决策 9｜任务编排

- **现状**：无任务表；CLI 单命令；extraction_runs 只记录抽取。
- **候选**：A. DB 队列；B. Redis/Celery；C. 文件驱动。
- **推荐 A**。理由：单机、规模小、事务一致、无新增运维组件；`FOR UPDATE SKIP LOCKED` 足够。
- **代价**：task_runs/task_profiles 两表；worker 单进程。
- **依赖**：无（schema 在 A 批）。

### 决策 10｜API/Web

- **现状**：无 API/Web；服务以 CLI 为主。
- **候选**：A. FastAPI + 轻量 Web；B. 纯 CLI 继续；C. 直接上 React SPA。
- **推荐 A**。理由：最小可用、易测；Web 只调 API。
- **代价**：新增依赖与前端目录（实施时审批）。
- **依赖**：1–9。

### 决策 11｜数据库角色与 GRANT

- **现状**：应用以 postgres 超级用户连接；docs/23 有设计未实施。
- **候选**：A. 立即实施；B. E 批实施。
- **推荐 B**。理由：当前单机开发；角色切换会影响迁移/测试，需独立验证批次。
- **可延后条件**：G2 功能批次完成前必须落地；在此之前不得对外暴露 API。
- **依赖**：E 批。

### 决策 12｜blob 备份与恢复

- **现状**：3 份 dump；`managed_storage` 空；无 blob 备份/一致性校验。
- **候选**：A. 仅 PG dump；B. PG dump + blob manifest + 校验 + 演练。
- **推荐 B**。理由：数据库备份 ≠ 系统备份。
- **可延后条件**：在真实资料入库（A 批）完成后、数据不可重建前必须落地。
- **依赖**：A 批产生 blob。

### 决策 13｜审计扩展

- **现状**：审计仅审核状态变化 + inbox 登记。
- **推荐**：服务层统一 `ops.audit`；动作命名表见数据模型 §5.4；各批随实现。
- **代价**：少量写入开销。

### 决策 14｜出境检查

- **现状**：无应用层检查；仅文档约定。
- **推荐**：`model.call` 内 egress guard；读取输入引用的 source.access；restricted 禁外部 provider；记录阻断审计。
- **依赖**：1（access/rights）。

### 决策 15｜准入与复核

- **现状**：`rights_license/rights_records` 存在；C1-2A 有 review_required.json。
- **推荐**：准入门禁在 ingest 服务（unknown 许可→`research_only`/`restricted` + 审计）；review_items 入库 + API 复核；JSON 作为兼容导出。
- **A1/N1**：材料授权未解决，**保持阻断**；不在本设计授权范围内。

---

## 3. 决策依赖图

```
1 ─→ 14
2 ─→ 3 ─→ 5 ─→ 4 ─→ 8（经 9）
2 ─→ 6
3,5 ─→ 7
9 ─→ 8
1,2,3,6 ─→ 10
11,12 独立（E 批）
13 横切
15 依赖 1 + 6 + 10
```

**禁止的循环**：6（知识）不得依赖 4（run）的运行时状态；改为引用 document/chunks 快照。

---

## 4. 未决与待验证清单

| 项 | 状态 | 需要什么才能冻结 |
|---|---|---|
| 检索扩展（pg_trgm/zhparser）可用性 | 待验证 | ops 评估 contrib 安装可行性；不可用则维持 LIKE+向量 |
| embedding 模型与维度 | 待验证 | 选定供应商/本地模型后定维度与 HNSW 参数 |
| 中文分词/全文方案 | 待验证 | 同上；否则列入已知限制 |
| task runner 并发模型 | 已决策（单 worker） | 规模增长后复评 |
| A1/N1 准入 | 待授权（外部） | 文件 + 书面许可；不影响架构冻结 |
