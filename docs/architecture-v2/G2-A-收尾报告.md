# G2-A 收尾批次报告

> 批次性质：G2-A 收尾（非新架构设计）。
> 执行基线：`ca96f55`（G2-A 实施）
> 本轮代码修复提交：`1455e9c`；报告提交见 `git log`（父提交 `1455e9c`）
> 边界：未执行持久库迁移、未修改持久数据、未进入 G2-B、未处理 A1/N1。

---

## 1. 基准核对（执行前实际状态）

| 项 | 实际值 |
|---|---|
| Git HEAD（开始） | `ca96f55` |
| 测试 | 434 passed |
| 持久库 | 17 migrations / 36 tables / 190 rows |
| 指纹 | `58998eb0aae9fe80e3760126e86f4fcc`（完整 `…747b`） |
| 023/020 | 未在持久库执行（新表 0 个） |
| 021/022/024 | 未启动 |

与任务书给定基准一致；本轮结束状态见 §6。

---

## 2. A：G1 冻结前置条件核查

### 2.1 F1 复核结论（更正：报告在人类工作区）

- `7b7243c`（G1-R2-F1）存在，内容为数据模型 §2.3.1 与 §9 对齐的单点修正；
- WorkBuddy 独立复核报告位于：
  `/Users/zhuoma/WorkBuddy/spaces/2026_12_04_23-23-55/审计报告-F1单点修正复核.md`
  （同目录另有 `审计报告-G2A实施独立审计.md`，其 §6 完整列出 D1–D8）；
- **F1 复核结论：交付判定 PASS｜终判 APPROVED WITH CONDITIONS（维持）**；
  三处修改全部到位，上一轮唯一条件（§2.3.1 底部残留旧段）已消除；
- F1 报告遗留一项 L1（路线图 `:55` 索引清单表述），不属 F1 授权范围，需 A 批迁移文件编写前清理；
- G1 是否最终无条件冻结仍由 ChatGPT 裁定；本轮不自行宣布冻结。

### 2.2 G1 设计文档闭环抽查

- §2.3.1 已包含：`source_files UNIQUE(id,sha256)`、复合外键、数据库级哈希一致性、current/version 按 `source_file_id`；
- 全文检索无“同一文件只有一个当前版本”等歧义旧表述；
- 六份文档头部基线语义一致（`cea8be6` 输入 / `f38f9c2` 原始 / `4c9fddd` R1 / 本轮）；
- **未发现影响 G2-A 的架构冲突**：G2-A 代码与 020 复合外键、per-file current、约束生命周期表一致。

### 2.3 结论

- F1 文档修正已在仓库中；**F1 已获 WorkBuddy 独立复核 PASS**（报告见 §2.1 路径）；
- G1 最终无条件冻结仍待 ChatGPT 裁定；本轮不代行该裁定；
- G2-A 实施不依赖 G1 新改动，无阻塞冲突。

---

## 3. B：D1/D2 修复

### 3.1 D1：Blob 身份改用 `source_files.sha256`

**问题**：`find_orphan_blobs` / `_discard_orphan_blob` 以 `documents.file_sha256` 判定引用；G2-A 入库即写 `source_files`，尚未解析的文件没有 document → 会被误判孤儿，甚至被清理逻辑误删。

**修复**（`src/unsheltered/inbox.py`）：
- 新增 `_blob_referenced()`（实际实现 `inbox.py:259-267`）：先查 `source_files.sha256`，命中即返回；**未命中（或 source_files 表不存在）时一律回退查 `documents.file_sha256`**——该回退在 post-020 过渡期同样生效，属于保守兼容，不是"仅 pre-020 才回退"；
- `find_orphan_blobs` 与 `_discard_orphan_blob` 统一走该函数。

**测试**：
- `test_unparsed_source_file_is_not_orphan`：入库未解析文件不在孤儿列表，且清理逻辑不删除；
- `test_legacy_document_blob_not_orphan`：pre-020 旧 document 仍被识别为引用（过渡兼容）。

### 3.2 D2：并发与提交失败路径

