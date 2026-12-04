# G2-A 问题清单（P0 / P1 / P2）

> 批次：G2-A-R1 整改　基线：`fd7d0e5`
> 原则：P0 立即停止并上报；P1 在授权内修复并补测；P2 进 backlog，不扩大范围。

## P0（架构/数据安全/不可逆）

**无。** 本轮未发现需要停止操作的 P0 问题；持久库未被修改。

## P1（功能 Bug / 可靠性）

| # | 问题 | 状态 | 证据 |
|---|---|---|---|
| P1-01 | `find_orphan_blobs` 用 `documents.file_sha256` 判定引用，未解析的 source_file 会被误判/误删（D1） | **已修复** | `src/inbox.py`；`test_unparsed_source_file_is_not_orphan` |
| P1-02 | 并发同 SHA ingest 可能触发唯一约束报错（D2） | **已修复** | `attach_file` 捕获 UniqueViolation 回查；`test_concurrent_same_sha_ingest` |
| P1-03 | blob 已写入但 DB 未提交时，孤儿识别与清理（D2） | **等价语义已验证**（主动 rollback 模拟）；真实 commit 故障 **NOT VERIFIED** | `test_blob_after_rollback_is_detected_and_cleanable` |
| P1-04 | B1/B2：`verify_hit` 对负索引/越界/非法区间宽容 | **已修复** | `_valid_ranges` + `test_verify_hit_rejects_invalid_ranges` |
| P1-05 | C1：Brief 未校验 manifest 记录的文件哈希 | **已修复** | `_normalized_pages` + `test_manifest_tamper_rejects_brief` |
| P1-06 | C2：Blob 完整性校验未接入实际路径 | **已修复** | parse 入口校验 + `blob_audit.verify_all` + CLI `verify-blobs` + 篡改测试 |
| P1-07 | A3：失败任务同 key 重试未测试 | **已修复** | `test_retry_failed_task_same_key` |
| P1-08 | A1：tmp 写失败/rename 失败未注入 | **已修复**（覆盖原 P2-01） | `test_tmp_write_failure_cleanup`、`test_rename_failure_cleanup` |

## 验证边界（主动模拟 vs 真实故障）

| 路径 | 验证方式 | 状态 |
|---|---|---|
| 并发同 SHA ingest | 双线程真实并发（Barrier + 独立连接） | **已验证** |
| blob 已写、DB 未提交 | 调用方主动 `rollback()` 模拟 | **等价语义已验证** |
| tmp 写失败 / rename 失败 | 故障注入（fsync/replace） | **已验证（本轮）** |
| 孤儿清理 TOCTOU | 未测试 | **NOT VERIFIED（E 批前）** |
| 真实 commit 故障（连接中断/延迟约束失败） | 未测试（主动 rollback 仅为等价模拟） | **NOT VERIFIED** |

> 主动 rollback 模拟 ≠ 真实 commit 故障；不得据此宣称所有提交失败路径已覆盖。

## 本轮已闭环（原 P2-01 / P2-07）

- P2-01 tmp 写失败 / rename 失败故障注入：已由 P1-08 覆盖并关闭；
- P2-07 审计报告位置：F1 报告位于 `/Users/zhuoma/WorkBuddy/spaces/2026_12_04_23-23-55/审计报告-F1单点修正复核.md`，结论 PASS；D1–D8 见同目录 G2A 实施审计 §6。

## P2（文档/体验/性能/测试补强）

| # | 问题 | 说明 | 计划 |
|---|---|---|---|
| P2-02 | Brief 校验路径固定 `artifacts/g2a` | 未配置化 | 环境配置化时处理 |
| P2-03 | review_items 生成范围有限 | 仅 review_required/provisional/layout uncertain | 按真实需求扩展 |
| P2-04 | documents 回退在 post-020 仍生效 | 实际实现：source_files 命中即返回；**未命中一律回退 documents**（非"仅表不存在时"）；保守但可能掩盖 post-020 孤儿；代码 docstring 也需同步（本轮不改代码） | 旧 ingress 退役后移除；A 批前同步注释 |
| P2-05 | 回滚依赖数据预检 | 不兼容数据会中止，需人工处理 | 运维 runbook 已记录 |
| P2-06 | 迁移 CLI 无“只执行单条”参数 | 分别授权时需临时目录或手工脚本 | 迁移工具增强（非阻塞） |
| P2-08 | 文档索引未覆盖全部新增报告 | 已补本轮三份 | 持续维护 |
| P2-09（D4） | 跨页 chunk 0 样本；`verify_hit` 只读单页，跨页 chunk 会校验失败 | 等级 **中低**；原始时点：**B 批前 / 若有跨页输入前** | B 批前补样本与实现 |
| P2-10（D5） | `build_brief` 引用不足 3 条时抛异常，与 v1.1 §8.3"空结果"语义不符 | 等级 **低**；原始时点：**可延期** | 语义对齐时处理 |
| P2-11（D6） | 解析失败残留半成品 artifacts 目录（无 DB 行） | 等级 **低**；原始时点：**可延期** | 清理策略补强 |
| P2-12（D8） | v1.2 文档仓库内不存在，task_id/attempt/retry 细则无法逐字对照 | 等级 **低**；原始时点：**若 v1.2 存在需补验** | 文档归档后补验 |
| P2-13（L1） | F1 报告 L1：路线图 `:55` 索引清单表述待与数据模型 §6 对齐 | 等级 **低**；时点：**A 批迁移文件编写前** | A 批前修订文档 |
