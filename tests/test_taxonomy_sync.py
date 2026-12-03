"""词表同步：数据库枚举 / Python 镜像 / Obsidian 词表，三处必须一致。

这类测试防的是**静默漂移**：数据库里加了 'data'，Obsidian 那边没加，
半年后会出现"这张卡在库里搜不到"这种很难查的问题。
"""
from __future__ import annotations

import os

import pytest

from unsheltered import vocab

VAULT = os.path.expanduser("~/UNSHELTERED")


def _psv(path):
    rows = []
    with open(path, encoding="utf-8") as fh:
        for raw in fh:
            line = raw.rstrip("\n")
            if not line.strip() or line.lstrip().startswith("#"):
                continue
            rows.append([p.strip() for p in line.split("|")])
    return rows


def _db_enums(conn):
    rows = conn.execute("""
        SELECT t.typname, array_agg(e.enumlabel ORDER BY e.enumsortorder)
        FROM pg_type t JOIN pg_enum e ON e.enumtypid = t.oid
        GROUP BY t.typname
    """).fetchall()
    return {name: set(labels) for name, labels in rows}


def test_db_enums_match_python_mirror(conn):
    db = _db_enums(conn)
    expected = {
        "source_kind": vocab.SOURCE_KIND,
        "knowledge_kind": vocab.KNOWLEDGE_KIND,
        "claim_level": vocab.CLAIM_LEVEL,
        "source_quality": vocab.SOURCE_QUALITY,
        "freshness": vocab.FRESHNESS,
        "evidence_status": vocab.EVIDENCE_STATUS,
        "provenance": vocab.PROVENANCE,
        "review_state": vocab.REVIEW_STATE,
        "relation_kind": vocab.RELATION_KIND,
        "observation_how": vocab.OBSERVATION_HOW,
        "access_level": vocab.ACCESS_LEVEL,
        "rights_license": vocab.RIGHTS_LICENSE,
        "confidence_level": vocab.CONFIDENCE_LEVEL,
    }
    for name, values in expected.items():
        assert name in db, "数据库缺少枚举 %s" % name
        assert db[name] == values, "枚举 %s 不一致：库=%s 代码=%s" % (
            name, sorted(db[name]), sorted(values))


def test_evidence_axes_match_vault_psv():
    psv = os.path.join(VAULT, "00_SYSTEM", "taxonomy", "evidence.psv")
    if not os.path.exists(psv):
        pytest.skip("找不到 Obsidian 证据词表")
    axes = {}
    for row in _psv(psv):
        axes.setdefault(row[0], set()).add(row[1])

    assert axes["source_quality"] == vocab.SOURCE_QUALITY
    assert axes["freshness"] == vocab.FRESHNESS
    assert axes["evidence_status"] == vocab.EVIDENCE_STATUS


def test_knowledge_kinds_match_vault_psv():
    psv = os.path.join(VAULT, "00_SYSTEM", "taxonomy", "knowledge-types.psv")
    if not os.path.exists(psv):
        pytest.skip("找不到 Obsidian 知识类型词表")
    kinds = {row[0] for row in _psv(psv)}
    # Obsidian 侧还有 topic / method_note 两个非知识卡类型，数据库里各有独立表
    vault_knowledge = kinds & vocab.KNOWLEDGE_KIND
    assert vault_knowledge == vocab.KNOWLEDGE_KIND


def test_disciplines_seeded_from_vault(conn):
    psv = os.path.join(VAULT, "00_SYSTEM", "taxonomy", "disciplines.psv")
    if not os.path.exists(psv):
        pytest.skip("找不到 Obsidian 学科词表")
    expected = len(_psv(psv))
    actual = conn.execute("SELECT count(*) FROM disciplines").fetchone()[0]
    assert actual == expected, "学科条数不一致：库=%d 词表=%d" % (actual, expected)

    # 父级外键必须全部有效（生成器写错会在这里暴露）
    orphans = conn.execute("""
        SELECT count(*) FROM disciplines d
        WHERE d.parent IS NOT NULL
          AND NOT EXISTS (SELECT 1 FROM disciplines p WHERE p.code = d.parent)
    """).fetchone()[0]
    assert orphans == 0, "有 %d 条学科的父级不存在" % orphans
