"""迁移的可重复性与防篡改。

两条规则必须成立，否则"所有数据库操作都有迁移文件"这条纪律会被绕过：
1. 重复执行不重复建表（幂等）；
2. 已执行的迁移文件被改动 → 报错，而不是静默重跑。
"""
from __future__ import annotations

import dataclasses
import os
import shutil

import pytest

from unsheltered import migrations


def test_second_apply_is_noop(pg_env):
    """已经全部应用过，再跑一次不该执行任何东西。"""
    applied = migrations.apply_all(pg_env["settings"], verbose=False)
    assert applied == [], "重复执行时又跑了迁移：%s" % applied


def test_status_lists_all_files(pg_env):
    """迁移数量以目录为准，不写死数字（Phase 2 会不断新增迁移）。"""
    on_disk = sorted(f for f in os.listdir(migrations.MIGRATIONS_DIR) if f.endswith(".sql"))
    status = migrations.status(pg_env["settings"])
    assert len(status) == len(on_disk)
    assert all(applied for _, applied in status)


def test_tampered_migration_is_rejected(pg_env):
    """改已执行的迁移文件必须报错 —— 否则本地和线上会悄悄分叉。"""
    from dbtest import open_guarded

    # 单独开一个库，避免污染主测试库
    with open_guarded(pg_env["settings"], pg_env["pgdata"], autocommit=True) as admin:
        admin.execute("DROP DATABASE IF EXISTS tamper_test")
        admin.execute("CREATE DATABASE tamper_test")

    other = dataclasses.replace(pg_env["settings"], pg_db="tamper_test")
    tmpdir = os.path.join(pg_env["server"].runtime_path, "migrations_copy")
    if os.path.isdir(tmpdir):
        shutil.rmtree(tmpdir)
    shutil.copytree(migrations.MIGRATIONS_DIR, tmpdir)

    applied = migrations.apply_all(other, directory=tmpdir, verbose=False)
    expected = len([f for f in os.listdir(tmpdir) if f.endswith(".sql")])
    assert len(applied) == expected

    target = os.path.join(tmpdir, "003_core_tables.sql")
    with open(target, "a", encoding="utf-8") as fh:
        fh.write("\n-- 偷偷加一行注释\n")

    with pytest.raises(migrations.MigrationError) as exc:
        migrations.apply_all(other, directory=tmpdir, verbose=False)
    assert "checksum" in str(exc.value)

    # 收尾：删掉临时库（这是测试专用的库，不是业务数据）
    with open_guarded(pg_env["settings"], pg_env["pgdata"], autocommit=True) as admin:
        admin.execute("DROP DATABASE IF EXISTS tamper_test")
