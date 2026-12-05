"""HTTP 传输层（可注入）。

为什么自己定义 Transport 而不是直接用 HTTP 库：
测试需要"真实调用路径 + 假响应"，而不是 mock 掉最终函数。
Adapter 负责构造请求、解析响应；Transport 只负责把字节发出去、把字节拿回来。

本文件用标准库 http.client，不引入新依赖。
关键区分：TransportError.sent 表示**请求是否已完整发出**——
  - 连接建立失败      → sent=False → CONNECTION_ERROR（安全重试）
  - 已发出但读不到响应 → sent=True  → OUTCOME_UNKNOWN（可能已计费，不能当普通失败）
"""
from __future__ import annotations

import http.client
import os
import socket
import ssl
from dataclasses import dataclass, field
from typing import Dict, Mapping, Protocol, Tuple
from urllib.parse import urlsplit


@dataclass(frozen=True)
class HTTPRequest:
    method: str
    url: str
    headers: Tuple[Tuple[str, str], ...]
    body: bytes
    timeout_s: float = 60.0

    def header(self, name: str) -> str:
        lowered = name.lower()
        for key, value in self.headers:
            if key.lower() == lowered:
                return value
        return ""


@dataclass(frozen=True)
class HTTPResponse:
    status_code: int
    body: bytes
    headers: Mapping[str, str] = field(default_factory=dict)


class TransportError(Exception):
    """传输失败。sent 表明请求是否可能已被服务端接收。"""

    def __init__(self, kind: str, sent: bool, message: str) -> None:
        self.kind = kind          # connect | timeout | protocol
        self.sent = sent
        self.safe_message = message[:300]
        super().__init__("%s (sent=%s): %s" % (kind, sent, self.safe_message))


class HTTPTransport(Protocol):
    def send(self, request: HTTPRequest) -> HTTPResponse:  # pragma: no cover - 协议
        ...


class StdlibTransport:
    """标准库实现。只允许 https，拒绝重定向。"""

    def __init__(self, allow_redirects: bool = False) -> None:
        if allow_redirects:
            raise ValueError("本系统不允许自动跟随重定向（会把凭据带到别的地址）")
        self.allow_redirects = False

    def send(self, request: HTTPRequest) -> HTTPResponse:
        # 真实 Provider 必须显式授权；测试/普通默认路径在发送前阻断。
        if os.environ.get("UNSHELTERED_TEST_MODE") == "1":
            raise TransportError("provider_blocked", False,
                                  "测试模式禁止真实 Provider 网络请求")
        if os.environ.get("UNSHELTERED_ALLOW_REAL_PROVIDER") != "1":
            raise TransportError("provider_blocked", False,
                                  "未显式授权真实 Provider；设置 UNSHELTERED_ALLOW_REAL_PROVIDER=1")
        parts = urlsplit(request.url)
        if parts.scheme != "https":
            raise TransportError("connect", False, "只允许 https 出站请求")
        if not parts.hostname:
            raise TransportError("connect", False, "URL 缺少主机名")

        port = parts.port or 443
        path = parts.path or "/"
        if parts.query:
            path = "%s?%s" % (path, parts.query)

        connection = http.client.HTTPSConnection(
            parts.hostname, port, timeout=request.timeout_s,
            context=ssl.create_default_context(),
        )
        try:
            # 阶段 1：建立连接。失败 → 请求确定未发出
            try:
                connection.connect()
            except (socket.timeout, socket.gaierror, OSError, ssl.SSLError) as exc:
                raise TransportError("connect", False, "连接失败：%s" % type(exc).__name__) from None

            # 阶段 2：发送请求。中途失败 → 无法确认是否发出，按"可能已发出"处理
            try:
                connection.request(request.method, path, body=request.body,
                                   headers=dict(request.headers))
            except (socket.timeout, OSError, http.client.HTTPException) as exc:
                raise TransportError("connect", True, "发送中断：%s" % type(exc).__name__) from None

            # 阶段 3：读取响应。此时请求确定已发出
            try:
                raw = connection.getresponse()
                data = raw.read()
            except socket.timeout:
                raise TransportError("timeout", True, "读取响应超时（请求已发出）") from None
            except (ConnectionError, OSError, http.client.HTTPException) as exc:
                raise TransportError("protocol", True, "读取响应失败：%s" % type(exc).__name__) from None

            return HTTPResponse(
                status_code=raw.status,
                body=data,
                headers={k.lower(): v for k, v in raw.getheaders()},
            )
        finally:
            connection.close()


class FakeTransport:
    """测试用：脚本化响应。记录每次调用，用于断言请求构造。

    用法：
        fake = FakeTransport([FakeTransport.json(200, {...})])
        # 或者
        fake = FakeTransport([FakeTransport.raise_error("timeout", sent=True)])
    """

    def __init__(self, scripted) -> None:
        self.scripted = list(scripted)
        self.requests = []

    def send(self, request: HTTPRequest) -> HTTPResponse:
        self.requests.append(request)
        if not self.scripted:
            raise AssertionError("FakeTransport 没有更多脚本化响应")
        item = self.scripted.pop(0)
        if isinstance(item, Exception):
            raise item
        return item

    @staticmethod
    def json(status: int, payload, headers: Dict[str, str] = None) -> HTTPResponse:
        import json as _json

        return HTTPResponse(status_code=status,
                            body=_json.dumps(payload).encode("utf-8"),
                            headers=headers or {"content-type": "application/json"})

    @staticmethod
    def text(status: int, body: str) -> HTTPResponse:
        return HTTPResponse(status_code=status, body=body.encode("utf-8"))

    @staticmethod
    def raise_error(kind: str, sent: bool) -> TransportError:
        return TransportError(kind, sent, "伪造的传输错误")
