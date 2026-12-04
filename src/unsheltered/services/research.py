"""B1-1：只读 Research Pack。

根据研究问题检索 knowledge_units / knowledge_evidence，并组织完整的
unit → evidence → chunk → document → source 来源链。

边界：
- 只读；不写 knowledge_units/knowledge_evidence/audit_log；
- 不生成结论，不评测来源权威性；
- 不伪造统计年份、来源属性或人工判断；
- 自动输出与人工维护文件分离。
"""
from __future__ import annotations

import csv
import difflib
import hashlib
import json
import os
import re
import tempfile
import uuid
from datetime import datetime, timezone
from typing import Any, Dict, Iterable, List, Optional, Tuple

from .knowledge_search import get_knowledge, search_knowledge

STATUS_OK = "ok"
STATUS_INVALID = "invalid_input"
STATUS_NO_MATCH = "no_match"

AUTO_FILES = ("research_pack.json", "evidence_index.json", "warnings.json")
HUMAN_FILES = ("workspace.json", "comparison_template.csv")


class ResearchPackError(RuntimeError):
    pass


def _utc_now() -> str:
    return datetime.now(timezone.utc).isoformat()


def _atomic_write(path: str, content: str) -> None:
    directory = os.path.dirname(path)
    os.makedirs(directory, exist_ok=True)
    fd, tmp = tempfile.mkstemp(prefix=".tmp-", dir=directory, text=True)
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as fh:
            fh.write(content)
        os.replace(tmp, path)
    finally:
        if os.path.exists(tmp):
            os.unlink(tmp)


def _write_json(path: str, value: Any) -> None:
    _atomic_write(path, json.dumps(value, ensure_ascii=False, indent=2) + "\n")


def _sha256_file(path: str) -> str:
    digest = hashlib.sha256()
    with open(path, "rb") as fh:
        for block in iter(lambda: fh.read(1024 * 1024), b""):
            digest.update(block)
    return digest.hexdigest()


def _read_json(path: str) -> Optional[Dict[str, Any]]:
    if not os.path.exists(path):
        return None
    with open(path, encoding="utf-8") as fh:
        value = json.load(fh)
    if not isinstance(value, dict):
        raise ResearchPackError("workspace.json 必须是 JSON 对象")
    return value


def _safe_research_id(value: Any) -> str:
    if not isinstance(value, str) or not value.strip():
        raise ResearchPackError("research_id 不能为空")
    value = value.strip()
    if not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9._-]{0,127}", value):
        raise ResearchPackError("research_id 只能包含字母、数字、点、下划线和连字符")
    return value


def _norm_years(raw: Any) -> Optional[Dict[str, int]]:
    if raw is None or raw == "":
        return None
    if isinstance(raw, dict):
        start, end = raw.get("start_year"), raw.get("end_year")
    elif isinstance(raw, str):
        match = re.fullmatch(r"\s*(\d{4})\s*[-–—]\s*(\d{4})\s*", raw)
        if not match:
            raise ResearchPackError("time_range 必须是 YYYY-YYYY")
        start, end = int(match.group(1)), int(match.group(2))
    else:
        raise ResearchPackError("time_range 格式非法")
    if not isinstance(start, int) or not isinstance(end, int) or start > end:
        raise ResearchPackError("time_range 起始年份不能大于结束年份")
    return {"start_year": start, "end_year": end}


def _as_list(value: Any) -> List[str]:
    if value is None:
        return []
    if isinstance(value, str):
        return [x.strip() for x in value.split(",") if x.strip()]
    if isinstance(value, (list, tuple)):
        return [str(x).strip() for x in value if str(x).strip()]
    raise ResearchPackError("列表参数必须是数组或逗号分隔字符串")


def _normalise_text(text: str) -> str:
    text = re.sub(r"\d+(?:\.\d+)?", "", text)
    return re.sub(r"[^\u4e00-\u9fff]", "", text)


def _numbers(text: str) -> Tuple[str, ...]:
    return tuple(re.findall(r"\d+(?:\.\d+)?", text))


def _source_meta(meta: Any, key: str) -> Any:
    return meta.get(key) if isinstance(meta, dict) else None


def _is_reprint(source: Dict[str, Any], source_id: str, unit_code: str,
                reprint_source_ids: set, reprint_unit_codes: set) -> bool:
    if source_id in reprint_source_ids or unit_code in reprint_unit_codes:
        return True
    meta = source.get("metadata") or {}
    return bool(_source_meta(meta, "is_reprint")
                or _source_meta(meta, "reprint_of")
                or _source_meta(meta, "reprint_source"))


