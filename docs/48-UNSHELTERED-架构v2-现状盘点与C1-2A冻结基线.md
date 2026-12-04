# UNSHELTERED 总体架构 v2 · 现状盘点与 C1-2A 冻结基线（架构草案输入）

> 性质：**输入材料**，不是目标架构设计。本文件只做三件事：
> ① 记录 C1-2A 冻结状态；② 盘点现有系统/接口/数据模型；③ 列八模块缺口与待评审问题。
> 目标架构、接口约束、数据边界、验收标准由 G1 阶段（评审方）确定。
> 本轮只读：数据库仅做 SELECT；未建代码、未改库、未迁移、未动冻结证据。

---

## 1. C1-2A 冻结记录

**状态：冻结通过**（评审结论 2026-12-04，基线 `080daea`）。

### 1.1 已验证能力（进入冻结基线）

| 能力 | 证据 |
|---|---|
| 文本提取与阅读顺序 | P1 两解析器 T1/T2 PASS；S1 六项 PASS |
| 表格识别与独立结构 | P1 两个真实表格 cells 精确一致；S1 表格隔离 |
| 页眉、页码、脚注分类 | P1 页眉/页码 8/8；脚注召回 10/10（PyMuPDF）、4/10+6 review（pdfplumber） |
| 跨页关系 | P1 T5 PASS；S2 链接正确 |
| 中文编号标题层级 | P1 T6 PASS（8/8，level 2/3） |
| 异常内容追踪与原文保全 | review_required.json（稳定 ID/定位/状态）；未覆盖行兜底 unresolved |
| 回归测试 | P1 / S1 / S2，两解析器；418 passed |

### 1.2 已知限制（冻结时随附）

1. P1 只有 **1 个**真实中文 PDF 样本（单栏）；
2. **真实多栏**中文 PDF 尚未覆盖（仅 S1 合成验证）；
3. pdfplumber 脚注召回 **4/10**，靠 review 清单兜底，不等于已解决；
4. review 清单存在页底正文噪声（宁可多复核，不误归类）；
5. 单样本通过**不能外推**为中文 PDF 普遍可用；
6. 真实版面规则（栏/脚注/标题）仍有样本级特化成分。

### 1.3 冻结后的规则

- 不再追加 B-9C/B-9D 式解析优化批次；
- 新真实材料问题先记录为"已知限制/缺陷案例"；
- 只有影响系统整体可用性、或有足够真实样本证明普遍性时，才重开对应能力；
- **不进入 C1-2B；不处理 A1/N1；不做表格类型数据库迁移。**

---

## 2. 现有系统盘点

### 2.1 代码结构（`src/unsheltered/`，19 个模块 ≈3.2k 行）

| 模块 | 职责 | 状态 |
|---|---|---|
| `cli.py` | 命令行入口 | 可用：migrate / status / config / health / inbox |
| `config.py` | 环境配置（POSTGRES_*、NAS_ROOT、APP_ENV 等） | 可用 |
| `db.py` | 连接与事务 | 可用 |
| `migrations.py` | 迁移执行器（校验和、拒改历史、单事务） | 可用，17 条已应用 |
| `errors.py` | 错误分类 | 可用 |
| `gateway.py` | 模型调用网关（重试/超时/错误分类/记账） | 已实现，真实调用受密钥门禁 |
| `providers/{base,deepseek,factory}.py` | 供应商适配 | DeepSeek 已实现 |
| `transport.py` | HTTP 传输层 | 可用 |
| `idempotency.py` | 幂等（作用域+请求指纹+DB 抢占） | 已实现 |
| `ledger.py` | 调用账本 | 已实现 |
| `pricing.py` | 价格与成本估算 | 已实现 |
| `modelconfig.py` | 模型/供应商配置 | 已实现 |
| `inbox.py` | INBOX 登记（内容寻址、五类异常、查重） | 已实现 |
| `vocab.py` | 词表/枚举同步 | 可用 |
| `__main__.py` | 模块入口 | 可用 |

### 2.2 数据模型（PostgreSQL 16 + pgvector，36 表 / 2 视图 / 20 枚举）

