#!/usr/bin/env python3
"""C1-2A-B9A 分块 v3：真实版面上游结构判定加固。

相对 v2 的核心变化：
1. **栏判定三态**：single_column / multi_column / uncertain，附带可审计证据；
   证据不足时**不重排**（保留原始 y/x 顺序），而不是强行分栏；
2. **脚注联合判定**：标记 + 页底区带 + 行高（字号代理）+ 与正文的分离；
   禁止纯 `y > 0.65*page_height`；无法确认时记 unresolved；
3. **标题多特征**：中文编号（第N章/一、/（一）/1./（1））+ 行高显著高于正文
   + 短行 + 不以标点结尾；仅编号匹配记为 provisional；
4. **图像/链接元素**：从 raw/images.json 读入，输出 visual_only_elements，不混入文本；
5. **结构状态**：每个 chunk 带 structure_status ∈ confirmed/provisional/unresolved/review_required；
6. **偏移不变**：chunk.ranges 仍是不可变规范化文本的逐字切片。

用法：
    python env/control/chunking.py --rundir <run> [--reading-order column-major|row-major]
"""
from __future__ import annotations

import argparse
import hashlib
import json
import os
import re
import statistics
import sys
from typing import Any, Dict, List, Optional, Tuple

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import _common  # noqa: E402

CHUNKING_RULES_VERSION = "v3"
MAX_CHARS = 400
GUTTER_MIN_WIDTH = 40.0
GUTTER_EMPTY_RATIO = 0.6
HEADER_RATIO = 0.10
PAGE_NUMBER_RATIO = 0.94
FOOTNOTE_RATIO = 0.84
HEADING_HEIGHT_RATIO = 1.03
FOOTNOTE_HEIGHT_RATIO = 0.95

PAGE_NUMBER_RE = re.compile(r"^\d{1,3}$")
FOOTER_RE = re.compile(r"^(?:Page\s+\d+|第\s*\d+\s*页|\d{1,3})$")
FOOTNOTE_MARK_RE = re.compile(r"^(?:\d{1,2}[\s.、]|\[\d+\]|注\s*\d+|S1-NOTE)")
TERMINAL_RE = re.compile(r"[。！？!?…\.”」』：:；;、]$")

HEADING_PATTERNS: Tuple[Tuple[int, re.Pattern], ...] = (
    (1, re.compile(r"^第[一二三四五六七八九十百零〇\d]+章")),
    (1, re.compile(r"^Chapter\s+\d+\b")),
    (2, re.compile(r"^[一二三四五六七八九十]+、")),
    (2, re.compile(r"^第[一二三四五六七八九十百零〇\d]+节")),
    (2, re.compile(r"^Section\s+\d+(?:\.\d+)?\b")),
    (3, re.compile(r"^（[一二三四五六七八九十]+）")),
    (3, re.compile(r"^Subsection\s+\d+(?:\.\d+)+\b")),
    (3, re.compile(r"^\d+\.\s+\S")),
    (3, re.compile(r"^（\d+）")),
)


def _space_free(text: str) -> str:
    return re.sub(r"\s+", "", text)


def _union(boxes: List[Optional[List[float]]]) -> Optional[List[float]]:
    valid = [b for b in boxes if b and len(b) == 4]
    if not valid:
        return None
    return [min(b[0] for b in valid), min(b[1] for b in valid),
            max(b[2] for b in valid), max(b[3] for b in valid)]


# ------------------------------------------------------------ 视觉行（统一两种解析器）

