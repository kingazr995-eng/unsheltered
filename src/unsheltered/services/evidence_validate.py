"""G2-C-02A：AI Evidence 结构化输出与确定性校验。

边界：
- 只做 JSON/字段/quote/数字/定位边界的确定性校验；
- 不做语义真伪判断；
- 不写数据库；
- 不修改模型返回的 quote。
"""
from __future__ import annotations

import json
import re
from typing import Any, Dict, List, Optional, Tuple

EVIDENCE_TYPES = {"direct", "derived", "model_interpretation", "uncertain"}
UNCERTAINTY = {"none", "low", "medium", "high"}
ROOT_KEYS = {"status", "items", "insufficient_reason"}
ITEM_KEYS = {"quote", "statement", "evidence_type", "temporal", "subjects",
             "uncertainty", "insufficient_reason"}
FORBIDDEN_MODEL_KEYS = {
    "source_id", "document_id", "chunk_id", "evidence_id",
    "page", "page_start", "page_end", "char_start", "char_end",
    "bbox", "locator", "file_sha256", "source_file_id",
}
TEMPORAL_KEYS = {"text", "start_year", "end_year"}
NUMBER_RE = re.compile(r"\d+(?:\.\d+)?")


class ValidationError(RuntimeError):
    pass


def _err(code: str, message: str, field: str = "") -> Dict[str, str]:
    return {"code": code, "field": field, "message": message}


def _keys(value: Any, allowed: set, where: str, errors: List[Dict[str, str]]) -> None:
    if not isinstance(value, dict):
        errors.append(_err("not_object", "%s 必须是对象" % where, where))
        return
    for key in value:
        if key not in allowed:
            errors.append(_err("unknown_field", "%s 含未知字段：%s" % (where, key), key))
        if key in FORBIDDEN_MODEL_KEYS:
            errors.append(_err("model_supplied_identity",
                               "%s 不得包含数据库身份/定位字段：%s" % (where, key), key))


def _str(value: Any, where: str, low: int, high: int,
         errors: List[Dict[str, str]], required: bool = True) -> Optional[str]:
    if value is None:
        if required:
            errors.append(_err("missing", "%s 缺失" % where, where))
        return None
    if not isinstance(value, str):
        errors.append(_err("not_string", "%s 必须是字符串" % where, where))
        return None
    if not (low <= len(value) <= high):
        errors.append(_err("length", "%s 长度必须在 %d–%d" % (where, low, high), where))
        return None
    return value


def validate_temporal(value: Any, errors: List[Dict[str, str]]) -> Optional[Dict[str, Any]]:
    if value is None:
        return None
    if not isinstance(value, dict):
        errors.append(_err("temporal_not_object", "temporal 必须是对象", "temporal"))
        return None
    _keys(value, TEMPORAL_KEYS, "temporal", errors)
    text = value.get("text")
    if text is not None and (not isinstance(text, str) or len(text) > 100):
        errors.append(_err("temporal_text", "temporal.text 必须是不超过 100 字符的字符串",
                           "temporal.text"))
    start = value.get("start_year")
    end = value.get("end_year")
    for name, item in (("start_year", start), ("end_year", end)):
        if item is not None and (not isinstance(item, int) or isinstance(item, bool)
                                 or not (1900 <= item <= 2200)):
            errors.append(_err("temporal_year", "temporal.%s 必须是 1900–2200 的整数" % name,
                               "temporal.%s" % name))
    if isinstance(start, int) and isinstance(end, int) and start > end:
        errors.append(_err("temporal_order", "temporal.start_year 不能大于 end_year",
                           "temporal"))
    return {k: v for k, v in value.items() if k in TEMPORAL_KEYS}


