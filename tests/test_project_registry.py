"""Project Registry lifecycle: active/archive/restore without destructive delete."""
from __future__ import annotations

from unsheltered.services import projects as proj


def test_project_archive_hides_from_default_list_and_restores(tmp_path):
    p = proj.create_project(name="archive-me", research_question="q", root=str(tmp_path))
    assert len(proj.list_projects(str(tmp_path))) == 1
    a = proj.archive_project(p["project_id"], root=str(tmp_path), reason="paused")
    assert a["status"] == "archived" and a["archived_at"]
    assert proj.list_projects(str(tmp_path)) == []
    assert proj.list_projects(str(tmp_path), include_archived=True)
    r = proj.restore_project(p["project_id"], root=str(tmp_path), reason="resume")
    assert r["status"] == "created" and "archived_at" not in r
    assert len(proj.list_projects(str(tmp_path))) == 1


def test_archive_restore_is_idempotent_and_preserves_events(tmp_path):
    p = proj.create_project(name="idem", research_question="q", root=str(tmp_path))
    proj.archive_project(p["project_id"], root=str(tmp_path))
    proj.archive_project(p["project_id"], root=str(tmp_path))
    proj.restore_project(p["project_id"], root=str(tmp_path))
    proj.restore_project(p["project_id"], root=str(tmp_path))
    q = proj.get_project(p["project_id"], str(tmp_path))
    assert q["status"] == "created"
    actions = [e["action"] for e in q["events"]]
    assert actions.count("project.archived") == 1
    assert actions.count("project.restored") == 1


def test_project_update_metadata(tmp_path):
    p = proj.create_project(name="edit", research_question="old", root=str(tmp_path))
    q = proj.update_project(p["project_id"], name="new", scope="prefecture", root=str(tmp_path))
    assert q["name"] == "new" and q["scope"] == "prefecture"
    assert any(e["action"] == "project.updated" for e in q["events"])