def _source_rows(conn, ids: Iterable[str]) -> Dict[str, Dict[str, Any]]:
    ids = sorted(set(ids))
    if not ids:
        return {}
    rows = conn.execute(
        """SELECT id,title,publisher,year,published_at,metadata,url,kind
           FROM sources WHERE id = ANY(%s)""", (ids,)).fetchall()
    result = {}
    for r in rows:
        result[str(r[0])] = {
            "source_id": str(r[0]),
            "source_title": r[1],
            "publisher": r[2],
            "statistical_year": r[3],
            "published_at": r[4].isoformat() if r[4] else None,
            "metadata": r[5] or {},
            "url": r[6],
            "kind": r[7],
        }
    return result


def _unit_warnings(review_state: str, evidence: List[Dict[str, Any]],
                   reprint: bool, unavailable: bool,
                   single_source: bool, conflict: bool) -> List[str]:
    warnings = []
    if review_state == "ai_extracted":
        warnings.append("ai_extracted")
    if unavailable:
        warnings.append("unavailable_evidence")
    if any(not e.get("locator") for e in evidence):
        warnings.append("missing_locator")
    if reprint:
        warnings.append("source_reprint")
    if single_source:
        warnings.append("single_source")
    if conflict:
        warnings.append("possible_conflict")
    return warnings


def _conflict_pairs(units: List[Dict[str, Any]]) -> List[Dict[str, Any]]:
    """只生成候选；不判定冲突。"""
    pairs = []
    for i in range(len(units)):
        for j in range(i + 1, len(units)):
            a, b = units[i], units[j]
            if not a.get("statement") or not b.get("statement"):
                continue
            if a.get("statistical_year") != b.get("statistical_year"):
                continue
            if a.get("source_id") == b.get("source_id"):
                continue
            na, nb = _normalise_text(a["statement"]), _normalise_text(b["statement"])
            if not na or not nb:
                continue
            ratio = difflib.SequenceMatcher(None, na, nb).ratio()
            if ratio < 0.6:
                continue
            if _numbers(a["statement"]) == _numbers(b["statement"]):
                continue
            pairs.append({
                "kind": "auto_candidate",
                "unit_codes": [a["code"], b["code"]],
                "statistical_year": a.get("statistical_year"),
                "similarity": round(ratio, 3),
                "note": "同统计年份、相似表述、数值不同；仅供人工核查，不是冲突判定",
            })
    return pairs


def _manual_conflict_pairs(units: List[Dict[str, Any]],
                           groups: List[Dict[str, Any]]) -> List[Dict[str, Any]]:
    by_code = {u["code"]: u for u in units}
    pairs = []
    for group in groups:
        if not isinstance(group, dict):
            continue
        label = str(group.get("label") or "").strip()
        codes = [str(x) for x in group.get("unit_codes", []) if str(x)]
        found = [by_code[c] for c in codes if c in by_code]
        if len(found) < 2:
            continue
        nums = {u["code"]: _numbers(u.get("statement", "")) for u in found}
        if len(set(nums.values())) <= 1:
            continue
        pairs.append({
            "kind": "manual_group",
            "label": label or "manual comparison group",
            "unit_codes": [u["code"] for u in found],
            "statistical_years": [u.get("statistical_year") for u in found],
            "note": "研究者配置的比较组；差异需人工核实，不是系统冲突判定",
        })
    return pairs


def _workspace_from_input(*, research_id: str, title: Any, research_question: Any,
                          geography: Any, time_range: Any, keywords: Any,
                          source_ids: Any, unit_codes: Any,
                          reprint_source_ids: Any, reprint_unit_codes: Any,
                          known_missing_years: Any, source_publication_notes: Any,
                          comparison_groups: Any) -> Dict[str, Any]:
    kw = _as_list(keywords)
    ucodes = _as_list(unit_codes)
    years = _norm_years(time_range)
    if not title or not str(title).strip():
        raise ResearchPackError("新建 workspace 时 title 不能为空")
    if not research_question or not str(research_question).strip():
        raise ResearchPackError("新建 workspace 时 research_question 不能为空")
    if not kw and not ucodes:
        raise ResearchPackError("keywords 和 unit_codes 至少提供一个")
    if not ucodes:
        pass
    return {
        "research_id": research_id,
        "title": str(title).strip(),
        "research_question": str(research_question).strip(),
        "geography": str(geography or "甘南藏族自治州").strip(),
        "time_range": years,
        "keywords": kw,
        "source_ids": _as_list(source_ids),
        "unit_codes": ucodes,
        "reprint_source_ids": _as_list(reprint_source_ids),
        "reprint_unit_codes": _as_list(reprint_unit_codes),
        "known_missing_years": [int(x) for x in _as_list(known_missing_years)
                                if str(x).isdigit()],
        "source_publication_notes": (source_publication_notes
                                     if isinstance(source_publication_notes, dict) else {}),
        "comparison_groups": comparison_groups if isinstance(comparison_groups, list) else [],
        "status": "sourcing",
        "created_at": _utc_now(),
        "updated_at": _utc_now(),
    }


