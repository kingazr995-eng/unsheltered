# UNSHELTERED · 全项目现状审计

> 审计对象：`~/projects/unsheltered`（后端系统）+ `~/UNSHELTERED`（Obsidian 知识库）
> 审计时间：2026-12-03 13:16 (Asia/Shanghai)
> 审计方式：只读。**未修改任何源代码、未执行迁移、未改动数据库内容、未安装/升级依赖、未改配置。**
>
> 证据标记约定：
> - `[CMD]` 命令与其真实输出
> - `[FILE]` 文件路径
> - `[DB]` 数据库查询结果
> - `[STATIC]` 解析文件文本得出（**非运行结果**）
> - `[HISTORY]` 历史记录中的结果，本次未复跑
> - `UNKNOWN` 无法验证，不推测
>
> **文件名冲突说明**：任务指定的文件名是 `docs/09-…`，但仓库已有 `docs/09-Phase2实施记录.md`。
> 本次按指定文件名新建，两文件同号并存。未擅自重命名已有文件。

---

## 1. 项目总览

| 项 | 事实 | 证据 |
|---|---|---|
| 仓库 | `~/projects/unsheltered`，git 仓库，分支 `main` | `[CMD] git branch --show-current → main` |
| 提交数 | 3 | `[CMD] git log --oneline → 7a2a9e5 / fe36bc5 / db6fac2` |
| 工作区 | 干净（0 处变更） | `[CMD] git status --short → 空` |
| 受版本控制文件 | 50 个 | `[CMD] git ls-files \| wc -l → 50` |
| 代码规模 | Python 2565 行 / SQL 1290 行 / Markdown 1411 行 / YAML 88 行 | `[CMD] git ls-files -z '*.py' \| xargs -0 cat \| wc -l` 等 |
| 另一侧系统 | `~/UNSHELTERED` Obsidian 库，93 个跟踪文件，4 次提交，工作区干净 | `[CMD] cd ~/UNSHELTERED && git log --oneline` |

**已具备的能力**：数据库 schema 与约束（Phase 1 完整，Phase 2 部分）、迁移执行器、配置校验、命令行工具。
**不具备的能力**：任何真实的模型调用、文档解析、检索、Embedding、研究工作流。

---

## 2. 项目目录结构

`[CMD] find . -not -path "./.venv*" -not -path "./.git*" …` 的真实输出（共 50 个受控文件）：

```
unsheltered/
├── .env.example            配置样例（无真实密钥；.env 不存在）
├── Dockerfile              Python 镜像，非 root          [STATIC] 未构建过
├── Makefile                make test/migrate/up          [STATIC]
├── docker-compose.yml      db(pgvector) + migrate        [STATIC] 未运行过
├── pytest.ini              测试配置
├── requirements.txt        运行期依赖（psycopg、PyYAML）
├── requirements-dev.txt    开发依赖（+ pytest、pgserver）
├── config/
│   ├── models.yaml         供应商/模型/超时/重试/预算/计价规则
│   └── holidays.yaml       节假日结构 —— 内容是空占位（data_complete=false）
├── migrations/             12 个 SQL 迁移，1290 行
├── scripts/
│   └── gen_seed_disciplines.py   从 Obsidian 词表生成 010
├── src/unsheltered/        8 个模块，898 行
│   ├── config.py           应用配置（DB + 运行环境）
│   ├── db.py               连接、事务、参数化查询
│   ├── migrations.py       迁移执行器（checksum + 幂等）
│   ├── modelconfig.py      Phase 2 配置加载与校验（409 行）
│   ├── vocab.py            枚举的 Python 镜像
│   ├── cli.py              migrate/status/config/health
│   └── __main__.py / __init__.py
├── tests/                  8 个文件，107 个用例
└── docs/                   9 份文档（01—09）
```

**区分：实际存在 / 占位 / 缺失**

| 类别 | 内容 |
|---|---|
| 实际可运行代码 | `src/` 全部 8 个模块、`scripts/` 1 个脚本、8 个测试文件 |
| 实际配置 | `config/models.yaml`（有效）、`requirements*.txt`、`pytest.ini`、`.env.example` |
| 占位内容 | `config/holidays.yaml` —— 只有结构，`years.2026.data_complete=false`、`dates=[]` |
| 声明但不存在 | `.env`（未创建，符合预期）、`data/`（已清理）、任何 `*.lock` |
| 文档写的但未验证 | `Dockerfile`、`docker-compose.yml` 从未执行 |

