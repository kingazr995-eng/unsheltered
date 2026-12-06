"""Real 1024-dim multilingual embeddings via fastembed ONNX + pgvector."""
from __future__ import annotations

import hashlib
import json
import os
from typing import Any, Dict, List, Optional

MODEL_NAME = "intfloat/multilingual-e5-large"
MODEL_REVISION = "ac6781cd1cf88b8306a536d7c9d18a5bd57cc14b"
MODEL_ONNX_SHA256 = "0cf1883fee81c63819a44e2ba0efa51d4043d9759685a4ebebbde97e0623d15c"
CACHE_DIR = os.environ.get("UNSHELTERED_EMBEDDING_CACHE", ".models/fastembed")
DIM = 1024
MANIFEST_PATH = os.path.join(os.path.dirname(os.path.dirname(os.path.dirname(
    os.path.dirname(os.path.abspath(__file__))))), "benchmarks", "embedding_model_manifest.json")
# Retrieval is pinned to exactly this model + revision. Vectors with another
# model/revision are never mixed into the default result set.
CURRENT_MODEL = MODEL_NAME
CURRENT_REVISION = MODEL_REVISION
# The model is pre-downloaded; do not contact HuggingFace on every load.
os.environ.setdefault("HF_HUB_OFFLINE", "1")
os.environ.setdefault("HF_ENDPOINT", "https://hf-mirror.com")
_MODEL = None


class EmbeddingError(RuntimeError):
    pass


def _snapshot_dir() -> str:
    import glob
    snapshots = glob.glob(os.path.join(
        CACHE_DIR, "models--qdrant--multilingual-e5-large-onnx", "snapshots", "*"))
    if not snapshots:
        raise EmbeddingError("模型快照不存在：%s" % CACHE_DIR)
    return snapshots[0]


def verify_model(snapshot: Optional[str] = None, *,
                 expected_sha256: Optional[str] = None,
                 expected_revision: Optional[str] = None) -> Dict[str, Any]:
    """Verify model revision and ONNX data SHA without modifying files."""
    snapshot = snapshot or _snapshot_dir()
    expected_revision = expected_revision or MODEL_REVISION
    expected_sha256 = expected_sha256 or MODEL_ONNX_SHA256
    if os.path.basename(os.path.realpath(snapshot)) != expected_revision:
        raise EmbeddingError("模型 revision 不匹配：%s != %s" % (
            os.path.basename(os.path.realpath(snapshot)), expected_revision))
    if os.path.exists(MANIFEST_PATH):
        with open(MANIFEST_PATH, encoding="utf-8") as fh:
            manifest = json.load(fh)
        if manifest.get("revision") != expected_revision:
            raise EmbeddingError("manifest revision 与运行时 revision 不一致")
        if manifest.get("onnx_sha256") != expected_sha256:
            raise EmbeddingError("manifest SHA-256 与运行时期望不一致")
    data = os.path.realpath(os.path.join(snapshot, "model.onnx_data"))
    if not os.path.isfile(data):
        raise EmbeddingError("模型 ONNX 数据文件不存在：%s" % data)
    h = hashlib.sha256()
    with open(data, "rb") as fh:
        for block in iter(lambda: fh.read(1024 * 1024), b""):
            h.update(block)
    actual = h.hexdigest()
    if actual != expected_sha256:
        raise EmbeddingError("模型 SHA-256 校验失败：%s != %s" % (actual, expected_sha256))
    return {"snapshot": snapshot, "revision": expected_revision,
            "sha256": actual, "path": data}


def get_model():
    global _MODEL
    if _MODEL is None:
        verify_model(_snapshot_dir())
        try:
            from fastembed import TextEmbedding
            _MODEL = TextEmbedding(model_name=MODEL_NAME, cache_dir=CACHE_DIR,
                                   providers=["CPUExecutionProvider"],
                                   specific_model_path=_snapshot_dir())
        except Exception as exc:  # noqa: BLE001
            raise EmbeddingError("Embedding 模型不可用：%s" % exc) from exc
    return _MODEL


def embed_query(text: str) -> List[float]:
    if not (text or "").strip():
        raise EmbeddingError("query 不能为空")
    vec = list(get_model().embed(["query: " + text]))[0]
    if len(vec) != DIM:
        raise EmbeddingError("Embedding 维度错误：%s" % len(vec))
    return [float(x) for x in vec]


def embed_passages(texts: List[str]) -> List[List[float]]:
    prefixed = ["passage: " + (t or "") for t in texts]
    out = [list(v) for v in get_model().embed(prefixed)]
    if any(len(v) != DIM for v in out):
        raise EmbeddingError("Embedding 维度错误")
    return [list(map(float, v)) for v in out]


def _chunks(conn, project_id: str, limit: int = 100,
            chunk_ids: Optional[List[str]] = None):
    """只返回本项目尚未嵌入（按 chunk+内容哈希）的 chunk。

    旧实现每次都取 `ORDER BY ... LIMIT n` 的前 n 个，已嵌入时永远跳过同一批，
    导致项目 chunk 数大于 limit 时索引永远建不完。这里先一次性读取已有哈希集合，
    再按顺序取真正的 pending 记录。
    """
    sids = [str(r[0]) for r in conn.execute(
        "SELECT source_id FROM project_sources WHERE project_id=%s", (project_id,)).fetchall()]
    if not sids:
        return []
    if chunk_ids:
        rows = conn.execute("""SELECT c.id,c.body,d.id,d.source_id,c.locator
                               FROM chunks c JOIN documents d ON d.id=c.document_id
                               WHERE d.is_current AND d.source_id=ANY(%s)
                                 AND c.id=ANY(%s)
                               ORDER BY c.document_id,c.ordinal""",
                            (sids, chunk_ids)).fetchall()
    else:
        rows = conn.execute("""SELECT c.id,c.body,d.id,d.source_id,c.locator
                               FROM chunks c JOIN documents d ON d.id=c.document_id
                               WHERE d.is_current AND d.source_id=ANY(%s)
                               ORDER BY c.document_id,c.ordinal""", (sids,)).fetchall()
    done = {(str(r[0]), r[1]) for r in conn.execute(
        """SELECT chunk_id,content_sha256 FROM chunk_embeddings
           WHERE project_id=%s AND model=%s AND model_revision=%s AND status='current'""",
        (project_id, MODEL_NAME, MODEL_REVISION)).fetchall()}
    pending = []
    for r in rows:
        sha = hashlib.sha256((r[1] or "").encode("utf-8")).hexdigest()
        if (str(r[0]), sha) in done:
            continue
        pending.append(r)
        if len(pending) >= limit:
            break
    return pending


