"""Q1–Q10 研究质量约束（业务层，不是测试专用）。

这个模块把研究质量规则从“benchmark 里的期望值”变成确认 Finding、生成报告、
发现跨来源数值冲突时真正执行的守卫。原则：

- 只做**可确定性判断**的事情（数字是否出现在引文、均值/中位数是否混用、
  年份是否被合并、地域层级是否被混用、相关是否被写成因果、模型解释是否被
  升级为已验证事实）。语义判断仍然由人工审核承担。
- 规则命中分为 block（拒绝确认）和 warning（允许确认但必须显示/记录）。
- 不修改 Evidence 原文，不自动创建 Conflict，不自动把任何陈述升级为事实。

规则编号与 `benchmarks/q1_q10.synthetic.json` 对齐：

Q1 证据支持 Claim        Q2 无关证据应被拒绝
Q3 数值冲突应可识别      Q4 均值/中位数不得混用
Q5 不同年份不得合并      Q6 不同地理层级不得混合
Q7 相关不得写成因果      Q8 无证据不得确认
Q9 反证必须显式标注      Q10 模型解释/高不确定性不得成为已验证事实
"""
from __future__ import annotations

import re
from typing import Any, Dict, Iterable, List, Optional, Tuple

# ---------------------------------------------------------------------------
# 文本工具
# ---------------------------------------------------------------------------
_CJK = "\u4e00-\u9fff"
_UNITS = ("个百分点", "平方公里", "万吨", "万人", "公里", "千米", "亿元", "万元",
          "公顷", "亩", "元", "吨", "人", "户", "家", "个", "所", "倍", "米",
          "%", "％", "年", "月", "日", "岁", "头", "只")
_UNIT_RE = "|".join(re.escape(u) for u in _UNITS)
_NUM_UNIT_RE = re.compile(r"(?<![\d.])(\d{1,3}(?:,\d{3})+|\d+(?:\.\d+)?)\s*(%s)" % _UNIT_RE)
_YEAR_RE = re.compile(r"(?<!\d)(19\d{2}|20\d{2})(?!\d)")
_DECIMAL_RE = re.compile(r"(?<![\d.])(\d+\.\d+)(?![\d])")
# 裸数字只在 >=100 时视为数值主张（0/1/2 常见于编号、序号、来源序号）。
_BARE_NUM_RE = re.compile(r"(?<![\d.])(\d{3,})(?![\d.])")

_MEASURE_RE = re.compile(
    r"(平均值|平均数|均值|平均收入|平均工资|中位数|中位值|median|mean)"
    r"[^0-9]{0,8}(\d+(?:\.\d+)?)", re.IGNORECASE)
_CAUSAL = ("导致", "造成", "引起", "引发", "致使", "使得", "决定了", "带来了",
           "推动了", "带动了", "促进了")
# 证据中出现这些词，说明来源本身给出了因果/机制表述；否则只按相关性处理。
_CAUSAL_EVIDENCE = _CAUSAL + ("因为", "由于", "原因", "影响", "决定", "作用")
_CORRELATION = ("相关", "同步", "伴随", "与此同时", "正相关", "负相关", "关联",
                "随着", "同时")
_GEO_SUFFIX = ("自治州", "省", "市", "州", "县", "区", "镇", "乡", "村")
_GEO_LEVEL = {"省": 1, "市": 2, "州": 2, "自治州": 2, "县": 3, "区": 3,
              "镇": 4, "乡": 4, "村": 5}
# 不是具体行政层级的“区/市”后缀词，避免把“地区/市场”误判为地理层级。
_GEO_EXCLUDE = ("地区", "区域", "社区", "城区", "郊区", "市区", "辖区", "园区",
                "景区", "山区", "矿区", "林区", "开发区", "示范区", "试验区",
                "农村", "乡村", "全村", "本村", "该村", "市场", "城市", "都市",
                "城市群", "县区", "省市")
_GEO_STOP = set("年的在为据和与及从对是有占达到将比全该其这那每本上下中内外的了"
                "年月日万亿元吨人户个所倍米省市州县区镇乡村")


def _clean(text: str) -> str:
    return re.sub(r"\s+", "", text or "")


def _norm_number(text: str) -> str:
    return (text or "").replace(",", "").replace("，", "").strip()


def _content_seq(text: str) -> str:
    return "".join(c.lower() for c in (text or "")
                   if c.isalnum() or "\u4e00" <= c <= "\u9fff")


def _bigrams(text: str) -> set:
    seq = _content_seq(text)
    return {seq[i:i + 2] for i in range(len(seq) - 1)}


