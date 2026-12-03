# Phase 2 前置工程验收

> 任务：Persistent Database Baseline & Configuration Stabilization
> 执行时间：2026-12-03 13:20—13:35 (Asia/Shanghai)
> 环境：macOS 26.6.2 / arm64 / Python 3.9.6 / PostgreSQL 16.2 / pgvector 0.6.2
>
> 本阶段**没有开发 Model Gateway**，没有新增业务功能。
> 所有数字均为本次真实执行的输出；无法验证的项标明 UNKNOWN。

---

## 1. 两个原始集群的对比

原件路径（**全程未修改、未删除**）：
`/var/folders/3r/d0mcml9n1_j5zxd_slyc75cr0000gn/T/cli-pg-lt2au3ci`
`/var/folders/3r/d0mcml9n1_j5zxd_slyc75cr0000gn/T/cli-pg-tcs1nxxm`

审计方式：`cp -R` 到 `/tmp` 后只读查询，查完删除副本。

| 维度 | 集群 A `cli-pg-lt2au3ci` | 集群 B `cli-pg-tcs1nxxm` |
|---|---|---|
| PG 版本 | 16.2 | 16.2 |
| pgvector | **0.6.2** | **未安装** |
| schema_migrations | 存在，**10 条**（最后 010） | **表不存在** |
| BASE TABLE | **20** | **0** |
| 视图 / 索引 / 触发器 / 枚举 | 1 / 57 / 26 / 13 | 0 / 0 / 0 / 0 |
| 基础数据 | disciplines **160 行**；sources、knowledge_units 均为 0 | 无 |
| 成因（推断，标注为推断） | 之前 CLI 演示留下的可用库 | 首次迁移因 `pgcrypto` 不存在而失败，只留下空集群 |

**差异影响**：B 没有任何可用内容，也无法作为基线（连向量扩展都没有）。
**结论**：A 是唯一候选。**没有"二选一"的余地，因此不存在我自作主张挑一个的问题。**

## 2. 选择基线的理由

1. B 为空且缺 pgvector —— 无法承载 Phase 1 已验收的结构；
2. A 的 10 条迁移记录、20 张表、160 条学科数据与 Phase 1 验收时一致；
3. A 中没有业务数据（sources / knowledge_units 均为 0），不含任何私人或项目内容，适合作为干净基线。

**未做的事**：没有合并两个集群，没有用 B 覆盖 A，没有删除任何一个原件。

## 3. 备份与恢复验证

**备份**（在副本上执行，原件不动）：

```
pg_dump -Fc -d postgres → backups/baseline-001-010-20261203.dump
大小        : 77,372 字节
SHA-256     : fb9b10d848779429f6edaadc392eec7101b267b28d10939dab958b09ad9df764
TOC 条目    : 178（归档头） / 173 个可恢复对象
```

**恢复验证**：恢复到**新建的独立集群**的 `unsheltered` 库，逐项比对：

| 项 | 源集群 A | 恢复后 | 一致 |
|---|---|---|---|
| BASE TABLE | 20 | 20 | ✅ |
| 视图 | 1 | 1 | ✅ |
| 索引 | 57 | 57 | ✅ |
| 触发器 | 26 | 26 | ✅ |
| 枚举 | 13 | 13 | ✅ |
| disciplines 行数 | 160 | 160 | ✅ |
| 迁移记录 | 10 | 10（最后 010） | ✅ |

**恢复后的库就是持久开发数据库**（见第 4 节）。

## 4. 持久开发数据库的实际信息

| 项 | 值 |
|---|---|
| 集群目录 | `~/projects/unsheltered/data/devdb`（已被 `.gitignore` 排除） |
| 连接 | `host=127.0.0.1 port=55432 dbname=unsheltered user=postgres`（本地 trust，无密码） |
| socket | `~/projects/unsheltered/data/devdb` |
| 管理脚本 | `python3 scripts/devdb.py {init,start,stop,status,dsn,backup,restore,createdb,sql,psql}` |
| 守护方式 | `pg_ctl start` 独立守护进程（**不是** pgserver 的进程内实例） |
| 当前状态 | **运行中** |

为什么不用 pgserver 的 `get_server()`：它把 postgres 挂在自己的进程下，脚本退出服务即停——
残留集群正是这么产生的。持久库必须独立守护，所以改用了 `pg_ctl`。

## 5. 迁移 011 / 012 执行记录

**执行前检查**

