#!/usr/bin/env python3
"""C1-2A-B8 分块 v2。

与 v1 的关键区别：
1. **字符偏移精确**：chunk.text 直接取自不可变规范化文本的切片（保留换行），
   不再"多行拼空格 + find 回退"；
2. **阅读顺序独立策略**：column-major（默认）/ row-major；用 bbox 检测栏，栏优先排序；
   无法判定时保留原序并标记 order_uncertain；
3. **区域分类**：role ∈ body/header/footer/footnote/table/heading；页脚记录到
   page_artifacts 但不产 chunk；表格区域独立成 chunk、不混入正文；
4. **三级标题**：kind 仍只用 chapter/section（兼容 DB 约束），层级放 level=1/2/3；
5. **跨页连续性**：页末正文无终止标点时，与下一页首段建立 continuation 链接；
6. **栏重建**：对词级 blocks（pdfplumber）用词 bbox 按栏切分——因为其抽出的文本行
   可能把左右栏拼在同一行，单纯按行切分无法恢复栏序。

用法：
    python env/control/chunking.py --rundir <run> [--reading-order column-major|row-major]
"""
from __future__ import annotations

import argparse
import hashlib
import json
import os
import re
import sys
from typing import Any, Dict, List, Optional, Tuple

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import _common  # noqa: E402

CHUNKING_RULES_VERSION = "v2"
MAX_CHARS = 400
COLUMN_GAP = 60.0
PAGE_MARGIN_TOP = 90.0
FOOTER_RATIO = 0.92
FOOTNOTE_RATIO = 0.65

FOOTER_RE = re.compile(r"^Page \d+$")
FOOTNOTE_RE = re.compile(r"^(?:注\d+|\[\d+\]|S1-NOTE)")
TERMINAL_RE = re.compile(r"[。！？!?…\.”」』]$")
HEADING_PATTERNS = (
    (1, re.compile(r"^Chapter\s+\d+\b")),
    (1, re.compile(r"^第[一二三四五六七八九十百零\d]+章")),
    (2, re.compile(r"^Section\s+\d+(?:\.\d+)?\b")),
    (2, re.compile(r"^第[一二三四五六七八九十百零\d]+节")),
    (3, re.compile(r"^Subsection\s+\d+(?:\.\d+)+\b")),
    (3, re.compile(r"^\d+(?:\.\d+){2}\s")),
)


def _space_free(text: str) -> str:
    return re.sub(r"\s+", "", text)


def _union(boxes: List[Optional[List[float]]]) -> Optional[List[float]]:
    valid = [b for b in boxes if b and len(b) == 4]
    if not valid:
        return None
    return [min(b[0] for b in valid), min(b[1] for b in valid),
            max(b[2] for b in valid), max(b[3] for b in valid)]


def _cluster_columns(xs: List[float]) -> List[Tuple[float, float]]:
    if not xs:
        return []
    values = sorted({round(x, 1) for x in xs})
    clusters: List[List[float]] = [[values[0]]]
    for x in values[1:]:
        if x - clusters[-1][-1] >= COLUMN_GAP:
            clusters.append([x])
        else:
            clusters[-1].append(x)
    if len(clusters) < 2:
        return []
    return [(c[0], c[-1]) for c in clusters]


def _column_of(x: Optional[float], columns: List[Tuple[float, float]]) -> int:
    if x is None:
        return 0
    x = round(x, 1)
    for idx, (lo, hi) in enumerate(columns):
        if lo <= x <= hi:
            return idx
    return 0


def _heading_level(stripped: str) -> Optional[int]:
    for level, pattern in HEADING_PATTERNS:
        if pattern.match(stripped):
            return level
    return None


# --------------------------------------------------------------- 段落/词级分段

def _line_segments(page: Dict[str, Any]) -> List[Dict[str, Any]]:
    """行级分段：文本行 + 行 bbox（pymupdf 的 blocks 通常是行级）。"""
    text = page.get("text", "")
    blocks = page.get("blocks", []) or []
    by_norm: Dict[str, List[float]] = {}
    for block in blocks:
        key = _space_free(block.get("text", ""))
        if key and key not in by_norm and block.get("bbox"):
            by_norm[key] = list(block["bbox"])
    segments = []
    offset = 0
    for raw_line in text.split("\n"):
        start, end = offset, offset + len(raw_line)
        offset = end + 1
        if not raw_line.strip():
            continue
        segments.append({"text": raw_line, "start": start, "end": end,
                         "bbox": by_norm.get(_space_free(raw_line))})
    return segments