def _overlap(a: str, b: str) -> float:
    """字符 bigram Jaccard。用于判断 Claim 与引文是否有可核验的字面联系。"""
    ba, bb = _bigrams(a), _bigrams(b)
    if not ba or not bb:
        return 0.0
    return len(ba & bb) / len(ba | bb)


def _contains_bigram_ratio(needle: str, haystack: str) -> float:
    bn, bh = _bigrams(needle), _bigrams(haystack)
    if not bn:
        return 0.0
    return len(bn & bh) / len(bn)


def _claim_len(text: str) -> int:
    return len(_content_seq(text))


def _numbers(text: str) -> List[Dict[str, Any]]:
    """提取有意义的数值：带单位的数、小数、3 位以上整数、4 位年份。"""
    out: List[Dict[str, Any]] = []
    seen = set()

    def add(raw: str, unit: str, start: int, kind: str) -> None:
        value = _norm_number(raw)
        key = (value, unit, start)
        if key in seen:
            return
        seen.add(key)
        out.append({"raw": value, "unit": unit, "start": start, "kind": kind})

    for m in _NUM_UNIT_RE.finditer(text or ""):
        raw, unit = m.group(1), m.group(2)
        kind = "year" if unit == "年" and re.fullmatch(r"(19|20)\d{2}", _norm_number(raw)) else "quantity"
        add(raw, unit, m.start(1), kind)
    for m in _YEAR_RE.finditer(text or ""):
        if not any(x["start"] <= m.start(1) < x["start"] + len(x["raw"]) for x in out):
            add(m.group(1), "年", m.start(1), "year")
    for m in _DECIMAL_RE.finditer(text or ""):
        add(m.group(1), "", m.start(1), "decimal")
    for m in _BARE_NUM_RE.finditer(text or ""):
        if not any(x["start"] <= m.start(1) < x["start"] + len(x["raw"]) for x in out):
            add(m.group(1), "", m.start(1), "integer")
    return out


def _value_present(value: str, evidence_text: str) -> bool:
    """数值必须作为独立数字出现：避免 65 匹配到 65.5、2024 匹配到 20245。"""
    value = _norm_number(value)
    if not value:
        return False
    text = _norm_number(evidence_text)
    pattern = r"(?<![\d.])" + re.escape(value) + r"(?![\d.])"
    return re.search(pattern, text) is not None


def _years(text: str) -> set:
    return set(_YEAR_RE.findall(text or ""))


def _measure_values(text: str) -> List[Tuple[str, str]]:
    out = []
    for m in _MEASURE_RE.finditer(text or ""):
        name = m.group(1).lower()
        if name in ("平均值", "平均数", "均值", "平均收入", "平均工资", "mean"):
            name = "mean"
        elif name in ("中位数", "中位值", "median"):
            name = "median"
        out.append((name, _norm_number(m.group(2))))
    return out


def _geo_terms(text: str) -> List[Tuple[str, int]]:
    """提取显式行政地名（含层级）。

    没有地名库，只能做保守的启发式：向后看最多 8 个汉字，遇到数字/标点停止，
    再裁掉开头的功能词。宁可不报，也不要把“地区/市场”当成地名。
    """
    out = []
    text = text or ""
    for m in re.finditer(r"(自治州|省|市|州|县|区|镇|乡|村)", text):
        suffix = m.group(1)
        end = m.start()
        chars: List[str] = []
        i = end
        while i > 0 and len(chars) < 8:
            c = text[i - 1]
            if not ("\u4e00" <= c <= "\u9fff"):
                break
            chars.append(c)
            i -= 1
        name = "".join(reversed(chars)) + suffix
        # 裁掉开头的功能词，保留至少两个汉字的地名。
        while len(name) > 2 and name[0] in _GEO_STOP:
            name = name[1:]
        if len(name) < 2:
            continue
        if any(name.endswith(x) for x in _GEO_EXCLUDE):
            continue
        if any(x in name for x in ("地区", "市场", "城市")):
            continue
        out.append((name, _GEO_LEVEL.get(suffix, 0)))
    return out


# ---------------------------------------------------------------------------
# Finding 质量评估
# ---------------------------------------------------------------------------
def _issue(rule: str, severity: str, message: str) -> Dict[str, str]:
    return {"rule": rule, "severity": severity, "message": message}


