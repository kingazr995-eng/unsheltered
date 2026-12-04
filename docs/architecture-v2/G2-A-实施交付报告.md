# G2-A 实施交付报告（代码 + 临时集群验证）

> 状态：**代码已实现，临时集群验证通过；持久开发库尚未迁移，尚未做正式验收。**
> 依据：G2-A v1.1（`c19731e`）与用户"现在授权实施、复核并行"的指令。
> 边界：未执行持久库迁移、未启动 021/022/024、未进入 B 批、未读 A1/N1。

## 1. 基线与提交

| 项 | 值 |
|---|---|
| 实施前基线 | `c19731e`（G2-A v1.1） |
| 本轮提交 | 见 `git log` 最新一条（父提交 `c19731e`） |
| 修改类型 | 代码 + 迁移 + 回滚工件 + 测试 + 文档 |
| 持久库 | **未迁移**：`schema_migrations` 仍 17 条，指纹 `58998eb0…` 未变 |

## 2. 实现内容

### 2.1 迁移顺序机制（实现必要补充）

`migrations/APPLY_ORDER` + `migrations._discover()`：显式顺序 `…018 → 023 → 020`，并校验清单与目录一致。
原因：执行器原按文件名排序，020 会先于 023，导致 `parsing_runs.task_id` 外键失败。
该文件是 G2-A v1.1 未单列的实现细节，不改变设计结论（023→020）。

### 2.2 迁移

| 文件 | 内容 |
|---|---|
| `migrations/023_task_model.sql` | task_runs / task_profiles；model_calls/extraction_runs 关联列 |
| `migrations/020_source_structure.sql` | source_external_ids / source_files / parsing_runs / review_items；documents 复合 FK、current/version 约束替换；chunks 5 列；Raw 删除守卫 |
| `maintenance/rollback/020_rollback_source_structure.sql` | 约束生命周期回滚；数据预检失败即中止；无部分状态 |
| `maintenance/rollback/023_rollback_task_model.sql` | 回滚任务表与关联列 |

### 2.3 服务与 CLI

- `storage.py`：内容寻址写入（tmp→fsync→哈希校验→原子 rename→0444；已存在复用）。
- `services/ingest.py`：source 去重（外部标识）、source_file 幂等、审计。
- `services/parse.py`：task_runs/parsing_runs 生命周期；调用冻结的 C1-2A 链（run_parse→normalize→chunking）；persist documents/chunks/review_items；失败不产生 document。
- `services/review.py`：列表/决策（只改 review 状态，不改 chunks，写审计）。
- `services/search.py`：LIKE + current 过滤（无向量）。
- `services/brief.py`：Evidence Brief 模板 + 引用回切校验（对照 parsing_run 的 normalized 证据）。
- CLI：`ingest`、`parse`、`review list/decide`、`search`、`brief`。

## 3. 测试矩阵与结果（434 passed）

| 编号 | 场景 | 测试 | 结果 |
|---|---|---|---|
| T01 | 首次入库 | `test_ingest_sha_and_dedupe`（fixture） | PASS |
| T02 | 重复入库去重 | 同上 | PASS |
| T03 | Blob 写入/只读/复用/缺文件 | `test_blob_write_verify_and_readonly` | PASS（未做 rename 故障注入，见 §5） |
| T04 | 解析成功 | `test_parse_persisted_and_ranges_roundtrip` | PASS |
| T05 | ranges 全量回切 | 同上（全量遍历 chunks） | PASS |
| T06 | 新 key 重解析版本 | `test_reparse_new_version` | PASS |
| T07 | current per source_file | `test_two_source_files_have_independent_current` | PASS |
| T08 | 解析失败无残留 | `test_parse_failure_leaves_no_document` | PASS |
| T09 | 同 key 幂等 | `test_idempotent_same_key` | PASS |
| T10 | review 生成 | `test_review_generated_and_decided` | PASS |
| T11 | review 决策 + 审计 + chunks 不变 | 同上 | PASS |
| T12 | 检索 + 回切 | `test_search_and_verification` | PASS |
| T13 | 无命中空结果 | `test_search_no_hit` | PASS |
| T14 | Brief 引用校验 | `test_brief_ok` | PASS |
| T15 | 引用造假检测 | `test_search_and_verification`（篡改 quote） | PASS |
| T16 | 023→020 正向 | `test_forward_023_then_020` | PASS |
| T17 | 020→023 兼容回滚 | `test_rollback_020_then_023_compatible` | PASS |
| T18 | 020 不兼容回滚中止 | `test_rollback_020_incompatible_aborts_without_partial_state` | PASS |
| T19 | 既有回归 | 全量 pytest | **434 passed** |
| T20 | CLI 端到端 | `test_cli_end_to_end` | PASS |

覆盖边界：无 021/022/024、无模型调用、无向量、无 Web、无 A1/N1。

## 4. 关键验证证据

- 临时集群（pgserver）上执行 023→020；逐项断言表/约束/索引；
- 兼容回滚：恢复 018/015 旧约束与索引，drop 020 表/列；
- 不兼容回滚：构造同文件多版本后回滚 → 明确报错 "020 回滚中止"，事务回滚后 020 结构完好（无部分状态）；
- P1 全量 chunks ranges 与规范化页文本逐字相等；
- documents.file_sha256 与 source_files.sha256 一致（复合外键）；
- review 决策前后 chunks 行数与字节数不变，审计 +1；
- Brief 3 条引用全部通过回切；篡改 quote 立即失败。

## 5. 未覆盖 / 已知限制

1. **T03 故障注入未做**：未模拟 rename/fsync 失败；只验证正常协议与缺文件错误。
2. **持久开发库未迁移**：023/020 只在临时集群验证；迁移文件尚未在持久库执行或验收。
3. **未在持久库跑端到端验收**：正式验收需迁移执行后按 G2-A §6 重跑。
4. Brief 校验依赖 `artifacts/g2a/<run>/normalized`；该路径目前固定在仓库 artifacts 下，尚未配置化。
5. review_items 当前只从 `review_required`、`provisional`、`layout uncertain` 生成；无独立人工构造入口。
6. 检索仅 LIKE；quality 属 B 批评估。
7. 测试对既有 015/018 用例做了语义更新（适配 020 演进；未弱化断言，改为新约束下更强的断言）。

## 6. 边界声明

- 未修改 001–018 历史迁移文件；未修改冻结证据；未改主 `.venv`/锁文件；
- 未在持久开发库执行任何 DDL/DML；指纹 `58998eb0…` 未变；
- 未启动 021/022/024；未进入 B 批；未处理 A1/N1；
- 本轮不是 G2-A 最终验收，只是实施交付 + 临时集群验证。

## 7. 下一步（需单独授权）

1. 批准在持久开发库依次执行 **023 → 020**（分别授权、分别记录指纹）；
2. 执行后在持久库按 G2-A §6 跑 P1 端到端验收（ingest→parse→review→search→brief）；
3. 验收通过后更新 G2-A 状态；**不自动进入 B 批**。
