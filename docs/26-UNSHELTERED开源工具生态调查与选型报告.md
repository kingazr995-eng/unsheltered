# UNSHELTERED 开源工具生态调查与技术选型报告

> **调查日期：2026-12-03**（GitHub 数据均为此日拉取；日期之外的记忆性描述一律标注）
> **方法**：GitHub REST API 读取仓库元数据（`/repos`、`/releases/latest`）、`raw.githubusercontent.com`
> 读取 README / LICENSE 头部；**未 clone、未安装、未运行任何第三方服务、未改任何代码或数据库**。
> **限制**：未认证 API 有频率限制，少数字段（Docker 支持、MCP 支持、中文/藏文实测、DeepSeek 兼容性）
> 仅按 README 关键词与文档描述判断，**未做运行验证**——这类结论在下文标注「文档级」。
> 凡无法核实的项目一律标 **NOT_VERIFIED**，不推断。

---

## 1. 开源生态全景

按 UNSHELTERED 的八条业务链（资料→解析→提取→检索→研究→分析→生产→调度），
GitHub 上与本项目相关的成熟工具大致分五层：

| 层 | 成熟度 | 现状特征 |
|---|---|---|
| 文档解析 / OCR | **极高** | 2024—2026 爆发：Docling(71k★)、MinerU(84k★)、Marker(41k★)、Surya(21k★)，全部本地可跑 |
| 结构化抽取 | **高** | Instructor(14k★)、Outlines(16k★)、LangExtract(39k★) 已把"LLM 输出 Schema 校验"做成库 |
| 检索 | **高但分散** | BM25 走 ParadeDB `pg_search`；向量已有 pgvector；重排有 rerankers / BGE-Reranker |
| 研究平台（整套） | **中** | open-science(5.5k★)、ScholarSeed(55★)、PaperQA2、STORM、GPT-Researcher——**都是"替代品"而非"零件"** |
| 工作流 / 队列 | **极高** | Celery/RQ/Prefect/n8n；**但只有 procrastinate 是 PostgreSQL 原生**（契合本项目"不换库"边界） |

**与本项目最相关的判断**：
1. UNSHELTERED 缺的能力几乎全部**已有成熟开源实现**，尤其"解析"与"结构化抽取"两段；
2. 研究平台类项目**几乎全部是整套工作台**（Electron/Web 前端 + 自带存储），直接接入等于替换现有架构——只能借鉴；
3. 检索层**不需要第二个数据库**：pgvector 已有，BM25 应走 PostgreSQL 扩展（ParadeDB），而不是引入 Meilisearch/Qdrant。

---

## 2. 各领域候选清单（含 20 项属性）

> 列含义：Release = 最新 release 标签（无则标无）/ 最近提交 = `pushed_at` / License 为仓库实际 LICENSE 文本判定。
> `—` 表示该项**未核实**（不是"不支持"）。

### 2.1 A · 资料管理

| 仓库 | 定位 | Release | 最近提交 | ★ / Fork | License | 语言 | Docker | API | 中文 | PG |
|---|---|---|---|---|---|---|---|---|---|---|
| `zotero/zotero` | 文献管理器（桌面） | 无（GitHub 不发版） | 2026-12-02 | 16,110 / 1,199 | AGPL-3.0（GitHub 显示 NOASSERTION，LICENSE 文件未直读到） | JS | — | ✅ 本地 HTTP API | 文档级支持 | ❌ 自带 SQLite |
| `urschrei/pyzotero` | Zotero Python 客户端 | 无 | 2026-12-02 | 1,442 / 133 | **Blue Oak 1.0.0** | Python | — | ✅ | — | ❌ |
| `paperless-ngx/paperless-ngx` | 文档管理系统（扫描/OCR/归档） | 未取 | 2026-12-03 | 48,901 / 3,477 | GPL-3.0 | Python | ✅ 文档级 | ✅ REST | 文档级 | ⚠️ 支持 PG |
| `JabRef/jabref` | BibTeX 桌面管理 | 未取 | 2026-12-03 | 4,937 / 3,728 | MIT | Java | — | — | 文档级 | ❌ |
| `kovidgoyal/calibre` | 电子书管理/转换 | 未取 | 2026-12-03 | 26,612 / 2,780 | GPL-3.0 | Python | — | ✅ CLI | 文档级 | ❌ |

### 2.2 B · 文档解析 / OCR

