"""G4：本地审核者身份。

当前系统没有 Web 认证层。这里不把任意字符串当人工身份，而是只接受
当前操作系统用户；身份格式固定为 `local:<os_user>`。
这是单用户本地工作台身份，不是多用户认证系统。
"""
from __future__ import annotations

import getpass


class ReviewerIdentityError(RuntimeError):
    pass


def current_reviewer() -> dict:
    user = getpass.getuser().strip()
    if not user:
        raise ReviewerIdentityError("无法解析当前操作系统用户，拒绝审核")
    return {
        "reviewer": "local:" + user,
        "display_name": user,
        "source": "local_os_user",
        "authenticated": True,
    }


def require_reviewer(value: str) -> str:
    """校验外部传入身份必须是当前本地身份，防止任意 reviewer 字符串。"""
    current = current_reviewer()["reviewer"]
    if value != current:
        raise ReviewerIdentityError(
            "reviewer 身份不匹配：当前本地身份为 %s；不接受任意 reviewer 字符串" % current)
    return current
