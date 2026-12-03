# C1-1 · INBOX 与来源登记（验收报告）

> 代码冻结提交：**`308fbb1`**（`C1-1：INBOX 与来源登记（内容寻址存储）`）
> 执行时间：2026-12-03 16:45—17:10 (Asia/Shanghai)
> 开发环境：**临时数据库**（pgserver 集群，测试结束销毁）；**未在持久库执行任何操作**。
> 结论：五种异常逐条通过；全量 **348 passed**；持久库未被改动。

---

## 1. 交付物

| 文件 | 类型 | 说明 |
|---|---|---|
| `src/unsheltered/inbox.py` | 新增 | 内容寻址存储 + 五异常 + 查重/存证/审计 |
| `src/unsheltered/cli.py` | 修改 | 新增 `inbox ingest` 子命令 |
| `tests/test_inbox.py` | 新增 | 20 个用例（含 CLI 端到端） |
| `.gitignore` | 修改 | 忽略 `managed_storage/`、`inbox/*`（保留 `inbox/.gitkeep`） |
| `inbox/.gitkeep` | 新增 | INBOX 投递区占位 |

**未新增迁移文件**：`documents`（015）与 `sources`（003）已具备所需字段，
`documents.file_sha256` 即存证依据，存储路径由哈希推导，无需建表。

---

## 2. 设计

### 2.1 内容寻址布局

```
managed_storage/<sha256 前两位>/<sha256>
例：managed_storage/c4/c46339a2c5035d9ca4ccddb796b849fc0613b24984353851b73d8c2a4f213782
```

**不按文件名分桶**——同名不同内容、同内容不同名都能正确落位；路径可复算，不需要额外的路径列。

### 2.2 五条不变量

1. 一个 sha256 只对应一份内容；
2. 写入后 `chmod 0444`（只读），任何路径都不覆盖已存在 blob；
3. 已存在 blob 先重算哈希，大小/哈希不符 → `CorruptBlob`（不覆盖、不继续）；
4. source 层查重（DOI / ISBN / 类型+标题+年份），document 层用 `file_sha256` 存证；
5. 失败不留半成品：不写数据库行；本次新建的 blob 与临时文件删除。

### 2.3 写入顺序（原子性依据）

```
读文件算 sha256（流式）
  → 事务开始 + pg_advisory_xact_lock(sha)
    → source 查重（DuplicateSource）
    → document 查重（DuplicateFile）
    → blob：临时文件 → 复制时校验 → fsync → os.replace（原子）→ chmod 0444
    → INSERT sources / documents / audit_log
  → COMMIT
异常：事务回滚；本次新建 blob 删除
```

`os.replace` 保证读者永远看不到半个文件；`chmod 0444` 保证写入后不可变。

---

## 3. 五种异常：逐条验收

| # | 异常 | code | 触发条件 | 期望 | 实测 | 用例 |
|---|---|---|---|---|---|---|
| ① | 重复来源 | `DUPLICATE_SOURCE` | DOI 相同（大小写不敏感）/ ISBN 相同（忽略连字符）/ 类型+标题+年份相同 | 拒绝，返回 `existing_source_id`，不写行 | ✅ | `test_exception_1_duplicate_source_by_doi`、`test_exception_1b_duplicate_source_by_title_and_year` |
| ② | 重复文件 | `DUPLICATE_FILE` | 同一 sha256 已登记为 document | 拒绝，返回 `existing_document_id` / `existing_source_id`，不写行 | ✅ | `test_exception_2_duplicate_file` |
| ③ | 文件缺失/不可读 | `MISSING_FILE` | 路径不存在 / 是目录 / 不可读 | 拒绝，不写行、不建目录 | ✅ | `test_exception_3_missing_file` |
| ④ | 内容损坏 | `CORRUPT_BLOB` | 已有同名 blob 但大小/哈希不符；或复制校验失败 | 拒绝，**不覆盖**既有 blob，不写行 | ✅ | `test_exception_4_corrupt_existing_blob` |
| ⑤ | 元数据非法 | `INVALID_METADATA` | 必填缺失、枚举越界、与 DB 约束冲突（book 无页码 / video 无时长 / paper 无 doi+url） | 拒绝，**连 blob 都不写** | ✅ | `test_exception_5_invalid_metadata`（8 组参数化）、`test_exception_5_does_not_write_blob` |

### 3.1 异常 ① 的实测细节

- 同 DOI、大小写不同（`10.1234/dup` vs `10.1234/DUP`）→ 拒绝；
- 无 DOI 时按"类型+标题+年份"命中，标题前后空格会被 `btrim` 归一；
- 拒绝后 `sources`/`documents` 行数不变（断言 `(1,1)`）。

### 3.2 异常 ④ 的实测细节

预先在目标路径放入错误内容（无数据库行），再登记同一文件：

- 抛 `CorruptBlob`；
- 事后读取该 blob，内容**仍是原来的错误内容**（证明未被覆盖）；
- 数据库行数不变。

### 3.3 异常 ⑤ 的实测细节