**最近修改情况** `[CMD] git log --shortstat`：

| 提交 | 时间 | 变更 |
|---|---|---|
| `7a2a9e5` | 2026-12-03 13:14:41 | 15 文件，+1940 −12 |
| `fe36bc5` | 2026-12-03 13:08:11 | 1 文件（设计文档），+355 |
| `db6fac2` | 2026-12-03 13:04:54 | 41 文件，+3274 |

---

## 3. 数据库现状

### 3.1 版本

| 项 | 值 | 证据 |
|---|---|---|
| PostgreSQL | **16.2**（aarch64-apple-darwin23.5.0） | `[DB] select version()` |
| pgvector | **0.6.2** | `[DB] select extversion from pg_extension where extname='vector'` |
| 来源 | pgserver 0.1.4 内置，**不是系统安装的 Postgres** | `[CMD] .venv/lib/.../pgserver/pginstall` |

### 3.2 数据库是否存在、状态如何

**关键事实：当前没有任何正在运行的数据库服务。**
`[CMD] ps aux | grep [p]ostgres → 无服务进程`

磁盘上仅存两个**测试遗留的临时集群**（在 `/var/folders/.../T/`），我复制一份后只读查询、查完即删副本，原件未动：

| 集群 | 内容 | 说明 |
|---|---|---|
| `cli-pg-lt2au3ci` | 已应用 10 个迁移 | 之前 CLI 演示留下的 |
| `cli-pg-tcs1nxxm` | `public` schema **无任何表** | 首次因 pgcrypto 失败留下的空集群 |

`[DB]`（在副本上执行，只读 SELECT）：

```
表（BASE TABLE）: 20
视图            : 1
索引            : 57
触发器          : 26（不含内部触发器）
约束            : CHECK 52 / FOREIGN KEY 18 / PRIMARY KEY 20 / UNIQUE 15
public 函数     : 45（其中约 37 个来自 pgvector 扩展）
枚举            : 13
迁移记录        : 001—010 共 10 条
```

### 3.3 迁移清单与执行事实

`[STATIC]` 文件解析结果（**不代表已执行**）：

| 迁移 | 行数 | 表 | 视图 | 索引 | 触发器 | 函数 | 枚举 |
|---|---|---|---|---|---|---|---|
| 001_extensions | 9 | 0 | 0 | 0 | 0 | 0 | 0 |
| 002_enums | 43 | 0 | 0 | 0 | 0 | 0 | 13 |
| 003_core_tables | 96 | 4 | 0 | 1 | 0 | 0 | 0 |
| 004_personal_core | 85 | 6 | 0 | 0 | 0 | 0 | 0 |
| 005_research | 77 | 4 | 0 | 0 | 0 | 0 | 0 |
| 006_rights | 42 | 3 | 0 | 0 | 0 | 0 | 0 |
| 007_triggers | 142 | 0 | 0 | 0 | 9 | 7 | 0 |
| 008_audit_indexes | 52 | 1 | 1 | 19 | 3 | 0 | 0 |
| 009_vectors | 19 | 0 | 0 | 2 | 0 | 0 | 0 |
| **010_seed_disciplines** | 204 | 1 | 0 | 0 | 4 | 1 | 0 |
| **011_model_gateway** | 494 | 10 | 0 | 11 | 9 | 9 | 7 |
| **012_seed_prices** | 27 | 0 | 0 | 0 | 0 | 0 | 0 |

**执行状态（这是本节最重要的结论）：**

| 迁移 | 文件存在 | 是否在任何一个存活数据库中执行过 | 证据 |
|---|---|---|---|
| 001—010 | 是 | **是** | `[DB] schema_migrations` 有 10 行 |
| 011 | 是 | **否** | 唯一存活的已迁移集群只有 001—010 |
| 012 | 是 | **否** | 同上 |

> 011/012 只在历次 `pytest` 的**临时库**里执行过，测试结束即销毁（conftest 里 `server.cleanup()`）。
> 因此"迁移文件存在"与"迁移已执行"**当前不一致**。这是事实，不是缺陷。

### 3.4 重点约束核查（逐条对应你的要求）