def _visual_lines(page: Dict[str, Any]) -> List[Dict[str, Any]]:
    """把页面还原成视觉行：text/start/end/bbox/words（可带词 bbox）。"""
    text = page.get("text", "")
    blocks = page.get("blocks") or []
    lines_in_text = [line for line in text.split("\n") if line.strip()]
    word_level = len(blocks) >= max(1, len(lines_in_text)) + 2
    result: List[Dict[str, Any]] = []
    cursor = 0

    if word_level:
        bands: Dict[int, List[Dict[str, Any]]] = {}
        for block in blocks:
            bbox = block.get("bbox") or []
            if len(bbox) != 4:
                continue
            band = int(round(bbox[1] / 4.0))
            bands.setdefault(band, []).append(block)
        for band in sorted(bands):
            words = sorted(bands[band], key=lambda b: b["bbox"][0])
            located = []
            for word in words:
                needle = word["text"]
                idx = text.find(needle, cursor)
                if idx < 0:
                    idx = text.find(needle)
                if idx < 0:
                    continue
                located.append({"text": needle, "start": idx, "end": idx + len(needle),
                                "bbox": list(word["bbox"])})
                cursor = idx + len(needle)
            if not located:
                continue
            result.append({"text": text[located[0]["start"]:located[-1]["end"]],
                           "start": located[0]["start"], "end": located[-1]["end"],
                           "bbox": _union([w["bbox"] for w in located]), "words": located})
        return result

    by_norm: Dict[str, List[float]] = {}
    for block in blocks:
        key = _space_free(block.get("text", ""))
        if key and key not in by_norm and block.get("bbox"):
            by_norm[key] = list(block["bbox"])
    offset = 0
    for raw_line in text.split("\n"):
        start, end = offset, offset + len(raw_line)
        offset = end + 1
        if not raw_line.strip():
            continue
        result.append({"text": raw_line, "start": start, "end": end,
                       "bbox": by_norm.get(_space_free(raw_line)), "words": []})
    return result


def _height(line: Dict[str, Any]) -> float:
    bbox = line.get("bbox")
    return (bbox[3] - bbox[1]) if bbox and len(bbox) == 4 else 0.0


# ------------------------------------------------------------ 栏判定（三态 + 证据）

def decide_layout(lines: List[Dict[str, Any]], tables: List[Dict[str, Any]],
                  images: List[Dict[str, Any]], page_no: int) -> Dict[str, Any]:
    """栏判定。pdfplumber 的行 bbox 可能横跨两栏，因此栏证据优先用词 bbox。"""
    valid = [l for l in lines if l.get("bbox")]
    if not valid:
        return {"type": "uncertain", "evidence": {"reason": "no_positioned_lines"},
                "reason": "no_positioned_lines", "columns": [], "body_lines": 0}
    page_height = max(l["bbox"][3] for l in valid)
    body = [l for l in valid
            if l["bbox"][1] > page_height * HEADER_RATIO
            and l["bbox"][3] < page_height * PAGE_NUMBER_RATIO
            and not PAGE_NUMBER_RE.match(l["text"].strip())]
    if len(body) < 3:
        return {"type": "uncertain", "evidence": {"reason": "too_few_body_lines",
                                                  "body_lines": len(body)},
                "reason": "too_few_body_lines", "columns": [], "body_lines": len(body)}

    word_units = [w["bbox"] for l in body for w in l.get("words", []) if w.get("bbox")]
    units = word_units if word_units else [l["bbox"] for l in body]
    min_x = min(u[0] for u in units)
    max_x = max(u[2] for u in units)
    empty_ratio = []
    for x in range(int(min_x), int(max_x) + 1):
        covered = sum(1 for u in units if u[0] <= x <= u[2])
        empty_ratio.append(1.0 - covered / float(len(units)))
    runs: List[Tuple[int, int]] = []
    idx = 0
    while idx < len(empty_ratio):
        if empty_ratio[idx] >= GUTTER_EMPTY_RATIO:
            begin = idx
            while idx < len(empty_ratio) and empty_ratio[idx] >= GUTTER_EMPTY_RATIO:
                idx += 1
            runs.append((begin, idx - 1))
        else:
            idx += 1
    wide_runs = [(b, e) for b, e in runs if (e - b + 1) >= GUTTER_MIN_WIDTH]
    evidence: Dict[str, Any] = {
        "page_height": round(page_height, 1),
        "body_lines": len(body),
        "gutter_candidates": len(wide_runs),
        "gutter_width": (wide_runs[0][1] - wide_runs[0][0] + 1) if wide_runs else 0,
    }
    if not wide_runs:
        return {"type": "single_column", "evidence": evidence,
                "reason": "no_gutter_candidate", "columns": [], "body_lines": len(body)}

    if len(wide_runs) > 2:
        return {"type": "uncertain", "evidence": evidence,
                "reason": "multiple_gutters_unsupported", "columns": [], "body_lines": len(body)}

    gutter = (min_x + wide_runs[0][0] + min_x + wide_runs[0][1]) / 2.0
    left = [u for u in units if u[2] <= gutter]
    right = [u for u in units if u[0] >= gutter]
    spanning = [u for u in units if u[0] < gutter < u[2]]
    cross_tables = sum(1 for t in tables if t.get("page") == page_no and t.get("bbox")
                       and t["bbox"][0] < gutter < t["bbox"][2])
    cross_images = sum(1 for i in images if i.get("page") == page_no and i.get("bbox")
                       and i["bbox"][0] < gutter < i["bbox"][2])
    vertical_span = (max([l["bbox"][1] for l in body]) - min([l["bbox"][1] for l in body]))
    evidence.update({
        "gutter_x": round(gutter, 1),
        "left_lines": len(left),
        "right_lines": len(right),
        "spanning_lines": len(spanning),
        "cross_column_tables": cross_tables,
        "cross_column_images": cross_images,
        "vertical_span": round(vertical_span, 1),
        "body_vertical_span_ratio": round(vertical_span / max(1.0, page_height), 3),
    })
    if len(left) >= 3 and len(right) >= 3 and len(spanning) <= max(2, len(units) * 0.2):
        return {"type": "multi_column", "evidence": evidence,
                "reason": "gutter_with_both_sides", "columns": [[min_x, gutter], [gutter, max_x]],
                "body_lines": len(body)}
    return {"type": "uncertain", "evidence": evidence,
            "reason": "insufficient_column_evidence", "columns": [], "body_lines": len(body)}