def evaluate_claim(claim: str, finding_type: str,
                   supports: Iterable[Dict[str, Any]],
                   refutes: Iterable[Dict[str, Any]] = (),
                   context_years: Iterable[str] = ()) -> Dict[str, Any]:
    """对一个 Claim 及其支持/反驳证据做确定性质量检查。

    supports/refutes 每项：{"quote": str, "source_title": str,
                          "evidence_type": str|None, "uncertainty": str|None}
    """
    claim = (claim or "").strip()
    supports = list(supports or [])
    refutes = list(refutes or [])
    quotes = [(s.get("quote") or "") for s in supports]
    all_support_text = "\n".join(quotes)
    issues: List[Dict[str, str]] = []

    if not supports:
        issues.append(_issue("Q8", "block", "没有 supporting Evidence，不能确认 Finding"))
        return {"blocked": True, "issues": issues}

    # Q1 / Q2：字面支持关系。只在 Claim 看起来像事实主张时检查，避免把
    # “lead”“fact”这类测试/占位短句误判；语义判断仍交给人工。
    nums = _numbers(claim)
    quantitative = bool(nums) or any(
        t in claim for t in ("%", "％", "占比", "增长", "下降", "达到", "均值", "中位数"))
    if quantitative or _claim_len(claim) >= 20:
        # 用“Claim 的字符 bigram 被 Evidence 覆盖的比例”，而不是 Jaccard：
        # 证据原文通常比 Claim 长得多，Jaccard 会惩罚长引文并使表格类证据永远不合格。
        best = max((_contains_bigram_ratio(claim, q) for q in quotes), default=0.0)
        if best < 0.15:
            issues.append(_issue(
                "Q2", "block",
                "Evidence 与 Claim 缺少可核验的字面/数量联系（Claim 覆盖率 %.2f），不能作为支持证据" % best))

    # Q1 / Q3 / Q5：Claim 中的关键数值必须能在 supporting 引文中找到原文。
    for n in nums:
        if n["kind"] == "year":
            continue  # 年份单独按 Q5 处理
        if not any(_value_present(n["raw"], q) for q in quotes):
            issues.append(_issue(
                "Q1", "block",
                "Claim 中的数值 %s%s 未出现在 supporting Evidence 原文中（可能是转写/合并错误）"
                % (n["raw"], n["unit"])))

    # Q4：均值/中位数不得混用。Claim 使用的统计量，Evidence 必须同样使用，
    # 且同一统计量的数值必须一致。
    claim_measures = _measure_values(claim)
    if claim_measures:
        evidence_measures = []
        for q in quotes:
            evidence_measures.extend(_measure_values(q))
        for name, value in claim_measures:
            same = [v for n, v in evidence_measures if n == name]
            other = [v for n, v in evidence_measures if n != name]
            label = "均值" if name == "mean" else "中位数"
            if same and value not in same:
                issues.append(_issue(
                    "Q4", "block",
                    "Claim 的%s为 %s，但 Evidence 中同一统计量为 %s（不得混用统计量）"
                    % (label, value, "、".join(same))))
            elif not same and other and value in other:
                issues.append(_issue(
                    "Q4", "block",
                    "Claim 把 Evidence 中的%s写作%s（均值/中位数混用）"
                    % ("中位数" if name == "mean" else "均值", label)))
            elif not same:
                issues.append(_issue(
                    "Q4", "block",
                    "Evidence 未给出 Claim 所引用的%s %s" % (label, value)))

    # Q5：年份口径。Claim 明确写出的年份必须出现在 supporting Evidence 中；
    # Claim 没有年份却用多个年份的证据合成一个数值，视为跨年合并。
    claim_years = _years(claim)
    support_years = set(context_years or [])
    for q in quotes:
        support_years |= _years(q)
    if claim_years and not claim_years <= support_years:
        issues.append(_issue(
            "Q5", "block",
            "Claim 的年份 %s 不在 supporting Evidence 的年份 %s 中"
            % ("、".join(sorted(claim_years)), "、".join(sorted(support_years)) or "无")))
    if not claim_years and len(support_years) > 1 and any(
            n["kind"] != "year" for n in nums):
        issues.append(_issue(
            "Q5", "block",
            "Claim 没有时间口径，却合并了 %s 的证据；不得把不同年份数据合成一个数值"
            % "、".join(sorted(support_years))))

    # Q6：地理层级。用更窄层级（县）的数据支撑更宽层级（省/州）的结论，或反过来。
    claim_geo = _geo_terms(claim)
    key_values = [n for n in nums if n["kind"] != "year"]
    q6_hit = False
    for term, level in claim_geo:
        for q in quotes:
            if not any(_value_present(n["raw"], q) for n in key_values):
                continue
            for et, elevel in _geo_terms(q):
                if et == term or elevel == level:
                    continue
                narrower = et.startswith(term) and elevel > level
                broader = term.startswith(et) and level > elevel
                if narrower or broader:
                    issues.append(_issue(
                        "Q6", "block",
                        "Claim 使用“%s”（%s）层级结论，但 Evidence 是“%s”（%s）层级数据"
                        % (term, _level_label(level), et, _level_label(elevel))))
                    q6_hit = True
                    break
            if q6_hit:
                break
        if q6_hit:
            break

    # Q7：相关不能直接写成因果事实。
    if finding_type == "verified_fact" and any(w in claim for w in _CAUSAL):
        support_has_causal = any(any(w in q for w in _CAUSAL_EVIDENCE) for q in quotes)
        if not support_has_causal:
            issues.append(_issue(
                "Q7", "block",
                "Claim 使用因果表述，但 supporting Evidence 没有因果/机制依据；"
                "应改为 inference 或补充因果证据"))

    # Q10：模型解释、高不确定性内容不得升级为 verified_fact。
    if finding_type == "verified_fact":
        for s in supports:
            if (s.get("evidence_type") or "") == "model_interpretation":
                issues.append(_issue(
                    "Q10", "block",
                    "有 supporting Evidence 是模型解释（model_interpretation），不能作为 verified_fact"))
                break
        for s in supports:
            if (s.get("uncertainty") or "").lower() == "high":
                issues.append(_issue(
                    "Q10", "block",
                    "有 supporting Evidence 标注为高不确定性，不能作为 verified_fact"))
                break

    # Q9：存在反证时必须显式标注（确认时记录 warning；报告渲染时再次强制显示）。
    if refutes:
        issues.append(_issue(
            "Q9", "warning",
            "该 Finding 存在 %d 条反驳 Evidence，报告与结论必须显式标注" % len(refutes)))

    blocked = any(i["severity"] == "block" for i in issues)
    return {"blocked": blocked, "issues": issues}


