# 迁移 018 设计输入 · locator 多形态（只写设计，不实施）

> 状态：**设计稿。** 未创建迁移、未执行 DDL、未改任何表。
> 触发问题：015 的 `chunks.page_start` 为 NOT NULL，而 `locator` 正则已支持时间戳
> （`12:30`、`00:01:20-00:01:35`）。结果：**音视频转录片段无法入库**。
> 复核意见 L3 要求把它作为迁移 018 的输入。

---

## 1. 现状（只读实测）

| 位置 | 现状 | 限制 |
|---|---|---|
| `chunks.page_start` | `integer NOT NULL CHECK (>= 1)` | 无页码的介质（视频/音频/网页/数据集/档案）无法表示 |
| `chunks.page_end` | 可空 | 同上 |
| `chunks.locator` | 正则已含 `p.12` / `ch.N` / `§N` / `fig.N` / `tbl.N` / `表N` / `¶N` / `R1C2` / `12:30` | 词法支持时间，但列约束不允许无页码 |
| `chunks.char_start/char_end` | 可空 | 对非文本介质无意义 |
| `knowledge_units.locator` | NOT NULL，同一正则 | 卡片引文可以写时间戳，但底层 chunk 进不来 |
| `knowledge_evidence.locator` | NOT NULL，同一正则 | 同上 |

`source_kind` 枚举实测只有 6 种：`book / paper / report / video / news / data`。
**没有 `social`、没有 `archive`** —— 社交与一手档案目前连来源都建不了（见 §6）。

---

## 2. 目标

让"定位"从"页码"泛化为**定位族**，每族有各自的必填字段与校验，同时保持
`locator` 字符串仍然是**人类可读的引文**（报告、卡片、证据里直接展示）。

---

## 3. 设计

### 3.1 新增 `locator_kind`

```sql
ALTER TABLE chunks ADD COLUMN locator_kind text NOT NULL DEFAULT 'page'
    CHECK (locator_kind IN ('page','chapter','timestamp','paragraph','row','archive','anchor'));
```

| kind | 适用介质 | 必填定位字段 | locator 词法 |
|---|---|---|---|
| `page` | 书籍 / 论文 / 报告 PDF | `page_start`（≥1） | `p.12` / `p.12-14` |
| `chapter` | EPUB / 无固定页码的电子书 | `chapter` (text) | `ch.4 §2` |
| `timestamp` | 视频 / 音频 / 播客 | `time_start_ms`（≥0） | `12:30` / `00:01:20-00:01:35` |
| `paragraph` | 新闻 / 网页正文 | `anchor`（CSS 选择器或文本锚点） | `¶7` |
| `row` | 数据集 / 表格 | `row_ref`（如 `sheet!A12:C20`） | `R12C1` |
| `archive` | 一手档案 | `archive_ref`（盒/卷/件） | `¶3` 或自定义 |
| `anchor` | 兜底：用户手动选段 | `char_start` | `¶N` |

### 3.2 列变更

```sql
-- 页码可空化（原本 NOT NULL）
ALTER TABLE chunks ALTER COLUMN page_start DROP NOT NULL;
ALTER TABLE chunks DROP CONSTRAINT chunks_page_start_check;          -- 旧 CHECK 允许 NULL 后重加
ALTER TABLE chunks ADD CONSTRAINT chunks_page_start_check
    CHECK (page_start IS NULL OR page_start >= 1);

-- 新增定位字段
ALTER TABLE chunks ADD COLUMN time_start_ms bigint CHECK (time_start_ms IS NULL OR time_start_ms >= 0);
ALTER TABLE chunks ADD COLUMN time_end_ms   bigint CHECK (time_end_ms   IS NULL OR time_end_ms >= 0);
ALTER TABLE chunks ADD COLUMN chapter       text;
ALTER TABLE chunks ADD COLUMN anchor        text;
ALTER TABLE chunks ADD COLUMN row_ref        text;
ALTER TABLE chunks ADD COLUMN archive_ref    text;

-- 各族必填项
ALTER TABLE chunks ADD CONSTRAINT chunks_locator_family_check CHECK (
    (locator_kind = 'page'      AND page_start IS NOT NULL)
 OR (locator_kind = 'chapter'   AND chapter IS NOT NULL)
 OR (locator_kind = 'timestamp' AND time_start_ms IS NOT NULL)
 OR (locator_kind = 'paragraph' AND anchor IS NOT NULL)
 OR (locator_kind = 'row'       AND row_ref IS NOT NULL)
 OR (locator_kind = 'archive'   AND archive_ref IS NOT NULL)
 OR (locator_kind = 'anchor'    AND char_start IS NOT NULL)
);
ALTER TABLE chunks ADD CONSTRAINT chunks_time_range_check
    CHECK (time_end_ms IS NULL OR time_start_ms IS NULL OR time_end_ms >= time_start_ms);
```

### 3.3 locator 词法按族收窄

保留一个总正则，再按 `locator_kind` 加第二条 CHECK（避免"词法与 kind 不符"）：

