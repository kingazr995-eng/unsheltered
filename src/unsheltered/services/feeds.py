"""RSS/Atom + public article collection into the existing INBOX/Source flow.

Security: only http(s), timeout, byte cap, no script execution, SSRF guards,
explicit loopback allowance for tests.
"""
from __future__ import annotations

import hashlib
import html
import ipaddress
import json
import os
import socket
import time
import urllib.error
import urllib.parse
import urllib.request
import uuid
from typing import Any, Dict, List, Optional

import feedparser
import trafilatura

MAX_BYTES = 5 * 1024 * 1024
TIMEOUT = 15
UA = "UNSHELTERED-feed/1.0 (+local research collector)"


class FeedError(RuntimeError):
    pass


def _host_is_public(host: str) -> bool:
    if os.environ.get("UNSHELTERED_ALLOW_LOOPBACK_FETCH") == "1" and host in ("127.0.0.1", "localhost", "::1"):
        return True
    try:
        infos = socket.getaddrinfo(host, None)
    except socket.gaierror:
        return False
    for info in infos:
        ip = ipaddress.ip_address(info[4][0])
        if ip.is_private or ip.is_loopback or ip.is_link_local or ip.is_reserved or ip.is_multicast:
            return False
    return True


def validate_url(url: str) -> str:
    parsed = urllib.parse.urlparse(url)
    if parsed.scheme not in ("http", "https") or not parsed.hostname:
        raise FeedError("只允许 http/https 公开 URL")
    if parsed.username or parsed.password:
        raise FeedError("URL 不得包含凭据")
    if not _host_is_public(parsed.hostname):
        raise FeedError("SSRF 拒绝：私有/本机/保留地址")
    return url


def _resolve_public(host: str, port: int):
    """Resolve all A/AAAA addresses and require every address to be allowed."""
    infos = socket.getaddrinfo(host, port, type=socket.SOCK_STREAM)
    ips = []
    for info in infos:
        ip = ipaddress.ip_address(info[4][0])
        allowed_loop = (os.environ.get("UNSHELTERED_ALLOW_LOOPBACK_FETCH") == "1"
                        and (ip.is_loopback or info[4][0] == "::1"))
        if (ip.is_private or ip.is_loopback or ip.is_link_local
                or ip.is_reserved or ip.is_multicast) and not allowed_loop:
            raise FeedError("SSRF 拒绝：解析结果包含私有/本机地址")
        ips.append(str(ip))
    if not ips:
        raise FeedError("DNS 无可用地址")
    return ips[0]


class _PinnedHTTPSConnection(__import__("http.client").client.HTTPSConnection):
    """HTTPS connection to a pinned IP while SNI/证书主机名 remain the URL host."""
    def __init__(self, host, port=None, **kwargs):
        self._server_hostname = kwargs.pop("server_hostname")
        super().__init__(host, port, **kwargs)

    def connect(self):
        self.sock = self._create_connection((self.host, self.port), self.timeout,
                                            self.source_address)
        if self._tunnel_host:
            self._tunnel()
        self.sock = self._context.wrap_socket(self.sock,
                                              server_hostname=self._server_hostname)