# ------------------------------------------------------------ 分类

def _split_by_columns(line: Dict[str, Any], columns: List[List[float]], text: str,
                      role: str, level: Optional[int], status: str) -> List[Dict[str, Any]]:
    """把横跨多栏的视觉行按词 x0 拆成各栏的段（保持原文本逐字切片）。"""
    words = [w for w in line.get("words", []) if w.get("bbox")]
    if not words:
        return []
    boundary = columns[0][1] if len(columns) >= 2 else None
    if boundary is None:
        return []
    groups: Dict[int, List[Dict[str, Any]]] = {}
    for word in words:
        groups.setdefault(0 if word["bbox"][0] < boundary else 1, []).append(word)
    segments = []
    for col in sorted(groups):
        items = sorted(groups[col], key=lambda w: w["bbox"][0])
        start = min(w["start"] for w in items)
        end = max(w["end"] for w in items)
        segments.append({
            "text": text[start:end], "start": start, "end": end,
            "bbox": _union([w["bbox"] for w in items]),
            "words": items, "role": role, "level": level,
            "structure_status": status,
        })
    return segments


def _heading_level(text: str, height: float, median_height: float,
                   structure_status: str = "") -> Tuple[Optional[int], str]:
    stripped = text.strip()
    for level, pattern in HEADING_PATTERNS:
        if pattern.match(stripped):
            strong = height >= median_height * 1.02
            if len(stripped) > 60 or TERMINAL_RE.search(stripped):
                return None, ""
            return level, ("confirmed" if strong else "provisional")
    return None, ""