```sql
ALTER TABLE chunks ADD CONSTRAINT chunks_locator_matches_kind CHECK (
    (locator_kind IN ('page','chapter') AND locator ~ '^(p\.\d+(-\d+)?|ch\.\d+( §\d+(\.\d+)?)?|§\d+(\.\d+)*)$')
 OR (locator_kind = 'timestamp'          AND locator ~ '^\d{1,2}:\d{2}(:\d{2})?(-\d{1,2}:\d{2}(:\d{2})?)?$')
 OR (locator_kind IN ('paragraph','anchor','archive') AND locator ~ '^¶\d+$')
 OR (locator_kind = 'row'                AND locator ~ '^R\d+C\d+$')
);
```

### 3.4 证据侧

`knowledge_evidence` 不重复存 `locator_kind`（避免两处不一致），改为：

- 保持 `locator` NOT NULL（细粒度引文，如 `p.13` 或 `12:31`）；
- 新增 `CHECK` 由 `chunk_id` 派生不可行（CHECK 不能跨表），**改由应用层校验**；
- 或加触发器：证据的 locator 词法必须与所属 chunk 的 `locator_kind` 匹配。

推荐触发器（设计，未实施）：

```sql
CREATE OR REPLACE FUNCTION guard_evidence_locator() RETURNS trigger AS $$
DECLARE k text;
BEGIN
    SELECT locator_kind INTO k FROM chunks WHERE id = NEW.chunk_id;
    IF k = 'timestamp' AND NEW.locator !~ '^\d{1,2}:\d{2}(:\d{2})?(-\d{1,2}:\d{2}(:\d{2})?)?$' THEN
        RAISE EXCEPTION '证据 locator 与片段类型 timestamp 不匹配：%', NEW.locator;
    END IF;
    IF k IN ('page','chapter') AND NEW.locator !~ '^(p\.\d+(-\d+)?|ch\.\d+( §\d+(\.\d+)?)?|§\d+(\.\d+)*)$' THEN
        RAISE EXCEPTION '证据 locator 与片段类型 % 不匹配：%', k, NEW.locator;
    END IF;
    RETURN NEW;
END;
$$ LANGUAGE plpgsql;
```

---

## 4. 兼容性与数据迁移

| 项 | 分析 |
|---|---|
| 现存数据 | 持久库 `chunks` 为 0 行；无历史数据迁移 |
| `locator_kind` 默认 `'page'` | 旧行自动归为 page；新行必须显式指定 |
| `page_start` 放开非空 | 旧约束仍由 `chunks_locator_family_check` 覆盖 page 族 |
| 索引 | `chunks_pages_idx (page_start, page_end)` 保留；新增 `chunks_time_idx (time_start_ms)` 供视频定位 |
| 依赖 | `knowledge_units.locator` 不必改（文本引文仍然有效） |
| 风险 | 放开 NOT NULL 后，若应用忘记写 `locator_kind` 会默认 page 并因 family CHECK 被拒（安全） |

---

## 5. 正向 / 负向测试设计

**正向**

| # | 场景 | 期望 |
|---|---|---|
| P1 | page 族：`locator_kind='page', page_start=12, locator='p.12'` | 通过 |
| P2 | timestamp 族：`time_start_ms=750000, locator='12:30'` | 通过（**当前不可行，018 后可行**） |
| P3 | chapter 族：`chapter='第四章', locator='ch.4'` | 通过 |
| P4 | 视频来源 + 转录片段 → 证据 locator `12:30-12:45` | 通过 |

**负向**

| # | 场景 | 期望 |
|---|---|---|
| N1 | `locator_kind='timestamp'` 但 `time_start_ms` 为空 | family CHECK 拒绝 |
| N2 | `locator_kind='page'` 但 `page_start` 为空 | family CHECK 拒绝 |
| N3 | `locator_kind='page'` 但 locator 写 `12:30` | kind 词法 CHECK 拒绝 |
| N4 | `time_end_ms < time_start_ms` | range CHECK 拒绝 |
| N5 | 证据 locator 是 `p.3` 而所属 chunk 是 timestamp | 触发器拒绝 |

---

## 6. 同期需要：`source_kind` 扩枚举

实测 `source_kind = book / paper / report / video / news / data`。
信源矩阵（docs/23）需要 `social` 与 `archive`，但**枚举里没有**。
建议 018 一并处理（或独立 019）：

```sql
ALTER TYPE source_kind ADD VALUE IF NOT EXISTS 'social';
ALTER TYPE source_kind ADD VALUE IF NOT EXISTS 'archive';
```

> 注意：`ALTER TYPE ... ADD VALUE` 在旧版本 PG 不能在事务块内执行；PG 12+ 允许，
> 但**之后不能在同事务里使用新值**。实施时需单独一个迁移或在事务外执行。

---

## 7. 回滚

018 的撤销包括：删除新增 CHECK/列/索引、恢复 `page_start NOT NULL`（**前提是该列无 NULL 行**）、
删除 `locator_kind`。恢复 NOT NULL 前必须先校验：

```sql
SELECT count(*) FROM chunks WHERE page_start IS NULL;  -- 必须为 0 才能恢复
```

---

## 8. 明确未做的事

- 未创建 `migrations/018`；
- 未执行任何 DDL；
- 未改 `chunks` / `knowledge_evidence`；
- 未扩 `source_kind` 枚举；
- 未实现证据 locator 触发器。
