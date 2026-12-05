"""罗斯巴德文献材料：原始/修订版本、盲审与不冒充 verified_fact 的回归测试。"""
from __future__ import annotations

import hashlib
import json
import os

from unsheltered.services.research_material import validate_material

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
BASE = os.path.join(ROOT, "research", "RES-BOOK-GD-ROTHBARD")


def _load(name):
    with open(os.path.join(BASE, name), encoding="utf-8") as fh:
        return json.load(fh)


def test_original_and_revised_are_distinct_and_valid():
    v1 = _load("extraction.v1.original.json")
    v2 = _load("extraction.v2.revised.json")
    assert v1["version"] == 1 and v1["status"] == "original_unrevised"
    assert v2["version"] == 2 and v2["status"] == "revised_pending_external_validation"
    assert v2["supersedes_version"] == 1
    assert validate_material(v2) == []
    assert v2["quality"]["verified_fact_count"] == 0
    assert all(r["validation_status"] == "unverified" for r in v2["relations"])
    assert len(v2["relations"]) == 10
    assert {r["type"] for r in v2["relations"]} >= {"author_claim", "inference", "normative_judgment"}


def test_revised_quotes_and_relations_fix_audit_findings():
    v2 = _load("extraction.v2.revised.json")
    quotes = {q["id"]: q["quote"] for q in v2["quotes"]}
    assert quotes["Q2"] == "所以，繁荣需要“衰退”。"
    assert quotes["Q3"].startswith("事实上，20世纪20年代")
    assert "这样也就无法对大萧条有所警觉" in quotes["Q3"]
    assert quotes["Q5"].startswith("但是")
    assert quotes["Q6"].startswith("当然，")
    assert quotes["Q7"].startswith("经济学理论证明，")
    props = {p["id"]: p for p in v2["propositions"]}
    assert props["P7"]["type"] == "normative_judgment"
    assert "批发物价和消费物价" in props["P4"]["statement"]
    assert "农产品价格支持" in props["P6"]["statement"]


def test_manifest_links_versions_and_audit():
    manifest = _load("manifest.json")
    assert manifest["material_id"] == "RES-BOOK-GD-ROTHBARD"
    assert [v["version"] for v in manifest["versions"]] == [1, 2]
    for version in manifest["versions"]:
        path = os.path.join(BASE, version["file"])
        assert hashlib.sha256(open(path, "rb").read()).hexdigest() == version["sha256"]
    audit = _load("audit.v1.json")
    assert audit["status"] == "textual_audit_complete"
    assert audit["counts"]["relations"]["empirically_validated"] == 0
    external = _load("external_validation_questions.json")
    assert [g["id"] for g in external["groups"]] == ["A", "B", "C"]
    assert all(g["current_status"] == "unverified" for g in external["groups"])