def chunk_document(normalized: Dict[str, Any], tables: List[Dict[str, Any]],
                   images: List[Dict[str, Any]], strategy: str = "column-major") -> Dict[str, Any]:
    pages = normalized.get("pages", [])
    page_lines: List[List[Dict[str, Any]]] = []
    layout_decisions: Dict[str, Any] = {}
    top_counts: Dict[str, int] = {}

    for page in pages:
        lines = _visual_lines(page)
        page_lines.append(lines)
        page_tables = [t for t in tables if t.get("page") == page["page"]]
        page_images = [i for i in images if i.get("page") == page["page"]]
        decision = decide_layout(lines, page_tables, page_images, page["page"])
        layout_decisions[str(page["page"])] = decision
        for line in lines:
            stripped = line["text"].strip()
            if line.get("bbox") and line["bbox"][1] < (decision["evidence"].get("page_height") or 842) * HEADER_RATIO:
                top_counts[stripped] = top_counts.get(stripped, 0) + 1
    headers = {text for text, count in top_counts.items() if count >= 2}

    chunks: List[Dict[str, Any]] = []
    page_artifacts: Dict[str, Any] = {}

    for page_index, page in enumerate(pages):
        page_no = page["page"]
        text = page.get("text", "")
        lines = page_lines[page_index]
        decision = layout_decisions[str(page_no)]
        page_height = decision["evidence"].get("page_height") or 842.0
        body_heights = [_height(l) for l in lines
                        if l.get("bbox") and _height(l) > 0
                        and page_height * HEADER_RATIO < l["bbox"][1] < page_height * FOOTNOTE_RATIO]
        median_height = statistics.median(body_heights) if body_heights else 0.0
        page_tables = [t for t in tables if t.get("page") == page_no and t.get("api") == "find_tables"]
        cell_texts = set()
        for t in page_tables:
            for row in t.get("cells") or []:
                for cell in row:
                    if isinstance(cell, str) and cell.strip():
                        cell_texts.add(cell.strip())
        table_boxes = [[float(x) for x in t["bbox"]] for t in page_tables if t.get("bbox")]

        bottom_zone = [l for l in lines
                       if l.get("bbox") and l["bbox"][1] > page_height * FOOTNOTE_RATIO]
        small_bottom = [l for l in bottom_zone
                        if _height(l) > 0 and _height(l) <= median_height * FOOTNOTE_HEIGHT_RATIO]
        page_has_references = any(l["text"].strip() == "参考文献" for l in lines)
        marker_bottom = []
        for l in bottom_zone:
            text_stripped = l["text"].strip()
            if not FOOTNOTE_MARK_RE.match(text_stripped):
                continue
            if page_has_references and text_stripped.startswith("["):
                continue
            marker_bottom.append(l)
        # 脚注起点优先取"标记行"的 y；没有标记才退回小字号行
        if marker_bottom:
            # 容差 2pt：脚注正文行与标记行常在同一基线上，浮点误差会导致漏判
            footnote_from = min(l["bbox"][1] for l in marker_bottom) - 2.0
        elif small_bottom:
            footnote_from = min(l["bbox"][1] for l in small_bottom)
        else:
            footnote_from = None
        classified = []
        for line in lines:
            stripped = line["text"].strip()
            bbox = line.get("bbox")
            role, level, status = "body", None, "confirmed"
            if stripped in headers and bbox and bbox[1] < page_height * HEADER_RATIO:
                role, status = "header", "confirmed"
            elif FOOTER_RE.match(stripped) and (
                    not PAGE_NUMBER_RE.match(stripped)
                    or (bbox and bbox[1] > page_height * 0.88)):
                # "Page N / 第N页" 明确是页码标签，位置不限；纯数字只在页底算页脚
                role, status = "footer", "confirmed"
            elif (footnote_from is not None and bbox and bbox[1] >= footnote_from):
                small = _height(line) <= median_height * FOOTNOTE_HEIGHT_RATIO
                marker = bool(FOOTNOTE_MARK_RE.match(stripped))
                if small:
                    role, status = "footnote", "confirmed"
                elif marker:
                    role, status = "footnote", "provisional"
                else:
                    role, status = "unresolved", "review_required"
            elif stripped in cell_texts or (bbox and any(
                    b["bbox"] and b["bbox"][0] <= (bbox[0] + bbox[2]) / 2 <= b["bbox"][2]
                    and b["bbox"][1] <= (bbox[1] + bbox[3]) / 2 <= b["bbox"][3] for b in [])):
                role, status = "table", "confirmed"
            elif any(bbox and box[0] <= (bbox[0] + bbox[2]) / 2 <= box[2]
                     and box[1] <= (bbox[1] + bbox[3]) / 2 <= box[3] for box in table_boxes) or stripped in cell_texts:
                role, status = "table", "confirmed"
            else:
                level, hstatus = _heading_level(stripped, _height(line), median_height)
                if level:
                    role, status = "heading", hstatus
            # 安全网：页底 90% 以下若仍被当成正文，说明脚注/页脚证据不足 →
            # 标为 unresolved（review_required），不强行归入正文
            if role == "body" and bbox and bbox[1] > page_height * 0.90:
                role, status = "unresolved", "review_required"
            if decision["type"] == "multi_column" and decision.get("columns") and line.get("words"):
                classified.extend(_split_by_columns(line, decision["columns"], text,
                                                    role, level, status))
            else:
                classified.append({**line, "role": role, "level": level,
                                   "structure_status": status})

        fn_lines = [c for c in classified if c["role"] == "footnote"]
        if fn_lines and footnote_from is not None:
            ys = sorted(c["bbox"][1] for c in classified if c.get("bbox"))
            gaps = [b - a for a, b in zip(ys, ys[1:]) if b > a]
            median_gap = statistics.median(gaps) if gaps else 20.0
            for c in classified:
                if c["role"] in ("body", "unresolved") and c.get("bbox") \
                        and c["bbox"][1] >= footnote_from:
                    near = any(abs(c["bbox"][1] - f["bbox"][1]) <= median_gap * 1.6
                               for f in fn_lines if f.get("bbox"))
                    if near:
                        c["role"] = "footnote"
                        c["structure_status"] = "confirmed"

        footer_lines = [c for c in classified if c["role"] == "footer"]
        if footer_lines:
            page_artifacts.setdefault(str(page_no), {})["footer"] = [
                {"text": c["text"].strip(), "char_start": c["start"], "char_end": c["end"],
                 "structure_status": "confirmed"} for c in footer_lines]

        body_sides = [c for c in classified if c["role"] in ("body", "heading") and c.get("bbox")]
        columns = (decision["columns"]
                   if decision["type"] == "multi_column" and strategy == "column-major"
                   else [])

        def column_of(bbox: Optional[List[float]]) -> int:
            if not bbox or not columns:
                return 0
            x = bbox[0]
            for idx, (lo, hi) in enumerate(columns):
                if lo <= x <= hi:
                    return idx
            return len(columns) - 1

        page_chunks: List[Dict[str, Any]] = []

        def make(segments: List[Dict[str, Any]], role: str, status: str,
                 kind: str = "paragraph", level: Optional[int] = None,
                 heading: Optional[str] = None,
                 extra: Optional[Dict[str, Any]] = None) -> None:
            if not segments:
                return
            ranges: List[List[int]] = []
            for seg in segments:
                if ranges and seg["start"] == ranges[-1][1] + 1:
                    ranges[-1][1] = seg["end"]
                else:
                    ranges.append([seg["start"], seg["end"]])
            pieces = [text[r[0]:r[1]] for r in ranges]
            body_text = "\n".join(pieces)
            if not body_text.strip():
                return
            chunk = {
                "role": role, "kind": kind, "level": level, "heading": heading,
                "text": body_text, "ranges": ranges,
                "char_start": ranges[0][0], "char_end": ranges[-1][1],
                "page": page_no, "bbox": _union([s.get("bbox") for s in segments]),
                "column": column_of(segments[0].get("bbox")),
                "structure_status": status,
            }
            if extra:
                chunk.update(extra)
            page_chunks.append(chunk)

        def emit(segments: List[Dict[str, Any]], role: str, status: str,
                 kind: str = "paragraph", level: Optional[int] = None,
                 heading: Optional[str] = None) -> None:
            make(segments, role, status, kind=kind, level=level, heading=heading)

        buffer: List[Dict[str, Any]] = []
        buffer_status = "confirmed"

        def flush_body() -> List[Dict[str, Any]]:
            if not buffer:
                return buffer
            group = list(buffer)
            while group:
                slice_group: List[Dict[str, Any]] = []
                length = 0
                while group and (not slice_group or length < MAX_CHARS):
                    seg = group.pop(0)
                    slice_group.append(seg)
                    length += len(seg["text"]) + 1
                emit(slice_group, "body", buffer_status)
            return []

        def process(segments: List[Dict[str, Any]], col: int) -> None:
            nonlocal buffer, buffer_status
            for seg in sorted(segments, key=lambda s: (s["bbox"][1] if s.get("bbox") else 1e9,
                                                       s["bbox"][0] if s.get("bbox") else 1e9)):
                role, status = seg["role"], seg["structure_status"]
                if role == "heading":
                    buffer = flush_body()
                    emit([seg], "heading", status, kind="chapter" if seg["level"] == 1 else "section",
                         level=seg["level"], heading=seg["text"].strip())
                elif role == "body":
                    if buffer and buffer_status != status:
                        buffer = flush_body()
                    buffer_status = status
                    buffer.append(seg)
                else:
                    buffer = flush_body()
                    emit([seg], role, status)
            buffer = flush_body()

        if columns:
            for col_idx in range(len(columns)):
                col_segments = [c for c in classified
                                if c["role"] in ("body", "heading") and column_of(c.get("bbox")) == col_idx]
                process(col_segments, col_idx)
        else:
            process([c for c in classified if c["role"] in ("body", "heading")], 0)

        header_lines = sorted([c for c in classified if c["role"] == "header"],
                              key=lambda s: s["start"])
        for seg in header_lines:
            emit([seg], "header", seg["structure_status"])

        footnote_lines = sorted([c for c in classified if c["role"] == "footnote"],
                                key=lambda s: s["start"])
        if footnote_lines:
            markers = [c["text"].strip()[:24] for c in footnote_lines
                       if FOOTNOTE_MARK_RE.match(c["text"].strip())]
            foot_status = "confirmed" if all(c["structure_status"] == "confirmed"
                                             for c in footnote_lines) else "provisional"
            make(footnote_lines, "footnote", foot_status,
                 extra={"footnote_markers": markers,
                        "footnote_line_count": len(footnote_lines)})

        for seg in sorted([c for c in classified if c["role"] == "unresolved"],
                          key=lambda s: s["start"]):
            emit([seg], "unresolved", seg["structure_status"])

        table_lines = sorted([c for c in classified if c["role"] == "table"],
                             key=lambda s: s["start"])
        if table_lines:
            groups: Dict[int, List[Dict[str, Any]]] = {}
            for seg in table_lines:
                box_index = -1
                bbox = seg.get("bbox")
                if bbox:
                    cx = (bbox[0] + bbox[2]) / 2.0
                    cy = (bbox[1] + bbox[3]) / 2.0
                    for idx, box in enumerate(table_boxes):
                        if box[0] <= cx <= box[2] and box[1] <= cy <= box[3]:
                            box_index = idx
                            break
                groups.setdefault(box_index, []).append(seg)
            for idx, segs in groups.items():
                make(segs, "table", "confirmed", extra={"table_index": idx})

        # 兜底：页面文本行若未被任何 chunk 覆盖，生成 unresolved（原文绝不丢失）
        covered = []
        for chunk in page_chunks:
            covered.extend(chunk.get("ranges", []))
        def _overlaps(start: int, end: int) -> bool:
            return any(start < r[1] and end > r[0] for r in covered)
        raw_offset = 0
        for raw_line in text.split("\n"):
            start, end = raw_offset, raw_offset + len(raw_line)
            raw_offset = end + 1
            stripped_raw = raw_line.strip()
            if not stripped_raw:
                continue
            if _overlaps(start, end):
                continue
            if FOOTER_RE.match(stripped_raw):
                # 页码标签：归入 page_artifacts，不当作未解析内容
                page_artifacts.setdefault(str(page_no), {}).setdefault("footer", []).append(
                    {"text": stripped_raw, "char_start": start, "char_end": end,
                     "structure_status": "confirmed"})
                continue
            page_chunks.append({
                "role": "unresolved", "kind": "paragraph", "level": None, "heading": None,
                "text": text[start:end],
                "ranges": [[start, end]],
                "char_start": start, "char_end": end,
                "page": page_no, "bbox": None, "column": 0,
                "structure_status": "review_required",
                "unresolved_reason": "line_not_covered_by_chunks",
            })

        header_chunks = [c for c in page_chunks if c["role"] == "header"]
        others = [c for c in page_chunks if c["role"] != "header"]
        if decision["type"] == "multi_column" and strategy == "column-major":
            others.sort(key=lambda c: (c["column"],
                                       c["bbox"][1] if c["bbox"] else 1e9,
                                       c["bbox"][0] if c["bbox"] else 1e9))
        else:
            others.sort(key=lambda c: (c["bbox"][1] if c["bbox"] else 1e9,
                                       c["bbox"][0] if c["bbox"] else 1e9))
        chunks.extend(header_chunks + others)

    for ordinal, chunk in enumerate(chunks):
        chunk["ordinal"] = ordinal
        chunk["page_start"] = chunk.pop("page")
        chunk["page_end"] = chunk["page_start"]
        chunk["text_sha256"] = hashlib.sha256(chunk["text"].encode("utf-8")).hexdigest()

    _link_continuations(chunks, layout_decisions)

    status_counts: Dict[str, int] = {}
    for chunk in chunks:
        status = chunk.get("structure_status", "confirmed")
        status_counts[status] = status_counts.get(status, 0) + 1

    visual_only = [{"page": img.get("page"), "bbox": img.get("bbox"), "kind": img.get("kind", "image"),
                    "structure_status": "confirmed", "text": None} for img in images]

    return {
        "chunking_rules_version": CHUNKING_RULES_VERSION,
        "reading_order_strategy": strategy,
        "parser": normalized.get("parser"),
        "layout_decisions": layout_decisions,
        "page_artifacts": page_artifacts,
        "visual_only_elements": visual_only,
        "structure_summary": status_counts,
        "chunk_count": len(chunks),
        "chunks": chunks,
    }


