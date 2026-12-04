# UNSHELTERED 总体架构 v2 · 接口与任务契约

> 阶段：G1｜设计冻结
> 输入材料基线：`cea8be6`；设计包版本：`f38f9c2`（G1 原始）→ `4c9fddd`（G1-R1）→ 本轮 G1-R2
> 本文定义模块接口、数据形状、任务状态机、失败语义、幂等与数据所有权。
> **设计契约，不含实现。** 代码实施在 G2 批次中按本文实现并测试。

---

## 1. 服务层模块与所有权

| 服务模块 | 拥有的表 | 禁止 |
|---|---|---|
| `services.ingest` | sources、source_external_ids、source_files、rights_records | 不写 chunks/knowledge |
| `services.parse` | parsing_runs、documents、chunks（**写**）、review_items | 不写 knowledge_units |
| `services.structure` | chunks、review_items（**只读/导出**；写入归 parse） | 不写 sources/chunks |
| `services.knowledge` | knowledge_units、knowledge_evidence、relations | 不写 chunks/documents |
| `services.retrieval` | 只读（chunks/knowledge_units/embeddings） | 不写业务表 |
| `services.model` | model_calls、model_attempts、budget_reservations、validated_outputs | 不写内容表 |
| `services.jobs` | task_runs | 不直接写业务表 |
| `services.ops` | audit_log、backup manifest、一致性检查 | 不改业务数据 |
| `services.api` | 无（经上述服务） | 不直连 DB |

---

## 2. `ingest` 契约

### 2.1 `register_source(conn, payload: SourcePayload, actor: str) -> str`

`SourcePayload`：
```python
{
  "kind": "book|paper|news|report|video|data",
  "title": str, "title_orig": str|None, "authors": [str], "year": int|None,
  "language": "zh|en|bo|other", "publisher": str|None, "edition": str|None,
  "page_count": int|None, "duration_seconds": int|None,
  "external_ids": [{"scheme": "doi|isbn13|url|news_id|video_id", "value": str}],
  "metadata": {},                       # 类型专属
  "rights": {"license": "open|licensed|public_domain|research_only|unknown",
             "commercial": bool, "attribution": bool, "proof_path": str|None},
  "access": "public|internal|private|restricted",
  "published_at": str|None, "collected_at": str|None,
}
```
行为：
- 按 `(scheme, normalized_value)` 查重；命中→返回已有 source_id 并写 `audit_log action=source.register.duplicate`；
- 未命中→插入 source + external_ids + rights_records（若无 rights 则 `unknown`）；
- 最小必填按 kind 校验（book→page_count 或待补；paper→doi/url；video→duration），缺失返回 `InvalidMetadata`（沿用 inbox 错误语义）。

### 2.2 `attach_file(conn, source_id, src_path, role, storage_root, actor) -> FileRef`
- 计算 sha256；若已存在同 sha256 → 复用（幂等），不重复写 blob；
- 写入 `managed_storage/<sha[:2]>/<sha>`（0444、原子 replace）；
- 插入 source_files；返回 `{id, sha256, size, storage_path}`；
- 失败保证不留孤儿 blob（沿用 inbox 现有逻辑）。

### 2.3 `intake(conn, ...)` 组合接口
`register_source` + `attach_file` + 可选 `jobs.enqueue("parse")`，单事务提交；重复调用返回相同结果（幂等键 `ingest:<source_file_sha>:<actor_scope>`）。

---

## 3. `parse` 契约

### 3.1 `enqueue_parse(conn, source_file_id, parser, params, actor) -> task_id`
- 幂等键：`parse:<source_file_id>:<parser>:<params_sha256>`；
- 入队 `task_runs`（type=parse, status=queued）。

### 3.2 `run_parse(conn, task) -> ParsingResult`
- 创建 `parsing_runs`（status=running, parser/version/params_sha256）；
- 调用现冻结的 `env/control`（run_parse→normalize→chunking）作为执行器，产物写 artifacts；
- 计算 evidence manifest（文件→sha256）；
- 返回结构化结果（内存对象，不直接写 DB）。

### 3.3 `persist_parse(conn, run_id, result) -> document_id`
- 事务内：
  1. 更新 parsing_run（succeeded/partial/failed + manifest + warnings）；
  2. 插入 documents（parsing_run_id、version=max+1、is_current=true，旧版本置 false）；
  3. 批量插入 chunks（obj_type/level/ranges/structure_status/table_data/kind 映射）；
  4. 由 `structure_status=review_required`/provisional 生成 review_items；
