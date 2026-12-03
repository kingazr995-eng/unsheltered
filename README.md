# UNSHELTERED · 后端系统（Phase 1）

个人知识管理与 AI 研究生产系统的后端。双核心：**个人知识核心** + **研究与生产核心**，共享一层证据。

> 当前进度：Phase 1（项目结构 / 数据库设计 / Docker 部署）。
> 状态：数据库已在真实 PostgreSQL 16 + pgvector 上跑通，51 个测试通过。
> **Docker 部分未在本机验证**（本机没有 Docker，Docker Hub 不可达），见 `docs/05-验收标准.md`。

---

## 30 秒跑起来（不需要 Docker）

```bash
cd ~/projects/unsheltered
python3 -m venv .venv
.venv/bin/pip install -r requirements-dev.txt
.venv/bin/python -m pytest -q
# 期望：51 passed
```

测试会自己起一个内嵌 PostgreSQL（pgserver），跑完销毁。

## 有 Docker 时

```bash
cp .env.example .env      # 改密码
docker compose up -d db
docker compose run --rm migrate
docker compose run --rm migrate health
```

## 这套系统的核心不是表，是"拒绝"

| 规则 | 数据库的反应 |
|---|---|
| 知识卡没有出处 | 插入失败（`source_id` / `locator` NOT NULL） |
| AI 抽取的卡片没审核就想用 | 插入断言失败（触发器查 `review_state`） |
| 研究报告没签审核就写脚本 | 插入失败（触发器查 `approved_by`） |
| 第 5 类素材想进剪辑 | 插入失败（触发器查 `license`） |
| 想删除原始资料 | 删除失败（`forbid_hard_delete`） |
| 想改写历史结论 | 更新失败（`forbid_update`） |
| 学科代码写错一个字符 | 插入失败（触发器查 `disciplines` 160 条） |

每一条都有对应的测试，见 `docs/04`。

## 目录

```
migrations/   10 个迁移（001-010），按编号执行
src/          配置 / 连接 / 迁移执行器 / 词表镜像 / CLI
scripts/      从 Obsidian 词表生成学科种子
tests/        51 个用例，7 个文件
docs/         设计说明 / 数据结构 / 实施步骤 / 测试报告 / 验收标准 / 部署 / 排错
```

## 文档

| 文档 | 读它做什么 |
|---|---|
| [01 设计说明](docs/01-设计说明.md) | 为什么这样分层，已知风险 |
| [02 数据结构](docs/02-数据结构.md) | 21 张表 + 每条约束的理由 |
| [03 实施步骤](docs/03-阶段一实施步骤.md) | 从零到跑通，逐条命令 + 预期输出 |
| [04 测试报告](docs/04-测试说明与测试报告.md) | 51 个用例测什么，实测输出，4 个真实缺陷 |
| [05 验收标准](docs/05-验收标准.md) | 已完成 / 未验证 / 未开始，分开写 |
| [06 部署手册](docs/06-部署手册.md) | 服务器部署 + 备份 + 安全清单 |
| [07 故障排查](docs/07-故障排查.md) | 真实踩过的坑 |

## 和 Obsidian 知识库的关系

两者共用三样东西，由测试保证不漂：

1. **ID 体系**：`KN-THR-0001`、`SRC-BOOK-0001`、`OBS-0001`…
2. **学科词表**：`~/UNSHELTERED/00_SYSTEM/taxonomy/disciplines.psv` → 生成 `010_seed_disciplines.sql`
3. **locator 正则**：数据库约束 / Python 词表 / Obsidian 校验脚本，三处逐字一致

改任何一处而没改另外两处，`pytest tests/test_taxonomy_sync.py tests/test_schema_static.py` 会失败。

## 下一阶段

Phase 2：DeepSeek 统一调用服务。前置缺口——**DeepSeek 官方没有 embeddings 接口**，
向量来源要先定（本地 bge-m3 / 第三方 / 先只用全文检索），见 `docs/01` 第四节。