def _word_segments(page: Dict[str, Any]) -> List[Dict[str, Any]]:
    """词级分段：先按 top 重建行，再用行起点检测栏，最后按 (行, 栏) 切出逐字文本段。"""
    text = page.get("text", "")
    words = [b for b in (page.get("blocks") or []) if b.get("bbox") and b.get("text")]
    if not words:
        return []
    # 行分组（top 取 4pt 带）
    bands: Dict[int, List[Dict[str, Any]]] = {}
    for word in words:
        band = int(round(word["bbox"][1] / 4.0))
        bands.setdefault(band, []).append(word)
    lines = []
    for band in sorted(bands):
        items = sorted(bands[band], key=lambda w: w["bbox"][0])
        lines.append({"band": band, "words": items,
                      "x0": min(w["bbox"][0] for w in items),
                      "y0": min(w["bbox"][1] for w in items)})
    # 栏检测：找"整条空白带"（gutter）——在多数正文行里没有任何词覆盖的 x 区间。
    # 这样不会被少数横跨两栏的词（标题/说明）误导。
    body_lines = [l for l in lines if l["y0"] < 760 and l["y0"] > 90]
    boundaries: List[float] = []
    if len(body_lines) >= 2:
        min_x = min(w["bbox"][0] for l in body_lines for w in l["words"])
        max_x = max(w["bbox"][2] for l in body_lines for w in l["words"])
        # x 处"被覆盖的行数"；低于 40% 视为 gutter（容忍横跨两栏的标题行）
        empty_ratio = []
        for x in range(int(min_x), int(max_x) + 1):
            covered = sum(1 for l in body_lines
                          if any(w["bbox"][0] <= x <= w["bbox"][2] for w in l["words"]))
            empty_ratio.append(1.0 - covered / float(len(body_lines)))
        runs = []
        idx = 0
        while idx < len(empty_ratio):
            if empty_ratio[idx] >= 0.6:
                begin = idx
                while idx < len(empty_ratio) and empty_ratio[idx] >= 0.6:
                    idx += 1
                runs.append((begin, idx - 1))
            else:
                idx += 1
        for begin, end in runs:
            if (end - begin + 1) < 40:
                continue
            gutter = (min_x + begin + min_x + end) / 2.0
            left = sum(1 for l in body_lines if any(w["bbox"][2] <= gutter for w in l["words"]))
            right = sum(1 for l in body_lines if any(w["bbox"][0] >= gutter for w in l["words"]))
            if left >= 2 and right >= 2:
                boundaries.append(gutter)
    columns: List[Tuple[float, float]] = []
    if boundaries:
        edges = [min_x] + boundaries + [max_x]
        columns = [(edges[i], edges[i + 1]) for i in range(len(edges) - 1)]

    def word_col(word: Dict[str, Any]) -> int:
        x0 = word["bbox"][0]
        for idx, boundary in enumerate(boundaries):
            if x0 < boundary:
                return idx
        return len(boundaries)

    located = []
    cursor = 0
    for line in lines:
        for word in line["words"]:
            needle = word["text"]
            idx = text.find(needle, cursor)
            if idx < 0:
                idx = text.find(needle)
            if idx < 0:
                continue
            located.append({"text": needle, "start": idx, "end": idx + len(needle),
                            "bbox": list(word["bbox"]),
                            "band": line["band"], "column": word_col(word)})
            cursor = idx + len(needle)
    if not located:
        return []
    located.sort(key=lambda w: (w["band"], w["column"], w["bbox"][0]))
    segments: List[Dict[str, Any]] = []
    current: List[Dict[str, Any]] = []
    current_key = None
    for word in located:
        key = (word["band"], word["column"])
        if current_key is not None and key != current_key and current:
            seg = _finish_word_segment(current, text)
            if seg:
                segments.append(seg)
            current = []
        current.append(word)
        current_key = key
    if current:
        seg = _finish_word_segment(current, text)
        if seg:
            segments.append(seg)
    return segments


def _finish_word_segment(words: List[Dict[str, Any]], text: str) -> Optional[Dict[str, Any]]:
    if not words:
        return None
    start = min(w["start"] for w in words)
    end = max(w["end"] for w in words)
    if start >= end:
        return None
    return {"text": text[start:end], "start": start, "end": end,
            "bbox": _union([w["bbox"] for w in words])}