def build_research_pack(conn, *, out_root: str = "data/research",
                        research_id: str, title: Any = None,
                        research_question: Any = None, geography: Any = None,
                        time_range: Any = None, keywords: Any = None,
                        source_ids: Any = None, unit_codes: Any = None,
                        reprint_source_ids: Any = None,
                        reprint_unit_codes: Any = None,
                        known_missing_years: Any = None,
                        source_publication_notes: Any = None,
                        comparison_groups: Any = None) -> Dict[str, Any]:
    """生成只读 Research Pack，返回摘要和文件路径。"""
    rid = _safe_research_id(research_id)
    base = os.path.join(os.path.abspath(out_root), rid)
    os.makedirs(base, exist_ok=True)
    workspace_path = os.path.join(base, "workspace.json")
    existing = _read_json(workspace_path)
    if existing is not None:
        workspace = existing
        if str(workspace.get("research_id") or "") != rid:
            raise ResearchPackError("workspace.json 的 research_id 与参数不一致")
        workspace["time_range"] = _norm_years(workspace.get("time_range"))
    else:
        workspace = _workspace_from_input(
            research_id=rid, title=title, research_question=research_question,
            geography=geography, time_range=time_range, keywords=keywords,
            source_ids=source_ids, unit_codes=unit_codes,
            reprint_source_ids=reprint_source_ids,
            reprint_unit_codes=reprint_unit_codes,
            known_missing_years=known_missing_years,
            source_publication_notes=source_publication_notes,
            comparison_groups=comparison_groups)
        _write_json(workspace_path, workspace)

    kw = _as_list(workspace.get("keywords"))
    ucodes = _as_list(workspace.get("unit_codes"))
    source_filter = set(_as_list(workspace.get("source_ids")))
    reprint_sources = set(_as_list(workspace.get("reprint_source_ids")))
    reprint_units = set(_as_list(workspace.get("reprint_unit_codes")))
    groups = workspace.get("comparison_groups") or []
    known_missing = {int(x) for x in (workspace.get("known_missing_years") or [])
                     if isinstance(x, int)}
    publication_notes = workspace.get("source_publication_notes") or {}
    if not isinstance(publication_notes, dict):
        raise ResearchPackError("workspace.source_publication_notes 必须是对象")
    if not isinstance(groups, list):
        raise ResearchPackError("workspace.comparison_groups 必须是数组")
    if not kw and not ucodes:
        raise ResearchPackError("workspace 至少需要 keywords 或 unit_codes")

    codes = set(ucodes)
    search_hits: Dict[str, Dict[str, Any]] = {}
    for keyword in kw:
        if not keyword:
            continue
        result = search_knowledge(conn, query=keyword, limit=100)
        if result.get("status") == STATUS_OK:
            for rec in result.get("records", []):
                codes.add(rec["code"])
                search_hits[rec["code"]] = rec
    if not codes:
        return {"status": STATUS_NO_MATCH, "research_id": rid,
                "out_dir": base, "message": "没有匹配的知识单元"}

    units: List[Dict[str, Any]] = []
    evidence_rows: List[Dict[str, Any]] = []
    unavailable = []
    all_source_ids = set()
    for code in sorted(codes):
        detail = get_knowledge(conn, code)
        if detail.get("status") != STATUS_OK:
            # 保留不可用条目，不静默丢弃
            rec = search_hits.get(code) or {}
            units.append({
                "code": code,
                "statement": rec.get("statement"),
                "review_state": rec.get("review_state"),
                "provenance": rec.get("provenance"),
                "source_id": rec.get("source_id"),
                "locator": rec.get("locator"),
                "statistical_year": None,
                "source_title": None,
                "status": detail.get("status"),
                "warnings": ["unavailable_evidence"],
                "evidence_ids": [],
            })
            unavailable.append({"code": code, "status": detail.get("status")})
            continue
        unit = detail["unit"]
        evs = detail.get("evidence", [])
        if source_filter:
            unit_source = str(unit.get("source_id") or "")
            if unit_source not in source_filter:
                continue
        unit_source = str(unit.get("source_id") or "")
        all_source_ids.add(unit_source)
        unit_evidence_ids = []
        for ev in evs:
            source = ev.get("source") or {}
            sid = str(source.get("id") or unit_source)
            all_source_ids.add(sid)
            item = {
                "evidence_id": ev.get("id"),
                "unit_code": code,
                "statement": unit.get("statement"),
                "stance": ev.get("stance"),
                "quote": ev.get("quote"),
                "locator": ev.get("locator"),
                "chunk_id": ev.get("chunk_id"),
                "document_id": (ev.get("chunk") or {}).get("document_id"),
                "source_id": sid,
                "source_title": source.get("title"),
                "source_published_at": source.get("published_at"),
                "statistical_year": source.get("year"),
                "review_state": unit.get("review_state"),
                "provenance": unit.get("provenance"),
                "source_reprint": None,
                "warnings": [],
            }
            unit_evidence_ids.append(item["evidence_id"])
            evidence_rows.append(item)
        units.append({
            "code": code,
            "statement": unit.get("statement"),
            "review_state": unit.get("review_state"),
            "provenance": unit.get("provenance"),
            "source_id": unit_source,
            "locator": unit.get("locator"),
            "statistical_year": None,
            "source_title": None,
            "status": STATUS_OK,
            "warnings": [],
            "evidence_ids": unit_evidence_ids,
        })

    sources = _source_rows(conn, all_source_ids)
    for sid, src in sources.items():
        db_pub = src.get("published_at")
        note_pub = publication_notes.get(sid)
        if db_pub:
            src["published_at"] = db_pub
            src["published_at_metadata_source"] = "database"
        elif note_pub:
            src["published_at"] = note_pub
            src["published_at_metadata_source"] = "workspace_override"
        else:
            src["published_at"] = None
            src["published_at_metadata_source"] = "unknown"
        src["statistical_year_metadata_source"] = (
            "database" if src.get("statistical_year") is not None else "unknown")
    # fill source/year/published fields from source map
    for u in units:
        src = sources.get(str(u.get("source_id") or "")) or {}
        u["source_title"] = src.get("source_title")
        u["statistical_year"] = src.get("statistical_year")
        u["source_published_at"] = src.get("published_at")
        u["publisher"] = src.get("publisher")
        u["metadata_sources"] = {
            "statistical_year": src.get("statistical_year_metadata_source", "unknown"),
            "source_published_at": src.get("published_at_metadata_source", "unknown"),
        }
    for ev in evidence_rows:
        src = sources.get(str(ev.get("source_id") or "")) or {}
        ev["source_title"] = src.get("source_title") or ev.get("source_title")
        ev["source_published_at"] = src.get("published_at")
        ev["statistical_year"] = src.get("statistical_year")
        ev["metadata_sources"] = {
            "statistical_year": src.get("statistical_year_metadata_source", "unknown"),
            "source_published_at": src.get("published_at_metadata_source", "unknown"),
        }
        reprint = _is_reprint(src, str(ev.get("source_id") or ""),
                              str(ev.get("unit_code") or ""),
                              reprint_sources, reprint_units)
        ev["source_reprint"] = reprint

    years = workspace.get("time_range") or {}
    present_years = {u.get("statistical_year") for u in units
                     if isinstance(u.get("statistical_year"), int)}
    missing_years = []
    if isinstance(years.get("start_year"), int) and isinstance(years.get("end_year"), int):
        missing_years = [y for y in range(years["start_year"], years["end_year"] + 1)
                         if y not in present_years]
    missing_years = sorted(set(missing_years) | known_missing)

    reprint_source_ids_present = {
        sid for sid, src in sources.items()
        if sid in reprint_sources
        or bool(_source_meta(src.get("metadata") or {}, "is_reprint"))
        or bool(_source_meta(src.get("metadata") or {}, "reprint_of"))
        or bool(_source_meta(src.get("metadata") or {}, "reprint_source"))
    }
    independent_sources = {u.get("source_id") for u in units
                           if u.get("source_id")
                           and u.get("source_id") not in reprint_source_ids_present}
    single_source = len(independent_sources) <= 1
    reprint_unit_count = sum(
        1 for u in units
        if any(e.get("source_reprint") for e in evidence_rows
               if e.get("unit_code") == u.get("code")))
    conflicts = _conflict_pairs(units) + _manual_conflict_pairs(units, groups)
    conflict_codes = {c for p in conflicts for c in p.get("unit_codes", [])}

    warnings = []
    for u in units:
        ev = [e for e in evidence_rows if e["unit_code"] == u["code"]]
        reprint = any(e.get("source_reprint") for e in ev)
        u["warnings"] = _unit_warnings(
            str(u.get("review_state") or ""), ev, reprint,
            u.get("status") != STATUS_OK, single_source,
            u["code"] in conflict_codes)
        warnings.extend({"scope": "unit", "code": u["code"], "warning": w}
                        for w in u["warnings"])

    evidence_index = []
    for ev in evidence_rows:
        ev_warnings = []
        if ev["review_state"] == "ai_extracted":
            ev_warnings.append("ai_extracted")
        if not ev.get("locator"):
            ev_warnings.append("missing_locator")
        if ev.get("source_reprint"):
            ev_warnings.append("source_reprint")
        if single_source:
            ev_warnings.append("single_source")
        ev["warnings"] = ev_warnings
        evidence_index.append(ev)

    for pair in conflicts:
        warnings.append({"scope": "comparison", "warning": "possible_conflict",
                         "detail": pair})
    for code in unavailable:
        warnings.append({"scope": "unit", "code": code["code"],
                         "warning": "unavailable_evidence"})
    if missing_years:
        warnings.append({"scope": "pack", "warning": "missing_year",
                         "missing_years": missing_years})

    pack = {
        "status": STATUS_OK,
        "version": 1,
        "research": workspace,
        "generated_at": _utc_now(),
        "summary": {
            "unit_count": len(units),
            "evidence_count": len(evidence_index),
            "source_count": len(sources),
            "independent_source_count": len(independent_sources),
            "reprint_source_count": len(reprint_source_ids_present),
            "reprint_unit_count": reprint_unit_count,
            "single_source": single_source,
            "missing_years": missing_years,
            "unavailable_count": len(unavailable),
            "conflict_candidate_count": len(conflicts),
            "ai_extracted_count": sum(1 for u in units if u.get("review_state") == "ai_extracted"),
        },
        "sources": sorted(sources.values(), key=lambda x: x["source_id"]),
        "units": units,
        "evidence": evidence_index,
        "warnings": warnings,
        "possible_conflicts": conflicts,
        "unavailable": unavailable,
    }
    comparison_rows = []
    for u in units:
        comparison_rows.append({
            "unit_code": u["code"],
            "statement": u.get("statement") or "",
            "evidence_ids": ";".join(u.get("evidence_ids") or []),
            "source_id": u.get("source_id") or "",
            "source_title": u.get("source_title") or "",
            "statistical_year": u.get("statistical_year") or "",
            "review_state": u.get("review_state") or "",
            "warnings": ";".join(u.get("warnings") or []),
            "human_comparison": "",
            "human_judgment": "",
        })

    _write_json(os.path.join(base, "research_pack.json"), pack)
    _write_json(os.path.join(base, "evidence_index.json"), evidence_index)
    _write_json(os.path.join(base, "warnings.json"), {
        "research_id": rid,
        "generated_at": pack["generated_at"],
        "summary": pack["summary"],
        "warnings": warnings,
        "missing_years": missing_years,
        "possible_conflicts": conflicts,
        "unavailable": unavailable,
    })
    try:
        current_ws = _read_json(workspace_path)
        if current_ws is not None:
            history = current_ws.get("history")
            if not isinstance(history, list):
                history = []
            history.append({
                "at": pack["generated_at"], "action": "pack.generate", "version": 1,
                "unit_codes": [u["code"] for u in units],
                "evidence_ids": [e["evidence_id"] for e in evidence_index],
                "outputs": {
                    "research_pack.json": _sha256_file(os.path.join(base, "research_pack.json")),
                    "evidence_index.json": _sha256_file(os.path.join(base, "evidence_index.json")),
                    "warnings.json": _sha256_file(os.path.join(base, "warnings.json")),
                },
            })
            current_ws["history"] = history[-200:]
            current_ws["updated_at"] = pack["generated_at"]
            _write_json(workspace_path, current_ws)
    except OSError:
        pass
    template_path = os.path.join(base, "comparison_template.csv")
    if not os.path.exists(template_path):
        with tempfile.NamedTemporaryFile("w", encoding="utf-8", newline="",
                                         dir=base, delete=False) as fh:
            writer = csv.DictWriter(fh, fieldnames=list(comparison_rows[0].keys())
                                    if comparison_rows else ["unit_code"])
            writer.writeheader()
            writer.writerows(comparison_rows)
            tmp = fh.name
        os.replace(tmp, template_path)

    return {
        "status": STATUS_OK,
        "research_id": rid,
        "out_dir": base,
        "files": {
            "workspace": workspace_path,
            "research_pack": os.path.join(base, "research_pack.json"),
            "evidence_index": os.path.join(base, "evidence_index.json"),
            "comparison_template": template_path,
            "warnings": os.path.join(base, "warnings.json"),
        },
        "summary": pack["summary"],
        "warnings": warnings,
    }
