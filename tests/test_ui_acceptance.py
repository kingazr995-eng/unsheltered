"""UI-1 acceptance: NEXT ACTION must match project state."""
from unsheltered.web import _next_action


def test_next_action_empty_and_no_evidence():
    p = {"project_id": "p1", "sources": [], "documents": [], "conflicts": [], "report_versions": []}
    assert "资料" in _next_action({"sources": 0, "documents": 0, "pending": 0, "evidence": 0, "accepted": 0}, p)[0]
    p = {"project_id": "p1", "sources": [{"source_id": "s"}], "documents": ["d"], "conflicts": [], "report_versions": []}
    assert "第一条候选" in _next_action({"sources": 1, "documents": 1, "pending": 0, "evidence": 0, "accepted": 0}, p)[0]
    assert "至少接受" in _next_action({"sources": 1, "documents": 1, "pending": 0, "evidence": 1, "accepted": 0}, p)[0]


def test_next_action_pending_then_conflict_then_report():
    p = {"project_id": "p1", "sources": [{"source_id": "s"}], "documents": ["d"],
         "conflicts": [{"status": "unresolved"}], "report_versions": []}
    assert "审核" in _next_action({"sources": 1, "documents": 1, "pending": 1, "evidence": 1, "accepted": 0}, p)[0]
    assert "审核" in _next_action({"sources": 1, "documents": 1, "pending": 0, "needs_revision": 1, "evidence": 1, "accepted": 1}, p)[0]
    assert "争议" in _next_action({"sources": 1, "documents": 1, "pending": 0, "evidence": 1,
                                   "accepted": 1, "unresolved_conflicts": 1}, p)[0]
    p["conflicts"] = []
    assert "正式报告" in _next_action({"sources": 1, "documents": 1, "pending": 0, "evidence": 1, "accepted": 1}, p)[0]
    p["report_versions"] = [{"version": 1}]
    assert "正式报告" in _next_action({"sources": 1, "documents": 1, "pending": 0, "evidence": 1, "accepted": 1}, p)[0]


def test_assert_evidence_project_rejects_foreign():
    from unsheltered.web import _assert_evidence_project
    class C:
        def __init__(self, row): self.row = row
        def execute(self, sql, params): self.params = params; return self
        def fetchone(self): return self.row
    # A1: a project without a formal project_id cannot be used as an authorization scope.
    try:
        _assert_evidence_project(C((1,)), {"sources": [{"source_id": "s1"}]}, "e1")
    except ValueError as exc:
        assert "project_id" in str(exc) or "不属于" in str(exc)
    else:
        raise AssertionError("legacy project without project_id accepted")


def test_all_grid_column_classes_are_defined():
    """Web 页面用到的 col-N 必须都在 ui.CSS 中定义，否则布局会挤成窄列。"""
    import re
    from unsheltered import ui
    from unsheltered import web
    source = open(web.__file__, encoding="utf-8").read()
    used = set(re.findall(r"col-(\d+)", source))
    defined = set(re.findall(r"\.col-(\d+)\{", ui.CSS))
    missing = used - defined
    assert not missing, "未定义的栅格列：%s" % sorted(missing)
