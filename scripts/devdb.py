#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""持久开发数据库管理（Phase 2 前置工程）。

为什么不用 pgserver 的 get_server()：
  它把 postgres 挂在自己的进程下，脚本一退出服务就停（留下的残留集群就是这样产生的）。
  持久开发库需要一个**独立守护**的实例，所以这里直接用 pg_ctl 起停。

用法：
    python3 scripts/devdb.py init            初始化集群（已存在则跳过）
    python3 scripts/devdb.py start           启动（守护进程，可退出终端）
    python3 scripts/devdb.py stop            停止
    python3 scripts/devdb.py status          状态 + 表/迁移统计
    python3 scripts/devdb.py dsn             打印可直接 export 的连接信息
    python3 scripts/devdb.py backup [路径]    pg_dump 自定义格式 + sha256
    python3 scripts/devdb.py restore <文件> [--db 新库名]
    python3 scripts/devdb.py sql "SELECT 1"  执行只读查询
    python3 scripts/devdb.py psql            进入交互式 psql

环境变量：
    UNSHELTERED_DEVDB_DIR   集群目录（默认 data/devdb）
    UNSHELTERED_DEVDB_PORT  TCP 端口（默认 55432）
    UNSHELTERED_DEVDB_NAME  数据库名（默认 unsheltered）