def validate_item(item: Any, chunk_body: str,
                  errors: List[Dict[str, str]]) -> Optional[Dict[str, Any]]:
    if not isinstance(item, dict):
        errors.append(_err("item_not_object", "items 成员必须是对象", "items"))
        return None
    _keys(item, ITEM_KEYS, "items[]", errors)
    quote = _str(item.get("quote"), "quote", 1, 200, errors)
    statement = _str(item.get("statement"), "statement", 1, 500, errors)
    etype = item.get("evidence_type")
    if etype not in EVIDENCE_TYPES:
        errors.append(_err("evidence_type", "evidence_type 非法：%r" % (etype,),
                           "evidence_type"))
    uncertainty = item.get("uncertainty")
    if uncertainty not in UNCERTAINTY:
        errors.append(_err("uncertainty", "uncertainty 非法：%r" % (uncertainty,),
                           "uncertainty"))
    subjects = item.get("subjects")
    if not isinstance(subjects, list):
        errors.append(_err("subjects", "subjects 必须是数组", "subjects"))
        subjects = []
    elif len(subjects) > 10:
        errors.append(_err("subjects_count", "subjects 最多 10 项", "subjects"))
    else:
        for s in subjects:
            if not isinstance(s, str) or not (1 <= len(s) <= 80):
                errors.append(_err("subject", "subject 必须是 1–80 字符字符串", "subjects"))
    temporal = validate_temporal(item.get("temporal"), errors)
    reason = item.get("insufficient_reason")
    if reason is not None:
        _str(reason, "insufficient_reason", 0, 300, errors, required=False)

    if quote is not None and not chunk_body.startswith(quote) and quote not in chunk_body:
        errors.append(_err("quote_not_in_chunk", "quote 不是 chunk 正文连续子串", "quote"))
    if statement is not None:
        # 确定性边界：statement 中的数字必须能在原文正文中找到。
        # 这不是语义正确性证明；组合错误仍需人工判断。
        for number in NUMBER_RE.findall(statement):
            if number not in chunk_body:
                errors.append(_err(
                    "number_not_in_source",
                    "statement 数字 %r 未在 chunk 正文中出现；需要人工核实或降级" % number,
                    "statement"))
    if quote is None or statement is None or etype not in EVIDENCE_TYPES \
            or uncertainty not in UNCERTAINTY:
        return None
    return {
        "quote": quote,
        "statement": statement,
        "evidence_type": etype,
        "temporal": temporal,
        "subjects": subjects,
        "uncertainty": uncertainty,
        "insufficient_reason": reason,
    }


def validate_output(raw: Any, chunk_body: str) -> Dict[str, Any]:
    """解析并校验一次模型输出。

    返回：
      status: valid | insufficient | invalid
      candidates: 通过确定性校验的候选（尚未绑定来源）
      emitted: 模型声明的 item 数
      errors: 结构化错误
      insufficient_reason
    """
    errors: List[Dict[str, str]] = []
    if not isinstance(raw, str):
        return {"status": "invalid", "candidates": [], "emitted": 0,
                "errors": [_err("not_text", "模型响应必须是文本")],
                "insufficient_reason": None}
    text = raw.strip()
    if not text:
        return {"status": "invalid", "candidates": [], "emitted": 0,
                "errors": [_err("empty", "模型响应为空")], "insufficient_reason": None}
    try:
        payload = json.loads(text)
    except json.JSONDecodeError as exc:
        return {"status": "invalid", "candidates": [], "emitted": 0,
                "errors": [_err("invalid_json", "响应不是合法 JSON：%s" % exc)],
                "insufficient_reason": None}
    if not isinstance(payload, dict):
        return {"status": "invalid", "candidates": [], "emitted": 0,
                "errors": [_err("root_not_object", "响应顶层必须是对象")],
                "insufficient_reason": None}
    _keys(payload, ROOT_KEYS, "root", errors)
    status = payload.get("status")
    if status not in {"ok", "insufficient"}:
        errors.append(_err("status", "status 必须是 ok 或 insufficient", "status"))
    items = payload.get("items")
    if not isinstance(items, list):
        errors.append(_err("items", "items 必须是数组", "items"))
        items = []
    elif len(items) > 10:
        errors.append(_err("items_count", "items 最多 10 条", "items"))
    reason = payload.get("insufficient_reason")
    if reason is not None and (not isinstance(reason, str) or len(reason) > 300):
        errors.append(_err("insufficient_reason", "insufficient_reason 必须是不超过 300 字符的字符串",
                           "insufficient_reason"))
    if status == "insufficient":
        if items:
            errors.append(_err("insufficient_items", "insufficient 状态不得返回 items", "items"))
        if not isinstance(reason, str) or not reason.strip():
            errors.append(_err("insufficient_reason_required",
                               "insufficient 状态必须说明 insufficient_reason",
                               "insufficient_reason"))
        if errors:
            return {"status": "invalid", "candidates": [], "emitted": len(items),
                    "errors": errors, "insufficient_reason": None}
        return {"status": "insufficient", "candidates": [], "emitted": len(items),
                "errors": [], "insufficient_reason": reason}
    if status == "ok" and not items:
        errors.append(_err("empty_items", "ok 状态必须至少返回一条 items", "items"))
    candidates = []
    for item in items:
        before = len(errors)
        candidate = validate_item(item, chunk_body, errors)
        if candidate is not None and len(errors) == before:
            candidates.append(candidate)
    if errors:
        return {"status": "invalid", "candidates": [], "emitted": len(items),
                "errors": errors, "insufficient_reason": None}
    return {"status": "valid", "candidates": candidates, "emitted": len(items),
            "errors": [], "insufficient_reason": None}


def validation_summary(result: Dict[str, Any]) -> Dict[str, Any]:
    return {
        "status": result["status"],
        "emitted": result["emitted"],
        "kept": len(result["candidates"]),
        "errors": result["errors"],
        "semantic_verification_required": bool(result["candidates"]),
        "note": "确定性校验不证明语义正确；所有候选仍需人工审核。",
    }