| 要求 | 实现位置 | 当前状态 | 证据 |
|---|---|---|---|
| 知识来源强制 | `knowledge_units.source_id` NOT NULL + `locator` NOT NULL 且合正则 | **已在真实库生效** | `[DB]` 表 20 张、约束 52 个 CHECK 中包含 `knowledge_units_locator_check` |
| 审核状态不可伪造 | `review_needs_reviewer`：reviewed/approved 必须有审核人+时间 | **已在真实库生效** | 同上 |
| 历史不可覆盖 | `forbid_hard_delete`（sources/units/conclusions/revisions）、`forbid_update`（revision 表） | **已在真实库生效** | `[DB]` 触发器 26 个 |
| 个人观察隔离 | 独立表 `observations / questions / hypotheses / conclusions` | **已在真实库生效** | `[DB]` 20 张表中有这 4 张 |
| AI 不得自审 | `forbid_ai_auto_approval`（provenance='ai' + approved 拒绝） | **仅文件，未执行** | `[STATIC]` 011 第 490 行附近 |
| 调用账本终态不可改 | `model_calls_finalize_only` | **仅文件，未执行** | `[STATIC]` 011 |
| 费用只能是估算 | `cost_basis` CHECK 只允许 `'price_sheet'`；无 `actual_cost` 列 | **仅文件，未执行** | `[STATIC]` 011 |
| 预算并发安全 | `reserve_budget` 单条 UPDATE + 行锁 | **仅文件，未执行** | `[STATIC]` 011 |

### 3.5 触发器 / 约束 / 函数清单（存活库实测）

`[DB]` 已生效的 26 个触发器按用途分类（名称来自 `pg_trigger`）：

- **禁止删除/修改**：`sources_no_delete`、`knowledge_units_no_delete`、`conclusions_no_delete`、`conclusion_revisions_no_delete`、`conclusion_revisions_immutable`、`audit_log_no_update`、`audit_log_no_delete`
- **审核留痕**：`knowledge_units_state_log`
- **业务门禁**：`claims_evidence_gate`、`scripts_approval_gate`、`asset_usage_license_gate`、`sources_discipline_guard`、`knowledge_units_discipline_guard`、`topics_discipline_guard`、`selections_discipline_guard`
- **时间戳**：11 个 `*_touch`（由 DO 循环动态创建）

**未生效（仅文件）**：`model_calls_finalize_trg`、`model_attempts_no_update/no_delete`、
`prompt_versions_immutable_trg`、`validated_outputs_purge_trg`、`raw_access_no_update/no_delete`、
`budget_reservation_transition_trg`、`knowledge_units_ai_approval_guard`。

---

## 4. 测试结果

### 4.1 本次实际运行（只跑不碰数据库的测试）

**约束冲突处理**：任务要求"不得执行数据库迁移"，而除 4 个文件外的测试都会启动临时库并执行迁移。
**我以约束 2 优先**，只运行这 4 个无副作用文件（未写 `.pytest_cache`，加 `-p no:cacheprovider`）：

`[CMD] pytest -p no:cacheprovider -q tests/test_config.py tests/test_model_config.py tests/test_schema_static.py tests/test_deploy_config.py`

```
.......................................                                  [100%]
39 passed in 0.28s
```

`[CMD] pytest -p no:cacheprovider --collect-only -q`

```
107 tests collected in 0.05s
```

### 4.2 分类汇总

| 类别 | 数量 | 本次状态 |
|---|---|---|
| 用例总数 | **107** | 收集成功 |
| 本次实际运行 | 39 | **39 通过，0 失败，0 跳过** |
| 需要数据库的用例 | **68** | **NOT_RUN**（运行会执行迁移，违反约束 2） |

`[CMD]` 各文件用例数：

| 文件 | 用例 | 需要 DB | 本次 |
|---|---|---|---|
| test_config.py | 5 | 否 | 已跑 ✅ |
| test_model_config.py | 19 | 否 | 已跑 ✅ |
| test_schema_static.py | 7 | 否 | 已跑 ✅ |
| test_deploy_config.py | 8 | 否 | 已跑 ✅ |
| test_db_constraints.py | 24 | 是 | NOT_RUN |
| test_phase2_schema.py | 37 | 是 | NOT_RUN |
| test_taxonomy_sync.py | 4 | 是 | NOT_RUN |
| test_migrations_lifecycle.py | 3 | 是 | NOT_RUN |

### 4.3 历史结果（非本次复跑，`[HISTORY]`）

`[FILE] docs/09-Phase2实施记录.md` 记录：`107 passed in 2.05s`（2026-12-03 13:14 前后）。
本次**未复现**该结果，仅作为历史参考，不作为当前证据。

### 4.4 覆盖的模块

