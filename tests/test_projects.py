"""UNSHELTERED v1 文件化 Research Project 测试。"""
from __future__ import annotations

import os

import pytest

from unsheltered.services import projects


def test_project_lifecycle_and_report_versioning(tmp_path):
    root = str(tmp_path)
    p = projects.create_project(name="测试项目", research_question="问题是什么？",
                                goals="目标", scope="范围", method="方法", root=root)
    pid = p["project_id"]
    assert projects.get_project(pid, root)["status"] == "created"
    projects.add_source(pid, source_id="s1", source_file_id="f1", title="资料一", root=root)
    projects.add_conflict(pid, issue="口径", claim_a="A", claim_b="B", root=root)
    assert projects.get_project(pid, root)["status"] == "cross_checking"
    projects.save_report(pid, markdown="# 报告\n", structured={"status": "draft"}, root=root)
    projects.save_report(pid, markdown="# 报告 v2\n", structured={"status": "draft"}, root=root)
    assert len(projects.get_project(pid, root)["report_versions"]) == 2
    assert projects.get_report(pid, 2, root)["markdown"].startswith("# 报告 v2")
    assert len(projects.list_projects(root)) == 1