def _link_continuations(chunks: List[Dict[str, Any]], layout_decisions: Dict[str, Any]) -> None:
    """仅在两侧都是 confirmed 正文、且页面栏判定不是 uncertain 时建立跨页链接。"""
    by_page: Dict[int, List[Dict[str, Any]]] = {}
    for chunk in chunks:
        by_page.setdefault(chunk["page_start"], []).append(chunk)
    for page_no in sorted(by_page):
        current = [c for c in by_page[page_no] if c["role"] == "body"
                   and c.get("structure_status") == "confirmed"]
        nxt = [c for c in by_page.get(page_no + 1, []) if c["role"] == "body"
               and c.get("structure_status") == "confirmed"]
        if not current or not nxt:
            continue
        last, first = current[-1], nxt[0]
        stripped = last["text"].rstrip()
        if stripped and not TERMINAL_RE.search(stripped):
            last["continued_by"] = first["ordinal"]
            first["continuation_of"] = last["ordinal"]


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(description="C1-2A-B9A 分块 v3")
    parser.add_argument("--rundir", required=True)
    parser.add_argument("--reading-order", default="column-major",
                        choices=["column-major", "row-major"])
    args = parser.parse_args(argv)

    norm_path = os.path.join(args.rundir, "normalized", "normalized.json")
    before = _common.sha256_file(norm_path)
    with open(norm_path, encoding="utf-8") as fh:
        normalized = json.load(fh)
    tables_path = os.path.join(args.rundir, "raw", "tables.json")
    tables = []
    if os.path.exists(tables_path):
        with open(tables_path, encoding="utf-8") as fh:
            tables = json.load(fh).get("tables", [])
    images_path = os.path.join(args.rundir, "raw", "images.json")
    images = []
    if os.path.exists(images_path):
        with open(images_path, encoding="utf-8") as fh:
            images = json.load(fh).get("images", [])

    result = chunk_document(normalized, tables, images, args.reading_order)

    out_dir = os.path.join(args.rundir, "chunks")
    os.makedirs(out_dir, exist_ok=True)
    data = _common.canonical_bytes(result) + b"\n"
    with open(os.path.join(out_dir, "chunks.json"), "wb") as fh:
        fh.write(data)
    digest = _common.sha256_bytes(data)
    with open(os.path.join(out_dir, "sha256.txt"), "w", encoding="utf-8") as fh:
        fh.write(digest + "\n")

    if before != _common.sha256_file(norm_path):
        raise SystemExit("normalized.json 在分块过程中被改动，拒绝继续")

    layout_types = {p: d["type"] for p, d in result["layout_decisions"].items()}
    print("chunk_count=%d chunk_sha256=%s layout=%s structure=%s" % (
        result["chunk_count"], digest, layout_types, result["structure_summary"]))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