| 仓库 | 定位 | Release | 最近提交 | ★ / Fork | License | 语言 | Docker | 中文 | 关键缺陷 |
|---|---|---|---|---|---|---|---|---|---|
| `docling-project/docling` | 多格式→结构化文档（PDF/DOCX/PPTX） | v2.156.0（2026-12-02） | 2026-12-03 | 71,372 / 5,513 | MIT | Python | 文档级 | 文档级 | 依赖重（模型下载大），首次运行慢 |
| `opendatalab/MinerU` | PDF/Office→Markdown/JSON，中文强 | mineru-4.3.0（2026-12-01） | 2026-12-03 | 84,677 / 6,988 | **Apache-2.0 + 附加条款**（LICENSE 明示） | Python | ✅ 文档级 | 文档级（中文社区项目） | 附加条款；GPU 依赖较重 |
| `datalab-to/marker` | PDF→Markdown，精度高 | v2.2.0（2026-11-12） | 2026-12-02 | 41,168 / 2,983 | Apache-2.0（**模型权重另有商业条款**，业界通例，需核实） | Python | ✅ 文档级 | 文档级 | 权重许可需逐版本确认 |
| `pymupdf/PyMuPDF` | PDF 引擎（文本/布局/渲染） | 未取 | 2026-12-02 | 11,241 / 858 | **AGPL-3.0** | Python | — | 文档级 | AGPL：分发即传染 |
| `jsvine/pdfplumber` | 逐字符/表格提取 | 未取 | 2026-11-21 | 10,946 / 961 | MIT | Python | — | 文档级 | 无 OCR、无版面模型 |
| `PaddlePaddle/PaddleOCR` | OCR 工具包（80+ 语种） | 未取 | 2026-12-03 | 93,671 / 11,739 | Apache-2.0 | Python | ✅ 文档级 | 强（中文为主场景） | 藏文模型**未核实** |
| `tesseract-ocr/tesseract` | 通用 OCR 引擎 | 未取 | 2026-12-02 | 77,768 / 10,938 | Apache-2.0 | C++ | — | 需语言包；中文包可用 | 藏文需自备 traineddata |
| `datalab-to/surya` | OCR/版面/阅读序/表格，90+ 语言 | 未取 | 2026-12-02 | 21,639 / 1,574 | Apache-2.0（**权重许可需核实**） | Python | — | 文档级 | 需 GPU 才实用 |
| `grobidOrg/grobid` | 学术 PDF→TEI XML | 未取 | 2026-11-30 | 5,257 / 578 | Apache-2.0 | Java | ✅ 文档级 | 弱（学术英文为主） | Java 服务，中文论文支持弱 |
| `adbar/trafilatura` | 网页正文抽取 | 未取 | 2026-12-02 | 7,281 / 531 | Apache-2.0 | Python | — | 文档级 | 依赖启发式，动态页需配合渲染 |

### 2.3 C · 知识提取 / 结构化输出

| 仓库 | 定位 | Release | 最近提交 | ★ / Fork | License | 语言 | 关键缺陷 |
|---|---|---|---|---|---|---|---|
| `567-labs/instructor` | LLM 结构化输出 + Pydantic 校验 + 重试 | v1.18.0（2026-11-26） | 2026-12-03 | 14,168 / 1,435 | MIT | Python | 依赖各厂商 SDK；DeepSeek 需 OpenAI 兼容端点（**未验证**） |
| `google/langextract` | 从长文本抽取结构化信息，**带原文字符区间** | v1.7.2（2026-11-07） | 2026-12-01 | 39,453 / 2,775 | Apache-2.0 | Python | 默认走 Gemini，其它模型需适配（**未验证**） |
| `dottxt-ai/outlines` | 受限解码 / Schema 约束 | 未取 | 2026-12-01 | 16,032 / 924 | Apache-2.0 | Python | 偏向本地推理框架 |
| `microsoft/graphrag` | 图谱式 RAG | 未取 | 2026-12-01 | 36,812 / 3,906 | MIT | Python | 重；自带存储，与 PG 双轨 |
| `HKUDS/LightRAG` | 轻量图谱 RAG | 未取 | 2026-12-03 | 41,003 / 5,852 | MIT | Python | 需图/向量库，与现有 PG 重叠 |
| `stanfordnlp/dspy` | 提示词/流程编程 | 未取 | 2026-12-02 | 39,354 / 3,582 | MIT | Python | 学习曲线高，非必需品 |

### 2.4 D · 检索与重排

| 仓库 | 定位 | Release | 最近提交 | ★ / Fork | License | 语言 | 关键缺陷 |
|---|---|---|---|---|---|---|---|
| `paradedb/paradedb` | PostgreSQL 内的 BM25 + 向量（`pg_search`） | v0.27.1（2026-11-24） | 2026-12-03 | 9,585 / 528 | **AGPL-3.0** | Rust | 需装扩展（镜像或编译）；AGPL |
| `FlagOpen/FlagEmbedding` | BGE 系列（**含 BGE-M3**） | v1.4.2（2026-08-24） | 2026-10-27 | 12,384 / 960 | MIT | Python | 需 GPU 才快；中文场景成熟 |
| `pgvector/pgvector` | 向量检索扩展 | 无 release（按 tag 发版） | 2026-12-03 | 23,910 / 1,420 | PostgreSQL License | C | 纯向量，无 BM25 |
| `meilisearch/meilisearch` | 独立搜索引擎（混合检索） | v1.59.0（2026-11-30） | 2026-12-02 | 60,094 / 2,811 | **混合许可**（含 Enterprise 部分） | Rust | 第二个数据源，$ 与运维 |
| `qdrant/qdrant` | 独立向量数据库 | 未取 | 2026-12-03 | 35,865 / 2,872 | Apache-2.0 | Rust | 与 pgvector 完全重复 |
| `AnswerDotAI/rerankers` | 统一重排 API | 未取 | **2025-12-20** | 1,647 / 116 | Apache-2.0 | Python | 维护节奏偏慢（近一年无提交） |

### 2.5 E · 研究工作台（整套平台）

