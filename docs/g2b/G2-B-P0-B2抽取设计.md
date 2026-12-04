# G2-B-P0 · B-2 AI 辅助抽取设计（最小可用，不改 schema）

> 目的：在不新增数据库迁移的前提下，用现有 `knowledge_units` / `knowledge_evidence` 完成
> “事实/观点/数据/论点/概念/引用/定位/来源/复核状态”的抽取与追溯。
> 本文件是设计，不含实现代码；实施需 B-2 授权。

---

## 1. 现有可用字段（实测）

| 表 | 关键字段 | 约束/枚举 |
|---|---|---|
| `knowledge_units` | code, kind, statement, source_id, locator, quote, discipline, source_quality, freshness, evidence_status, provenance, review_state, reviewed_by/at, embedding | `kind`: concept/theory/fact/case/opinion/method；`provenance`: human/ai/imported；`review_state`: draft/ai_extracted/reviewed/approved/rejected；`evidence_status`: verified/cross_checked/single_source/disputed/unverified；AI 不能直接以 reviewed/approved 创建（触发器） |
| `knowledge_evidence` | knowledge_unit_id, chunk_id, stance, locator, quote, extraction_run_id | `chunk_id NOT NULL`；`stance`: supports/refutes/context；`quote ≤ 200`；locator 需匹配正则 |
| `chunks` | id, document_id, body, page_start, locator, ranges, structure_status | 020 后可用；需先完成迁移 |

**限制**：无专门的“抽取类型/断言类型”字段、无 `knowledge_units.chunk_id`、无 stale 字段（021 未应用）。本设计用**现有字段 + 编码约定**表达；不新增迁移。

---

## 2. 类型映射与溯源约定

| 抽取对象 | `kind` | `provenance` | `review_state` | code 前缀 | 证据 |
|---|---|---|---|---|---|
| 事实陈述（原文明确） | fact | **imported** | ai_extracted | `SRC-FACT-` | 必须有 knowledge_evidence（stance=supports，quote 精确） |
| 作者观点/判断 | opinion | imported | ai_extracted | `SRC-OPINION-` | 必须有 evidence（supports/context） |
| 关键数据 | fact | imported | ai_extracted | `SRC-DATA-` | 必须有 evidence；statement 含数值/单位/时间 |
| 核心论点/框架 | theory 或 opinion | imported | ai_extracted | `SRC-ARG-` | 必须有 evidence |
| 重要概念 | concept | imported | ai_extracted | `SRC-CONCEPT-` | 可选 evidence（定义所在 chunk） |
| **AI 推断/假设** | theory/opinion（按内容） | **ai** | ai_extracted | `INF-` | **不得**挂 supports 证据；可挂 context 指向前提，但不得冒充原文 |

规则：
1. **原文明确陈述** → `provenance='imported'` + 精确 quote + chunk 定位；
2. **AI 推断** → `provenance='ai'` + code `INF-`，报告/简报中必须标注“AI 推断”，不得写成来源事实；
3. **不自动审核**：所有抽取项初始 `review_state='ai_extracted'`；人工复核后由人改为 reviewed/approved（触发器要求 reviewed_by/at）。
4. `quote` 必须逐字来自 chunk.body（长度 ≤200；长证据用 chunk id + locator 定位）；
5. `locator` 取 chunk.locator（p.N 或 p.N-M），不得自造；
6. `source_id` 必须等于 chunk→document→source_file→source 的 source_id；
7. code 约定：`SRC-FACT-<source_sha8>-<chunk_ordinal>-<seq>`，`INF-...`；保证可读、可去重。

---

## 3. 抽取中间产物（JSONL，入库前）

```json
{
  "item_id": "uuid",
  "source_id": "uuid",
  "document_id": "uuid",
  "chunk_id": "uuid",
  "code": "SRC-FACT-1a2b3c4d-12-01",
  "kind": "fact",
  "provenance": "imported",
  "statement": "……",
  "quote": "……（≤200 字，逐字）",
  "locator": "p.3",
  "stance": "supports",
  "evidence_status": "single_source",
  "source_quality": "peer_reviewed",
  "review_state": "ai_extracted",
  "note": "抽取依据/不确定点（可选）"
}
```

校验（脚本）：
- quote 是 chunk.body 的子串；locator == chunk.locator；
- source_id 与 chunk 归属一致；
- imported 必须有 quote；ai 不得有 supports 证据；
- code 唯一、格式匹配；kind/provenance/review_state 在枚举内；
- quote ≤200；statement 非空。

## 4. 入库流程（B-2 实施）

1. 选 1 份样本（建议 P1 或首篇论文），先抽 20–50 条；
2. 生成 JSONL → 校验 → 人工抽样核对（quote/定位/类型）；
3. 用最小写入脚本 `scripts/knowledge_import.py`（B-2 实现）事务写入：
   - `knowledge_units`（imported/ai 两类）；
   - imported 写 `knowledge_evidence`（chunk_id/stance/quote/locator）；
   - 记录 `audit_log action='knowledge.extract.import'`；
4. 人工复核：脚本/CLI 更新 review_state、reviewed_by/at、notes；写审计；
5. 批量处理其余资料；统计每源条数、拒收条数、证据缺失条数。

## 5. 人工复核状态与证据强度

- `review_state`：ai_extracted → reviewed → approved（或 rejected）；
- `evidence_status`：single_source → cross_checked（多源一致）/ disputed（冲突）/ unverified；
- `source_quality`：primary/peer_reviewed/academic_book/official_stats/reliable_news/commentary；
- 报告只能引用 reviewed/approved 的条目作为“确认事实”；ai_extracted 只能作为“待复核线索”。

## 6. 不做 / 已知限制

- 不新增迁移、不新增表/列；
- 不自动调用 LLM（无密钥且网关预算未实际扣减）；抽取由执行方辅助完成，必须标记 provenance；
- 不做自动跨源合并；冲突由 B-3/B-4 人工判断并更新 evidence_status；
- code 前缀是约定而非数据库约束（脚本校验补足）；
- stale 重定位按 P0 过渡方案（audit_log + 人工），021 授权后再正式化。