- 有直接测试：`config.py`、`modelconfig.py`、`migrations.py`（DB 侧）、`db.py`（间接）
- 无直接测试：`cli.py`（只有手工跑过）、`vocab.py`（被 taxonomy 测试间接覆盖）

### 4.5 未覆盖的关键业务逻辑（明确缺口）

| 缺口 | 说明 |
|---|---|
| 真实 HTTP 调用 | 代码里**不存在**网络调用，自然没有测试 |
| 重试/退避/限流执行逻辑 | 只有 `RetryPolicy` 数据结构，没有执行代码 |
| 并发与幂等（应用层） | 数据库有唯一键，应用层未实现 |
| 加密与 30 天清理 | 未实现 |
| 中文全文检索效果 | 未实现（`simple` 配置对中文无效） |
| CLI 端到端 | 无自动化测试，仅手工执行过 |

---

## 5. Phase 2 实施现状

### 5.1 已存在的代码（本次实测）

| 模块 | 状态 | 证据 |
|---|---|---|
| Provider Config（`modelconfig.py`） | **已实现 + 已测试** | `[CMD] wc -l → 409 行`；19 个用例通过 |
| `config/models.yaml`、`config/holidays.yaml` | 已实现（节假日为占位） | `[FILE]` |
| 迁移 011（表/触发器/函数） | **文件存在，未执行** | `[STATIC]`；`[DB]` 无 011 记录 |
| 迁移 012（价格种子） | **文件存在，未执行** | 同上 |

### 5.2 尚未实现的功能（六个模块逐一核实）

`[CMD] grep -rln "class ModelGateway…" src/`

| 模块 | 结果 | 说明 |
|---|---|---|
| Model Gateway | **不存在** | 无任何 HTTP 调用代码 |
| Usage Ledger（写库代码） | **不存在** | 只有表结构（未执行） |
| Prompt Registry（代码） | **不存在** | 只有表结构（未执行） |
| Response Validator | **不存在** | — |
| Retry / RateLimit 执行 | **不存在** | `RetryPolicy` 仅为配置数据类 |
| Embedding Service | **不存在** | `[CMD] grep -li bge/embed src/ → 0` |

`[CMD]` 网络相关引用检查：`httpx` 0 处、`urllib.request`/`requests` 0 处、`chat/completions` 0 处。
**结论：Phase 2 目前只有配置层与数据库层，没有任何真实调用代码。**

### 5.3 检查项结论

| 检查 | 结果 | 证据 |
|---|---|---|
| migration 011 是否存在 | 存在（494 行） | `[STATIC]` |
| 011 是否执行 | **未在任何存活库执行** | `[DB] schema_migrations` 仅 001—010 |
| `.env.example` 模型配置 | `DEEPSEEK_MODEL=deepseek-flash`（第 19 行） | `[CMD] grep -n` |
| 旧模型标识 `deepseek-chat` | 仅出现在测试断言与文档说明中，**配置里已无** | `[CMD] grep -rn deepseek-chat → 4 处，均为说明性文本` |
| 是否有真实 API 调用测试 | **没有** | `[CMD] grep httpx/requests → 0` |
| API Key 是否泄漏 | 未发现真实密钥；`sk-` 字样 4 处均为测试假值与文档示例；`.env` 不存在、未被 git 跟踪 | `[CMD] grep -rln "sk-" → tests/test_config.py、tests/test_model_config.py、docs/08-Phase2设计.md` |

### 5.4 发现的配置不一致（重要）

**`DEEPSEEK_MODEL` 是一个"死变量"**：`.env.example` 里声明了它，但 `src/` 中**没有任何代码读取它**
（`[CMD] grep -rn "DEEPSEEK_MODEL" src/ → 0`）。模型名实际由 `config/models.yaml` 决定。
风险：使用者以为改 `.env` 就能换模型，实际无效。**需要二选一**（接上覆盖逻辑 / 从样例里删掉）。

### 5.5 设计文档与实际进度的偏差

`[FILE] docs/08-Phase2设计.md` 第 325—337 行的验收表，全部 13 项仍标"待做"。
但其中至少 4 项在步骤 1—3 后已部分成立（零硬编码模型名、配置校验、终态不可改、AI 永不自动审核）。
**文档未随实施更新**，若只读该表会低估实际进度、也看不出哪些是"文件已写但未执行"。

---

## 6. 开发环境

