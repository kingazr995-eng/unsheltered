# G2-A 问题清单（P0 / P1 / P2）

> 批次：G2-A 收尾　基线：`1455e9c`
> 原则：P0 立即停止并上报；P1 在授权内修复并补测；P2 进 backlog，不扩大范围。

## P0（架构/数据安全/不可逆）

**无。** 本轮未发现需要停止操作的 P0 问题；持久库未被修改。

## P1（功能 Bug / 可靠性）

| # | 问题 | 状态 | 证据 |
|---|---|---|---|
| P1-01 | `find_orphan_blobs` 用 `documents.file_sha256` 判定引用，未解析的 source_file 会被误判/误删（D1） | **已修复** | `src/inbox.py`；`test_unparsed_source_file_is_not_orphan` |
| P1-02 | 并发同 SHA ingest 可能触发唯一约束报错（D2） | **已修复** | `attach_file` 捕获 UniqueViolation 回查；`test_concurrent_same_sha_ingest` |
| P1-03 | blob 已写入但 DB 未提交时，孤儿识别与清理未验证（D2） | **已验证** | `test_blob_after_rollback_is_detected_and_cleanable` |

## P2（文档/体验/性能/测试补强）

| # | 问题 | 说明 | 计划 |
|---|---|---|---|
| P2-01 | rename/fsync 故障注入未做 | 仅验证正常协议与缺文件错误 | 可靠性测试补强（G2-B 前） |
| P2-02 | Brief 校验路径固定 `artifacts/g2a` | 未配置化 | 环境配置化时处理 |
| P2-03 | review_items 生成范围有限 | 仅 review_required/provisional/layout uncertain | 按真实需求扩展 |
| P2-04 | pre-020 legacy 回退 | `_blob_referenced` 仍保留 documents 回退 | 020 全面启用、旧 ingress 退役后移除 |
| P2-05 | 回滚依赖数据预检 | 不兼容数据会中止，需人工处理 | 运维 runbook 已记录 |
| P2-06 | 迁移 CLI 无“只执行单条”参数 | 分别授权时需临时目录或手工脚本 | 迁移工具增强（非阻塞） |
| P2-07 | WorkBuddy v2/F1 报告未入库 | 本机无复核报告文件 | 请审计方提供归档 |
| P2-08 | 文档索引未覆盖全部新增报告 | 已补本轮三份 | 持续维护 |
