from unsheltered.services.cross_source import compare_pair, scope_profile


def test_scope_profile_year_geo_period():
    p = scope_profile("2024年1—7月甘南州工业增加值增长9.6%")
    assert 2024 in p["years"] and "prefecture" in p["geographies"]
    assert any(x["value"] == 9.6 for x in p["numbers"])


def test_different_year_is_time_difference_not_conflict():
    a = {"evidence_id": "a", "statement": "2024年甘南州工业增加值增长4.3%", "quote": "2024年"}
    b = {"evidence_id": "b", "statement": "2025年甘南州工业增加值增长9.6%", "quote": "2025年"}
    c = compare_pair(a, b)
    assert c["classification"] == "TIME_DIFFERENCE" and c["status"] == "CANDIDATE_ONLY"


def test_same_year_numbers_candidate_only():
    a = {"evidence_id": "a", "statement": "2024年甘南州工业增加值28.31亿元", "quote": "28.31亿元"}
    b = {"evidence_id": "b", "statement": "2024年甘南州工业增加值29.00亿元", "quote": "29.00亿元"}
    c = compare_pair(a, b)
    assert c["classification"] == "POSSIBLE_VALUE_DIFFERENCE"
    assert c["status"] == "CANDIDATE_ONLY"


def test_counter_evidence_direction_heuristic():
    from unsheltered.services.cross_source import POS, NEG
    assert any(x in "工业增长" for x in POS)
    assert any(x in "工业下降" for x in NEG)