def _fetch(url: str, *, max_bytes: int = MAX_BYTES, timeout: int = TIMEOUT,
           max_redirects: int = 5) -> bytes:
    """Pin the connection to a validated DNS result; revalidate every redirect.

    We do not rely on urllib's implicit resolution/redirect because that would
    allow a second DNS lookup after validation (DNS rebinding).
    """
    import http.client, ssl
    current = validate_url(url)
    for _ in range(max_redirects + 1):
        p = urllib.parse.urlparse(current)
        host = p.hostname
        port = p.port or (443 if p.scheme == "https" else 80)
        ip = _resolve_public(host, port)
        host_header = p.netloc.split("@")[-1]
        path = urllib.parse.urlunparse(("", "", p.path or "/", p.params, p.query, ""))
        if p.scheme == "https":
            ca_file = os.environ.get("UNSHELTERED_TLS_CA_BUNDLE")
            ctx = ssl.create_default_context(cafile=ca_file) if ca_file else ssl.create_default_context()
            conn = _PinnedHTTPSConnection(ip, port, timeout=timeout,
                                          context=ctx, server_hostname=host)
        else:
            conn = http.client.HTTPConnection(ip, port, timeout=timeout)
        try:
            conn.request("GET", path, headers={"Host": host_header, "User-Agent": UA,
                                               "Accept": "*/*"})
            resp = conn.getresponse()
            location = resp.getheader("Location")
            status = resp.status
            if status in (301, 302, 303, 307, 308) and location:
                current = validate_url(urllib.parse.urljoin(current, location))
                continue
            if status >= 400:
                raise FeedError("HTTP %s" % status)
            data = resp.read(max_bytes + 1)
            if len(data) > max_bytes:
                raise FeedError("响应超过 %d bytes 上限" % max_bytes)
            return data
        finally:
            conn.close()
    raise FeedError("重定向次数超过上限")


def normalize_url(url: str) -> str:
    p = urllib.parse.urlparse(url.strip())
    return urllib.parse.urlunparse((p.scheme.lower(), p.netloc.lower(), p.path,
                                    "", urllib.parse.urlencode(
                                        [(k, v) for k, v in urllib.parse.parse_qsl(p.query)
                                         if k.lower() not in ("utm_source", "utm_medium", "utm_campaign")]),
                                    ""))


def extract_article(raw_html: bytes, url: str) -> Dict[str, Any]:
    text = raw_html.decode("utf-8", "replace")
    extracted = trafilatura.extract(text, url=url, include_links=False,
                                    include_comments=False, favor_recall=True) or ""
    # Metadata only, never execute page scripts.
    meta = trafilatura.extract_metadata(text, default_url=url)
    title = getattr(meta, "title", None) if meta else None
    published = getattr(meta, "date", None) if meta else None
    site = getattr(meta, "sitename", None) if meta else None
    return {"title": (title or "").strip(), "text": extracted.strip(),
            "published_at": published, "site_name": site}


def parse_feed(raw: bytes) -> Dict[str, Any]:
    parsed = feedparser.parse(raw)
    if getattr(parsed, "bozo", 0) and not parsed.entries:
        raise FeedError("feed 解析失败：%s" % getattr(parsed, "bozo_exception", "unknown"))
    out = []
    for e in parsed.entries:
        link = e.get("link") or (e.get("links") or [{}])[0].get("href")
        if not link:
            continue
        out.append({"title": html.unescape(e.get("title") or "").strip(),
                    "url": link,
                    "published_at": e.get("published") or e.get("updated"),
                    "summary": e.get("summary") or ""})
    return {"title": (parsed.feed.get("title") if parsed.feed else "") or "",
            "entries": out}


def _state_path(root: str) -> str:
    return os.path.join(root, "feed_state.json")


def _load_state(root: str) -> Dict[str, Any]:
    path = _state_path(root)
    if not os.path.exists(path):
        return {"urls": {}, "hashes": {}}
    with open(path, encoding="utf-8") as fh:
        return json.load(fh)


def _save_state(root: str, state: Dict[str, Any]) -> None:
    os.makedirs(root, exist_ok=True)
    tmp = _state_path(root) + ".tmp." + uuid.uuid4().hex
    with open(tmp, "w", encoding="utf-8") as fh:
        json.dump(state, fh, ensure_ascii=False, sort_keys=True, indent=2)
        fh.flush(); os.fsync(fh.fileno())
    os.replace(tmp, _state_path(root))