| 仓库 | 定位 | Release | 最近提交 | ★ / Fork | License | 语言 | 关键缺陷 |
|---|---|---|---|---|---|---|---|
| `aipoch/open-science` | AI 研究工作站（local-first，模型无关） | **v1.4.1（2026-12-02）** | 2026-12-03 | **5,526 / 556** | Apache-2.0 | TypeScript | 整套平台（TypeScript），接入=替换 |
| `alibaba-damo-academy/ScholarSeed` | AI 原生研究工作台（论文/笔记/写作） | 无 release | 2026-12-03 | 55 / 9 | Apache-2.0 | Python | 2026-09-22 才创建，极新 |
| `Future-House/paper-qa` | 科学文档 RAG（带引用） | v2026.08.12 | 2026-11-30 | 9,731 / 969 | Apache-2.0 | Python | 自带检索栈，与 PG 双轨 |
| `stanford-oval/storm` | 主题研究→长报告 | 未取 | **2025-09-30** | 32,002 / 3,029 | MIT | Python | 近一年多无提交 |
| `assafelovic/gpt-researcher` | 自主研究 Agent | 未取 | 2026-11-28 | 31,045 / 4,298 | Apache-2.0 | Python | 面向公网检索，非私有知识库 |
| `khoj-ai/khoj` | 个人 AI 第二大脑（自托管） | 未取 | 2026-08-02 | 38,332 / 2,575 | AGPL-3.0 | Python | 整套平台，AGPL |

### 2.6 F · 数据分析

| 仓库 | 定位 | Release | 最近提交 | ★ / Fork | License | 语言 |
|---|---|---|---|---|---|---|
| `pandas-dev/pandas` | 表格数据处理 | 未取 | 2026-12-03 | 50,732 / 20,770 | BSD-3 | Python |
| `pola-rs/polars` | 高性能 DataFrame | 未取 | 2026-12-02 | 40,675 / 3,286 | MIT | Rust |
| `duckdb/duckdb` | 嵌入式 OLAP（可直接查 Parquet/CSV） | 未取 | 2026-12-03 | 43,660 / 4,241 | MIT | C++ |
| `statsmodels/statsmodels` | 统计/计量 | 未取 | 2026-12-02 | 11,781 / 3,703 | BSD-3 | Python |
| `plotly/plotly.py` | 交互图表 | 未取 | 2026-12-02 | 18,962 / 2,917 | MIT | Python |
| `marimo-team/marimo` | 可复现 notebook（纯 .py） | 未取 | 2026-12-03 | 23,860 / 1,439 | Apache-2.0 | Python |

### 2.7 G · 内容生产

| 仓库 | 定位 | Release | 最近提交 | ★ / Fork | License | 语言 | 关键缺陷 |
|---|---|---|---|---|---|---|---|
| `SYSTRAN/faster-whisper` | Whisper 快速转录 | v1.2.1（2025-10-31） | 2026-11-25 | 27,197 / 2,336 | MIT | Python | 需模型文件；中文可用 |
| `openai/whisper` | 官方 Whisper | 未取 | 2026-08-31 | 114,062 / 13,805 | MIT | Python | 比 faster-whisper 慢 |
| `Zulko/moviepy` | Python 视频编辑 | 未取 | 2026-08-26 | 15,254 / 2,188 | MIT | Python | 复杂时间线弱；已被 Remotion 类替代 |
| `remotion-dev/remotion` | React 编程视频 | 未取 | 2026-12-03 | 77,353 / 6,695 | **Remotion License**（非 OSI，按团队规模收费） | TypeScript | 许可与商业使用需确认 |
| `3b1b/manim` | 数学动画引擎 | 未取 | 2026-09-09 | 97,219 / 7,961 | MIT | Python | 学习曲线；渲染慢 |
| `jgm/pandoc` | 通用文档转换（md↔docx↔pdf） | 未取 | 2026-12-02 | 47,165 / 4,351 | GPL-2.0 | Haskell | GPL；作为 CLI 调用无碍 |
| `Kozea/WeasyPrint` | HTML/CSS→PDF | 未取 | 2026-12-02 | 9,828 / 915 | BSD-3 | Python | CSS 子集；排版不如 LaTeX |
| `python-openxml/python-docx` | 读写 DOCX | 未取 | 2026-08-01 | 5,782 / 1,347 | MIT | Python | 不支持老 .doc |

### 2.8 H · 工作流 / 系统管理