| 检查项 | 结果 |
|---|---|
| 顺序 | 按文件名排序：…010 → 011 → 012，符合依赖 |
| 011 依赖的 Phase 1 对象 | `forbid_update`/`forbid_hard_delete`(007)、`audit_log`(008)、`knowledge_units`(003)、`access_level`(002) 均已存在 |
| 重复执行保护 | 依赖执行器的 `schema_migrations` + SHA-256；011 内有 17 个 `CREATE TYPE/TABLE` 无 `IF NOT EXISTS`，因此**绝不能被重复执行** |
| 失败处理 | 每个文件一个事务（autocommit=True + 显式 BEGIN/COMMIT），失败即回滚该文件，不留半截 |

**执行输出**

```
  [已应用] 001 … 010
  [  --  ] 011_model_gateway.sql
  [  --  ] 012_seed_prices.sql
  应用 011_model_gateway.sql（29 ms）
  应用 012_seed_prices.sql（1 ms）
完成，本次执行 2 个迁移

# 再跑一次
完成，本次执行 0 个迁移        ← 幂等成立
```

**迁移记录（真实查询）**

```
 version                  | has_checksum | duration_ms
--------------------------+--------------+-------------
 012_seed_prices.sql      | t            |           1
 011_model_gateway.sql    | t            |          28
 010_seed_disciplines.sql | t            |           3
```

## 6. 迁移后的结构核验

`[DB]` 持久库实测：

| 项 | 迁移前 | 迁移后 | 增量 |
|---|---|---|---|
| BASE TABLE | 20 | **30** | +10 |
| 视图 | 1 | 1 | 0 |
| 索引 | 57 | **83** | +26 |
| 触发器 | 26 | **35** | +9 |
| 枚举 | 13 | **20** | +7 |
| 迁移 | 10 | **12** | +2 |

011 的 10 张表全部存在：`model_providers / model_prices / prompt_keys / prompt_versions /
model_calls / model_attempts / validated_outputs / raw_response_access_log /
budget_periods / budget_reservations`。
`prompt_one_active_idx`（同 key 仅一个 active）已建立。
价格表 6 行，`price_version=2026-12-official-docs`，`source_url` 指向官方定价页。

**约束真实性验证（不是看对象是否存在，而是跑完整场景）**

第一次做的探针有**假通过**（每个探针独立回滚，导致"终态后修改"作用在空行上、UPDATE 0 行也算成功）。
已重做为**单事务内完整场景**，8/8 通过：

| 场景 | 期望 | 实际 |
|---|---|---|
| 终态后再次修改 | 拒绝 | ✅ 拒绝（已是终态） |
| 物理删除资料 | 拒绝 | ✅ 拒绝（禁止物理删除） |
| AI 产出标为 approved | 拒绝 | ✅ 拒绝 |
| 事实断言无证据 | 拒绝 | ✅ 拒绝（fact_needs_unit） |
| 第 5 类素材进剪辑（完整链路） | 拒绝 | ✅ 拒绝 |
| prompt 正文被修改 | 拒绝 | ✅ 拒绝 |
| 预算超限 | 拒绝 | ✅ 拒绝（budget_exceeded） |
| 正常链路：选题→审核→脚本 | **通过** | ✅ 通过（正向对照） |

全部在事务内执行后 `ROLLBACK`，持久库中 `model_calls=0`、`budget_periods=0`，未留测试数据。

## 7. 68 个数据库测试的实际结果

**本次重新运行，不计历史结果。**

```
$ pytest -q
116 passed in 2.14s
```

| 项 | 数值 |
|---|---|
| 收集用例 | **116**（比审计时多 9 个：本轮新增配置冲突测试） |
| 通过 | **116** |
| 失败 | **0** |
| 跳过 | **0** |
| 其中数据库相关 | **68**（test_db_constraints 24 + test_phase2_schema 37 + test_taxonomy_sync 4 + test_migrations_lifecycle 3） |

**测试没有连错库的证据**（两重）：

1. 源码：`tests/conftest.py` 用 `tempfile.mkdtemp(prefix="unsheltered-pg-")` 建临时集群，
   并通过 `os.environ` 覆盖连接参数；`load_settings(dotenv_path=".env.nonexistent")` 避免读到真实 `.env`。
2. 指纹对比：测试前后对持久库做全量指纹（库列表 + 12 条迁移 + 30 张表行数）：

```
测试前 指纹 7eb880a2966b97cd7940d83e074616b6  表行数合计 182
测试后 指纹 7eb880a2966b97cd7940d83e074616b6  表行数合计 182
✅ 一致 —— 持久库未被测试修改
```

## 8. 模型配置变更

**问题**：`DEEPSEEK_MODEL` 是死变量（`.env.example` 声明、代码从不读取），改它看似换模型实则无效。

**定案**

