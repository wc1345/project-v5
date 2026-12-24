# -*- coding: utf-8 -*-
"""本地账号：密码登录、JWT 签发/验签、用户/部门读取（2026-12-24 从砚台搬出）。

表在 v5 PG 里：
  app_user       (uid 主键=登录标识, username 显示名, password_hash argon2, role, department_id, is_deleted, ...)
  app_department (id, name)

连接走 V5_PG_*（环境变量优先，其次 platform/.env；默认 127.0.0.1:5432 / 库 v5 / 用户 postgres）。
JWT 用 V5_JWT_SECRET（platform/.env），HS256，默认 7 天（V5_JWT_TTL_HOURS）。
"""
from __future__ import annotations

import datetime as dt
import os

import jwt

from . import scenario as S

JWT_ALG = "HS256"
JWT_ISSUER = "v5-experience"
JWT_AUD = "v5-web"


def _setting(key: str, default: str = "") -> str:
    """环境变量优先，其次 platform/.env。"""
    v = os.environ.get(key)
    if v is not None and str(v).strip() != "":
        return str(v).strip()
    try:
        return str(S._platform_env().get(key) or default).strip()
    except Exception:  # noqa: BLE001
        return default


def v5_pg_kw() -> dict:
    """v5 PG 连接参数（server / plan_graph / auth 共用一份口径）。"""
    kw = {
        "dbname": _setting("V5_PG_DB", "v5"),
        "user": _setting("V5_PG_USER", "postgres"),
        "host": _setting("V5_PG_HOST", "127.0.0.1"),
        "port": int(_setting("V5_PG_PORT", "5432")),
    }
    pwd = _setting("V5_PG_PASSWORD", "")
    if pwd:
        kw["password"] = pwd
    return kw


def v5_connect(connect_timeout: int = 3, **opt):
    import psycopg2
    return psycopg2.connect(connect_timeout=connect_timeout, **v5_pg_kw(), **opt)


def get_user(uid: str) -> dict | None:
    """按 uid 取一个未删除账号（带部门名）。查不到返回 None。"""
    uid = str(uid or "").strip()
    if not uid:
        return None
    try:
        conn = v5_connect(options="-c statement_timeout=5000")
    except Exception:  # noqa: BLE001
        return None
    try:
        with conn.cursor() as cur:
            cur.execute(
                "SELECT u.uid, u.username, u.role, u.department_id, coalesce(d.name,'') AS department_name, "
                "u.password_hash, u.is_deleted FROM app_user u "
                "LEFT JOIN app_department d ON d.id = u.department_id WHERE u.uid = %s",
                (uid,),
            )
            row = cur.fetchone()
        if not row or int(row[6] or 0) != 0:
            return None
        return {
            "uid": str(row[0]),
            "username": str(row[1] or ""),
            "role": str(row[2] or "user"),
            "department_id": row[3],
            "department_name": str(row[4] or ""),
            "password_hash": str(row[5] or ""),
        }
    finally:
        conn.close()


def verify_login(identifier: str, password: str) -> dict | None:
    """uid + 密码校验通过返回用户（不含 password_hash），否则 None。"""
    from argon2 import PasswordHasher
    from argon2.exceptions import InvalidHash, VerificationError, VerifyMismatchError

    identifier = str(identifier or "").strip()
    if not identifier or not password:
        return None
    u = get_user(identifier)
    if not u:
        return None
    try:
        PasswordHasher().verify(u["password_hash"], str(password))
    except (InvalidHash, VerifyMismatchError, VerificationError):
        return None
    u.pop("password_hash", None)
    return u


def _jwt_secret() -> str:
    return _setting("V5_JWT_SECRET", "")


def ready() -> bool:
    """健康探针用：JWT 密钥配了 + app_user 表能查。"""
    if not _jwt_secret():
        return False
    try:
        conn = v5_connect(options="-c statement_timeout=3000")
        try:
            with conn.cursor() as cur:
                cur.execute("select 1 from app_user limit 1")
                cur.fetchone()
        finally:
            conn.close()
        return True
    except Exception:  # noqa: BLE001
        return False


def make_token(user: dict) -> str:
    """签发本地 token（sub = uid）。"""
    secret = _jwt_secret()
    if not secret:
        raise ValueError("V5_JWT_SECRET 未配置")
    ttl_h = float(_setting("V5_JWT_TTL_HOURS", "168") or 168)
    now = dt.datetime.now(dt.timezone.utc)
    payload = {
        "sub": str(user["uid"]),
        "uid": str(user["uid"]),
        "iat": now,
        "exp": now + dt.timedelta(hours=ttl_h),
        "iss": JWT_ISSUER,
        "aud": JWT_AUD,
    }
    return jwt.encode(payload, secret, algorithm=JWT_ALG)


def user_from_token(token: str) -> dict | None:
    """验本地 token → 用户行（现查库：账号被删/停用立刻失效）。失败返回 None。"""
    secret = _jwt_secret()
    if not secret or not token:
        return None
    try:
        claims = jwt.decode(token, secret, algorithms=[JWT_ALG], issuer=JWT_ISSUER, audience=JWT_AUD)
    except Exception:  # noqa: BLE001
        return None
    uid = str(claims.get("sub") or claims.get("uid") or "").strip()
    if not uid:
        return None
    u = get_user(uid)
    if u:
        u.pop("password_hash", None)
    return u