| 项 | 值 | 证据 |
|---|---|---|
| macOS | **26.6.2**（Build 25G83） | `[CMD] sw_vers` |
| 芯片 | **arm64**（Apple Silicon） | `[CMD] uname -m → arm64` |
| Python | **3.9.6**（系统 `/Library/Developer/CommandLineTools`，venv 同版本） | `[CMD] python3 -V` |
| pgserver | **0.1.4**（macOS arm64 wheel） | `[CMD] pip list` |
| PostgreSQL | **16.2**（pgserver 内置，非系统级） | `[DB] select version()` |
| pgvector | **0.6.2**（pgserver 内置） | `[DB] pg_extension` |
| Docker | **未安装** | `[CMD] command -v docker → 未安装` |
| Docker Hub | **不可达**（HTTP 000，6 秒超时） | `[CMD] curl registry-1.docker.io/v2/` |
| Homebrew | **未安装** | `[CMD] command -v brew → 未安装` |
| colima / podman | 未安装 | `[CMD]` |
| Node.js | v24.15.0（非本项目依赖） | `[CMD] node -v` |
| Git | 分支 `main`，3 次提交，工作区干净 | `[CMD] git` |
| 依赖锁定 | **无 lock 文件**，只有 `requirements*.txt` 的范围约束 | `[CMD] ls \| grep -i lock → 无` |
| 已安装依赖 | pgserver 0.1.4、psycopg/psycopg-binary 3.2.13、pytest 8.4.2、PyYAML 6.0.3 | `[CMD] pip list` |
| 已批准但未安装 | httpx、jsonschema、cryptography | `[CMD] pip list 无匹配；requirements 无声明` |

---

## 7. 各阶段完成度

评级定义：`NOT_STARTED` 无代码 / `DESIGNED` 有设计或表结构 / `IMPLEMENTED` 有可运行代码 / `TESTED` 有自动化测试并通过 / `VERIFIED` 在真实环境端到端验证。

| 功能 | 状态 | 依据 |
|---|---|---|
| 资料解析 | **NOT_STARTED** | `[CMD] grep docling/mineru/parse_pdf src/ → 0` |
| 知识提取 | **NOT_STARTED** | 无抽取代码；仅 `knowledge_units` 表结构存在 |
| 人工审核 | **NOT_STARTED** | 数据库有 `review_needs_reviewer` 约束（`[DB]` 已生效），但**没有任何审核流程代码或界面** |
| 本地 Embedding | **NOT_STARTED** | `[CMD] grep bge/embed src/ → 0`；`embedding` 列存在但从未写入 |
| 中文关键词检索 | **NOT_STARTED** | `to_tsvector('simple')` 索引已建（`[STATIC]` 009），中文分词未处理、无检索代码 |
| 混合检索 | **NOT_STARTED** | 无检索代码 |
| 证据包 | **NOT_STARTED** | `claims`/`conclusion_evidence` 表是设计级支撑，无生成代码 |
| 研究工作流 | **NOT_STARTED** | Prompt Registry / Gateway / 三工作流均无代码 |
| 内容生产 | **NOT_STARTED** | 无脚本/分镜生成代码（Obsidian 侧只有模板） |
| 反馈回流 | **NOT_STARTED** | 无发布/数据采集代码；`q07_DISTRIBUTION` 仅目录 |

**总体：数据库层走在最前面；应用层只有配置与迁移工具。**

---

## 8. 已知风险与技术债务

| # | 风险 | 严重度 | 证据 | 建议 |
|---|---|---|---|---|
| 1 | Docker 部署完全未验证，且 Docker Hub 不可达 | 高 | `[CMD] curl → 000`；`[STATIC]` compose 从未运行 | 在有 Docker 的机器上补验收（docs/06 第 6 节） |
| 2 | 无依赖锁定，构建不可复现 | 中 | `[CMD] 无 lock 文件` | 生成 `requirements.lock`（`pip freeze`） |
| 3 | `holidays.yaml` 是空占位 | 中 | `[FILE] data_complete: false` | 填官方通知；缺数据时计价按峰时（会高估） |
| 4 | `DEEPSEEK_MODEL` 是死变量 | 中 | `[CMD] grep src/ → 0` | 接上覆盖逻辑或删除 |
| 5 | 设计文档验收表已过期 | 中 | `[FILE] docs/08 第 325–337 行` | 实施时同步更新，标明"文件已写/已执行" |
| 6 | 011/012 从未在存活库执行 | 中 | `[DB] 仅 001—010` | 步骤 3 的"执行"目前只在临时库发生过，交付前需在持久库跑一次 |
| 7 | 011 在首次执行后被修改过（触发器拆分） | 低 | `[HISTORY] docs/09` | 已发布迁移不可改；当前未发布，需在首次正式部署前冻结 |
| 8 | 加密依赖未定（pgcrypto 在测试环境不可用） | 中 | `[CMD] 迁移 001 已移除 pgcrypto` | 需批准 `cryptography`，走应用层 AES-GCM |
| 9 | `RetryPolicy` 只是数据结构 | 中 | `[STATIC] modelconfig.py` | 易被误读为"已有重试"；实现前明确标注 |
| 10 | 中文全文检索实际不可用 | 低 | `[STATIC] 009 用 simple 配置` | Phase 4 引入 zhparser/pg_bigm |
| 11 | 测试数 68/107 依赖数据库，无法随时全跑 | 低 | `[TEST] 收集结果` | 保持现状（临时库），但要在 CI 里允许启动 |