"""
from __future__ import annotations

import hashlib
import os
import subprocess
import sys
import time

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
CLUSTER = os.environ.get("UNSHELTERED_DEVDB_DIR", os.path.join(ROOT, "data", "devdb"))
PORT = os.environ.get("UNSHELTERED_DEVDB_PORT", "55432")
DB = os.environ.get("UNSHELTERED_DEVDB_NAME", "unsheltered")
BACKUP_DIR = os.path.join(ROOT, "backups")


def bin_dir() -> str:
    import pgserver  # 延迟导入：--help 时不需要装依赖

    return os.path.join(os.path.dirname(pgserver.__file__), "pginstall", "bin")


def tool(name: str) -> str:
    path = os.path.join(bin_dir(), name)
    if not os.path.exists(path):
        raise SystemExit("找不到 PostgreSQL 工具：%s" % path)
    return path


def run(args, check=True, capture=False):
    result = subprocess.run(args, capture_output=capture, text=True)
    if check and result.returncode != 0:
        out = (result.stdout or "") + (result.stderr or "")
        raise SystemExit("命令失败：%s\n%s" % (" ".join(args), out.strip()))
    return result


def is_running() -> bool:
    pidfile = os.path.join(CLUSTER, "postmaster.pid")
    if not os.path.exists(pidfile):
        return False
    with open(pidfile) as fh:
        pid = fh.readline().strip()
    if not pid.isdigit():
        return False
    try:
        os.kill(int(pid), 0)
        return True
    except OSError:
        return False


def cmd_init(_args) -> int:
    if os.path.exists(os.path.join(CLUSTER, "PG_VERSION")):
        print("集群已存在：%s（跳过 initdb）" % CLUSTER)
    else:
        os.makedirs(os.path.dirname(CLUSTER), exist_ok=True)
        print("初始化集群：%s" % CLUSTER)
        run([tool("initdb"), "-D", CLUSTER, "-U", "postgres",
             "--encoding=UTF8", "--locale=C", "--auth-local=trust", "--auth-host=trust"])
    _start_internal()
    print("集群就绪。下一步：restore <备份> 或 createdb")
    return 0


def cmd_createdb(_args) -> int:
    if not is_running():
        raise SystemExit("服务未运行，先 start")
    existing = run([tool("psql"), "-h", "127.0.0.1", "-p", PORT, "-U", "postgres",
                    "-d", "postgres", "-tAc",
                    "SELECT 1 FROM pg_database WHERE datname='%s'" % DB],
                   capture=True).stdout.strip()
    if existing == "1":
        print("数据库已存在：%s" % DB)
        return 0
    run([tool("createdb"), "-h", "127.0.0.1", "-p", PORT, "-U", "postgres", DB])
    print("已创建空数据库：%s" % DB)
    return 0


def _start_internal() -> None:
    if is_running():
        print("服务已在运行（端口 %s）" % PORT)
        return
    log = os.path.join(CLUSTER, "server.log")
    os.makedirs(CLUSTER, exist_ok=True)
    run([tool("pg_ctl"), "-D", CLUSTER, "-l", log, "-w", "-t", "30",
         "-o", "-p %s -k %s -c listen_addresses=127.0.0.1" % (PORT, CLUSTER), "start"])
    for _ in range(30):
        if is_running():
            break
        time.sleep(0.5)
    print("已启动：127.0.0.1:%s（socket: %s）" % (PORT, CLUSTER))


def cmd_start(_args) -> int:
    _start_internal()
    return 0


def cmd_stop(_args) -> int:
    if not is_running():
        print("服务未运行")
        return 0
    run([tool("pg_ctl"), "-D", CLUSTER, "-m", "fast", "stop"])
    print("已停止（数据保留在 %s）" % CLUSTER)
    return 0


def cmd_status(_args) -> int:
    running = is_running()
    print("集群目录: %s" % CLUSTER)
    print("运行状态: %s" % ("运行中（127.0.0.1:%s）" % PORT if running else "未运行"))
    if not running:
        return 0
    query = """
        SELECT current_setting('server_version'),
               coalesce((SELECT extversion FROM pg_extension WHERE extname='vector'), '未安装'),
               (SELECT count(*) FROM information_schema.tables
                 WHERE table_schema='public' AND table_type='BASE TABLE'),
               (SELECT count(*) FROM pg_indexes WHERE schemaname='public'),
               (SELECT count(*) FROM pg_trigger t JOIN pg_class c ON c.oid=t.tgrelid
                 JOIN pg_namespace n ON n.oid=c.relnamespace
                 WHERE n.nspname='public' AND NOT t.tgisinternal),
               (SELECT count(*) FROM schema_migrations),
               (SELECT max(version) FROM schema_migrations)
    """
    out = run([tool("psql"), "-h", "127.0.0.1", "-p", PORT, "-U", "postgres", "-d", DB,
               "-tAc", query], capture=True).stdout.strip().split("|")
    print("PG 版本 : %s" % out[0])
    print("pgvector: %s" % out[1])
    print("表      : %s  索引: %s  触发器: %s" % (out[2], out[3], out[4]))
    print("迁移    : %s 条，最后一条 %s" % (out[5], out[6]))
    return 0


def cmd_dsn(_args) -> int:
    print("export POSTGRES_HOST=127.0.0.1")
    print("export POSTGRES_PORT=%s" % PORT)
    print("export POSTGRES_DB=%s" % DB)
    print("export POSTGRES_USER=postgres")
    print("export POSTGRES_PASSWORD=")
    print("export POSTGRES_SOCKET_DIR=")
    print("# 也可以直接用 socket：host=%s" % CLUSTER)
    return 0


def cmd_backup(args) -> int:
    if not is_running():
        raise SystemExit("服务未运行，先 start")
    os.makedirs(BACKUP_DIR, exist_ok=True)
    target = args[0] if args else os.path.join(
        BACKUP_DIR, "unsheltered-%s.dump" % time.strftime("%Y%m%d-%H%M%S"))
    run([tool("pg_dump"), "-h", "127.0.0.1", "-p", PORT, "-U", "postgres",
         "-d", DB, "-Fc", "-f", target])
    digest = hashlib.sha256(open(target, "rb").read()).hexdigest()
    size = os.path.getsize(target)
    print("备份完成: %s" % target)
    print("大小: %d 字节" % size)
    print("SHA-256: %s" % digest)
    with open(target + ".sha256", "w") as fh:
        fh.write("%s  %s\n" % (digest, os.path.basename(target)))
    return 0


def cmd_restore(args) -> int:
    if not args:
        raise SystemExit("用法：restore <dump 文件> [--db 新库名]")
    source = args[0]
    if not os.path.exists(source):
        raise SystemExit("备份文件不存在：%s" % source)
    target_db = DB
    if "--db" in args:
        target_db = args[args.index("--db") + 1]
    if not is_running():
        raise SystemExit("服务未运行，先 start")
    exists = run([tool("psql"), "-h", "127.0.0.1", "-p", PORT, "-U", "postgres",
                  "-d", "postgres", "-tAc",
                  "SELECT 1 FROM pg_database WHERE datname='%s'" % target_db],
                 capture=True).stdout.strip()
    if exists == "1":
        raise SystemExit("目标库 %s 已存在：请换一个名字，或先手动删除" % target_db)
    run([tool("createdb"), "-h", "127.0.0.1", "-p", PORT, "-U", "postgres", target_db])
    run([tool("pg_restore"), "-h", "127.0.0.1", "-p", PORT, "-U", "postgres",
         "-d", target_db, "--no-owner", "--no-privileges", source])
    print("已恢复到新库：%s" % target_db)
    return 0


def cmd_sql(args) -> int:
    if not args:
        raise SystemExit("用法：sql \"SELECT ...\"")
    if not is_running():
        raise SystemExit("服务未运行，先 start")
    run([tool("psql"), "-h", "127.0.0.1", "-p", PORT, "-U", "postgres", "-d", DB,
         "-c", args[0]])
    return 0


def cmd_psql(_args) -> int:
    os.execv(tool("psql"), [tool("psql"), "-h", "127.0.0.1", "-p", PORT,
                            "-U", "postgres", "-d", DB])
    return 0


COMMANDS = {
    "init": cmd_init, "start": cmd_start, "stop": cmd_stop, "status": cmd_status,
    "dsn": cmd_dsn, "backup": cmd_backup, "restore": cmd_restore,
    "createdb": cmd_createdb,
    "sql": cmd_sql, "psql": cmd_psql,
}


def main(argv) -> int:
    if not argv or argv[0] in ("-h", "--help"):
        print(__doc__)
        return 0
    name = argv[0]
    if name not in COMMANDS:
        print("未知命令：%s\n" % name + __doc__)
        return 2
    return COMMANDS[name](argv[1:])


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
