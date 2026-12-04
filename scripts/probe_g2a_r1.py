#!/usr/bin/env python3
"""G2-A-R1 独立探针：B1/B2、C1、C2 复验（不依赖 pytest）。

在临时 pgserver 集群上跑真实 ingest/parse，篡改 Blob 与 manifest 后验证拒绝行为。
输出 JSON 到 stdout，并写 env/evidence/g2a-r1-probe.json。
"""
from __future__ import annotations

import hashlib
import json
import os
import sys
import tempfile
from urllib.parse import parse_qs, urlparse

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.join(ROOT, "src"))

import pgserver  # noqa: E402

from unsheltered import migrations  # noqa: E402
from unsheltered.config import load_settings  # noqa: E402
from unsheltered.services import blob_audit, brief as brief_svc, ingest as ingest_svc  # noqa: E402
from unsheltered.services import parse as parse_svc, search as search_svc  # noqa: E402

P1 = os.path.join(ROOT, "tests", "fixtures", "p1", "P1.pdf")


def main() -> int:
    pgdata = tempfile.mkdtemp(prefix="g2a-r1-probe-")
    server = pgserver.get_server(pgdata)
    result = {}
    try:
        parsed_uri = urlparse(server.get_uri())
        query = parse_qs(parsed_uri.query)
        os.environ["POSTGRES_SOCKET_DIR"] = query.get("host", ["/tmp"])[0]
        os.environ["POSTGRES_DB"] = parsed_uri.path.lstrip("/") or "postgres"
        os.environ["POSTGRES_USER"] = parsed_uri.username or "postgres"
        os.environ["POSTGRES_PORT"] = str(parsed_uri.port or 5432)
        os.environ.pop("POSTGRES_PASSWORD", None)
        settings = load_settings(dotenv_path=os.path.join(ROOT, ".env.nonexistent"))
        migrations.apply_all(settings, verbose=False)
        import psycopg
        conn = psycopg.connect(settings.dsn, autocommit=True)
        storage = tempfile.mkdtemp(prefix="g2a-r1-blobs-")
        try:
            spec = ingest_svc.SourceSpec(
                kind="paper", title="R1 探针样本", year=2024, doi="10.9999/r1-probe",
                external_ids=(ingest_svc.ExternalId("doi", "10.9999/r1-probe"),))
            info = ingest_svc.ingest(conn, storage, P1, spec, actor="probe")
            parsed = parse_svc.parse_document(conn, info["source_file_id"], actor="probe")
            hit = search_svc.search_chunks(conn, "情境教学", limit=1)[0]

            # B1/B2
            valid = brief_svc.verify_hit(conn, hit)
            bad = [dict(hit, ranges=r) for r in
                   ([[-1, 5]], [[5, 5]], [[0, 10 ** 9]], [[0.0, 5]],
                    [[True, 5]], [[0, "5"]], [], [0, 5])]
            b_results = [brief_svc.verify_hit(conn, h) for h in bad]
            result["B1_B2"] = {"valid": valid, "invalid_all_rejected": all(v is False for v in b_results),
                               "invalid_cases": len(bad)}

            # C1
            run_id = parsed["parsing_run_id"]
            norm_path = os.path.join(parse_svc.ARTIFACTS, run_id, "normalized", "normalized.json")
            original = open(norm_path, "rb").read()
            try:
                with open(norm_path, "wb") as fh:
                    fh.write(original + b"\n")
                try:
                    brief_svc._normalized_pages(conn, run_id)
                    c1_rejected = False
                    c1_error = None
                except brief_svc.BriefError as exc:
                    c1_rejected = True
                    c1_error = str(exc)
            finally:
                with open(norm_path, "wb") as fh:
                    fh.write(original)
            result["C1"] = {"rejected": c1_rejected, "error": c1_error}

            # C2
            tamper = os.path.join(tempfile.mkdtemp(prefix="g2a-r1-tamper-"), "tamper.pdf")
            with open(P1, "rb") as src, open(tamper, "wb") as dst:
                dst.write(src.read() + b"\n%probe-tamper")
            spec2 = ingest_svc.SourceSpec(kind="report", title="探针篡改样本", year=2024)
            info2 = ingest_svc.ingest(conn, storage, tamper, spec2, actor="probe")
            os.chmod(info2["storage_path"], 0o644)
            with open(info2["storage_path"], "wb") as fh:
                fh.write(b"tampered")
            try:
                parse_svc.parse_document(conn, info2["source_file_id"], actor="probe")
                c2_rejected, c2_error = False, None
            except parse_svc.ParseError as exc:
                c2_rejected, c2_error = True, str(exc)
            audit = blob_audit.verify_all(conn, storage)
            result["C2"] = {"rejected": c2_rejected, "error": c2_error,
                            "audit_ok": audit["ok"], "mismatches": len(audit["mismatches"]),
                            "documents_created": conn.execute(
                                "SELECT count(*) FROM documents WHERE source_file_id=%s",
                                (info2["source_file_id"],)).fetchone()[0]}

            result["sample"] = {"sha256": info["sha256"], "document_id": parsed["document_id"],
                                "parsing_run_id": run_id, "chunk_count": parsed["chunk_count"]}
        finally:
            conn.close()
    finally:
        try:
            server.cleanup()
        except Exception:  # noqa: BLE001
            pass
        import shutil
        shutil.rmtree(pgdata, ignore_errors=True)

    payload = {"schema": "g2a-r1-probe/v1", "results": result,
               "python": sys.version.split()[0], "p1_sha256": hashlib.sha256(
                   open(P1, "rb").read()).hexdigest()}
    out = os.path.join(ROOT, "env", "evidence", "g2a-r1-probe.json")
    os.makedirs(os.path.dirname(out), exist_ok=True)
    with open(out, "w", encoding="utf-8") as fh:
        json.dump(payload, fh, ensure_ascii=False, indent=2)
    print(json.dumps(payload, ensure_ascii=False, indent=2))
    ok = (result["B1_B2"]["valid"] and result["B1_B2"]["invalid_all_rejected"]
          and result["C1"]["rejected"] and result["C2"]["rejected"]
          and not result["C2"]["audit_ok"] and result["C2"]["documents_created"] == 0)
    return 0 if ok else 1


if __name__ == "__main__":
    raise SystemExit(main())
