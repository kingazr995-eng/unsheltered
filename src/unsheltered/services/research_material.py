"""文献研究材料只读校验。

本模块只校验结构化材料，不写数据库，不调用模型，不把作者主张升级为事实。
"""
from __future__ import annotations

from typing import Any, Dict, List

ALLOWED_TYPES = {
    "author_claim", "direct_quote", "author_cited_data",
    "inference", "normative_judgment", "research_question",
}


def validate_material(doc: Dict[str, Any]) -> List[str]:
    errors: List[str] = []
    if doc.get("status") == "verified":
        errors.append("material 不能整体标记 verified")
    if doc.get("quality", {}).get("verified_fact_count") not in (0, None):
        errors.append("本材料不得包含 verified_fact")

    for name in ("propositions", "quotes", "data", "relations"):
        items = doc.get(name)
        if not isinstance(items, list) or not items:
            errors.append("%s 必须是非空列表" % name)
            continue
        ids = []
        for item in items:
            if not item.get("id"):
                errors.append("%s 存在缺少 id 的条目" % name)
            ids.append(item.get("id"))
            typ = item.get("type")
            if typ not in ALLOWED_TYPES:
                errors.append("%s %s 类型非法：%s" % (name, item.get("id"), typ))
            if name == "relations":
                if item.get("validation_status") != "unverified":
                    errors.append("关系 %s 不得标记为已验证" % item.get("id"))
                if item.get("type") == "author_claim" and item.get("validation_status") == "validated":
                    errors.append("作者因果主张不得变成实证已验证")
        if len(ids) != len(set(ids)):
            errors.append("%s 存在重复 id" % name)

    for quote in doc.get("quotes", []):
        text = quote.get("quote", "")
        if len(text) > 200:
            errors.append("引文 %s 过长，超过现有 quote 约束 200 字" % quote.get("id"))
        if not quote.get("page"):
            errors.append("引文 %s 缺少页码" % quote.get("id"))

    for data in doc.get("data", []):
        if data.get("verification_status") != "unverified":
            errors.append("数据 %s 不得标记为已验证" % data.get("id"))
    return errors