| 项 | 决定 |
|---|---|
| 唯一权威来源 | `config/models.yaml` 的 `active: {provider, model}` |
| 环境变量覆盖权 | **有，但受限**：`UNSHELTERED_MODEL`（可选 `UNSHELTERED_MODEL_PROVIDER`）只能选择**已声明**的模型 |
| 非法覆盖 | 报错并列出可用模型，**不回退** |
| 弃用变量 | `active.deprecated_env` 列出（含 `DEEPSEEK_MODEL`），出现即报错；变量名写在配置里，不放代码 |
| 已批准模型 ID | `deepseek-flash`（配置默认值，已核对） |
| `.env.example` | 删除死变量，改为说明 + `UNSHELTERED_MODEL=` 空值；**未触碰任何真实 `.env`**（本机不存在 `.env`） |

**新增测试（9 个）**：配置权威来源、env 选中已声明模型、env 伪造模型报错、空值回退、
弃用变量报错、缺 `active` 段报错、active 指向未声明模型/未知供应商报错、样例不再含死变量。

**一处连带清理**：弃用变量名原本写在 `modelconfig.py` 里，被"业务代码不得出现模型标识"的测试抓出，
已移入 `config/models.yaml`，代码中零模型字面量。

## 9. 依赖锁定结果

| 文件 | 内容 |
|---|---|
| `requirements.lock` | 运行期 3 个精确版本：`psycopg==3.2.13`、`psycopg-binary==3.2.13`、`PyYAML==6.0.3` |
| `requirements-dev.lock` | 15 个包，`pip freeze` 全量输出 |

**干净环境验证**（新建 `/tmp/cleanenv`，从锁定文件安装，**未升级任何依赖**）：

```
pip install -r requirements-dev.lock   → exit 0
diff <(pip freeze) requirements-dev.lock → ✅ 完全一致（15 个包）
在干净环境中跑全部测试 → 116 passed in 4.40s
```

验证后已删除 `/tmp/cleanenv`。

## 10. 未解决问题与风险

| # | 问题 | 状态 | 影响 |
|---|---|---|---|
| 1 | Docker / compose 仍**未验证**（本机无 Docker，Docker Hub 不可达） | **NOT_VERIFIED** | 不能上生产；持久库仅供开发 |
| 2 | 持久库是本机 `data/devdb`，**未做异地备份** | 待办 | 磁盘损坏即丢；已有 `.dump` 在 `backups/` |
| 3 | 2026 节假日数据仍是空占位 | 待办 | 计价按峰时保守估算，费用高估 |
| 4 | 原始响应加密依赖 `cryptography` 尚未批准/安装 | 阻塞步骤 6 | 加密与 30 天清理无法实现 |
| 5 | 011/012 若在别处被改过，checksum 会拒绝执行 | 已知 | 迁移发布后必须新增而非修改 |
| 6 | `docs/08` 验收表仍全标"待做" | 文档债 | 与 docs/09、docs/10 不一致 |
| 7 | 测试总数会随 Phase 2 继续增长 | 正常 | CI 需允许启动临时库 |

## 11. Model Gateway 的开发入口

**前置条件已全部就绪：**

| 依赖 | 状态 |
|---|---|
| 持久库 `unsheltered` @ 127.0.0.1:55432 | ✅ 运行中，12 个迁移，30 张表 |
| `model_calls` / `model_attempts` / `prompt_*` / `validated_outputs` | ✅ 已真实建表并验证约束 |
| `reserve_budget` / `settle_budget` / `release_budget` | ✅ 已真实存在，超限拒绝已验证 |
| 价格表 6 行 + `price_version` | ✅ 已入库 |
| 配置层 `modelconfig.py`（含 active 解析） | ✅ 116 测试覆盖 |
| 依赖锁定 | ✅ 干净环境可复现 |

**开发入口（命令）**

```bash
cd ~/projects/unsheltered
python3 scripts/devdb.py start          # 若已停止
python3 scripts/devdb.py dsn            # 导出连接变量
export PYTHONPATH=src
export POSTGRES_HOST=127.0.0.1 POSTGRES_PORT=55432 POSTGRES_DB=unsheltered POSTGRES_USER=postgres
# 或 socket 模式：export POSTGRES_SOCKET_DIR=$PWD/data/devdb

python3 -m pytest -p no:cacheprovider -q          # 116 应全过
```

**第一步应实现**（顺序不能颠倒）：

1. `providers/deepseek.py` 适配器 + 可注入 transport（假供应商测试，不联网）；
2. `retry.py` 错误分类（400/401/402/413/422 不重试；408/429/5xx/网络/超时重试）；
3. `ledger.py`：**先写 in_flight 再发请求**，终态一次性收尾；
4. `budget.py`：调用 `reserve_budget` → 成功 `settle_budget` / 失败 `release_budget`；
5. `gateway.py` 串联。

**仍缺的两个外部输入**：`cryptography` 批准（加密原文）、2026 节假日数据（费用准确）。
这两项不阻塞第 1—3 步，但第 4 步之后会卡住。
