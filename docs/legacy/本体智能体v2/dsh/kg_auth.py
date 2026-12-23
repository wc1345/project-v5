# -*- coding: utf-8 -*-
"""认证层：口令校验、令牌签发与解析。

从 main.py 拆出（单文件 3200 行已到维护极限）。
"""
from __future__ import annotations

import base64
import contextvars
import hashlib
import hmac
import json
import os
import re
import secrets
import sqlite3
import time
import urllib.request
from collections import defaultdict
from datetime import date, datetime
from pathlib import Path
from typing import Any
from pydantic import BaseModel, Field

from .kg_config import ROLE_CONFIG, _CFG_DIR, _load_cfg


def _auth_secret() -> bytes:
    env = os.environ.get("KG_AUTH_SECRET")
    if env:
        return env.encode("utf-8")
    p = _CFG_DIR / ".auth_secret"
    if p.exists():
        return p.read_bytes().strip()
    _CFG_DIR.mkdir(parents=True, exist_ok=True)
    p.write_bytes(secrets.token_hex(32).encode())
    return p.read_bytes().strip()


_SECRET = _auth_secret()
TOKEN_TTL = int(os.environ.get("KG_TOKEN_TTL", "28800"))  # 默认 8 小时


def _b64e(raw: bytes) -> str:
    return base64.urlsafe_b64encode(raw).decode().rstrip("=")


def _b64d(txt: str) -> bytes:
    return base64.urlsafe_b64decode(txt + "=" * (-len(txt) % 4))


def load_users() -> list[dict]:
    """每次登录都重读，改密码/停用立即生效。"""
    return _load_cfg("users.json", {"users": []}).get("users", [])


def verify_password(username: str, password: str) -> dict | None:
    for rec in load_users():
        if rec.get("username") != username:
            continue
        if not rec.get("enabled", True):
            return None
        iters = int(rec.get("iterations", 210_000))
        dk = hashlib.pbkdf2_hmac("sha256", password.encode("utf-8"),
                                 str(rec.get("salt", "")).encode("utf-8"), iters)
        if hmac.compare_digest(dk.hex(), str(rec.get("hash", ""))):
            return rec
        return None
    return None


def issue_token(rec: dict) -> tuple[str, int]:
    now = int(time.time())
    exp = now + TOKEN_TTL
    payload = {"sub": rec["username"], "role": rec["role"],
               "name": rec.get("display", rec["username"]), "iat": now, "exp": exp}
    body = _b64e(json.dumps(payload, ensure_ascii=False, separators=(",", ":")).encode())
    sig = _b64e(hmac.new(_SECRET, body.encode(), hashlib.sha256).digest())
    return f"{body}.{sig}", exp


def parse_token(token: str) -> dict | None:
    try:
        body, sig = token.split(".", 1)
        want = _b64e(hmac.new(_SECRET, body.encode(), hashlib.sha256).digest())
        if not hmac.compare_digest(sig, want):
            return None
        payload = json.loads(_b64d(body))
        if int(payload.get("exp", 0)) < int(time.time()):
            return None
        if payload.get("role") not in ROLE_CONFIG:
            return None
        return payload
    except Exception:
        return None


# 注：current_user 已在前文（请求模型之后）定义，供路由做 Depends 绑定


class LoginRequest(BaseModel):
    username: str
    password: str


# 认证相关的 HTTP 路由在 main.py（本模块只管口令校验与令牌签发）