按域分组（当前行数）：

| 域 | 表 | 行数 |
|---|---|---|
| **资料** | `sources`(22 列)、`documents`(15 列)、`assets`、`asset_usages`、`rights_records` | 0 / 0 / 0 / 0 / 0 |
| **结构** | `chunks`(14 列)、`extraction_runs`、`extraction_run_calls` | 0 |
| **知识** | `knowledge_units`(19 列)、`claims`、`conclusions`、`conclusion_revisions`、`conclusion_evidence`、`hypotheses`、`relations`、`observations`、`topics`、`questions`、`knowledge_evidence` | 全部 0 |
| **研究产出** | `research_reports`、`validated_outputs`、`selections`、`scripts` | 0 |
| **模型** | `model_providers`、`model_prices`、`model_calls`(30 列)、`model_attempts`、`provider_usage`、`prompt_keys`、`prompt_versions`、`raw_response_access_log` | 1 / 6 / 2 / 2 / 0 / 0 / 0 / 0 |
| **预算** | `budget_periods`、`budget_reservations` | 0 |
| **治理** | `audit_log`、`schema_migrations`、`disciplines` | 2 / 17 / 160 |

视图：`active_knowledge_units`、`v_affected_knowledge_by_source_status`。
枚举覆盖：access/claim/confidence/evidence/freshness/knowledge_kind/observation/provenance/relation/review/rights/source/time/token/call_status/attempt_status/prompt_status/validation/reservation。

**关键约束/守卫**（已实现）：
- `documents.file_sha256` 唯一；内容寻址存储（`managed_storage/<sha256[:2]>/<sha256>`，只读 0444）；
- `provenance='ai'` 必须 born `ai_extracted`（M1 守卫）；
- 20 张表 `BEFORE TRUNCATE FOR EACH STATEMENT` 守卫；
- 5 类 INBOX 异常（DUPLICATE_SOURCE / DUPLICATE_FILE / MISSING_FILE / CORRUPT_BLOB / INVALID_METADATA）；
- 审核状态变化与 INBOX 登记写 `audit_log`；
- 迁移校验和（拒改历史文件，每文件单事务）。

### 2.3 迁移（17 条已应用，末条 018）

`001` 扩展 → `002` 枚举 → `003` 核心表 → `004` 个人核心 → `005` 研究 → `006` 权利 → `007` 触发器 → `008` 审计索引 → `009` 向量 → `010` 学科种子 → `011` 模型网关 → `012` 价格种子 → `013` 供应商用量 → `014` 幂等作用域 → `015` 研究管线（documents/chunks/extraction）→ `017` 审核守卫修复 → `018` 文件哈希唯一。

> `016`（015 回滚）已移出迁移目录，手工执行：`maintenance/rollback/016_rollback_015.sql`；`019` 为 018 回滚工件。

### 2.4 存储与产物

| 路径 | 内容 | 状态 |
|---|---|---|
| `managed_storage/` | 内容寻址 blob（只读） | 空（0 文件） |
| `inbox/` | 待登记文件 | 空 |
| `backups/` | 3 份 PostgreSQL dump | 最新 `unsheltered-20261203-175241.dump` |
| `artifacts/` | 解析运行产物（gitignored） | B-4/B-8/B-9A/B-9B/P1/S1/S2 |
| `env/control/` | 解析控制层（run_parse / normalize / chunking + config + rules） | v3（B-9B） |
| `env/evidence/` | 冻结证据（b4/b5/s1-gt/p1-gt/b9a/b9b） | 已入库 |
| `.parse-envs/` | 三个独立 venv（pymupdf / pdfplumber / docling 空） | 已建 |

### 2.5 解析子系统（C1-2A 成果）

- 独立 Python 3.12 venv：PyMuPDF 1.26.6、pdfplumber 0.11.11（Docling 隔离未启用）；
- 控制层：`run_parse.py`（环境钉死/输入 SHA 校验/raw 只读/图像采集）→ `normalize.py`（规则 v1）→ `chunking.py`（v3：三态栏判定/脚注联合/中文标题/结构状态/ranges 精确偏移）；
- 证据链：raw（0444）→ normalized → chunks，三级哈希；
- 回归：P1（真实，CC BY 4.0 fixture）+ S1/S2（合成）；
- 人工复核：`review_required.json`（稳定 ID、source_range、reason、review_status）。