- **失败语义**：事务失败→parsing_run 置 failed（独立事务写入），不入 documents/chunks；
- 幂等：`parsing_run_id` 唯一，重复 persist 返回已有 document_id。

### 3.4 `reparse` 规则
- 新解析=新 parsing_run=新 documents 版本；旧版本保留；
- 旧 chunks 不删除；知识引用旧 chunk 的单元标记 `stale`。

---

## 4. 任务层契约（M6）

### 4.1 状态机

```
queued ──claim──> running ──complete──> succeeded
                    │  ├─ partial（部分步骤失败但产出可用）
                    │  ├─ needs_review（需人工介入）
                    │  ├─ failed（不可重试）
                    │  └─ canceled（人工取消）
queued ──cancel──> canceled
failed/partial ──requeue(手动)──> queued
```
- `attempts` 达到 `max_attempts` → failed；
- `heartbeat_at` 超过 5 分钟 → 可被 worker 回收（stale running → queued，attempts+1）。

### 4.2 `jobs.enqueue(conn, task_type, input, idempotency_key, actor) -> task_id`
### 4.3 `jobs.claim(conn, worker_id) -> Task|None`
`SELECT ... WHERE status='queued' ORDER BY created_at FOR UPDATE SKIP LOCKED LIMIT 1`，置 running + heartbeat。
### 4.4 `jobs.complete(conn, task_id, output, status)` / `jobs.fail(conn, task_id, error_class, retryable)`
### 4.5 幂等键规范
`<task_type>:<business_key>:<input_sha256>`；同一键唯一；重复入队返回已有 task_id。
### 4.6 任务输入/输出形状
| task_type | input | output |
|---|---|---|
| ingest | source payload + file path | source_id/source_file_id |
| parse | source_file_id, parser, params | document_id, run_id, review_count |
| extract | document_id/chunk 范围, prompt_key, profile | knowledge_unit_ids, evidence_count, cost |
| index | document_id 或全量 | embedded_count |
| research | question, selection_id | report_id, unit_ids |
| produce | selection_id/report_id, format | artifact paths |
| backup | scope | manifest path + sha |
| verify | scope | 一致性报告（blob/DB/manifest） |
| reindex | 范围 | 重建数量 |

### 4.7 失败与重试
- 可重试：网络/超时/临时 DB/供应商 5xx → requeue（指数退避 30s×2^n，上限 30min）；
- 不可重试：校验失败/权限/预算阻断/数据缺失 → failed（写 error_class）；
- 解析失败不产生 document；已成功的旧版本保持 is_current。

---

## 5. `model` 契约（M5）

### 5.1 `model.call(conn, task_type, messages, *, task_id, prompt_key=None, params=None, idempotency_key=None) -> ModelResult`
流程：
1. 读 `task_profiles`（active）→ provider/model/params/max_cost；
2. egress guard：输入引用的 source.access=restricted 且 provider 外部 → 拒绝（`EgressBlocked`）；
3. 预算预留：`budget_reservations(state=held)`；超限返回 `budget_blocked`；
4. 调 gateway（既有幂等/重试/账本）；
5. settle 预算（consumed/released）+ 写 `model_calls.budget_reservation_id`；
6. 若 params 含 `response_schema` → `validated_outputs` 校验；schema 失败→`invalid_output`，不落业务表。

### 5.2 返回形状
`ModelResult{request_id, status, output_text|output_json, usage, cost_usd, latency_ms, error_class, warnings}`

### 5.3 Prompt 版本
- `prompt_versions`（既有）按 `prompt_key` 取 active；`model_calls.prompt_version_id/prompt_sha256` 记录；
- prompt 变更必须新版本 + changelog；禁止原地修改 active 版本。

---

## 6. `retrieval` 契约（M4）

### 6.1 `search(conn, query, *, mode="hybrid", filters, limit=20) -> SearchHit[]`
`SearchHit{chunk_id, document_id, source_id, text, ranges, page_start, score, score_parts{vector,lexical,rrf}, table_data?, kind?, access}`

### 6.2 模式
| mode | 实现（MVP） |
|---|---|
| vector | `chunks.embedding <=> qvec`（HNSW） |
| lexical | 精确子串 `body LIKE '%q%'`（无 pg_trgm，限制已知）；可选 `to_tsvector('simple')` 英文 |
| hybrid | RRF：`score=Σ 1/(k+rank_i)`，k=60；应用层融合 |
| rerank | 研究任务可选 LLM rerank（预算门禁）；默认关闭 |

