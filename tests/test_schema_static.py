"""静态检查：读 SQL 文件本身，不连数据库。

这类测试的价值在于**不需要数据库也能发现结构性错误**，
比如"某张表没有主键"或"两个仓库的正则各改各的"。
"""
from __future__ import annotations

import os
import re

import pytest

from unsheltered import vocab

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
MIG = os.path.join(ROOT, "migrations")
VAULT = os.path.expanduser("~/UNSHELTERED")


def _sql() -> str:
    parts = []
    for name in sorted(os.listdir(MIG)):
        if name.endswith(".sql"):
            with open(os.path.join(MIG, name), encoding="utf-8") as fh:
                parts.append(fh.read())
    return "\n".join(parts)


def _tables(sql: str):
    """返回 [(表名, 建表语句)]。"""
    out = []
    for match in re.finditer(r"CREATE TABLE (\w+) \((.*?)\n\);", sql, re.S):
        out.append((match.group(1), match.group(2)))
    return out


def test_migrations_are_numbered_and_ordered():
    files = sorted(f for f in os.listdir(MIG) if f.endswith(".sql"))
    assert files, "没有迁移文件"
    numbers = [int(f[:3]) for f in files]
    assert numbers == sorted(numbers)
    assert len(set(numbers)) == len(numbers), "迁移编号重复"

    # 允许编号缺口：某些编号按设计是"手工回滚脚本"，放在 maintenance/rollback/ 而不是
    # migrations/，以免被迁移执行器扫描/执行/登记（例如 016_rollback_015.sql）。
    rollback_numbers = set()
    rollbacks_dir = os.path.join(os.path.dirname(MIG), "maintenance", "rollback")
    if os.path.isdir(rollbacks_dir):
        for name in os.listdir(rollbacks_dir):
            if name.endswith(".sql") and name[:3].isdigit():
                rollback_numbers.add(int(name[:3]))

    present = set(numbers)
    expected = [n for n in range(1, max(numbers) + 1)
                if n in present or n not in rollback_numbers]
    assert numbers == expected, "迁移编号不连续（缺口：%r）" % (
        sorted(set(expected) - set(numbers)),)


def test_every_table_has_primary_key():
    missing = [name for name, body in _tables(_sql()) if "PRIMARY KEY" not in body]
    assert not missing, "以下表没有主键：%s" % missing


def test_no_cascade_delete_on_history_tables():
    """原则 9：原始资料与历史结论不能级联删除。"""
    sql = _sql()
    assert "ON DELETE CASCADE" not in sql.upper().replace("\n", " ")


def test_knowledge_units_require_source_and_locator():
    body = dict(_tables(_sql()))["knowledge_units"]
    assert re.search(r"source_id\s+uuid NOT NULL REFERENCES sources", body)
    assert re.search(r"locator\s+text NOT NULL", body)


def test_locator_regex_matches_vault_validator():
    """数据库正则、Python 词表、Obsidian 校验脚本，三处必须逐字一致。

    直接 import 校验脚本拿 pattern，而不是用正则去抠源码 —— 抠源码的测试
    会在对方重构时误报，比没有测试更糟。
    """
    import importlib.util

    sql = _sql()
    match = re.search(r"locator ~ '([^']+)'", sql)
    assert match, "003 里找不到 locator 正则约束"
    db_regex = match.group(1)

    assert db_regex == vocab.LOCATOR_REGEX, "数据库正则与 vocab.LOCATOR_REGEX 不一致"

    validator = os.path.join(VAULT, "00_SYSTEM", "check", "validate.py")
    if not os.path.exists(validator):
        pytest.skip("找不到 Obsidian 侧校验脚本，跳过跨仓库比对")

    spec = importlib.util.spec_from_file_location("vault_validate", validator)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)          # 该文件有 __main__ 保护，import 无副作用
    assert db_regex == module.LOCATOR_RE.pattern, (
        "数据库与 Obsidian 校验脚本的 locator 正则不一致\nDB:    %s\nVAULT: %s"
        % (db_regex, module.LOCATOR_RE.pattern)
    )


def test_foreign_keys_have_indexes():
    """外键列没有索引会让删除保护变成全表扫描。"""
    sql = _sql()
    bodies = dict(_tables(sql))
    # 显式索引
    indexed = set(re.findall(r"CREATE INDEX \w+\s+ON (\w+) \(([^)]+)\)", sql))
    unindexed = []
    for table, body in bodies.items():
        # UNIQUE(列) 与 PRIMARY KEY(列) 也会建隐式索引
        implicit = set()
        for clause in re.findall(r"(?:UNIQUE|PRIMARY KEY)\s*\(([^)]+)\)", body):
            for col in clause.split(","):
                implicit.add(col.strip())
        for line in body.splitlines():
            m = re.match(r"\s*(\w+)\s+uuid.*(?:REFERENCES|PRIMARY KEY)", line)
            if m and "REFERENCES" in line:
                column = m.group(1)
                if column in implicit or " UNIQUE" in line.upper():
                    continue
                if not any(t == table and column in cols for t, cols in indexed):
                    unindexed.append("%s.%s" % (table, column))
    assert not unindexed, "以下外键列没有索引：%s" % unindexed


def test_claim_marks_consistent_with_vocab():
    sql = _sql()
    for mark in vocab.CLAIM_MARKS:
        assert mark in sql, "迁移里缺少四级标记 %s 的约束" % mark
