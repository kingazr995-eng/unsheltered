# 数据库角色与 GRANT 设计（阶段 C 前置，只写设计，不实施）

> 状态：**设计稿。** 未创建角色、未改权限、未改连接配置。
> 解决的问题：`reviewed_by` 只是一个字符串，**无法证明操作者是真人**。
> 数据库侧唯一的正路是**主体隔离**——不同服务用不同角色连接，AI 角色**没有批准权限**。

---

## 1. 现状（只读实测）

```
[DB] SELECT rolname, rolsuper FROM pg_roles;
     postgres | t   ← 唯一可登录角色，且是超级用户
[DB] SELECT current_user;
     postgres
```

应用（Gateway、CLI、迁移）全部以 `postgres` 连接。**超级用户绕过所有 GRANT 与 RLS**，
因此当前**不具备任何数据库层的主体隔离**。

---

## 2. 四角色设计

| 角色 | 用途 | 关键限制 |
|---|---|---|
| `unsheltered_migrator` | 执行迁移（DDL） | 只给 schema owner 权限；**不给应用使用** |
| `unsheltered_ai` | 抽取服务（写候选卡） | **无 `knowledge_units` UPDATE 权限** → 不能批准 |
| `unsheltered_reviewer` | 人工审核服务 | 只能更新 `review_state / reviewed_by / reviewed_at` 三列 |
| `unsheltered_reader` | 查询 / 报表 / 检索 | 只读；不含 `raw_*` 敏感列 |

### 2.1 角色与登录

```sql
CREATE ROLE unsheltered_migrator LOGIN;
CREATE ROLE unsheltered_ai       LOGIN;
CREATE ROLE unsheltered_reviewer LOGIN;
CREATE ROLE unsheltered_reader   LOGIN;

GRANT USAGE ON SCHEMA public TO
    unsheltered_migrator, unsheltered_ai, unsheltered_reviewer, unsheltered_reader;
```

> 密码不写进迁移：由部署时 `ALTER ROLE … PASSWORD` 从密钥管理器注入；
> 迁移文件里只创建角色与授权（`CREATE ROLE ... NOLOGIN` 亦可，登录由运维授予）。

### 2.2 迁移管理员

```sql
GRANT ALL ON SCHEMA public TO unsheltered_migrator;
ALTER TABLE sources OWNER TO unsheltered_migrator;   -- 各表逐个（或改 schema owner）
-- 迁移执行器用该角色连接；应用账号无 DDL
```

### 2.3 AI 抽取服务（核心：不能批准）

```sql
GRANT SELECT ON ALL TABLES IN SCHEMA public TO unsheltered_ai;

-- 只写候选：INSERT 允许，UPDATE 一律不给
GRANT INSERT ON knowledge_units        TO unsheltered_ai;
GRANT INSERT ON knowledge_evidence     TO unsheltered_ai;
GRANT INSERT ON extraction_runs        TO unsheltered_ai;
GRANT INSERT ON extraction_run_calls   TO unsheltered_ai;
GRANT INSERT ON documents              TO unsheltered_ai;
GRANT INSERT ON chunks                 TO unsheltered_ai;
GRANT INSERT ON model_calls, model_attempts, provider_usage TO unsheltered_ai;

-- 批次收尾需要 UPDATE（触发器限制只能 running→终态）
GRANT UPDATE ON extraction_runs FOR unsheltered_ai;
```

**关键点**：`knowledge_units` 只授 `INSERT`。AI 服务**连 UPDATE 语句都发不出去**，
因此不可能把任何卡改成 `approved`——这比触发器更硬。

### 2.4 人工审核服务

```sql
GRANT SELECT ON ALL TABLES IN SCHEMA public TO unsheltered_reviewer;
-- 列级授权：只能改这三列（PG 的列级 GRANT）
GRANT UPDATE (review_state, reviewed_by, reviewed_at)
    ON knowledge_units TO unsheltered_reviewer;
```

> 列级 GRANT 的语义：`UPDATE knowledge_units SET statement=…` 会被拒绝，
> 因为该角色没有 `statement` 列的更新权。

### 2.5 只读

```sql
GRANT SELECT ON ALL TABLES IN SCHEMA public TO unsheltered_reader;
-- 敏感列排除（示例，需与 015 的 raw_* 设计对齐）
REVOKE SELECT (raw_ciphertext, raw_nonce, raw_key_id) ON validated_outputs FROM unsheltered_reader;
```