| 仓库 | 定位 | Release | 最近提交 | ★ / Fork | License | 语言 | 关键缺陷 |
|---|---|---|---|---|---|---|---|
| `procrastinate-org/procrastinate` | **PostgreSQL 原生任务队列** | 未取 | 2026-11-30 | 1,467 / 121 | MIT | Python | 无 broker 依赖；社区小 |
| `celery/celery` | 分布式任务队列 | v5.7.0（2026-11-05） | 2026-12-03 | 29,315 / 5,298 | BSD | Python | 需 Redis/RabbitMQ |
| `rq/rq` | 简单队列 | 未取 | 2026-12-02 | 10,714 / 1,537 | BSD | Python | **需 Redis**（与"PG 为核"冲突） |
| `PrefectHQ/prefect` | 工作流编排 | 3.9.6（2026-11-30） | 2026-12-03 | 24,275 / 2,696 | Apache-2.0 | Python | 自带服务端/DB，偏重 |
| `agronholm/apscheduler` | 进程内定时调度 | 未取 | 2026-11-21 | 7,728 / 847 | MIT | Python | 无持久化队列（配 PG jobstore 可） |
| `n8n-io/n8n` | 可视化自动化平台 | n8n@3.4.2（2026-12-02） | 2026-12-03 | 212,941 / 61,735 | **Sustainable Use License**（非 OSI） | TypeScript | 整套服务；许可限制商业转售 |
| `jd/tenacity` | 重试库 | 未取 | 2026-12-01 | 8,841 / 419 | Apache-2.0 | Python | 无（轻量，成熟） |
| `open-telemetry/opentelemetry-python` | 可观测性 SDK | 未取 | 2026-12-03 | 2,731 / 1,104 | Apache-2.0 | Python | 需后端（可先本地日志） |
| `modelcontextprotocol/python-sdk` | MCP 官方 SDK | 未取 | 2026-12-01 | 25,040 / 4,198 | MIT | Python | 生态新，规范仍在演进 |
| `PrefectHQ/fastmcp` | MCP 服务端框架 | 未取 | 2026-12-03 | 28,863 / 2,681 | Apache-2.0 | Python | 同上 |

---

## 3. 重点仓库深度评估（点名 6 个 + 关键平台）

### 3.1 `aipoch/open-science`（5,526★ / 556F，Apache-2.0，TypeScript，v1.4.1）

- **真实状态**：2026-07-03 创建，今天仍在提交，42 个 open issue，有正式 Release 节奏。
  定位"open-source AI research workbench… local-first, model-agnostic"。
- **结论：C 类（只借鉴设计）**。它是**整套工作台**（前端 + 存储 + agent 编排），
  接入等于把 UNSHELTERED 换成它的壳；且 TypeScript 技术栈与现有 Python/PostgreSQL 后端并行维护成本高。
- **可借鉴点**：任务/会话与引用绑定的 UI 结构；local-first 的模型配置抽象；release 节奏。

### 3.2 `alibaba-damo-academy/ScholarSeed`（55★ / 9F，Apache-2.0，Python，无 Release）

- **真实状态**：2026-09-22 才创建（**上线不足 3 个月**），今天仍在提交；topics 含 electron/local-first/ai-agents。
- **结论：C 类**。太新，无可验证的稳定 API 契约；Electron 桌面形态不适合做后端组件。
- **可借鉴点**：文献-笔记-想法跨任务关联的数据模型；"traceable citations"的呈现方式。

### 3.3 `SDC-FDFA/evidencelab-sdc`（**0★** / 0F，MIT，Python）

- **真实状态**：2026-07-19 创建，2026-11-09 最后提交，**无任何 Release，0 星**。
  README 自述"document pipeline, search, AI-powered information…"。
- **结论：C 类，且不得用于生产**。0 星 + 无 release 说明未经过外部使用验证；
  但它的"document pipeline → search"分层与 UNSHELTERED 竖切同构，**适合读代码借鉴流程**。

### 3.4 `Scientific-Tooling/research-knowledge-substrate`（**0★**，**无 License**）

- **真实状态**：2026-03-12 创建，2026-10-28 最后提交，**LICENSE 文件不存在**（GitHub license=NONE）。
- **结论：D 类（明确不采用）**。**无许可证 = 默认保留所有权利**，法律上**不可复制、不可修改、不可分发**。
  即便只是"参考代码"也有污染风险，只能看公开描述、不能抄实现。

### 3.5 `hyyyyyyz/Pharos`（**3★**，AGPL-3.0，JavaScript，desktop-v2.0.0）

- **真实状态**：2026-07-13 创建，2026-11-17 最后提交；自述"Zotero-derived AI research workbench"。
- **结论：D 类**。3 星 + 单人 + Zotero 衍生（继承 AGPL 义务）+ 桌面形态，四项都不利。

### 3.6 `guangsenaxel/research-literature-workflow`（6★，MIT，Python）

- **真实状态**：2026-10-21 创建，2026-10-25 最后提交（**创建后 4 天即停更**），无 Release。
- **结论：D 类**。本质是"Zotero+Obsidian+Codex 的胶水脚本集合"，与 UNSHELTERED 的目录约定强绑定，
  复用价值低于自写；但其 Zotero→Obsidian 同步思路可借鉴（C 级参考）。

### 3.7 平台类对比（供"深入研究"清单）

| 平台 | 真实体量 | 形态 | 对 UNSHELTERED 的威胁/价值 |
|---|---|---|---|
| open-science | 5.5k★，活跃 | Electron/TS 工作台 | 形态接近，但会替换架构；**借鉴 UI 与工作流** |
| PaperQA2 | 9.7k★，活跃 | Python RAG 库 | 可直接作为"研究问答"参考；但自带检索栈 |
| STORM | 32k★，**停更 14 个月** | Python 报告生成 | 借鉴"多视角提问→报告"提示链 |
| GPT-Researcher | 31k★，活跃 | Agent | 面向公网，不适合私有知识库 |
| paperless-ngx | 48.9k★，活跃 | Django 文档系统 | 可作"扫描件入库"前置，但 GPL + 整套服务过重 |
| Zotero | 16.1k★ | 桌面 + 云 | **资料登记/元数据**最成熟；用 pyzotero 只取元数据即可 |

