"""Local multi-user auth + project ACL foundation.

Not a remote identity provider: users, scrypt password hashes and grants live in
a local JSON file. If the file exists, the web layer can require HTTP Basic auth.
"""
from __future__ import annotations

import hashlib
import hmac
import json
import os
import secrets
import threading
import uuid

ROLES = {"admin": 4, "project_owner": 3, "researcher": 2, "viewer": 1}
ACTIONS = {"read": 1, "write": 2, "admin": 4}
_LOCK = threading.RLock()


class AuthError(RuntimeError):
    pass


def default_path() -> str:
    return os.environ.get("UNSHELTERED_AUTH_FILE", "data/auth/users.json")


def _read(path=None):
    path = path or default_path()
    if not os.path.exists(path):
        return {"users": {}, "grants": {}}
    try:
        with open(path, encoding="utf-8") as fh:
            data = json.load(fh)
    except (OSError, ValueError) as exc:
        raise AuthError("认证文件损坏：%s" % exc) from None
    data.setdefault("users", {}); data.setdefault("grants", {})
    return data


def _write(data, path=None):
    path = path or default_path()
    os.makedirs(os.path.dirname(os.path.abspath(path)), exist_ok=True)
    tmp = path + ".tmp." + uuid.uuid4().hex
    with open(tmp, "w", encoding="utf-8") as fh:
        json.dump(data, fh, ensure_ascii=False, indent=2, sort_keys=True)
        fh.flush(); os.fsync(fh.fileno())
    os.replace(tmp, path)
    os.chmod(path, 0o600)


def hash_password(password: str, salt: str = None) -> dict:
    if not password or len(password) < 8:
        raise AuthError("密码至少 8 位")
    salt = salt or secrets.token_hex(16)
    # Python 3.9 on this host lacks hashlib.scrypt; PBKDF2-HMAC-SHA256 is stdlib
    # and still a password KDF. The algorithm is stored for future migration.
    digest = hashlib.pbkdf2_hmac("sha256", password.encode("utf-8"),
                                 salt.encode("utf-8"), 200000, dklen=32).hex()
    return {"salt": salt, "hash": digest, "algo": "pbkdf2_sha256:200000"}


def create_user(username: str, password: str, role: str = "researcher", path=None) -> dict:
    username = (username or "").strip()
    if not username:
        raise AuthError("username 不能为空")
    if role not in ROLES:
        raise AuthError("非法角色")
    with _LOCK:
        data = _read(path)
        if username in data["users"]:
            raise AuthError("用户已存在")
        data["users"][username] = {"role": role, **hash_password(password),
                                   "active": True}
        _write(data, path)
    return {"username": username, "role": role}


def authenticate(username: str, password: str, path=None):
    data = _read(path)
    user = data["users"].get(username)
    if not user or not user.get("active"):
        return None
    if user.get("algo", "").startswith("pbkdf2_sha256"):
        iterations = int(user["algo"].split(":")[1])
        digest = hashlib.pbkdf2_hmac("sha256", (password or "").encode("utf-8"),
                                     user["salt"].encode("utf-8"),
                                     iterations, dklen=32).hex()
    else:
        digest = hashlib.scrypt((password or "").encode("utf-8"),
                                salt=user["salt"].encode("utf-8"),
                                n=2 ** 14, r=8, p=1, dklen=32).hex()
    if not hmac.compare_digest(digest, user["hash"]):
        return None
    return {"username": username, "role": user["role"]}


def grant_project(actor: str, project_id: str, target_user: str,
                  role: str = "researcher", path=None) -> dict:
    if role not in ROLES or role == "admin":
        raise AuthError("项目授权不能授予 admin")
    data = _read(path)
    a = data["users"].get(actor)
    if not a or a.get("role") != "admin":
        raise AuthError("只有 admin 可以授权")
    if target_user not in data["users"]:
        raise AuthError("目标用户不存在")
    data["grants"].setdefault(target_user, {})[project_id] = role
    _write(data, path)
    return {"user": target_user, "project_id": project_id, "role": role}


def revoke_project(actor: str, project_id: str, target_user: str, path=None) -> None:
    data = _read(path)
    a = data["users"].get(actor)
    if not a or a.get("role") != "admin":
        raise AuthError("只有 admin 可以撤销授权")
    data["grants"].get(target_user, {}).pop(project_id, None)
    _write(data, path)


def role_for(username: str, project_id: str, path=None) -> str:
    data = _read(path)
    user = data["users"].get(username)
    if not user or not user.get("active"):
        return "none"
    if user.get("role") == "admin":
        return "admin"
    return data["grants"].get(username, {}).get(project_id, "none")


def can(username: str, project_id: str, action: str, path=None) -> bool:
    if action not in ACTIONS:
        raise AuthError("非法动作")
    role = role_for(username, project_id, path)
    if role == "none":
        return False
    if role == "admin":
        return True
    if action == "admin":
        return False
    return ROLES.get(role, 0) >= ROLES["viewer"] and (
        action == "read" or ROLES.get(role, 0) >= ROLES["researcher"])


def is_admin(username: str, path=None) -> bool:
    data = _read(path)
    u = data["users"].get(username)
    return bool(u and u.get("active") and u.get("role") == "admin")


def enabled(path=None) -> bool:
    p = path or default_path()
    if not os.path.exists(p):
        return False
    try:
        return bool(_read(p)["users"])
    except AuthError:
        return True


def readable_projects(username: str, projects, path=None):
    return [p for p in projects if can(username, p.get("project_id", ""), "read", path)]