---

## 9. 与原始架构设计的偏差

| 原始设计 | 实际 | 性质 |
|---|---|---|
| Docker Compose + pgvector 镜像部署 | 配置已写，**从未运行**；验证用 pgserver | 未验证，非偏差 |
| Dify / n8n 编排 | 完全未开始，无任何代码 | 延后（Phase 5/6） |
| "创建迁移 011" | 实际是 011（schema）+ **012（价格种子）** | 合理拆分，需知悉 |
| 设计文档规定实施顺序（pricing 先行） | 实际按你的指令：config → migration → tests | 服从指令，文档未同步 |
| `.env` 可覆盖模型名 | 代码不读该变量 | **不一致**（见 5.4） |
| Phase 1 曾硬编码 `DEEPSEEK_*` | 步骤 1 已移除 | 已修正，有记录 |
| 价格两档 | 六档（3 token 类型 × 2 时段） | 按官方事实修正 |
| 文档 `docs/09` 编号 | 本次审计文件与 `09-Phase2实施记录.md` 同号 | 需你决定是否重命名 |

---

## 10. 下一阶段建议

**按优先级排列，均不含本次已越界的动作：**

1. **先冻结 011/012**：在一个持久数据库（或 Docker）上真实执行一次，并把输出记入 `docs/09`。
   现在"文件有、库没有"的状态会在下一步实现 Gateway 时暴露（表不存在，代码跑不起来）。
2. **补 2026 节假日数据**：这是计价模块的前置输入；空占位会导致费用估算偏高。
3. **批准 `cryptography`**：否则原始响应加密（审批项 7）无法实现。
4. **解决 `DEEPSEEK_MODEL` 死变量**：接上覆盖逻辑，或从 `.env.example` 删除。
5. **生成依赖锁文件**：`pip freeze > requirements.lock`，让构建可复现。
6. **更新设计文档验收表**：把"待做"改成三态（文件已写 / 已执行 / 已验证），避免误读。
7. 然后才进入 **步骤 4 Model Gateway**（依赖：`modelconfig` ✅、`model_calls` 表需先真实建好）。

**不建议现在做的事**：资料解析、Embedding、检索——它们依赖 Gateway 与审核流先跑通；
提前做会重演"系统很大、作品为零"的老问题。

---

## 附：本次审计的执行边界说明

| 约束 | 是否遵守 | 说明 |
|---|---|---|
| 不修改源代码 | ✅ | 唯一新增是本文档 |
| 不执行数据库迁移 | ✅ | 68 个需要数据库的测试未运行 |
| 不修改数据库内容 | ✅ | 只在**复制出来**的临时集群上执行只读 SELECT，查完删除副本，原件未动 |
| 不安装/升级依赖 | ✅ | 未执行任何 pip install/upgrade |
| 不改环境变量/配置 | ✅ | 未写 `.env`，未改 `models.yaml`/`holidays.yaml` |
| 不输出密钥 | ✅ | 只报告"是否存在/是否被跟踪"，未打印任何值 |
| 不把静态检查当运行结果 | ✅ | 全文以 `[STATIC]` / `[DB]` / `[CMD]` / `[HISTORY]` 区分 |
| 不把计划当已完成 | ✅ | 第 7 节全部为 NOT_STARTED，并注明仅为表结构 |
| 无法验证的标 UNKNOWN | ✅ | 见 §4.3（未复跑历史测试）、§6（Docker 相关） |