def sync_project_embeddings(conn, project_id: str, *, limit: int = 100,
                            batch_size: int = 16,
                            chunk_ids: Optional[List[str]] = None) -> Dict[str, Any]:
    rows = _chunks(conn, project_id, limit=limit, chunk_ids=chunk_ids)
    created, skipped, failures = 0, 0, []
    for start in range(0, len(rows), batch_size):
        batch = rows[start:start + batch_size]
        pending = []
        for r in batch:
            sha = hashlib.sha256((r[1] or "").encode("utf-8")).hexdigest()
            exists = conn.execute("""SELECT 1 FROM chunk_embeddings
                WHERE chunk_id=%s AND project_id=%s AND model=%s AND content_sha256=%s""",
                (r[0], project_id, MODEL_NAME, sha)).fetchone()
            if exists:
                skipped += 1
            else:
                pending.append((r, sha))
        if not pending:
            continue
        try:
            vecs = embed_passages([p[0][1] or "" for p in pending])
            with conn.transaction():
                for (r, sha), vec in zip(pending, vecs):
                    conn.execute("""INSERT INTO chunk_embeddings
                        (chunk_id,project_id,model,model_revision,dim,content_sha256,embedding,status)
                        VALUES (%s,%s,%s,%s,%s,%s,%s::vector,'current')
                        ON CONFLICT DO NOTHING""",
                        (r[0], project_id, MODEL_NAME, MODEL_REVISION, DIM, sha,
                         json.dumps(vec)))
                    created += 1
        except Exception as exc:  # noqa: BLE001
            failures.append({"batch_start": start, "error": "%s: %s" % (type(exc).__name__, exc)})
    return {"project_id": project_id, "chunks_seen": len(rows), "created": created,
            "skipped": skipped, "failures": failures,
            "model": MODEL_NAME, "revision": MODEL_REVISION, "dim": DIM,
            "model_sha256": MODEL_ONNX_SHA256}


def vector_search(conn, project_id: str, query: str, *, top_k: int = 10) -> List[Dict[str, Any]]:
    if top_k < 1 or top_k > 100:
        raise EmbeddingError("top_k 必须在 1..100")
    vec = embed_query(query)
    sids = [str(r[0]) for r in conn.execute(
        "SELECT source_id FROM project_sources WHERE project_id=%s", (project_id,)).fetchall()]
    if not sids:
        return []
    rows = conn.execute("""SELECT c.id,c.body,c.locator,d.id,d.source_id,s.title,
                                  ce.embedding <=> %s::vector AS distance,
                                  ce.model,ce.model_revision
                           FROM chunk_embeddings ce
                           JOIN chunks c ON c.id=ce.chunk_id
                           JOIN documents d ON d.id=c.document_id
                           JOIN sources s ON s.id=d.source_id
                           WHERE d.is_current AND d.source_id=ANY(%s)
                             AND ce.project_id=%s AND ce.model=%s
                             AND ce.model_revision=%s AND ce.status='current'
                           ORDER BY distance ASC LIMIT %s""",
                        (json.dumps(vec), sids, project_id, CURRENT_MODEL,
                         CURRENT_REVISION, top_k)).fetchall()
    return [{"chunk_id": str(r[0]), "text": r[1], "locator": r[2],
             "document_id": str(r[3]), "source_id": str(r[4]), "source_title": r[5],
             "distance": float(r[6]), "model": r[7], "model_revision": r[8]} for r in rows]


def hybrid_search(conn, project_id: str, query: str, *, top_k: int = 10) -> List[Dict[str, Any]]:
    from .search import search_chunks
    sids = [str(r[0]) for r in conn.execute(
        "SELECT source_id FROM project_sources WHERE project_id=%s", (project_id,)).fetchall()]
    lexical = [x for x in search_chunks(conn, query, limit=top_k * 3)
               if str(x.get("source_id")) in sids]
    vect = vector_search(conn, project_id, query, top_k=top_k * 3)
    rank = {}
    for i, x in enumerate(lexical):
        rank[x["chunk_id"]] = rank.get(x["chunk_id"], 0.0) + 1.0 / (60 + i + 1)
    for i, x in enumerate(vect):
        rank[x["chunk_id"]] = rank.get(x["chunk_id"], 0.0) + 1.0 / (60 + i + 1)
    by_id = {x["chunk_id"]: x for x in vect}
    for x in lexical:
        by_id.setdefault(x["chunk_id"], {"chunk_id": x["chunk_id"], "text": x["quote"],
                                        "document_id": x["document_id"],
                                        "source_id": x["source_id"], "locator": x["locator"]})
    out = [dict(by_id[k], rrf=rank[k]) for k in sorted(rank, key=rank.get, reverse=True)[:top_k]]
    return out
