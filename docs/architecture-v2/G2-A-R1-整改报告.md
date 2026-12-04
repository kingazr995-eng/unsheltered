# G2-A-R1 整改报告（核心正确性）

> 基线：`54cebf4`　代码修复提交：`fd7d0e5`　报告提交：见 `git log`（父 `fd7d0e5`）
> 范围：B1/B2、C1、C2、A3、A1、E1；未改迁移/冻结架构/持久库。

---

## 1. 基线核对

| 项 | 值 |
|---|---|
| 开始 HEAD | `54cebf4` |
| 测试（开始） | 438 passed |
| 持久库 | 17 migrations / 36 tables / 190 rows |
| 指纹 | `58998eb0…747b` |
| 023/020 | 未执行 |

## 2. 修复内容

### 2.1 B1/B2：`verify_hit` 严格区间

`src/unsheltered/services/brief.py`：
- 区间必须满足 `0 <= start < end <= len(text)`；拒绝负数、越界、空区间、反向区间；
- 类型必须是 `int`（显式排除 bool/float/str/None）；ranges 必须是 list 且元素为二元组；
- 不再依赖 Python 切片自动截断；
- 正常引用语义不变。

### 2.2 C1：manifest 哈希校验

`brief._normalized_pages`：
- 读取 manifest 的 `normalized/normalized.json` 路径与 sha256；
- 实际读取文件后重算哈希，不匹配 → `BriefError`，拒绝生成 Brief；
- 文件缺失、哈希格式非法、路径越界均拒绝；
- manifest 损坏不被降级为"引用不匹配"。

### 2.3 C2：Blob 完整性校验接入实际路径

- `parse.parse_document` 在调用解析器前对输入 Blob 重算 sha256；不一致 → `ParseError`，不产生 document；
- 新增 `services/blob_audit.verify_all` + CLI `verify-blobs`：巡检已登记 Blob，篡改/缺失返回非 0；
- `storage.put_blob` 的 OSError 包装为明确 `StorageError`，保留临时文件清理与不覆盖原则。

### 2.4 A3：失败任务同 key 重试

测试覆盖：
- 首次失败：task failed、attempts=0、parsing_run failed、无 document/chunk；
- 同 key 重试：attempts 0→1、task running→succeeded；
- 成功后 document 关联成功的 parsing_run，可检索/引用。

### 2.5 A1：tmp/rename 故障注入

测试覆盖：
- `os.fsync` 失败 → `StorageError`；临时文件清理；无最终 Blob；无 source_file 行；
- `os.replace` 失败 → 同上；
- 检查数据库状态，不只检查异常抛出。

### 2.6 E1：独立复现

见 `G2-A-R1-独立复现说明.md`；干净检出中完成解析环境、主环境与 23 项 G2-A 测试（实测）。

## 3. 测试与探针证据

| 证据 | 结果 |
|---|---|
| 全量测试 | **444 passed**（438 + 6 新增） |
| 独立探针（`scripts/probe_g2a_r1.py`） | B1/B2 8 个非法用例全拒绝；C1 manifest 篡改被拒；C2 Blob 篡改被拒、audit 发现 mismatch、0 document |
| 干净检出 G2-A 测试 | 23 passed |
| 探针证据文件 | `env/evidence/g2a-r1-probe.json` |

探针关键输出（摘要）：
- B1/B2：valid=true，invalid_all_rejected=true（8 例）；
- C1：`manifest 哈希不匹配：期望 8158…，实际 b9d2…`；
- C2：`Blob 完整性校验失败：期望 393a…，实际 d121…`；mismatches=1；documents_created=0。

## 4. 验证边界（明确区分）

| 路径 | 状态 |
|---|---|
| 并发同 SHA ingest（真实线程） | 已验证（前轮） |
| blob 已写、DB 未提交（主动 rollback 模拟） | 等价语义已验证；**非真实 commit 故障** |
| 真实 commit 故障（连接中断/延迟约束失败） | **NOT VERIFIED** |
| tmp 写失败 / rename 失败 | **本轮已验证**（故障注入） |
| 孤儿清理 TOCTOU | **NOT VERIFIED**（CLI 未接巡检；E 批前） |
| D4/D5/D6/D8 | 未修复，保留 P2 backlog |

## 5. Git 与数据库状态

| 项 | 值 |
|---|---|
| 代码提交 | `fd7d0e5` |
| 报告提交 | 见 `git log`（父 `fd7d0e5`） |
| 工作区 | 提交后干净 |
| 持久库 | 未变：17 migrations / 36 tables / 190 rows |
| 指纹 | `58998eb0…747b` |
| 迁移 | 未执行 023/020；未改迁移/回滚 |

## 6. 未解决 / NOT CHECKED

1. 真实 commit 故障未验证；
2. TOCTOU（孤儿清理）未验证；
3. D4（跨页 chunk）、D5（Brief 空结果语义）、D6（失败残留 artifacts）、D8（v1.2 文档）未修复；
4. pdfplumber 干净环境未重建（命令同构，未实测）；
5. 全量 444 在干净检出中的复跑未做（主仓库已跑）。

## 7. 结论

- 代码修复：B1/B2、C1、C2、A3、A1 已完成并验证；
- 测试：444 passed；独立探针通过；干净检出 G2-A 23 passed；
- 持久库：未动，迁移仍待授权；
- 本报告不宣称所有风险闭合；NOT CHECKED 项保留。