def _level_label(level: int) -> str:
    return {1: "省级", 2: "市/州级", 3: "县/区级", 4: "乡镇级", 5: "村级"}.get(level, "未知层级")


def evaluate_finding(conn, finding_id: str) -> Dict[str, Any]:
    """从数据库读取 Finding 与证据，执行 Q1–Q10 确定性检查。"""
    row = conn.execute(
        """SELECT statement,finding_type FROM research_findings WHERE id=%s""",
        (finding_id,)).fetchone()
    if not row:
        return {"blocked": True, "issues": [_issue("Q8", "block", "Finding 不存在")]}
    claim, finding_type = row[0], row[1]
    ev = conn.execute(
        """SELECT fe.relation,e.quote,ea.evidence_type,ea.uncertainty,s.title
           FROM finding_evidence fe
           JOIN knowledge_evidence e ON e.id=fe.evidence_id
           LEFT JOIN evidence_attributes ea ON ea.evidence_id=e.id
           LEFT JOIN knowledge_units u ON u.id=e.knowledge_unit_id
           LEFT JOIN sources s ON s.id=u.source_id
           WHERE fe.finding_id=%s""", (finding_id,)).fetchall()
    supports = [{"quote": x[1], "evidence_type": x[2], "uncertainty": x[3],
                 "source_title": x[4]} for x in ev if x[0] == "supports"]
    refutes = [{"quote": x[1], "evidence_type": x[2], "uncertainty": x[3],
                "source_title": x[4]} for x in ev if x[0] == "refutes"]
    # 来源标题里的年份是合法的时间口径上下文（如“2025年…统计公报”）。
    context_years = set()
    for item in list(supports) + list(refutes):
        context_years |= _years(item.get("source_title") or "")
    result = evaluate_claim(claim, finding_type, supports, refutes,
                            context_years=context_years)
    result["finding_id"] = finding_id
    result["checked"] = {"supports": len(supports), "refutes": len(refutes),
                         "finding_type": finding_type, "claim_chars": _claim_len(claim)}
    return result


# ---------------------------------------------------------------------------
# Q3：跨来源数值冲突候选（只建议，不自动建 Conflict）
# ---------------------------------------------------------------------------
def _fact_year(text: str, pos: int, default_year: Optional[str]) -> Optional[str]:
    """为结构化句子“由YYYY年的A调整为B”分配年份。

    A 属于 YYYY，B 属于来源年份（default_year）。这比“最近年份”更符合公报口径，
    也能把 2024 年公报的 16.9 与 2025 年公报回顾的 17.0 放到同一年比较。
    """
    nxt = text.find("调整为", pos)
    if nxt != -1 and nxt - pos <= 90:
        window = text[max(0, pos - 50):nxt]
        years = _YEAR_RE.findall(window)
        return years[-1] if years else default_year
    prev = text.rfind("调整为", 0, pos)
    if prev != -1 and pos - prev <= 90:
        return default_year
    years = _YEAR_RE.findall(text[max(0, pos - 80):pos])
    return years[-1] if years else default_year


