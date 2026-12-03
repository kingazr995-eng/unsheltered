#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""从 Obsidian 知识库的 disciplines.psv 生成 seed 迁移文件。

为什么要生成而不是手写：学科树会变。手写两份一定会漂，
漂了之后「库里能搜到 01.04，数据库里没有」这种错很难查。

用法：
    python3 scripts/gen_seed_disciplines.py [--vault ~/UNSHELTERED]
"""
from __future__ import annotations

import os
import sys

DEFAULT_VAULT = os.path.expanduser("~/UNSHELTERED")
PSV_REL = "00_SYSTEM/taxonomy/disciplines.psv"
OUT_REL = "migrations/010_seed_disciplines.sql"

HEADER = """-- 010 · 学科词表（由 scripts/gen_seed_disciplines.py 生成，不要手改）
--
-- 源文件：{psv}
-- 行数：{count}
--
-- 为什么进数据库：知识卡的 discipline[] 必须能被校验。
-- 触发器 enforce_discipline_codes 会拒绝不在本表里的学科代码。

CREATE TABLE disciplines (
    code   text PRIMARY KEY,
    level  smallint NOT NULL CHECK (level BETWEEN 1 AND 3),
    name   text NOT NULL CHECK (length(btrim(name)) > 0),
    parent text REFERENCES disciplines(code),
    note   text
);

INSERT INTO disciplines (code, level, name, parent, note) VALUES
"""

FOOTER = """;

-- ---------- 学科代码守卫 ----------
CREATE OR REPLACE FUNCTION enforce_discipline_codes() RETURNS trigger AS $$
DECLARE
    bad text;
BEGIN
    SELECT c INTO bad
    FROM unnest(NEW.discipline) AS c
    WHERE NOT EXISTS (SELECT 1 FROM disciplines d WHERE d.code = c)
    LIMIT 1;

    IF bad IS NOT NULL THEN
        RAISE EXCEPTION '学科代码不在词表里：%（先在 disciplines 表登记）', bad
            USING ERRCODE = 'check_violation';
    END IF;
    RETURN NEW;
END;
$$ LANGUAGE plpgsql;

CREATE TRIGGER sources_discipline_guard
    BEFORE INSERT OR UPDATE ON sources FOR EACH ROW EXECUTE FUNCTION enforce_discipline_codes();
CREATE TRIGGER knowledge_units_discipline_guard
    BEFORE INSERT OR UPDATE ON knowledge_units FOR EACH ROW EXECUTE FUNCTION enforce_discipline_codes();
CREATE TRIGGER topics_discipline_guard
    BEFORE INSERT OR UPDATE ON topics FOR EACH ROW EXECUTE FUNCTION enforce_discipline_codes();
CREATE TRIGGER selections_discipline_guard
    BEFORE INSERT OR UPDATE ON selections FOR EACH ROW EXECUTE FUNCTION enforce_discipline_codes();
"""


def sql_str(value: str | None) -> str:
    if value is None or value == "":
        return "NULL"
    return "'" + value.replace("'", "''") + "'"


def main() -> int:
    vault = DEFAULT_VAULT
    if "--vault" in sys.argv:
        vault = os.path.expanduser(sys.argv[sys.argv.index("--vault") + 1])

    psv_path = os.path.join(vault, PSV_REL)
    if not os.path.exists(psv_path):
        print("找不到词表：%s" % psv_path, file=sys.stderr)
        return 2

    rows = []
    with open(psv_path, encoding="utf-8") as fh:
        for raw in fh:
            line = raw.rstrip("\n")
            if not line.strip() or line.lstrip().startswith("#"):
                continue
            parts = [p.strip() for p in line.split("|")]
            while len(parts) < 5:
                parts.append("")
            code, level, name, parent, note = parts[:5]
            if not code or not name:
                continue
            rows.append((code, int(level), name, parent or None, note or None))

    # 父级必须存在且先插入（psv 本身是父在前）
    seen = set()
    values = []
    for code, level, name, parent, note in rows:
        if parent and parent not in seen:
            print("警告：%s 的父级 %s 尚未出现，父级外键会失败" % (code, parent), file=sys.stderr)
        seen.add(code)
        values.append(
            "    (%s, %d, %s, %s, %s)" % (sql_str(code), level, sql_str(name),
                                          sql_str(parent), sql_str(note))
        )

    body = HEADER.format(psv=PSV_REL, count=len(rows))
    body += ",\n".join(values)
    body += FOOTER

    out_path = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), OUT_REL)
    with open(out_path, "w", encoding="utf-8") as fh:
        fh.write(body)

    print("已生成 %s（%d 条学科）" % (OUT_REL, len(rows)))
    return 0


if __name__ == "__main__":
    sys.exit(main())
