"""G2-C-01：首条可运行业务链路。

资料登记 → 解析 → Evidence 提取 → 人工审核 → 多条 Evidence 比较 → 带引用 Brief。

边界：
- 只在调用方提供的测试数据库/事务中写入；不连接持久库；
- 不新增/修改 migration；
- 不修改原始 Evidence；不伪造真实人工身份；
- 测试数据由调用方显式标记为 test fixture，不冒充真实研究证据。
"""
from __future__ import annotations

import os
import uuid
from typing import Any, Dict, List, Optional

from . import ingest as ingest_svc
from . import knowledge_import as import_svc
from . import knowledge_review as review_svc
from . import parse as parse_svc
from .knowledge_search import get_knowledge
from .research import build_research_pack
from .research_workflow import add_finding, build_brief, build_comparison, ensure_findings


class BusinessChainError(RuntimeError):
    pass


def _quote(body: str, limit: int = 160) -> str:
    text = body.strip()
    if not text:
        raise BusinessChainError("chunk 正文为空，无法生成 Evidence")
    return text[:limit]


def _item(*, run_id: str, index: int, source_id: str, document_id: str,
          chunk_id: str, locator: str, body: str,
          extra: Optional[Dict[str, Any]] = None) -> Dict[str, Any]:
    quote = _quote(body)
    item = {
        "item_id": str(uuid.uuid4()),
        "source_id": source_id,
        "document_id": document_id,
        "chunk_id": chunk_id,
        "code": "TEST-G2C-%s-%02d" % (run_id, index),
        "kind": "fact",
        "provenance": "imported",
        "statement": "[测试数据] " + body.strip()[:450],
        "review_state": "ai_extracted",
        "source_quality": "academic_book",
        "freshness": "long_term",
        "evidence_status": "single_source",
        "quote": quote,
        "locator": locator,
        "evidence": [{"chunk_id": chunk_id, "stance": "supports",
                      "locator": locator, "quote": quote}],
    }
    if extra:
        item.update(extra)
    return item