def collect_feed(url: str, inbox_dir: str, state_root: str, *,
                 limit: int = 20, delay: float = 0.3) -> Dict[str, Any]:
    """Fetch one feed, extract article bodies, write INBOX files. No DB writes."""
    started = time.time()
    try:
        raw = _fetch(url)
        feed = parse_feed(raw)
    except Exception as exc:  # noqa: BLE001
        failure = [{"url": url, "error": "%s: %s" % (type(exc).__name__, str(exc)[:200])}]
        os.makedirs(state_root, exist_ok=True)
        with open(os.path.join(state_root, "feed_log.jsonl"), "a", encoding="utf-8") as fh:
            fh.write(json.dumps({"feed": url, "failed_fetch": True, "error": failure[0]["error"]},
                                ensure_ascii=False) + "\n")
        return {"feed": url, "feed_title": "", "created": [], "skipped": [],
                "failures": failure, "elapsed_s": round(time.time() - started, 3)}
    state = _load_state(state_root)
    os.makedirs(inbox_dir, exist_ok=True)
    created, skipped, failures = [], [], []
    for entry in feed["entries"][:limit]:
        try:
            canonical = normalize_url(entry["url"])
            if canonical in state["urls"]:
                skipped.append({"url": canonical, "reason": "url_duplicate"})
                continue
            article_raw = _fetch(canonical)
            article = extract_article(article_raw, canonical)
            if not article["text"].strip():
                failures.append({"url": canonical, "error": "empty_body"})
                continue
            fingerprint = hashlib.sha256(article["text"].encode("utf-8")).hexdigest()
            if fingerprint in state["hashes"]:
                skipped.append({"url": canonical, "reason": "content_duplicate"})
                continue
            name = "feed-" + hashlib.sha256(canonical.encode()).hexdigest()[:16]
            md_path = os.path.join(inbox_dir, name + ".md")
            side = os.path.join(inbox_dir, name + ".json")
            with open(md_path, "w", encoding="utf-8") as fh:
                fh.write(article["text"] + "\n")
            record = {"url": canonical, "title": article["title"] or entry["title"],
                      "published_at": article["published_at"] or entry["published_at"],
                      "collected_at": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()),
                      "site_name": article["site_name"], "fingerprint": fingerprint,
                      "source": "rss", "synthetic": False}
            with open(side, "w", encoding="utf-8") as fh:
                json.dump(record, fh, ensure_ascii=False, indent=2)
            state["urls"][canonical] = {"fingerprint": fingerprint, "file": md_path}
            state["hashes"][fingerprint] = canonical
            created.append({"url": canonical, "file": md_path, "metadata": side,
                            "title": record["title"]})
            time.sleep(delay)
        except Exception as exc:  # noqa: BLE001
            failures.append({"url": entry.get("url"), "error": "%s: %s" % (type(exc).__name__, str(exc)[:200])})
    _save_state(state_root, state)
    # best-effort append-only log
    log = os.path.join(state_root, "feed_log.jsonl")
    os.makedirs(state_root, exist_ok=True)
    with open(log, "a", encoding="utf-8") as fh:
        fh.write(json.dumps({"feed": url, "started": started, "elapsed_s": round(time.time() - started, 3),
                             "created": len(created), "skipped": len(skipped),
                             "failed": len(failures)}, ensure_ascii=False) + "\n")
    return {"feed": url, "feed_title": feed["title"], "created": created,
            "skipped": skipped, "failures": failures, "elapsed_s": round(time.time() - started, 3)}