### 2.6 测试与守卫

- 29 个测试文件 / **418 passed**；
- 数据库测试全部用 `pgserver` 临时集群；`tests/dbtest.py` 守卫要求 data_directory 为临时目录且库名不是 `unsheltered`；
- 迁移生命周期、静态模式、回滚工件、INBOX、网关、幂等、账本、定价、解析控制层、P1/S1/S2 均有覆盖。

---

## 3. 接口清单

| 接口 | 形式 | 说明 |
|---|---|---|
| CLI | `python -m unsheltered.cli {migrate,status,config,health,inbox}` | 运维与登记 |
| Python 内部 API | `gateway.call()`, `inbox.ingest()`, `ledger`, `idempotency`, `migrations.apply()` | 无 HTTP API |
| 数据库接口 | 36 表 + 2 视图 + 约束/触发器 | 应用通过 psycopg 直连（当前 postgres 超级用户） |
| 文件接口 | 内容寻址 blob、inbox 投递、artifacts 产物 | 无对象存储 |
| 解析接口 | `env/control/*.py` 命令行 | 仅本地，产 artifacts，不入库 |
| 模型接口 | DeepSeek HTTP（经 gateway） | 需要密钥；无真实调用记录 |

---

## 4. 已知限制（全量整合，供架构 v2 参考）

### 4.1 解析（C1-2A 冻结时随附）

见 §1.2 六条。

### 4.2 数据库与安全

| # | 限制 |
|---|---|
| 1 | 无数据库角色隔离，应用仍以 `postgres` 超级用户连接；GRANT 设计未实施（`docs/23`） |
| 2 | `reviewed_by` 只是字符串，不能证明操作者是真人 |
| 3 | 审计只覆盖审核状态变化与 INBOX 登记；解析、抽取等动作无审计 |
| 4 | 无应用层资料出境检查（仅文档约定） |
| 5 | `managed_storage` blob 未纳入数据库备份，缺独立备份策略 |
| 6 | `audit_log` 序列有空洞（id 3、4 为回滚探针），已在文档声明 |
| 7 | 部分旧表仍可 TRUNCATE（守卫覆盖 20 张，非全部） |
| 8 | 表格类型迁移暂缓：`chunks.kind` 只有 chapter/section/paragraph；解析产物的 table/subsection 只在 artifacts 中 |

### 4.3 环境与网络

| # | 限制 |
|---|---|
| 1 | Docker 从未在本机验证（无 Docker，Hub 不可达） |
| 2 | 官方 HuggingFace 不可达，Docling 模型来源无法验证 → Docling 隔离 |
| 3 | 部分开放源（csdata.org、data.gov.tw、EuropePMC）不可达；P1 通过 Zenodo 获得 |
| 4 | DeepSeek API 密钥未配置，真实调用不可用（历史仅 2 次冒烟） |

### 4.4 业务能力缺口

知识抽取、人工审核流、检索/重排、任务编排、Web/API、多用户、成本预算执行、A1/N1 真实材料——**均未开始**。

---

## 5. 架构 v2 八模块缺口盘点（只列问题，不做决策）

