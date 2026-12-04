"""G2-C-04：Evidence 引用忠实性审计测试（无数据库写入）。"""
from __future__ import annotations

from unsheltered.services.evidence_fidelity import audit_evidence


class FakeConn:
    def __init__(self, rows):
        self.rows = rows

    def execute(self, sql, params):
        return self

    def fetchall(self):
        return self.rows


def _pack(statement, quote, unit="U1", year=2024, source_reprint=False):
    return {
        "units": [{"code": unit, "statement": statement}],
        "evidence": [{
            "evidence_id": "E1", "unit_code": unit, "quote": quote,
            "source_reprint": source_reprint,
        }],
    }


def _rows(body="342689 万元", year=2024):
    return [("E1", "C1", body, "S1", year)]


def test_direct_quote_is_direct():
    pack = _pack("2024年甘南州地区生产总值256.33亿元。", "2024年甘南州地区生产总值256.33亿元。")
    r = audit_evidence(FakeConn(_rows("2024年甘南州地区生产总值256.33亿元。", 2024)), pack)[0]
    assert r["fidelity_status"] == "direct"
    assert r["citation_status"] == "direct_quote"


def test_unit_conversion_is_derived_not_direct():
    pack = _pack("2023年舟曲县地区生产总值342689万元（34.27亿元）。",
                 "全年全县实现地区生产总值342689 万元", year=2023)
    r = audit_evidence(FakeConn(_rows("全年全县实现地区生产总值342689 万元", 2023)), pack)[0]
    assert r["fidelity_status"] == "derived"
    assert r["derived_values"]
    assert any("34.27" in d["statement_value"] for d in r["derived_values"])


def test_unsupported_number_is_rejected():
    pack = _pack("2022年甘南州农村居民人均可支配收入10883元，比上年增长7.3%。",
                 "2022 年全州农村居民人均可支配收入达到10883 元", year=2022)
    r = audit_evidence(FakeConn(_rows("2022 年全州农村居民人均可支配收入达到10883 元", 2022)), pack)[0]
    assert r["fidelity_status"] == "unsupported"
    assert "7.3" in r["unmatched_numbers"]


def test_year_can_come_from_source_metadata():
    pack = _pack("2024年甘南州地区生产总值256.33亿元。", "地区生产总值256.33亿元")
    r = audit_evidence(FakeConn(_rows("地区生产总值256.33亿元", 2024)), pack)[0]
    assert r["fidelity_status"] == "direct"
    assert "2024" in r["metadata_years"]


def test_source_reprint_is_flagged():
    pack = _pack("2022年甘肃省地区生产总值11201.6亿元。",
                 "全省地区生产总值11201.6亿元", year=2022, source_reprint=True)
    r = audit_evidence(FakeConn(_rows("全省地区生产总值11201.6亿元", 2022)), pack)[0]
    assert r["source_reprint"] is True
    assert "source_reprint_not_independent" in r["issues"]