**修复**（`src/unsheltered/services/ingest.py`）：
- `attach_file` 插入 `source_files` 时捕获 `UniqueViolation`，回查并复用同一行（并发同 SHA 不再报错/重复）；
- 若已登记到其他 source，明确报错，不覆盖。

**测试**：
- `test_concurrent_same_sha_ingest`：两线程 barrier 同时 ingest 同一文件 → 同一 `source_file_id`，`source_files` 恰好 1 行；
- `test_blob_after_rollback_is_detected_and_cleanable`：blob 已 rename、**调用方主动 `rollback()`**（等价语义模拟，不是真实 commit 故障）→ 巡检识别为孤儿，可安全清理；
- **验证边界**：真实 commit 故障（连接中断、延迟约束失败等）**尚未验证**；tmp 写失败 / rename 失败**尚未验证**（P2-01）。

### 3.3 对既有测试与 G2-A 流程影响

- 全量测试：**438 passed**（434 + 4 新增）；
- G2-A 端到端（ingest→parse→review→search→brief）测试仍通过；
- 未修改迁移、未改持久库。

---

## 4. C：问题清单

见 `G2-A-问题清单.md`。摘要：**P0 = 0**；D1/D2 为 P1 已修复；其余为非阻塞 P2，进入 backlog。

---

## 5. 测试报告

```
438 passed in ~24s
```

| 套件 | 数量 | 说明 |
|---|---|---|
| 既有回归 | 418 | 历史用例已适配 020 演进（数量不变、未弱化） |
| G2-A 服务/CLI | 17 | ingest/parse/review/search/brief、D1/D2 |
| G2-A 迁移 | 3 | 023→020 正向、兼容回滚、不兼容中止 |

> 合计 438（418 + 17 + 3），与 pytest 实际收集一致。

---

## 6. 本轮结束时状态

| 项 | 值 |
|---|---|
| Git | 见 `git log`（代码修复 `1455e9c`，报告提交其后） |
| 工作区 | 应干净（提交后） |
| 持久库 | **未变**：17 migrations / 36 tables / 190 rows |
| 指纹 | `58998eb0…747b`（与执行前一致） |
| 023/020 | 仍未在持久库执行 |

---

### 3.4 验证边界（主动模拟 vs 真实故障）

| 路径 | 验证方式 | 结论 |
|---|---|---|
| 并发同 SHA ingest | 双线程 + `Barrier(2)` + 两个独立连接（真实并发） | **已验证** |
| blob 已写、DB 未提交 | 调用方主动 `writer.rollback()`（主动回滚模拟） | **等价语义已验证** |
| 真实 commit 故障（连接中断/延迟约束失败） | 未测试 | **NOT VERIFIED** |
| tmp 写入失败 / rename 失败 | 未测试 | **NOT CHECKED（P2-01）** |
| 孤儿清理 TOCTOU | 未测试；CLI 未接入巡检 | **NOT VERIFIED（E 批前）** |

> 不得把"主动 rollback 模拟"表述为"真实 commit 故障已覆盖"。

## 7. 结论（必须区分的四件事）

1. **代码修复是否完成**：D1、D2 已完成，测试通过；
2. **测试是否通过**：是，438 passed；
3. **WorkBuddy 是否可以独立审计**：可以；本轮代码/测试/报告可复核；
4. **持久库迁移是否具备技术准入条件**：**具备**（迁移文件、顺序、回滚、临时集群验证、备份方案均已准备，见迁移准备报告）；
5. **是否仍需 ChatGPT 授权**：**是**。持久库 023/020 执行、G2-A 正式验收均未发生，需单独授权。

---

## 8. 下一阶段建议

1. F1 已由 WorkBuddy 复核 PASS；本轮收尾的整改项（F1 位置、D4/D5/D6/D8 补登、回退条件描述）由 WorkBuddy 抽查；
2. ChatGPT 裁定 G1 冻结状态与 G2-A 验收；
3. 授权后按《G2-A 持久库迁移准备》执行 023→020，并跑 P1 端到端验收；
4. 验收通过后再讨论 G2-B 多文档研究验证；本轮不启动。