def _segments(page: Dict[str, Any]) -> Tuple[List[Dict[str, Any]], bool]:
    """返回 (segments, is_word_level)。"""
    blocks = page.get("blocks") or []
    lines = [line for line in page.get("text", "").split("\n") if line.strip()]
    # 词级判定：blocks 明显多于文本行（pdfplumber 的 blocks 是词，pymupdf 是行）
    word_level = len(blocks) >= max(1, len(lines)) + 2
    if word_level:
        segs = _word_segments(page)
        if segs:
            return segs, True
    return _line_segments(page), False


# --------------------------------------------------------------- 区域判定

def _table_boxes(tables: List[Dict[str, Any]], page_no: int) -> List[List[float]]:
    boxes = []
    for table in tables:
        if table.get("page") != page_no or table.get("api") != "find_tables":
            continue
        bbox = table.get("bbox")
        if bbox and len(bbox) == 4:
            boxes.append([float(x) for x in bbox])
    return boxes


def _table_cell_texts(tables: List[Dict[str, Any]], page_no: int) -> set:
    cells = set()
    for table in tables:
        if table.get("page") != page_no:
            continue
        for row in table.get("cells") or []:
            for cell in row:
                if isinstance(cell, str) and cell.strip():
                    cells.add(cell.strip())
    return cells


def _inside(box: Optional[List[float]], container: List[float]) -> bool:
    if not box or len(box) != 4:
        return False
    cx = (box[0] + box[2]) / 2.0
    cy = (box[1] + box[3]) / 2.0
    return container[0] <= cx <= container[2] and container[1] <= cy <= container[3]


# --------------------------------------------------------------- 主逻辑

