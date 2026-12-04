# G2-B-B2 抽取实施准备报告

> 目的：为 B-2 落地最小 `knowledge_import` 与 JSONL 校验；**不执行真实 API、不新增迁移**。
> 依赖：023/020 迁移 + B-1 解析入库（当前均未执行/未开始）。

---

## 1. 最小写入面（现有表，无 schema 变更）

| 表 | 写入内容 |
|---|---|
| `knowledge_units` | 每条抽取项：code/kind/statement/source_id/locator/quote/source_quality/freshness/evidence_status/provenance/review_state |
| `knowledge_evidence` | source-grounded 项的证据：knowledge_unit_id/chunk_id/stance/locator/quote |
| `audit_log` | action=\`knowledge.extract.import\`（批量/单条），detail 含 item_id/code/来源/结果 |

不新增表/列/迁移。

## 2. JSONL 契约

每行一个 item：
```json
{
  "item_id": "uuid",
  "source_id": "uuid",
  "document_id": "uuid",
  "chunk_id": "uuid",
  "code": "SRC-FACT-<sha8>-<ordinal>-<seq>",
  "kind": "fact|opinion|theory|concept|case|method",
  "provenance": "imported|ai",
  "statement": "……",
  "quote": "……（≤200 字）",
  "locator": "p.3",
  "stance": "supports|refutes|context|null",
  "source_quality": "primary|peer_reviewed|academic_book|official_stats|reliable_news|commentary",
  "evidence_status": "verified|cross_checked|single_source|disputed|unverified",
  "review_state": "ai_extracted",
  "note": "可选"
}
```

## 3. 校验规则（脚本在写库前全部强制）

1. **quote 精确匹配**：\`quote == chunk.body\` 的连续子串，且长度 1–200；
2. **locator 一致**：\`locator == chunk.locator\`，不得自造；
3. **来源归属**：\`chunk.document.source_file.source_id == item.source_id\`，且 document_id 匹配；
4. **类型/枚举**：kind、provenance、stance、source_quality、evidence_status、review_state 必须在允许集合；
5. **AI 与原文区分**：
   - \`provenance='imported'\` 必须至少有 1 条 evidence（supports/context），quote 来自 chunk；
   - \`provenance='ai'\` 的 code 必须以 \`INF-\` 开头，**禁止** stance=supports 的证据；可允许 context 指向前提；
6. **code 唯一**：同批次/跨批次不得重复；格式匹配；
7. **review_state**：新写入只能是 \`ai_extracted\`；不得直接 approved；
8. 单行失败不得中断整批（见 §5）。

## 4. 幂等写入

- 以 \`code\` 作为业务幂等键（无 schema 唯一约束，脚本先查后写）；
- 已存在相同 code：比较 statement/quote/kind/provenance；一致 → skip；不一致 → 报冲突，人工处理，不覆盖；
- 每条 item 在**独立 savepoint** 内写 unit + evidence；evidence 失败则回滚该 item；
- 批量结束后输出：inserted / skipped / conflicts / failed 计数与明细 JSON；
- 重跑同一 JSONL：应全部 skip，不产生重复；
- 若中断：按 code 断点续跑，已成功项不重写。

## 5. 失败恢复

- 结构校验失败（写库前）：整批拒收，输出错误行号/字段；
- 单条 DB 失败：该条回滚，记录 error_class/detail，继续其他条；
- 事务策略：整批外层事务 + 每 item savepoint；若需要“全成功或全失败”，提供 \`--atomic\` 模式；
- 不删除/覆盖已存在 unit；冲突人工处理；
- 审计记录写入成功/失败数量（不写密钥/大段文本）。

## 6. 人工复核

- 复核后用脚本更新 review_state（reviewed/approved/rejected）、reviewed_by、reviewed_at、notes；
- 写 audit_log \`knowledge.review\`；
- 只有 reviewed/approved 可作为报告“确认事实”；ai_extracted 仅作线索；
- 不自动把 AI 推断升级为事实。

## 7. 样本优先

B-2 先对 1 份资料抽 20–50 条，跑完整校验/写入/复核/重跑幂等，再批量。
样本审计记录：每类型数量、quote 校验通过率、人工驳回原因、失败项。

## 8. NOT CHECKED / 前置

- 023/020 未执行 → 无 chunks/source_files，无法真实写入；
- 无 API key → 不执行模型调用；抽取由执行方辅助，provenance 必须如实；
- 未实现 `knowledge_import` 代码（本轮仅准备）；
- 未新增迁移。