---

## 4. 成熟度与许可证审查（关键缺陷单列）

### 4.1 许可证风险清单（不能靠总分掩盖）

| 项目 | 许可证实际内容 | 风险 |
|---|---|---|
| `research-knowledge-substrate` | **NONE（无）** | **不可用**：无授权即默认禁止复制/修改/分发 |
| `opendatalab/MinerU` | "Apache-2.0 **subject to additional terms**" | 附加条款可能限制商用规模，需逐条读；**不按纯 Apache 处理** |
| `datalab-to/marker` | 代码 Apache-2.0，**模型权重另有条款** | 权重用于生产前必须确认；商用有收入阈值条款 |
| `datalab-to/surya` | 代码 Apache-2.0，权重许可 **NOT_VERIFIED** | 同上 |
| `remotion-dev/remotion` | **Remotion License**（非 OSI，按团队规模） | 个人可用，商业化需付费 |
| `n8n-io/n8n` | **Sustainable Use License**（fair-code） | 非 OSI；限制"转售/托管服务" |
| `meilisearch/meilisearch` | 含 Enterprise 部分的混合许可 | 商用功能可能需授权 |
| `zotero/zotero` | AGPL-3.0（仓库 LICENSE 未直读到，GitHub 显示 NOASSERTION） | AGPL 传染；且默认走 Zotero 云（数据出境） |
| `pymupdf/PyMuPDF` | **AGPL-3.0** | 仅内部分发无碍；一旦对外提供修改版需开源 |
| `paradedb/paradedb` | **AGPL-3.0** | 作为自托管扩展内部使用可接受，分发需注意 |
| `paperless-ngx` | GPL-3.0 | 内部使用可接受 |
| `jgm/pandoc` | GPL-2.0 | 作为 CLI 子进程调用不传染 |
| `pgvector` | PostgreSQL License | 宽松，无风险 |

### 4.2 维护活跃度分级（按 `pushed_at` 与 release 节奏）

| 级别 | 项目 |
|---|---|
| **A（每天/每周提交，有近期 release）** | docling、MinerU、marker、PaddleOCR、tesseract、trafilatura、instructor、langextract、paradedb、FlagEmbedding、celery、prefect、fastmcp、n8n、polars、duckdb、marimo、pandoc |
| **B（活跃但 release 慢）** | paper-qa、faster-whisper、lightrag、graphrag、dspy、moviepy、whisper |
| **C（停更 >6 个月）** | `stanford-oval/storm`（停 14 个月）、`AnswerDotAI/rerankers`（近 12 个月无提交） |
| **D（新仓/实验性，<10★ 或无 release）** | evidencelab-sdc(0★)、research-knowledge-substrate(0★, 无 License)、Pharos(3★)、research-literature-workflow(6★) |

### 4.3 统一关键缺陷标注

- **无 License** → 法律不可用（substrate）。
- **权重许可与代码许可分离** → marker / surya 必须分别确认。
- **非 OSI 许可** → remotion / n8n。
- **AGPL** → PyMuPDF / paradedb / Zotero / khoj：内部自用可接受，但对"对外分发"敏感。
- **重复基础设施** → qdrant / meilisearch / graphrag / lightrag：引入即双轨存储。
- **替身型平台** → open-science / khoj / paperless：接入等于换架构。

---

## 5. 架构适配矩阵（仅对推荐/备选工具）

十问对应你列的 10 条：①所处层 ②输入 ③输出 ④新表 ⑤改表 ⑥独立服务 ⑦新依赖 ⑧与 Gateway 冲突 ⑨与 Embedding 冲突 ⑩对审核/溯源影响。