def run_business_chain(conn, *, fixture_path: str, storage_root: str,
                       work_root: str,
                       reviewer: str = "test-fixture-reviewer",
                       actor: str = "g2c-test",
                       run_id: Optional[str] = None) -> Dict[str, Any]:
    """执行一条测试数据业务链路，返回每步可追溯结果和输出文件。"""
    if not os.path.isfile(fixture_path):
        raise BusinessChainError("fixture 不存在：%s" % fixture_path)
    if not reviewer.strip():
        raise BusinessChainError("reviewer 不能为空")
    run_id = run_id or uuid.uuid4().hex[:8]
    os.makedirs(storage_root, exist_ok=True)
    os.makedirs(work_root, exist_ok=True)

    # 1. 资料登记：显式 test_data 标记 + 唯一 DOI，避免冒充真实来源
    spec = ingest_svc.SourceSpec(
        kind="paper",
        title="[TEST DATA] G2-C-01 业务链路测试资料",
        authors=("test-fixture",),
        year=2024,
        language="zh",
        doi="10.0000/g2c-%s" % run_id,
        external_ids=(ingest_svc.ExternalId("doi", "10.0000/g2c-%s" % run_id),),
        access="internal",
        metadata={"test_data": True, "purpose": "G2-C-01 end-to-end test"},
    )
    ingested = ingest_svc.ingest(conn, storage_root, fixture_path, spec, actor=actor)

    # 2. 解析
    parsed = parse_svc.parse_document(conn, ingested["source_file_id"],
                                      parser="pymupdf", actor=actor)
    document_id = parsed["document_id"]

    # 3. 从真实 chunks 生成测试 Knowledge Unit / Evidence
    chunks = conn.execute(
        """SELECT id, body, locator, ordinal FROM chunks
           WHERE document_id=%s ORDER BY ordinal LIMIT 3""",
        (document_id,)).fetchall()
    if len(chunks) < 2:
        raise BusinessChainError("解析后 chunks 少于 2 个，无法进行多 Evidence 比较")
    items: List[Dict[str, Any]] = []
    for index, row in enumerate(chunks[:2], start=1):
        chunk_id, body, locator, _ordinal = row
        extra = None
        if index == 1 and len(chunks) > 2:
            c3 = chunks[2]
            extra = {"evidence": [
                {"chunk_id": str(row[0]), "stance": "supports",
                 "locator": locator, "quote": _quote(body)},
                {"chunk_id": str(c3[0]), "stance": "context",
                 "locator": c3[2], "quote": _quote(c3[1])},
            ]}
        items.append(_item(
            run_id=run_id, index=index, source_id=ingested["source_id"],
            document_id=document_id, chunk_id=str(chunk_id),
            locator=locator, body=body, extra=extra))

    imported = import_svc.import_items(conn, items, batch_id="g2c-%s" % run_id,
                                       actor=actor)
    if imported["inserted"] < 2:
        raise BusinessChainError("测试 Knowledge Unit 导入不足 2 条：%s" % imported)

    # 4. 读取并验证 Evidence 来源链
    units: List[Dict[str, Any]] = []
    for item in items:
        detail = get_knowledge(conn, item["code"])
        if detail.get("status") != "ok":
            raise BusinessChainError("Evidence 链不可用：%s" % item["code"])
        for ev in detail.get("evidence", []):
            chunk = ev.get("chunk") or {}
            doc = ev.get("document") or {}
            source = ev.get("source") or {}
            if not ev.get("chunk_id") or not chunk.get("document_id") or not doc.get("id") or not source.get("id"):
                raise BusinessChainError("Evidence 来源链不完整：%s" % ev.get("id"))
        units.append({"code": item["code"], "detail": detail})

    # 5. 审核：显式测试 reviewer；confirm 到 reviewed，不伪造真实身份
    reviews = []
    for u in units:
        r = review_svc.decide_review(
            conn, u["code"], "confirm", reviewer,
            reason="G2-C-01 测试夹具审核，验证状态机；不是真实研究者审核",
            actor=actor)
        reviews.append(r)
        u["review_state"] = r["after"]

    # 6. 研究 Workspace + Comparison + Findings + Brief
    out_root = os.path.join(work_root, "research")
    codes = [u["code"] for u in units]
    pack_result = build_research_pack(
        conn, out_root=out_root,
        research_id="G2C-%s" % run_id,
        title="[TEST DATA] G2-C-01 首条业务链路",
        research_question="测试资料中的两段陈述能否形成可追溯的比较判断？",
        geography="测试范围",
        time_range="2024-2024",
        keywords=None,
        unit_codes=codes,
        comparison_groups=[{"label": "G2-C 测试比较组", "unit_codes": codes}],
    )
    if pack_result.get("status") != "ok":
        raise BusinessChainError("Research Pack 生成失败：%s" % pack_result)
    comparison = build_comparison(conn, out_root=out_root,
                                  research_id="G2C-%s" % run_id)
    ensure_findings(conn, out_root=out_root, research_id="G2C-%s" % run_id)
    first_evidence_ids = []
    for u in units:
        for ev in u["detail"].get("evidence", []):
            if ev.get("id"):
                first_evidence_ids.append(str(ev["id"]))
    inference = add_finding(
        conn, out_root=out_root, research_id="G2C-%s" % run_id,
        finding_type="inference",
        statement="[测试数据] 两段 Evidence 指向不同测试片段，需人工判断其可比较性；系统不自动认定冲突。",
        supporting_evidence_ids=first_evidence_ids[:2],
        reasoning="同一测试文档的两个片段；仅用于验证链路，不构成真实研究判断。",
        uncertainty="高：测试夹具内容不代表真实研究对象",
        alternative_explanation="也可能只是文档不同段落，问题设定本身不同",
        human_note="test fixture only",
    )
    brief = build_brief(conn, out_root=out_root, research_id="G2C-%s" % run_id)

    return {
        "status": "ok",
        "run_id": run_id,
        "test_data": True,
        "ingest": ingested,
        "parse": parsed,
        "import": imported,
        "units": [
            {"code": u["code"], "review_state": u.get("review_state"),
             "evidence": [
                 {"evidence_id": e.get("id"), "chunk_id": e.get("chunk_id"),
                  "document_id": (e.get("chunk") or {}).get("document_id"),
                  "source_id": (e.get("source") or {}).get("id"),
                  "document_version_id": (e.get("document") or {}).get("id"),
                  "locator": e.get("locator"), "quote": e.get("quote")}
                 for e in u["detail"].get("evidence", [])
             ]}
            for u in units
        ],
        "reviews": reviews,
        "research": {
            "pack": pack_result,
            "comparison": comparison,
            "inference_finding": inference,
            "brief": brief,
        },
        "reviewer": reviewer,
        "limitations": [
            "Evidence 审核当前由 knowledge_units.review_state 承担，不是独立 Evidence 级审核表。",
            "测试数据由 [TEST DATA] 标题和 metadata.test_data 明确标记，不冒充真实研究证据。",
            "比较只产生候选，不自动裁定统计冲突。",
            "Brief 中 inference 为测试夹具候选，status=pending_review。",
        ],
    }
