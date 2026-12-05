"""用户账号：注册、登录校验、重置密码与删除，账号保存在本地 users.json。"""

import base64
import hashlib
import hmac
import json
import os
import re
from datetime import date
from pathlib import Path

from app.runtime import base_dir

ADMIN_USERNAME = "hongtaoliu"
ADMIN_PASSWORD = "984943019"
USERS_FILE = base_dir() / "users.json"
MIN_PASSWORD = 6
ITERATIONS = 120_000
USERNAME_PATTERN = re.compile(r"^[\w-]{2,20}$")


class UserError(ValueError):
    """账号操作失败（用户名或密码不符合要求）。"""


def _path(path=None):
    return Path(path) if path is not None else Path(USERS_FILE)


def _digest(password, salt):
    return base64.b64encode(
        hashlib.pbkdf2_hmac("sha256", password.encode("utf-8"), salt, ITERATIONS)).decode("ascii")


def load_users(path=None):
    """读取注册用户列表；文件缺失或损坏时返回空列表。"""
    try:
        data = json.loads(_path(path).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return []
    items = data.get("users") if isinstance(data, dict) else data
    if not isinstance(items, list):
        return []
    return [item for item in items if isinstance(item, dict) and item.get("username")]


def _save_users(users, path=None):
    target = _path(path)
    target.parent.mkdir(parents=True, exist_ok=True)
    temp = target.with_name(target.name + ".tmp")
    temp.write_text(json.dumps({"users": users}, ensure_ascii=False, indent=2) + "\n",
                    encoding="utf-8")
    os.replace(temp, target)


def _find(users, username):
    return next((item for item in users if item.get("username") == username), None)


def is_admin(username):
    return username == ADMIN_USERNAME


def exists(username, path=None):
    return is_admin(username) or _find(load_users(path), username) is not None


def authenticate(username, password, path=None):
    """校验用户名与密码；内置超级管理员不依赖 users.json。"""
    username = (username or "").strip()
    if is_admin(username):
        return password == ADMIN_PASSWORD
    user = _find(load_users(path), username)
    if user is None:
        return False
    try:
        salt = base64.b64decode(user.get("salt", ""))
    except ValueError:
        return False
    return hmac.compare_digest(user.get("hash", ""), _digest(password or "", salt))


def register(username, password, path=None):
    """注册普通用户；用户名重复、占用管理员名或格式不符时抛 UserError。"""
    username = (username or "").strip()
    if not USERNAME_PATTERN.match(username):
        raise UserError("用户名需为 2~20 位汉字、字母、数字、下划线或短横线")
    if is_admin(username):
        raise UserError("该用户名为内置超级管理员，不能注册")
    if len(password or "") < MIN_PASSWORD:
        raise UserError(f"密码至少 {MIN_PASSWORD} 位")
    users = load_users(path)
    if _find(users, username) is not None:
        raise UserError("用户名已存在")
    salt = os.urandom(16)
    users.append({"username": username,
                  "salt": base64.b64encode(salt).decode("ascii"),
                  "hash": _digest(password, salt),
                  "created": date.today().isoformat()})
    _save_users(users, path)


def reset_password(username, password, path=None):
    if is_admin(username):
        raise UserError("内置超级管理员密码固定，不能重置")
    if len(password or "") < MIN_PASSWORD:
        raise UserError(f"密码至少 {MIN_PASSWORD} 位")
    users = load_users(path)
    user = _find(users, username)
    if user is None:
        raise UserError("用户不存在")
    salt = os.urandom(16)
    user["salt"] = base64.b64encode(salt).decode("ascii")
    user["hash"] = _digest(password, salt)
    _save_users(users, path)


def delete_user(username, path=None):
    if is_admin(username):
        raise UserError("内置超级管理员不能删除")
    users = load_users(path)
    remaining = [item for item in users if item.get("username") != username]
    if len(remaining) == len(users):
        raise UserError("用户不存在")
    _save_users(remaining, path)


def list_users(path=None):
    """账号列表：内置超级管理员在前，其余按创建先后。"""
    entries = [{"username": ADMIN_USERNAME, "created": "内置", "admin": True}]
    entries.extend({"username": item["username"], "created": item.get("created", ""),
                    "admin": False} for item in load_users(path))
    return entries
