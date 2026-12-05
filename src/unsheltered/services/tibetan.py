"""Tibetan text handling using only the Python standard library.

This is Unicode normalization + tsheg/shad boundary segmentation. It is NOT a
full Tibetan NLP tokenizer/lemmatizer; no external model is used.
"""
from __future__ import annotations

import re
import unicodedata

TSHEG = "\u0f0b"
SHAD = "\u0f0d"
NYIS_SHAD = "\u0f0e"
BOUNDARIES = (TSHEG, SHAD, NYIS_SHAD)


def normalize(text: str) -> str:
    """NFC normalize while preserving every Tibetan codepoint (no case folding)."""
    return unicodedata.normalize("NFC", text or "")


def segment(text: str) -> list:
    """Split at tsheg/shad boundaries; delimiters stay attached to the preceding token."""
    value = normalize(text)
    parts, current = [], ""
    for ch in value:
        current += ch
        if ch in BOUNDARIES:
            if current:
                parts.append(current)
            current = ""
    if current:
        parts.append(current)
    return parts


def tokens(text: str) -> list:
    """Boundary tokens with whitespace removed; punctuation-only tokens are dropped."""
    out = []
    for part in segment(text):
        cleaned = re.sub(r"\s+", "", part)
        if cleaned and not all(ch in (set(BOUNDARIES) | {" ", "\t", "\r", "\n"}) for ch in cleaned):
            out.append(cleaned)
    return out


def contains(haystack: str, needle: str) -> bool:
    return normalize(needle).strip() in normalize(haystack)


def search(texts, query: str, limit: int = 50) -> list:
    q = normalize(query).strip()
    if not q:
        return []
    hits = []
    for idx, text in enumerate(texts):
        if contains(text, q):
            hits.append({"index": idx, "text": text})
        if len(hits) >= limit:
            break
    return hits