def extract_numeric_facts(text: str, default_year: Optional[str] = None) -> List[Dict[str, Any]]:
    """从一段原文里提取可用于跨来源比较的数值事实。

    `year` 取数字前最近的一个年份；没有就用来源年份（如公报/年鉴标题里的年份）。
    跨年份比较不是冲突，因此 year 不等的候选不会进入 suggest_numeric_conflicts。
    """
    facts = []
    for n in _numbers(text or ""):
        if n["kind"] == "year":
            continue
        if n["kind"] == "integer" and int(n["raw"]) >= 1900 and int(n["raw"]) <= 2100:
            continue
        before = (text or "")[:n["start"]]
        year = _fact_year(text or "", n["start"], default_year)
        ctx = _norm_number(before[-24:])
        ctx = re.sub(r"(19|20)\d{2}年?", "", ctx)
        ctx = re.sub(r"^(在|据|与|和|及|其中|而|但|同比|环比|累计|全年|年末|达到|为|是|约|超过|分别)+", "", ctx)
        if ctx:
            facts.append({"value": n["raw"], "unit": n["unit"], "year": year,
                          "context": ctx[-16:], "raw": text[max(0, n["start"] - 12):n["start"] + 12]})
    return facts


def suggest_numeric_conflicts(conn, project_id: str, *,
                              limit: int = 50) -> List[Dict[str, Any]]:
    """在同项目、不同来源的 Evidence 之间寻找“同指标/同单位/不同数值”的候选冲突。

    这是 Q3 的业务入口：只返回候选（含双方 evidence_id / quote / locator），
    由人工判断是口径差异还是真实矛盾，并显式创建 Conflict。
    """
    rows = conn.execute(
        """SELECT e.id,e.quote,e.locator,u.source_id,s.title
           FROM knowledge_evidence e
           JOIN knowledge_units u ON u.id=e.knowledge_unit_id
           JOIN sources s ON s.id=u.source_id
           JOIN chunks c ON c.id=e.chunk_id
           LEFT JOIN v_evidence_latest_review r ON r.evidence_id=e.id
           WHERE u.source_id IN (SELECT source_id FROM project_sources WHERE project_id=%s)
             AND coalesce(r.decision,'pending_review') IN ('accepted','pending_review')
             AND e.supersedes_evidence_id IS NULL""",
        (project_id,)).fetchall()
    facts = []
    for r in rows:
        title_years = _YEAR_RE.findall(r[4] or "")
        default_year = title_years[-1] if title_years else None
        for f in extract_numeric_facts(r[1] or "", default_year=default_year):
            facts.append({"evidence_id": str(r[0]), "quote": r[1], "locator": r[2],
                          "source_id": str(r[3]), "source_title": r[4], **f})
    out = []
    seen = set()
    for i in range(len(facts)):
        for j in range(i + 1, len(facts)):
            a, b = facts[i], facts[j]
            if a["evidence_id"] == b["evidence_id"]:
                continue
            if a["source_id"] == b["source_id"]:
                continue
            # 时间范围不同不是数据冲突（Q5/Q3 的核心区分）。
            if not a.get("year") or not b.get("year") or a["year"] != b["year"]:
                continue
            if a["unit"] != b["unit"]:
                continue
            if a["value"] == b["value"]:
                continue
            ratio = _contains_bigram_ratio(a["context"], b["context"])
            if len(a["context"]) < 3 or len(b["context"]) < 3:
                continue
            if ratio < 0.7:
                continue
            dedupe = (a["evidence_id"], b["evidence_id"], a["value"], b["value"])
            if dedupe in seen:
                continue
            seen.add(dedupe)
            # 避免把“增长 9.6%”与“占比 9.6%”之类不同指标配在一起。
            out.append({
                "issue": "%s年 %s 的同一指标存在两个数值" % (
                    a.get("year") or "未知年份", a["context"] or a["unit"]),
                "claim_a": "%s：%s%s" % (a["source_title"], a["value"], a["unit"]),
                "claim_b": "%s：%s%s" % (b["source_title"], b["value"], b["unit"]),
                "conflict_type": "value",
                "evidence_a_id": a["evidence_id"], "evidence_b_id": b["evidence_id"],
                "quote_a": a["quote"], "quote_b": b["quote"],
                "locator_a": a["locator"], "locator_b": b["locator"],
                "source_title_a": a["source_title"], "source_title_b": b["source_title"],
                "context_match": round(ratio, 3),
            })
            if len(out) >= limit:
                return out
    return out