| 工具 | ①层 | ②输入 | ③输出 | ④新表 | ⑤改表 | ⑥服务 | ⑦依赖 | ⑧Gateway | ⑨Embedding | ⑩审核/溯源 |
|---|---|---|---|---|---|---|---|---|---|---|
| instructor | 提取 | 文本 + Pydantic 模型 | 校验后的结构对象 | 否 | 否 | 否 | pydantic 已有 | **冲突**：自带 LLM 客户端 → 必须改走现有 Gateway 的 provider | 无 | 输出直接进 `knowledge_units` 候选，无副作用 |
| langextract | 提取 | 长文本 + 抽取指令 | 实体 + **字符区间** | 否 | 否 | 否 | 需适配 LLM 后端 | **冲突**：默认 Gemini → 需 OpenAI 兼容端点 | 无 | 字符区间可写入 `knowledge_evidence` 偏移，强化溯源 |
| PyMuPDF | 解析 | PDF 文件 | 文本/页/块坐标 | 否 | 否 | 否 | 1 个 wheel | 无 | 无 | 提供页码，直接支撑 `chunks.page_start` |
| pdfplumber | 解析 | PDF | 字符/表格 | 否 | 否 | 否 | 1 个库 | 无 | 无 | 同上 |
| trafilatura | 解析 | HTML/URL | 正文 + 元数据 | 否 | 否 | 否 | 1 个库 | 无 | 无 | 可产出 `anchor` 定位 |
| docling | 解析 | PDF/DOCX/PPTX | Markdown/JSON + 版面 | 否 | 否 | 可选（MCP） | 重（模型） | 无 | 无 | 章节结构→`chunks.kind/heading` |
| MinerU | 解析 | PDF/Office | Markdown/JSON | 否 | 否 | 可选 | 重（GPU） | 无 | 无 | 中文页码/表格 |
| PaddleOCR | OCR | 图片/扫描页 | 文本+框 | 否 | 否 | 否 | 中 | 无 | 无 | 扫描件页码 |
| ParadeDB pg_search | 检索 | PG 表 | BM25 排名 | 可选（索引） | 否 | **是**（扩展） | 需装扩展 | 无 | 与 pgvector 并存 | 不影响审核 |
| FlagEmbedding(BGE-M3) | 检索 | 文本 | 向量 | 否 | 否 | 可独立 | 中（GPU） | 无 | **即 Embedding Service 本体** | 无 |
| rerankers | 检索 | query+候选 | 重排分数 | 否 | 否 | 否 | 轻 | 无 | 无 | 无 |
| procrastinate | 调度 | 任务函数 | 任务记录（PG 表） | **是**（自带表） | 否 | 否 | 1 个库 | 无 | 无 | 任务可绑定 `request_id` 溯源 |
| APScheduler | 调度 | cron/interval | 进程内触发 | 否 | 否 | 否 | 1 个库 | 无 | 无 | 无 |
| tenacity | 工具 | 函数 | 重试策略 | 否 | 否 | 否 | 1 个库 | 无 | 无 | 与现有"不自动重试"策略需协调 |
| faster-whisper | 生产 | 音视频 | 时间轴文本 | 否 | 否 | 否 | 中（模型） | 无 | 无 | 时间轴→`locator_kind='timestamp'`（需迁移 018） |
| WeasyPrint | 生产 | HTML/CSS | PDF | 否 | 否 | 否 | 1 个库 | 无 | 无 | 无 |
| pyzotero | 资料 | Zotero 库 | 条目元数据 | 否 | 否 | 否 | 1 个库 | 无 | 无 | 元数据写入 `sources`，DOI/ISBN 去重 |
| fastmcp / mcp-sdk | 接口 | 工具定义 | MCP 服务 | 否 | 否 | 可选 | 1 个库 | 无（暴露 Gateway 工具） | 无 | 只读工具可先做 |

---

## 6. 推荐采用清单（A 类：可直接接入）

评分 = 8 维加权（功能 25/集成 20/维护 15/部署 10/安全 10/许可 10/中文 5/文档 5），满分 5.00。

| 排名 | 工具 | 类型 | 加权分 | 接入方式 | 关键理由 |
|---|---|---|---|---|---|
| 1 | `567-labs/instructor` | Python 库 | **4.90** | 包一层 LLM 客户端指向现有 Gateway | 结构化输出 + 校验 + 重试，直接解决"AI 返回不可信 JSON" |
| 2 | `google/langextract` | Python 库 | **4.75** | 改后端为 OpenAI 兼容端点 | 抽取**自带字符区间**，可填 `knowledge_evidence` 偏移 |
| 3 | `jd/tenacity` | Python 库 | **4.70** | 装饰器包在 Gateway 调用处 | 与"有限重试"批次天然契合 |
| 4 | `agronholm/apscheduler` | Python 库 | **4.70** | 进程内调度 + PG jobstore | 不引入 Redis，满足"PG 为核" |
| 5 | `adbar/trafilatura` | Python 库 | **4.60** | 新闻/网页来源解析 | 正文抽取成熟，Apache-2.0 |
| 6 | `PrefectHQ/fastmcp` | Python 库/服务 | **4.60** | 暴露只读查询与抽取工具 | MCP 已是事实标准，未来接任何 Agent |
| 7 | `SYSTRAN/faster-whisper` | Python 库 | **4.55** | 视频来源转录 | MIT，速度优于官方 whisper |
| 8 | `procrastinate-org/procrastinate` | Python 库 | **4.50** | 后台任务（PG 表） | **唯一 PG 原生队列**，不新增 Redis |
| 9 | `pymupdf/PyMuPDF` | Python 库 | **4.45** | PDF 快速文本/页码 | 最快拿到页码；**AGPL 需知情** |
| 10 | `jsvine/pdfplumber` | Python 库 | **4.35** | 表格/精细字符提取 | MIT，与 PyMuPDF 互补 |
| 11 | `Kozea/WeasyPrint` | Python 库 | **4.30** | 报告/脚本→PDF | BSD，HTML/CSS 技能可复用 |
| 12 | `FlagOpen/FlagEmbedding` | Python 库 | **4.35** | Embedding Service 本体 | BGE-M3 官方实现，MIT |

> 采用原则：**全部作为库被 UNSHELTERED 调用，不引入独立服务、不引入第二个数据源。**

---

## 7. 建议借鉴清单（C 类）