### 6.3 过滤
source_kind、年份区间、discipline、access、document 版本（默认 `is_current=true`，**current 粒度按 source_file**：同一 source 的每个文件各有一个 current 版本；跨文件"source 当前版本"由 API 按 `source_files.role` 优先级派生，不依赖数据库唯一约束）。
### 6.4 定位
返回 `pages/ranges` + `locator`，前端可跳原文；`source.access` 决定是否可展示原文。
### 6.5 索引刷新
- 解析入库后异步 `index` 任务为新增 chunks 生成 embedding（batch 32，预算记录）；
- 重解析新版本：新 chunks 独立 embedding；旧版本保留但默认不检索（is_current 过滤）；
- 全量重建：`reindex` 任务，分批提交。

---

## 7. `api` 契约（M7）

REST 前缀 `/api/v1`，JSON；鉴权：本地 token（环境变量）换 session cookie；角色 `admin/reviewer/viewer`。

| 方法 | 路径 | 说明 | 权限 |
|---|---|---|---|
| POST | /sources | 创建/导入资料（含文件上传） | admin |
| GET | /sources | 列表（过滤/分页） | viewer |
| GET | /sources/{id} | 详情（files[] 及每个文件的 current_document_id、解析状态） | viewer |
| POST | /sources/{id}/parse | 触发解析 | admin |
| GET | /documents/{id} | 解析版本与状态 | viewer |
| GET | /documents/{id}/chunks | 结构对象分页 | viewer |
| GET | /review-items | 待复核列表 | reviewer |
| POST | /review-items/{id}/decide | accept/reject/resolve + notes | reviewer |
| POST | /search | 检索（mode/filters） | viewer |
| GET | /knowledge/{id} | 知识对象 + 证据链 | viewer |
| POST | /research | 创建研究任务（问题） | admin |
| GET | /tasks/{id} | 任务状态/成本 | viewer |
| GET | /costs | 成本汇总 | admin |
| GET | /health | 系统状态 | public |

**约束**：API 层只做鉴权/参数校验/编排，业务规则在服务层；错误统一 `{error_class, message, detail}`。

---

## 8. `ops` 契约（M8）

| 接口 | 行为 |
|---|---|
| `ops.backup(scope)` | pg_dump + blob manifest（sha256 列表）+ 校验和；返回 manifest 路径 |
| `ops.verify_restore(manifest)` | 在临时库恢复并比对行数/指纹/关键哈希 |
| `ops.consistency_check()` | DB source_files ↔ blob 1:1；孤儿/缺失报告 |
| `ops.egress_guard(source_ids, provider)` | restricted 禁止外发；返回 blocked 列表 |
| `ops.migrate_roles()` | 创建 app/migrator 角色与 GRANT（E 批） |
| `ops.audit(actor, action, entity, entity_id, detail)` | 统一审计写入 |

备份清单（manifest）字段：`{db_dump_path, db_dump_sha256, pg_version, object_count, blob_manifest_path, created_at, tool_versions}`。

---

## 9. 接口失败语义总表

| 错误类 | 触发 | 调用方行为 |
|---|---|---|
| `InvalidMetadata` | ingest 必填缺失/格式错 | 400，不写库 |
| `DuplicateFile` | sha256 已存在 | 幂等返回已有 file |
| `ParseFailed` | 解析器异常 | parsing_run=failed；不产生 document |
| `PartialParse` | 部分页失败 | documents=partial；review_items 记录 |
| `EgressBlocked` | restricted 资料外发 | 403，不调外部 API |
| `BudgetBlocked` | 预算超限 | 409，不调外部 API |
| `InvalidOutput` | 模型输出 schema 失败 | 422，落 validated_outputs(status=rejected) |
| `TaskStale` | heartbeat 超时 | worker 回收 |

---

## 10. 跨模块调用矩阵

| 调用方 | 被调用方 | 数据所有权 |
|---|---|---|
| api | ingest/parse/knowledge/retrieval/jobs | 无 |
| jobs | parse/extract/index/research/produce | task_runs |
| parse | model（解析辅助可选） | parsing_runs/documents/chunks |
| extract | retrieval + model + knowledge | knowledge_units/evidence |
| research | retrieval + model + knowledge + reports | research_reports |
| index | retrieval（写 embedding） | chunks.embedding |
| ops | 全部只读 + audit/backup | audit_log |