def ingest_collected(conn, metadata_path: str, storage_root: str, *,
                     project_id: str, actor: str = "feed") -> Dict[str, Any]:
    """Register a collected article through existing Source + Document + Chunk."""
    from .ingest import ExternalId, SourceSpec, ingest
    from .project_sources import bind_source
    import hashlib
    with open(metadata_path, encoding="utf-8") as fh:
        meta = json.load(fh)
    article_path = metadata_path[:-5] + ".md" if metadata_path.endswith(".json") else metadata_path
    if not os.path.exists(article_path):
        raise FeedError("INBOX article 文件不存在")
    text = open(article_path, encoding="utf-8").read()
    spec = SourceSpec(kind="news", title=meta.get("title") or os.path.basename(article_path),
                      language="other", access="public",
                      external_ids=[ExternalId("url", meta["url"])])
    result = ingest(conn, storage_root, article_path, spec, actor=actor)
    source_id = result["source_id"]
    bind_source(conn, project_id, source_id, actor=actor)
    source_file_id = result["source_file_id"]
    sha = conn.execute("SELECT sha256 FROM source_files WHERE id=%s", (source_file_id,)).fetchone()[0]
    with conn.transaction():
        run_id = str(conn.execute("""INSERT INTO parsing_runs
            (source_file_id,task_id,parser,parser_version,params,params_sha256,status,started_at,created_by)
            VALUES (%s,NULL,'manual','feed-1',%s,%s,'running',now(),%s) RETURNING id""",
            (source_file_id, json.dumps({"feed": meta.get("url")}),
             hashlib.sha256(("feed:" + sha).encode()).hexdigest(), actor)).fetchone()[0])
        version = conn.execute("SELECT coalesce(max(version),0)+1 FROM documents WHERE source_file_id=%s",
                               (source_file_id,)).fetchone()[0]
        conn.execute("UPDATE documents SET is_current=false WHERE source_file_id=%s AND is_current",
                     (source_file_id,))
        doc = str(conn.execute("""INSERT INTO documents
            (source_id,source_file_id,parsing_run_id,version,is_current,kind,parser,
             parser_version,file_sha256,page_count,language,status,access)
            VALUES (%s,%s,%s,%s,true,'manual','manual','feed-1',%s,1,'other','parsed','public')
            RETURNING id""", (source_id, source_file_id, run_id, version, sha)).fetchone()[0])
        conn.execute("""INSERT INTO chunks
            (document_id,ordinal,kind,body,char_start,char_end,page_start,page_end,locator,
             checksum,obj_type,ranges,structure_status)
            VALUES (%s,0,'paragraph',%s,0,%s,1,1,'p.1',%s,'body_text',%s,'confirmed')""",
            (doc, text, len(text), hashlib.sha256(text.encode()).hexdigest(),
             json.dumps([[0, len(text)]])))
        conn.execute("UPDATE parsing_runs SET status='succeeded',finished_at=now() WHERE id=%s", (run_id,))
    return {"source_id": source_id, "source_file_id": source_file_id,
            "document_id": doc, "chunk_count": 1, "title": spec.title,
            "url": meta.get("url")}


def _feeds_config(root: str) -> str:
    return os.path.join(root, "feeds.json")


def add_feed(root: str, url: str, *, project_id: str, title: str = "") -> Dict[str, Any]:
    validate_url(url)
    os.makedirs(root, exist_ok=True)
    path = _feeds_config(root)
    data = {"feeds": []}
    if os.path.exists(path):
        with open(path, encoding="utf-8") as fh:
            data = json.load(fh)
    for f in data["feeds"]:
        if f["url"] == url:
            return f
    item = {"url": url, "project_id": project_id, "title": title,
            "added_at": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()),
            "interval_seconds": 3600, "enabled": True, "next_due": 0,
            "last_polled": None, "last_status": "never", "last_error": None,
            "failure_count": 0}
    data["feeds"].append(item)
    tmp = path + ".tmp." + uuid.uuid4().hex
    with open(tmp, "w", encoding="utf-8") as fh:
        json.dump(data, fh, ensure_ascii=False, indent=2); fh.flush(); os.fsync(fh.fileno())
    os.replace(tmp, path)
    return item


def list_feeds(root: str) -> List[Dict[str, Any]]:
    path = _feeds_config(root)
    if not os.path.exists(path):
        return []
    with open(path, encoding="utf-8") as fh:
        return json.load(fh).get("feeds", [])


def poll_all(root: str, inbox_dir: str, *, limit: int = 20,
             project_id: Optional[str] = None) -> List[Dict[str, Any]]:
    out = []
    for f in list_feeds(root):
        if project_id and f.get("project_id") != project_id:
            continue
        try:
            out.append(collect_feed(f["url"], inbox_dir, root, limit=limit))
        except Exception as exc:  # noqa: BLE001
            out.append({"feed": f["url"], "created": [], "skipped": [],
                        "failures": [{"error": "%s: %s" % (type(exc).__name__, exc)}]})
    return out