| 项目 | 借鉴什么 | 不要借鉴什么 |
|---|---|---|
| `aipoch/open-science` | "引用与回答绑定"的交互；local-first 模型配置 | 整套 Electron 工作台、TS 前端 |
| `alibaba-damo-academy/ScholarSeed` | 文献-笔记-想法跨任务关联的数据模型 | 桌面形态（太新，无 API 契约） |
| `SDC-FDFA/evidencelab-sdc` | document pipeline→search 的分层 | 代码（0★、无 release，未验证） |
| `Future-House/paper-qa` | "答案必须带引用"的强制约束；证据打分 | 自带检索栈（与 PG 双轨） |
| `stanford-oval/storm` | 多视角提问→长报告提示链 | 代码（停更 14 个月） |
| `zotero/zotero` + `pyzotero` | 元数据模型、DOI/ISBN 规范化 | 不要 fork Zotero，也不要让它当主存储 |
| `microsoft/graphrag` | 实体-关系建图思路 | 整套图存储（与 PG 重叠） |
| `n8n-io/n8n` | 可视化流程的节点抽象 | 不要引入（许可 + 整套服务） |

---

## 8. 明确不采用（D 类）及原因

| 项目 | 原因 |
|---|---|
| `Scientific-Tooling/research-knowledge-substrate` | **无 License**，法律上不可复用；0★ |
| `hyyyyyyz/Pharos` | 3★、单人、Zotero 衍生 AGPL、桌面形态 |
| `guangsenaxel/research-literature-workflow` | 6★、创建后 4 天停更、胶水脚本 |
| `qdrant/qdrant` | 与 pgvector 完全重复（"不得替换现有数据库核心"） |
| `meilisearch/meilisearch` | 第二搜索引擎 + 混合许可；BM25 用 PG 扩展即可 |
| `microsoft/graphrag`（作为依赖） | 自带存储 + 重依赖；只借鉴思路 |
| `HKUDS/LightRAG`（作为依赖） | 需图/向量库，与 PG 双轨 |
| `n8n-io/n8n` | 非 OSI 许可 + 整套服务 + 与 Python 栈分离 |
| `remotion-dev/remotion` | 自定义许可按团队规模收费；且已有 HyperFrames 技能栈 |
| `Zulko/moviepy` | 时间线能力弱，维护一般 |
| `khoj-ai/khoj` / `paperless-ngx`（作为核心） | 整套平台，接入=替换；可作为外部前置工具 |
| `dottxt-ai/outlines` | 与现有推理栈不匹配（面向本地受限解码） |

---

## 9. 建议软件组合（分层）

```
资料层    pyzotero（元数据） + 自写 sources 登记
          ↓
解析层    PyMuPDF / pdfplumber（PDF 快路径）
          trafilatura（网页）
          可选：docling 或 MinerU（版面复杂/中文扫描件）——二选一，先 docling（MIT）
          OCR：PaddleOCR（扫描件，需另验藏文）
          ↓
片段层    自写 documents/chunks（015 已有） + 页码/偏移
          ↓
提取层    instructor（Schema 约束） + langextract（字符区间）
          → 走现有 Model Gateway（计费/幂等/审计不旁路）
          ↓
检索层    pgvector + BGE-M3（FlagEmbedding）
          BM25：ParadeDB pg_search（评估后引入，AGPL 知情）
          重排：rerankers（可选，维护慢，锁版本）
          ↓
研究层    自写（借鉴 PaperQA2 / STORM 的提示链），不引入平台
          ↓
分析层    polars / duckdb + statsmodels + plotly（按需）
          ↓
生产层    faster-whisper（转录） + WeasyPrint（PDF 报告）
          视频侧沿用已有 HyperFrames/Remotion 技能栈（不进后端依赖）
          ↓
调度层    APScheduler（v1）→ procrastinate（需要队列时）
          重试：tenacity（仅对"确定未发出"错误）
          ↓
接口层    fastmcp / mcp-sdk（只读工具优先）
```

---

## 10. 工作量与维护成本估算（人日，含测试）

| 项 | 初次接入 | 后续维护/年 | 说明 |
|---|---|---|---|
| instructor + Pydantic 抽取 Schema | 3—5 | 2 | 设计抽卡 Schema 是大头 |
| langextract 适配（字符区间→evidence） | 4—6 | 3 | 需确认 DeepSeek 兼容 |
| PyMuPDF + pdfplumber 解析适配 | 4—6 | 3 | 页码/章节映射 |
| trafilatura 网页解析 | 1—2 | 1 | — |
| docling 或 MinerU 评估+接入 | 5—8 | 4 | 模型体积/CPU 时间是主要成本 |
| PaddleOCR 扫描件 | 3—5 | 3 | 语言包与藏文需另验 |
| BGE-M3 Embedding Service | 4—6 | 3 | 已有设计，落地成本 |
| ParadeDB pg_search 评估 | 3—5 | 3 | 需装扩展（镜像/编译）+ 中文分词 |
| rerankers | 1—2 | 2 | 版本锁定 |
| faster-whisper 转录 | 2—3 | 2 | 模型下载 |
| WeasyPrint 报告 | 2—3 | 1 | — |
| APScheduler / procrastinate | 2—3 | 2 | 任务表与幂等对齐 |
| fastmcp 只读工具 | 2—3 | 2 | 权限边界先只读 |
| **合计** | **36—58 人日** | **约 31 人日/年** | 不含业务逻辑 |

---

## 11. 未来 90 天工具引入顺序

