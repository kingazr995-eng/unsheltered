# G2-B-P0.1 备份与恢复演练报告

> 授权范围：仅备份/校验/独立临时集群恢复演练；**未执行 023/020，未修改持久库**。
> 执行时间：2026-12-05 01:27 (+08)
> 持久库：17 migrations / 36 tables / 190 rows；指纹 `58998eb0…747b`

---

## 1. 备份文件

| 项 | 值 |
|---|---|
| 数据库 dump | `backups/g2b-p0.1-unsheltered-20261204T172717Z.dump` |
| 格式/大小 | custom（gzip），169 KB |
| SHA256 | `d6e1e4474452d66c670765a3bb90671b984969a58c151fe97d400ae50572f55c` |
| 文件资料备份 | `backups/g2b-p0.1-files-20261204T172717Z.tar.gz`（29 KB） |
| 文件备份 SHA256 | `0e3055cd7ff34d6adb6793117eb23a93fbbdcd44a8d5707390869d9d96ccf5b3` |
| 备份范围 | inbox/、env/evidence/、config/（不含密钥） |
| managed_storage | **目录当前不存在**（0 blob）；不纳入 tar，报告中记录为 N/A |

> `backups/` 已被 .gitignore 忽略；dump/tar 不入库。

## 2. dump 可读性

`pg_restore --list` 成功，TOC Entries = 356，dbname=unsheltered，压缩 gzip。
**仅凭此不判定恢复成功**；下方为实际恢复验证。

## 3. 独立临时集群恢复演练

- 环境：pgserver 临时 PostgreSQL 16 + pgvector，独立 data 目录；
- 操作：创建空集群 → `CREATE DATABASE unsheltered`（与源库同名）→
  `pg_restore --no-owner --no-privileges` 导入 dump；
- **未连接持久库执行恢复**；演练后销毁临时集群；
- 恢复后未做业务写入。

## 4. 恢复前后基线对比

| 指标 | 持久库（备份前） | 临时恢复库 | 结果 |
|---|---|---|---|
| migrations | 17 | 17 | 一致 |
| tables | 36 | 36 | 一致 |
| rows | 190 | 190 | 一致 |
| 完整指纹 | `58998eb0aae9fe80e3760126e86f4fcc5b2a3d94c40c5685c6ad2c677396747b` | **同左** | **完全一致** |

> 数据不是只看 count：恢复库的指纹按同一算法复算（含每表行数、数据库名、迁移列表），与源库逐位一致。

## 5. 文件备份校验

- 解包到临时目录，逐目录 `diff -r`：inbox / env/evidence / config **全部一致**；
- tar 的 SHA256 已记录；
- 未包含 `.env` 或任何密钥（`config/` 只含 models.yaml/holidays 等配置）。

## 6. 演练中发现的问题

1. **指纹包含数据库名**：首次恢复使用库名 `restored`，表/行/迁移一致但指纹不同（`dbs` 列表不同）；
   改为同名 `unsheltered` 后指纹完全一致。→ 恢复验证必须使用同名库，或显式忽略 dbs 差异。
2. **managed_storage 当前不存在**：此前报告写“空”，实际目录未创建；备份记录为 N/A，B-1 首次入库时会创建。
3. `pg_restore --list` 成功不代表数据正确；本次已实际恢复并逐表计数/指纹核验。

## 7. 结论与边界

- 备份可用、可读、可恢复；独立临时集群恢复后与源库**完全一致**；
- 文件备份完整可校验；
- 持久库未被写入/修改；指纹仍为 `58998eb0…747b`；
- 本报告不构成 023/020 执行授权。