### 2.6 新表的默认授权

```sql
ALTER DEFAULT PRIVILEGES FOR ROLE unsheltered_migrator IN SCHEMA public
    GRANT SELECT ON TABLES TO unsheltered_reader;
ALTER DEFAULT PRIVILEGES FOR ROLE unsheltered_migrator IN SCHEMA public
    GRANT SELECT ON TABLES TO unsheltered_ai, unsheltered_reviewer;
```

---

## 3. 可选加强：行级安全（RLS）

```sql
ALTER TABLE knowledge_units ENABLE ROW LEVEL SECURITY;
CREATE POLICY ai_can_only_see_candidates ON knowledge_units
    FOR SELECT TO unsheltered_ai
    USING (review_state IN ('draft','ai_extracted'));
```

权衡：RLS 会让所有查询多一次策略判定，且对 `SECURITY DEFINER` 函数无效；
第一版建议**先做列级 GRANT**（更简单、可验证），RLS 作为后续加强。

---

## 4. 验证设计（可在临时库执行）

| # | 场景 | 期望 |
|---|---|---|
| V1 | 以 `unsheltered_ai` 执行 `UPDATE knowledge_units SET review_state='approved'` | **权限拒绝**（不是触发器拒绝） |
| V2 | 以 `unsheltered_ai` 执行 `INSERT … review_state='ai_extracted'` | 成功 |
| V3 | 以 `unsheltered_reviewer` 执行 `UPDATE … SET review_state='approved', reviewed_by=…` | 成功 |
| V4 | 以 `unsheltered_reviewer` 执行 `UPDATE … SET statement='改掉'` | 权限拒绝（未授该列） |
| V5 | 以 `unsheltered_reader` 执行任意写 | 权限拒绝 |
| V6 | 以 `unsheltered_migrator` 执行迁移 | 成功 |
| V7 | 应用账号尝试 `CREATE TABLE` | 权限拒绝 |

> 这 7 条都能在 `pgserver` 临时集群里跑（`CREATE ROLE` 需要超级用户，临时库有）。
> **目前一条都没有实现**，也还没有对应测试。

---

## 5. 落地顺序（阶段 C）

1. 迁移 019 创建四个角色 + 授权（DDL 仍由 `postgres` 执行一次）；
2. 应用配置拆成两套连接串：`AI_DATABASE_URL` / `REVIEW_DATABASE_URL`；
3. 审核接口独立进程/独立凭据，**不复用 AI 服务的连接池**；
4. 删除应用的超级用户连接串；
5. 用 §4 的 V1—V7 作为验收条件。

---

## 6. 风险与限制

| # | 风险 | 说明 |
|---|---|---|
| 1 | 超级用户绕过一切 | 只要应用还用 `postgres`，本设计等于零 |
| 2 | 列级 GRANT 覆盖面有限 | 新增列默认**不**继承已有列级授权，需在迁移里显式补 |
| 3 | 迁移与应用的 owner 关系 | 若表 owner 是 `postgres`，`unsheltered_migrator` 仍需被授予对象权限 |
| 4 | 密码分发 | 角色有 LOGIN 但没密码时无法连接；密码必须走密钥管理 |
| 5 | 连接池共用 | 若 AI 与审核共用连接池，隔离失效 |
| 6 | RLS 与函数 | `SECURITY DEFINER` 函数会以定义者身份绕过 RLS |

---

## 7. 明确未做的事

- 未创建任何角色；
- 未修改任何 GRANT；
- 未改应用连接配置；
- 未写 §4 的验证测试。

**在角色隔离落地之前，任何文档都不得声称"数据库已实现 AI 与人工的身份隔离"。**
---

## 8. 与迁移编号的同步（2026-12-03）

当前迁移序列：001—015、017（`migrations/`，16 个文件）；016 是手工回滚脚本，位于
`maintenance/rollback/016_rollback_015.sql`，**不属于迁移序列**（回滚/恢复规程见 `docs/27`）。
本文件角色设计若落地，建议作为独立迁移（下一可用编号 018 或 019）。
TRUNCATE 守卫现状：20 张表（见 docs/22 §3.3）；角色隔离落地后应同步复核这些守卫的授权范围。
