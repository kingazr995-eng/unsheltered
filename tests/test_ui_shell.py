"""UI shell: workflow-first primary navigation and preserved legacy routes."""
from unsheltered import ui


def test_shell_primary_navigation_is_workflow_oriented():
    html = ui.shell(title="t", body="b", active="/")
    assert "工作台" in html and "收件箱" in html and "资料" in html
    assert "证据" in html and "分析" in html and "发现" in html
    assert "报告" in html and "系统" in html
    # legacy/read-only destinations remain reachable through disclosures
    for href in ("/documents", "/reader", "/search", "/knowledge", "/conflicts",
                 "/tasks", "/ai", "/tools", "/monitoring", "/operations", "/design"):
        assert ("href='%s'" % href) in html


def test_shell_marks_active_primary_nav():
    html = ui.shell(title="t", body="b", active="/sources")
    assert "href='/sources' aria-current='page'" in html and "资料" in html


def test_shell_keeps_local_no_external_assets():
    html = ui.shell(title="t", body="b")
    assert "http://" not in html and "https://" not in html
    assert "<script src=" not in html
    assert "command-center" in html
    assert "theme-toggle" in html and "unsheltered.theme" in html
