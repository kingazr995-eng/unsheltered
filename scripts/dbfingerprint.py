#!/usr/bin/env python3
"""数据库结构指纹（只读）。

为什么存在：
2026-12-03 的审计里，我用一个临时脚本算出了指纹（45bf5527…），但没把它纳入仓库，
导致复核者无法独立复算。本脚本把那套算法固化下来。

算法（必须保持不变，否则历史指纹不可比）：
    blob = json.dumps({
        "counts": {表名: 行数, ...},        # public 下所有 BASE TABLE，键排序
        "dbs":    [所有非模板数据库名],      # 排序
        "mig":    [schema_migrations.version …],  # 排序
    }, sort_keys=True, ensure_ascii=False)
    fingerprint = sha256(blob).hexdigest()

输出：
    - 短指纹（前 32 位）：与历史报告中的 45bf5527… 同一口径
    - 完整指纹（64 位）：便于精确比对

用法：
    python scripts/dbfingerprint.py                    # 读 POSTGRES_* 环境变量
    python scripts/dbfingerprint.py --dsn "host=... "  # 显式指定
    python scripts/dbfingerprint.py --json             # 输出机器可读结果

安全：只执行 SELECT / count(*) / information_schema 查询，不做任何写入。
"""
from __future__ import annotations

import argparse
import hashlib
import json
import os
import sys

sys.path.insert(0, os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "src"))


def compute(dsn: str) -> dict:
    import psycopg

    conn = psycopg.connect(dsn, autocommit=True)
    try:
        tables = [r[0] for r in conn.execute(
            """SELECT table_name FROM information_schema.tables
               WHERE table_schema='public' AND table_type='BASE TABLE'
               ORDER BY 1""").fetchall()]
        counts = {t: conn.execute('SELECT count(*) FROM "%s"' % t).fetchone()[0]
                  for t in tables}
        dbs = [r[0] for r in conn.execute(
            "SELECT datname FROM pg_database WHERE datistemplate = false ORDER BY 1").fetchall()]
        migrations = [r[0] for r in conn.execute(
            "SELECT version FROM schema_migrations ORDER BY 1").fetchall()]
    finally:
        conn.close()

    blob = json.dumps({"counts": counts, "dbs": dbs, "mig": migrations},
                      sort_keys=True, ensure_ascii=False)
    digest = hashlib.sha256(blob.encode()).hexdigest()
    return {
        "fingerprint": digest,           # 64 位
        "short": digest[:32],            # 与历史报告同口径
        "tables": len(counts),
        "rows": sum(counts.values()),
        "migrations": len(migrations),
        "databases": len(dbs),
    }


def main() -> int:
    parser = argparse.ArgumentParser(description="数据库结构指纹（只读）")
    parser.add_argument("--dsn", help="显式 DSN；缺省用 POSTGRES_* 环境变量")
    parser.add_argument("--json", action="store_true", help="输出 JSON")
    args = parser.parse_args()

    dsn = args.dsn
    if not dsn:
        from unsheltered.config import load_settings

        dsn = load_settings().dsn

    result = compute(dsn)
    if args.json:
        print(json.dumps(result, ensure_ascii=False))
    else:
        print("表数        :", result["tables"])
        print("行数合计    :", result["rows"])
        print("迁移        :", result["migrations"], "条")
        print("数据库      :", result["databases"], "个")
        print("短指纹      :", result["short"])
        print("完整指纹    :", result["fingerprint"])
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