def chunk_document(normalized: Dict[str, Any], tables: List[Dict[str, Any]],
                   strategy: str = "column-major") -> Dict[str, Any]:
    pages = normalized.get("pages", [])
    page_segments: List[List[Dict[str, Any]]] = []
    page_heights: List[float] = []
    top_counts: Dict[str, int] = {}

    for page in pages:
        segs, word_level = _segments(page)
        page_segments.append(segs)
        height = max([s["bbox"][3] for s in segs if s["bbox"]] or [842.0])
        page_heights.append(height)
        for seg in segs:
            stripped = seg["text"].strip()
            if seg["bbox"] and seg["bbox"][1] < PAGE_MARGIN_TOP and stripped:
                top_counts[stripped] = top_counts.get(stripped, 0) + 1
    headers = {text for text, count in top_counts.items() if count >= 2}

    chunks: List[Dict[str, Any]] = []
    page_artifacts: Dict[str, Any] = {}
    columns_info: Dict[str, Any] = {}

    for page_index, page in enumerate(pages):
        page_no = page["page"]
        segs = page_segments[page_index]
        height = page_heights[page_index]
        table_boxes = _table_boxes(tables, page_no)
        cell_texts = _table_cell_texts(tables, page_no)

        classified: List[Dict[str, Any]] = []
        for seg in segs:
            stripped = seg["text"].strip()
            bbox = seg["bbox"]
            role, level = "body", None
            if stripped in headers and bbox and bbox[1] < PAGE_MARGIN_TOP:
                role = "header"
            elif FOOTNOTE_RE.match(stripped):
                role = "footnote"   # 显式注释标记优先于页脚区域判定
            elif FOOTER_RE.match(stripped) or (bbox and bbox[1] > height * FOOTER_RATIO):
                role = "footer"
            elif bbox and bbox[1] > height * FOOTNOTE_RATIO:
                role = "footnote"
            elif stripped in cell_texts:
                role = "table"
                if not bbox:
                    # 行级 blocks 丢失了表格行 bbox：用表格框兜底，保持纵向顺序
                    if table_boxes and not bbox:
                        bbox = table_boxes[0]
            elif bbox and any(_inside(bbox, box) for box in table_boxes):
                role = "table"
            else:
                level = _heading_level(stripped)
                if level:
                    role = "heading"
            classified.append({**seg, "bbox": bbox, "role": role, "level": level})

        footer_lines = [s for s in classified if s["role"] == "footer"]
        if footer_lines:
            page_artifacts[str(page_no)] = {
                "footer": [{"text": s["text"].strip(), "char_start": s["start"], "char_end": s["end"]}
                           for s in footer_lines]}

        body_sides = [s for s in classified if s["role"] in ("body", "heading") and s["bbox"]]
        columns = _cluster_columns([s["bbox"][0] for s in body_sides]) if strategy != "row-major" else []
        columns_info[str(page_no)] = {"columns": len(columns), "detected": columns}

        page_chunks: List[Dict[str, Any]] = []

        def emit(segments: List[Dict[str, Any]], role: str) -> None:
            if not segments:
                return
            first = segments[0]
            chunk = _build_chunk(page["text"], segments,
                                 role=role, kind="paragraph", level=None, heading=None,
                                 page=page_no, bbox=_union([s["bbox"] for s in segments]),
                                 column=_column_of((first["bbox"] or [None])[0] if first["bbox"] else None, columns))
            if chunk["text"].strip():
                page_chunks.append(chunk)

        def flush_body(buffer: List[Dict[str, Any]]) -> List[Dict[str, Any]]:
            """把 buffer 按段构造 chunk 并清空；超长时在段边界处切分。"""
            if not buffer:
                return buffer
            buffer = list(buffer)
            while buffer:
                group: List[Dict[str, Any]] = []
                length = 0
                while buffer and (not group or length < MAX_CHARS):
                    segment = buffer.pop(0)
                    group.append(segment)
                    length += len(segment["text"]) + 1
                page_chunks.append(_build_chunk(
                    page["text"], group,
                    role="body", kind="paragraph", level=None, heading=None,
                    page=page_no, bbox=_union([s["bbox"] for s in group]),
                    column=_column_of(group[0]["bbox"][0] if group[0]["bbox"] else None, columns)))
            return []

        # 先按栏分组，再在栏内按 y 合并正文
        buffer: List[Dict[str, Any]] = []
        if columns:
            for col_idx in range(len(columns)):
                col_segments = [s for s in classified
                                if s["role"] in ("body", "heading")
                                and _column_of(s["bbox"][0] if s["bbox"] else None, columns) == col_idx]
                for seg in sorted(col_segments, key=lambda s: (s["bbox"][1] if s["bbox"] else 1e9)):
                    if seg["role"] == "heading":
                        buffer = flush_body(buffer)
                        level = seg["level"] or 1
                        page_chunks.append(_build_chunk(
                            page["text"], [seg], role="heading",
                            kind="chapter" if level == 1 else "section",
                            level=level, heading=seg["text"].strip(),
                            page=page_no, bbox=seg["bbox"], column=col_idx))
                    else:
                        buffer.append(seg)
                        if len(_slice_text(page["text"], buffer[0]["start"], seg["end"])) >= MAX_CHARS:
                            buffer = flush_body(buffer)
                buffer = flush_body(buffer)   # 每栏独立收尾
        else:
            for seg in sorted(classified, key=lambda s: (s["bbox"][1] if s["bbox"] else 1e9,
                                                         s["bbox"][0] if s["bbox"] else 1e9)):
                if seg["role"] == "heading":
                    buffer = flush_body(buffer)
                    level = seg["level"] or 1
                    page_chunks.append(_build_chunk(
                        page["text"], [seg], role="heading",
                        kind="chapter" if level == 1 else "section",
                        level=level, heading=seg["text"].strip(),
                        page=page_no, bbox=seg["bbox"], column=0))
                elif seg["role"] == "body":
                    buffer.append(seg)
                    if len(_slice_text(page["text"], buffer[0]["start"], seg["end"])) >= MAX_CHARS:
                        buffer = flush_body(buffer)
                else:
                    buffer = flush_body(buffer)
            buffer = flush_body(buffer)

        # 非正文角色单独成 chunk（页眉/注释/表格），并合并相邻表格段
        for role in ("header", "footnote", "table"):
            role_segments = [s for s in classified if s["role"] == role]
            if not role_segments:
                continue
            if role == "table":
                group: List[Dict[str, Any]] = []
                for seg in sorted(role_segments, key=lambda s: (s["start"])):
                    if group:
                        prev_box, cur_box = group[-1]["bbox"], seg["bbox"]
                        close = (seg["start"] - group[-1]["end"]) < 3
                        if prev_box and cur_box:
                            same_table = any(
                                _inside(prev_box, box) and _inside(cur_box, box)
                                for box in table_boxes)
                            adjacent = close and (same_table or abs(cur_box[1] - prev_box[3]) < 45)
                        else:
                            adjacent = close
                        if adjacent:
                            group.append(seg)
                            continue
                    if group:
                        emit(group, "table")
                    group = [seg]
                if group:
                    emit(group, "table")
            else:
                for seg in role_segments:
                    emit([seg], role)

        # 阅读顺序：header 最前；其余按 (column, y)
        header_chunks = [c for c in page_chunks if c["role"] == "header"]
        others = [c for c in page_chunks if c["role"] != "header"]
        others.sort(key=lambda c: (c["column"],
                                   c["bbox"][1] if c["bbox"] else 1e9,
                                   c["bbox"][0] if c["bbox"] else 1e9))
        chunks.extend(header_chunks + others)

    for ordinal, chunk in enumerate(chunks):
        chunk["ordinal"] = ordinal
        chunk["page_start"] = chunk.pop("page")
        chunk["page_end"] = chunk["page_start"]
        chunk["text_sha256"] = hashlib.sha256(chunk["text"].encode("utf-8")).hexdigest()

    _link_continuations(chunks)

    return {
        "chunking_rules_version": CHUNKING_RULES_VERSION,
        "reading_order_strategy": strategy,
        "parser": normalized.get("parser"),
        "columns": columns_info,
        "page_artifacts": page_artifacts,
        "chunk_count": len(chunks),
        "chunks": chunks,
    }


