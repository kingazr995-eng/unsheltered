"""Local TLS + redirect integration tests for the pinned HTTPS fetch path."""
from __future__ import annotations

import http.server
import os
import ssl
import subprocess
import threading

import pytest


def _run(cmd):
    subprocess.run(cmd, check=True, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)


def _cert(tmp_path, san: str, ca=None, name="server"):
    key = tmp_path / (name + ".key"); pem = tmp_path / (name + ".pem")
    csr = tmp_path / (name + ".csr")
    _run(["openssl", "req", "-newkey", "rsa:2048", "-nodes", "-keyout", str(key),
          "-out", str(csr), "-subj", "/CN=" + name])
    if ca:
        ext = tmp_path / (name + ".ext")
        ext.write_text("subjectAltName=" + san + "\n")
        _run(["openssl", "x509", "-req", "-in", str(csr), "-CA", str(ca[0]),
              "-CAkey", str(ca[1]), "-CAcreateserial", "-out", str(pem), "-days", "1",
              "-extfile", str(ext)])
    else:
        ext = tmp_path / (name + ".ext")
        ext.write_text("subjectAltName=" + san + "\n")
        _run(["openssl", "x509", "-req", "-in", str(csr), "-signkey", str(key),
              "-out", str(pem), "-days", "1", "-extfile", str(ext)])
    return key, pem


def _ca(tmp_path):
    key = tmp_path / "ca.key"; pem = tmp_path / "ca.pem"
    _run(["openssl", "req", "-x509", "-newkey", "rsa:2048", "-nodes",
          "-keyout", str(key), "-out", str(pem), "-days", "1", "-subj", "/CN=TestCA"])
    return pem, key


class _Handler(http.server.BaseHTTPRequestHandler):
    def do_GET(self):
        if self.path == "/redir-private":
            self.send_response(302); self.send_header("Location", "https://10.0.0.1/x"); self.end_headers()
        elif self.path == "/redir-ok":
            self.send_response(302); self.send_header("Location", "/ok"); self.end_headers()
        else:
            body = b"tls-ok"
            self.send_response(200); self.send_header("Content-Length", str(len(body))); self.end_headers()
            self.wfile.write(body)
    def log_message(self, *a): pass


def _server(cert, key):
    srv = http.server.ThreadingHTTPServer(("127.0.0.1", 0), _Handler)
    ctx = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
    ctx.load_cert_chain(str(cert), str(key))
    srv.socket = ctx.wrap_socket(srv.socket, server_side=True)
    t = threading.Thread(target=srv.serve_forever, daemon=True); t.start()
    return srv, t


def test_valid_local_tls_and_redirect_revalidation(tmp_path, monkeypatch):
    from unsheltered.services.feeds import _fetch
    monkeypatch.setenv("UNSHELTERED_ALLOW_LOOPBACK_FETCH", "1")
    ca, cakey = _ca(tmp_path)
    key, cert = _cert(tmp_path, "IP:127.0.0.1", ca=(ca, cakey))
    srv, t = _server(cert, key)
    port = srv.server_port
    try:
        monkeypatch.setenv("UNSHELTERED_TLS_CA_BUNDLE", str(ca))
        assert _fetch("https://127.0.0.1:%d/ok" % port) == b"tls-ok"
        assert _fetch("https://127.0.0.1:%d/redir-ok" % port) == b"tls-ok"
    finally:
        srv.shutdown(); srv.server_close(); t.join(timeout=3)


def test_self_signed_rejected(tmp_path, monkeypatch):
    from unsheltered.services.feeds import _fetch
    monkeypatch.setenv("UNSHELTERED_ALLOW_LOOPBACK_FETCH", "1")
    key, cert = _cert(tmp_path, "IP:127.0.0.1", ca=None)
    srv, t = _server(cert, key)
    try:
        monkeypatch.delenv("UNSHELTERED_TLS_CA_BUNDLE", raising=False); monkeypatch.delenv("SSL_CERT_FILE", raising=False)
        with pytest.raises(ssl.SSLError):
            _fetch("https://127.0.0.1:%d/ok" % srv.server_port)
    finally:
        srv.shutdown(); srv.server_close(); t.join(timeout=3)


def test_hostname_mismatch_rejected(tmp_path, monkeypatch):
    from unsheltered.services.feeds import _fetch
    monkeypatch.setenv("UNSHELTERED_ALLOW_LOOPBACK_FETCH", "1")
    ca, cakey = _ca(tmp_path)
    key, cert = _cert(tmp_path, "DNS:wrong.example", ca=(ca, cakey))
    srv, t = _server(cert, key)
    try:
        monkeypatch.setenv("UNSHELTERED_TLS_CA_BUNDLE", str(ca))
        with pytest.raises(ssl.SSLError):
            _fetch("https://127.0.0.1:%d/ok" % srv.server_port)
    finally:
        srv.shutdown(); srv.server_close(); t.join(timeout=3)


def test_https_redirect_to_private_rejected(tmp_path, monkeypatch):
    from unsheltered.services.feeds import FeedError, _fetch
    monkeypatch.setenv("UNSHELTERED_ALLOW_LOOPBACK_FETCH", "1")
    ca, cakey = _ca(tmp_path)
    key, cert = _cert(tmp_path, "IP:127.0.0.1", ca=(ca, cakey))
    srv, t = _server(cert, key)
    try:
        monkeypatch.setenv("UNSHELTERED_TLS_CA_BUNDLE", str(ca))
        with pytest.raises(FeedError):
            _fetch("https://127.0.0.1:%d/redir-private" % srv.server_port)
    finally:
        srv.shutdown(); srv.server_close(); t.join(timeout=3)