8 组参数化：`kind=movie`（枚举外）、空标题、book 无 `page_count`、video 无 `duration`、
paper 无 `doi/url`、`access=secret`、`language=fr`、`year=3000`。
全部在**碰数据库与存储之前**被拦下（`test_exception_5_does_not_write_blob` 断言存储目录为空）。

---

## 4. 正向验收

| 项 | 断言 | 用例 |
|---|---|---|
| 存储布局 | `blob_path == <root>/<sha[:2]>/<sha>` | `test_ingest_creates_content_addressed_blob_and_rows` |
| 原始文件不可变 | 权限 `0o444`；重算哈希与源文件一致 | 同上 |
| source 字段 | kind/title/authors/year/page_count/language/access/metadata 全部正确 | 同上 |
| document 存证 | version=1、is_current=true、kind 由扩展名推断、parser=manual、status=pending | 同上 + `test_document_kind_inferred_from_extension` |
| 审计 | `audit_log` 有 `action='inbox_ingest'`，entity_id=source_id，detail 含 sha256 | 同上 |
| 复用已存在 blob | 崩溃遗留的 blob（有内容无行）→ 校验后采用，**mtime 不变** | `test_adopts_existing_blob_without_rewrite` |
| 无临时文件残留 | 存储目录不存在 `.tmp-*` | `test_no_temp_files_left_behind` |
| CLI 端到端 | 成功返回 0 + JSON；重复文件返回 3 + `DUPLICATE_FILE`；缺元数据返回 3 + `INVALID_METADATA` | `test_cli_ingest_end_to_end` |

### 4.1 CLI 用法

```bash
PYTHONPATH=src .venv/bin/python -m unsheltered inbox ingest inbox/book.pdf \
  --kind book --title "书名" --authors "作者A,作者B" --year 2024 \
  --page-count 320 --language zh --access private --storage managed_storage --json
```

---

## 5. 测试结果

```
[CMD] .venv/bin/python -m pytest -p no:cacheprovider -q
[目标] pgserver 临时集群（会话新建、结束销毁），全部连接经 tests/dbtest.py 守卫

348 passed in 5.55s
```

| 项 | 数值 |
|---|---|
| 新增用例 | **20**（正向 4 + 异常 12 + 一致性/清理 3 + CLI 1） |
| 全量 | **348 passed**（此前 328） |
| 失败/跳过 | 0 / 0 |

**测试隔离说明**：`sources`/`documents` 有"禁止物理删除"守卫，测试不能靠清表隔离；
因此 INBOX 测试统一使用 conftest 的 `conn` fixture（事务内执行，结束回滚）。
CLI 端到端测试在临时集群内新建独立库 `inbox_cli_test`，跑完删除。

---

## 6. 持久库状态（未改动）

| 项 | 值 |
|---|---|
| 迁移 | 16 条（015、017 已应用） |
| 行数 / 指纹 | 189 行 / `733b3ea0073ef72f12ac1c2b15359893` |
| 是否执行迁移 | 否 |
| 是否写入业务数据 | 否 |

> C1-1 明确要求"临时库开发，验收后才上持久库"，本报告只提交代码与临时库证据。

---

## 7. 已知限制与风险

| # | 项 | 说明 |
|---|---|---|
| 1 | **无数据库唯一约束保证 sha256 唯一** | 目前靠 `pg_advisory_xact_lock` 串行化 + 应用层查重；建议后续迁移加 `UNIQUE (file_sha256)`（需单独批准） |
| 2 | blob 未纳入备份 | `backups/*.dump` 只含数据库；存储目录需独立备份策略（尚未设计） |
| 3 | 原始文件不删除/不移动 | 登记后文件仍留在 `inbox/`，需要人工清理或后续做归档动作 |
| 4 | 出境检查未实现 | 本模块不调用任何模型，也未做"是否允许出境"标记；阶段 C 抽取前必须补 |
| 5 | 权限隔离未实现 | 仍以超级用户连接；`sources.access` 只是标签 |
| 6 | 审计仅成功路径 | 拒绝的五种异常不写 `audit_log`（异常只返回给调用方） |
| 7 | 大文件未压测 | 流式哈希 1 MiB 块，未测 GB 级文件耗时 |
| 8 | 跨文件系统 `os.replace` | 临时文件与目标同目录，规避了跨设备问题；未在 NFS/NAS 上验证 |

---

## 8. 未验证事项

- NAS / NFS 上的原子 rename 与 0444 行为（当前只在本地 APFS 验证）；
- Windows 文件权限语义（本项目仅 macOS）；
- 藏文文件名/路径的处理（未测）；
- 并发两进程同时登记同一 sha256 的实测（有锁设计，但未写并发用例）；
- 超大文件（>1 GB）的内存与耗时。

---

## 9. 下一步（需批准）

1. 迁移 018：给 `documents.file_sha256` 加唯一约束（把第 7.1 条风险变成 DB 级保证）；
2. 文档解析（C1-2）：把 `documents.status` 从 `pending` 推进到 `parsed/partial/failed`；
3. 存储备份策略与 `inbox/` 归档动作；
4. 应用层出境检查（在调用模型前执行）。