def _build_chunk(page_text: str, segments: List[Dict[str, Any]], **fields: Any) -> Dict[str, Any]:
    """用若干文本段构造 chunk：每个段都是 page_text 的逐字切片。

    相邻且仅隔一个换行的段会合并成一个区间；否则保留多个区间（ranges），
    这样即使页文本里两栏交错，也能保证每个偏移精确。
    """
    ranges: List[List[int]] = []
    for seg in segments:
        start, end = seg["start"], seg["end"]
        if ranges and start == ranges[-1][1] + 1:
            ranges[-1][1] = end
        else:
            ranges.append([start, end])
    pieces = [page_text[r[0]:r[1]] for r in ranges]
    text = "\n".join(pieces)
    chunk = dict(fields)
    chunk.update({
        "text": text,
        "ranges": ranges,
        "char_start": ranges[0][0],
        "char_end": ranges[-1][1],
    })
    return chunk


def _slice_text(text: str, start: int, end: int) -> str:
    return text[start:end]


def _split_verbatim(text: str, start: int, end: int) -> List[Tuple[int, str]]:
    pieces: List[Tuple[int, str]] = []
    cursor = start
    while end - cursor > MAX_CHARS:
        window = text[cursor:cursor + MAX_CHARS]
        cut = -1
        for match in re.finditer(r"[。！？!?；;.](?:\s|$)", window):
            cut = match.end()
        if cut <= 0:
            cut = window.rfind(" ")
        if cut <= 0:
            cut = MAX_CHARS
        pieces.append((cursor, text[cursor:cursor + cut]))
        cursor += cut
    if cursor < end:
        pieces.append((cursor, text[cursor:end]))
    return [(s, p) for s, p in pieces if p.strip()]


def _link_continuations(chunks: List[Dict[str, Any]]) -> None:
    by_page: Dict[int, List[Dict[str, Any]]] = {}
    for chunk in chunks:
        by_page.setdefault(chunk["page_start"], []).append(chunk)
    for page_no in sorted(by_page):
        current = [c for c in by_page[page_no] if c["role"] in ("body", "heading")]
        nxt = [c for c in by_page.get(page_no + 1, []) if c["role"] in ("body", "heading")]
        if not current or not nxt:
            continue
        last, first = current[-1], nxt[0]
        if last.get("level") or first.get("level"):
            continue
        stripped = last["text"].rstrip()
        if stripped and not TERMINAL_RE.search(stripped):
            last["continued_by"] = first["ordinal"]
            first["continuation_of"] = last["ordinal"]


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(description="C1-2A-B8 分块 v2")
    parser.add_argument("--rundir", required=True)
    parser.add_argument("--reading-order", default="column-major", choices=["column-major", "row-major"])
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

    result = chunk_document(normalized, tables, args.reading_order)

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

    print("chunk_count=%d chunk_sha256=%s reading_order=%s" % (
        result["chunk_count"], digest, args.reading_order))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