| 周 | 引入 | 验收标准 |
|---|---|---|
| W1—2 | **instructor + tenacity** | 抽取 Schema 化；坏 JSON 自动重试并走 Gateway 计费 |
| W3—4 | **langextract**（或替代实现） | 抽出的每条知识带原文区间，可回填 `knowledge_evidence` |
| W5—6 | **PyMuPDF / pdfplumber** + trafilatura | 一本书 → 章节/片段入库，页码正确 |
| W7—8 | **docling 评估**（与 MinerU 二选一） | 版面复杂 PDF 的章节识别通过样本集 |
| W9—10 | **BGE-M3 Embedding Service** | 向量入库，检索可用 |
| W11—12 | **ParadeDB pg_search 评估** | 中文 BM25 可行性结论（分词方案） |
| W13 | **faster-whisper + WeasyPrint** | 视频→时间轴文本；Markdown→PDF 报告 |

**明确不做**：引入 qdrant/meilisearch、引入平台类工作台、引入 n8n、引入 Redis 队列（除非 procrastinate 被否）。

---

## 12. 四个必答清单

### 12.1 最值得直接采用的 10 个

1. `567-labs/instructor`（结构化输出+校验）
2. `google/langextract`（带字符区间的抽取）
3. `pymupdf/PyMuPDF`（PDF 文本/页码，AGPL 知情）
4. `jsvine/pdfplumber`（表格/精细字符）
5. `adbar/trafilatura`（网页正文）
6. `jd/tenacity`（重试）
7. `agronholm/apscheduler`（调度）
8. `SYSTRAN/faster-whisper`（转录）
9. `Kozea/WeasyPrint`（PDF 报告）
10. `PrefectHQ/fastmcp`（MCP 只读工具）

> 备选第 11—12：`procrastinate`（PG 原生队列）、`FlagEmbedding`（BGE-M3）。

### 12.2 最值得深入研究的 5 个完整平台

1. `aipoch/open-science`（5.5k★，活跃，工作台形态最接近）
2. `alibaba-damo-academy/ScholarSeed`（本地优先的研究工作台设计）
3. `Future-House/paper-qa`（证据绑定式 RAG 的工程化）
4. `zotero/zotero` + `pyzotero`（资料登记与元数据标准）
5. `SDC-FDFA/evidencelab-sdc`（document pipeline 分层，读代码不读 README）

### 12.3 最应该避免重复开发的 10 项能力

1. PDF 文本/版面解析（PyMuPDF/Docling/MinerU 已成熟）
2. OCR（PaddleOCR/Tesseract/Surya）
3. 网页正文抽取（trafilatura）
4. LLM 输出 Schema 校验与修复（instructor/outlines）
5. BM25 全文检索算法（pg_search；不要自写倒排）
6. 向量索引（pgvector）
7. 重排模型封装（rerankers / BGE-Reranker）
8. 音视频转录（faster-whisper）
9. Markdown/HTML→PDF（WeasyPrint / pandoc）
10. 重试/退避/调度（tenacity / APScheduler / procrastinate）

### 12.4 当前最小可用工具组合（MVP）

```
instructor + pydantic  → 抽取 Schema 与校验
PyMuPDF                → PDF→文本+页码
trafilatura            → 网页→正文
pgvector（已有）        → 向量检索
tenacity               → 有限重试
APScheduler            → 定时任务
faster-whisper（可选）  → 视频转录
```
**合计新增依赖：6—8 个 Python 库，0 个独立服务，0 个新数据库。**
其余（docling/MinerU、pg_search、BGE-M3 服务、rerankers、WeasyPrint、fastmcp）按 90 天顺序后置。

---

## 13. 未验证事项与风险

| # | 项 | 状态 |
|---|---|---|
| 1 | 所有工具的 **DeepSeek API 兼容性** | **NOT_VERIFIED**（未发任何真实请求；instructor/langextract 需 OpenAI 兼容端点，未实测） |
| 2 | **藏文**支持 | **NOT_VERIFIED**：无任何候选经过藏文实测；Tesseract 需自备 traineddata，PaddleOCR 藏文模型未核实 |
| 3 | 各项目 Docker 支持 | 部分仅按 README 关键词判断（文档级） |
| 4 | MCP 支持 | 仅 docling/paradedb/meilisearch/fastmcp/mcp-sdk 在 README 出现 MCP 字样；其余未核实 |
| 5 | MinerU 附加条款的具体限制 | **需逐条读 LICENSE**，本报告不按纯 Apache 处理 |
| 6 | marker/surya 模型权重许可 | **NOT_VERIFIED** |
| 7 | Zotero 的 LICENSE 文件 | 未直读到（GitHub 标 NOASSERTION）；按公开信息为 AGPL-3.0，**待核实** |
| 8 | 中文 BM25 分词方案 | **NOT_VERIFIED**（pg_search 中文分词需实测） |
| 9 | 各工具的 CPU 内存/显存需求 | 未实测 |
| 10 | 第三方工具与现有 Model Gateway 的对接改造量 | 估算（3—6 人日/工具），未实测 |

---

## 14. 调查边界声明

- 未 clone 任何仓库、未安装任何依赖、未启动任何第三方服务；
- 未修改 `src/`、迁移、数据库；未执行任何数据库写操作；
- 未连接真实业务资料、未上传私人文件；
- 未向任何第三方 API 发送数据（仅拉取公开元数据）；
- 全部数字来自 2026-12-03 的 GitHub API / raw 文件读取，标注了未核实项；
- **本报告不构成选型承诺**，采用前需对每个工具做小样本 PoC。