| # | 模块 | 现状 | 主要缺口 / 待评审问题 |
|---|---|---|---|
| 1 | **资料模型** | `sources`(22 列)+`documents` | 书籍/论文/新闻/报告/数据/视频的统一类型与必填字段；多版本与去重；`rights_records` 与 `access` 的联动；外部 ID（DOI/ISBN/URL）归一 |
| 2 | **结构模型** | `chunks`(14 列) + 解析产物（ranges/role/level/status） | artifacts 的 Structured 对象如何映射入库；`chunks` 缺 table/subsection/range/结构状态字段；Raw/Structured 边界；解析器版本与 run 追溯（`parsing_runs` 方案 A/B/C 未选） |
| 3 | **知识模型** | 19 张知识/研究表已建但空 | 概念/事实/论点/证据/推论/关系的本体与最小必填；`knowledge_units` 与 `claims/conclusions/relations` 的边界；AI 推断与原文证据的隔离；review_state 流转 |
| 4 | **检索架构** | pgvector 扩展与 embedding 列存在 | 全文（zhparser/pg_trgm?）、向量、混合、重排的 schema 与索引；chunk vs knowledge 两级检索；过滤（access/rights/discipline） |
| 5 | **模型架构** | gateway/ledger/pricing/idempotency 完整；prompt_versions 空 | 解析辅助/抽取/分析/生成四类调用的 prompt 版本与预算；多供应商与降级；成本上限执行（budget_reservations 未用） |
| 6 | **任务架构** | 无 job/queue；`extraction_runs` 仅知识抽取 | 导入→解析→抽取→索引→研究任务的编排、重试、幂等、进度与失败恢复；与 DB/文件系统的一致性 |
| 7 | **交互架构** | 无 API/Web | 资料管理、检索、研究产出的最小 API 与界面；权限与审计入口；人工复核工作流（review_required 的 UI 落点） |
| 8 | **运维架构** | dump 备份 + 恢复 SOP；日志基础 | 备份自动化与校验、blob 备份、监控/告警、权限与密钥管理、成本报表、故障处理 SOP |

---

## 6. 待评审的关键设计问题（供任务书引用）

1. 统一资料类型的枚举与最小必填集；视频/数据如何进 `sources`。
2. Raw / Structured / Knowledge 三层的**存取边界**：哪些入库、哪些只留 artifacts、哪些可重建。
3. Structured 对象类型（chapter/section/subsection/table/footnote/header/image）与数据库映射是否现在就统一，还是先落 artifacts。
4. 解析运行追溯选型：`parsing_runs` 独立表 + `chunks.parsing_run_id`（A）/ 复用 document 版本（B）/ 仅 document 关联（C）。
5. `chunks` 是否扩展 `kind`（table/subsection）与 `structure_status`、`ranges` 字段——需迁移审批。
6. 知识模型的本体与最小必填；AI 推断与人工确认的隔离字段。
7. 检索方案：pgvector 维度/索引类型、全文方案、混合重排、过滤与权限。
8. 模型预算：`budget_reservations` 如何与 `model_calls` 联动；超限行为。
9. 任务编排选型（DB 队列 / 外部队列 / 文件驱动）与幂等键设计。
10. API/Web 最小可用范围与鉴权方式。
11. 数据库角色与 GRANT（`docs/23` 设计未实施）的落地时点。
12. blob 备份与恢复策略（与 DB dump 的一致性）。
13. 审计覆盖范围扩展（解析/抽取/检索）。
14. 资料出境检查的应用层落点。
15. 真实材料准入（版权/许可门禁）与 review_required 的人工复核流程。

---

## 7. 建议的《设计冻结任务书》结构（G1 输入）

1. **目标与非目标**（v2 要解决什么、明确不做什么）；
2. **八模块设计**：每模块给数据模型/接口/状态机/验收标准；
3. **跨模块约束**：三层边界、ID 与版本、幂等、审计、权限、成本；
4. **迁移策略**：哪些需要新迁移（表格类型、parsing_runs、检索索引），哪些先 artifacts；
5. **实施批次**：按依赖排序的批次（建议先资料+结构入库，再知识+检索，再任务+交互）；
6. **验收与回归**：沿用现有 418 测试 + 新增架构级测试；P1/S1/S2 作为解析回归基线；
7. **边界**：A1/N1 准入条件、数据库变更审批、冻结证据保护。

---

## 8. 本轮边界声明

- 只读盘点：数据库仅 SELECT；未建表/改表/迁移；
- 未改 `src/`、`env/control/`、测试、冻结证据；
- 未读取 A1/N1；未引入 OCR/Docling；
- 未进入 C1-2B；
- 数据库指纹保持 `58998eb0aae9fe80e3760126e86f4fcc`，测试基线 418 passed。
