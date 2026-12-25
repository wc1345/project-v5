# -*- coding: utf-8 -*-
"""统一登录 / JWT / 用户读取（双数据域：真实企业 independent v5_real + 模拟问答 v5）。

- 真实企业域：账号、组织、权限都在独立库 `v5_real`（platform-style app_user/app_department）；
- 模拟问答域：沿用 `v5` 老账号表 app_user（username 主键）与原有权限包；
- token claim `domain` 区分 real / synthetic，服务端按域路由，不默认混用。
"""
from __future__ import annotations

import datetime as dt
import os

import jwt

from . import scenario as S

JWT_ALG = "HS256"
JWT_ISSUER = "v5-experience"
JWT_AUD = "v5-web"

REAL_AUTH_DDL = """
CREATE TABLE IF NOT EXISTS app_department (
    id bigserial PRIMARY KEY,
    name text UNIQUE NOT NULL
);
CREATE TABLE IF NOT EXISTS app_user (
    uid text PRIMARY KEY,
    username text NOT NULL,
    password_hash text NOT NULL,
    role text NOT NULL DEFAULT 'user',
    department_id bigint REFERENCES app_department(id),
    is_deleted int NOT NULL DEFAULT 0,
    created_at timestamptz NOT NULL DEFAULT now()
);
"""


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
    """模拟域 v5 PG 连接参数。"""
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


def real_pg_kw() -> dict:
    """真实企业独立库（默认 v5_real）连接参数。"""
    kw = v5_pg_kw()
    kw["dbname"] = _setting("V5_REAL_PG_DB", "v5_real")
    return kw


def v5_connect(connect_timeout: int = 3, **opt):
    import psycopg2
    return psycopg2.connect(connect_timeout=connect_timeout, **v5_pg_kw(), **opt)


def real_v5_connect(connect_timeout: int = 3, **opt):
    import psycopg2
    return psycopg2.connect(connect_timeout=connect_timeout, **real_pg_kw(), **opt)


def ensure_real_auth_schema() -> None:
    conn = real_v5_connect()
    try:
        with conn.cursor() as cur:
            cur.execute(REAL_AUTH_DDL)
        conn.commit()
    finally:
        conn.close()


def get_real_user(uid: str) -> dict | None:
    uid = str(uid or "").strip()
    if not uid:
        return None
    try:
        conn = real_v5_connect(options="-c statement_timeout=5000")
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
            "username": str(row[1] or row[0]),
            "role": "real",
            "web_role": "real",
            "domain": "real",
            "department_id": row[3],
            "department_name": str(row[4] or ""),
            "password_hash": str(row[5] or ""),
        }
    finally:
        conn.close()


def get_synthetic_user(uid: str) -> dict | None:
    """旧模拟账号表（v5.app_user: username 主键 / display_name / role_key）。"""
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
                "SELECT username, display_name, role_key, employee_id, password_hash, status "
                "FROM app_user WHERE username = %s",
                (uid,),
            )
            row = cur.fetchone()
        if not row or str(row[5] or "active") != "active":
            return None
        role_map = {"boss": "boss", "sales": "sales", "rd": "rd", "admin": "admin", "superadmin": "boss"}
        web_role = role_map.get(str(row[2] or "").lower(), "sales")
        return {
            "uid": str(row[0]),
            "username": str(row[0]),      # 前端按登录名 demo_* 匹配模拟账号
            "display": str(row[1] or row[0]),
            "role": web_role,
            "web_role": web_role,
            "domain": "synthetic",
            "department_id": None,
            "department_name": "",
            "employee_id": row[3],
            "password_hash": str(row[4] or ""),
        }
    finally:
        conn.close()


def get_user(uid: str) -> dict | None:
    """按 uid 查用户（真实域优先；两域 uid 命名空间不重叠）。"""
    uid = str(uid or "").strip()
    if not uid:
        return None
    u = get_real_user(uid)
    if u:
        return u
    return get_synthetic_user(uid)


def _verify_password(password_hash: str, password: str) -> bool:
    """兼容真实域 argon2 与模拟域 pbkdf2_sha256$iterations$salt$digest 两种哈希。"""
    h = str(password_hash or "")
    if not h:
        return False
    if h.startswith("pbkdf2_sha256$"):
        import base64
        import hashlib
        import hmac
        try:
            _, iter_s, salt_b64, digest_b64 = h.split("$", 3)
            salt = base64.b64decode(salt_b64)
            expected = base64.b64decode(digest_b64)
            got = hashlib.pbkdf2_hmac("sha256", str(password).encode("utf-8"), salt, int(iter_s))
            return hmac.compare_digest(got, expected)
        except Exception:  # noqa: BLE001
            return False
    try:
        from argon2 import PasswordHasher
        from argon2.exceptions import InvalidHash, VerificationError, VerifyMismatchError
        PasswordHasher().verify(h, str(password))
        return True
    except (InvalidHash, VerifyMismatchError, VerificationError):
        return False
    except Exception:  # noqa: BLE001
        return False


def verify_login(identifier: str, password: str) -> dict | None:
    """真实企业账号优先（v5_real.app_user.uid），否则模拟问答账号（v5.app_user.username）。"""
    identifier = str(identifier or "").strip()
    if not identifier or not password:
        return None
    candidates = [get_real_user(identifier), get_synthetic_user(identifier)]
    for u in candidates:
        if not u:
            continue
        if not _verify_password(u.get("password_hash") or "", str(password)):
            continue
        u = dict(u)
        u.pop("password_hash", None)
        return u
    return None


def _jwt_secret() -> str:
    return _setting("V5_JWT_SECRET", "")


def ready() -> bool:
    """健康探针用：JWT 密钥配了 + 至少真实认证表可用。"""
    if not _jwt_secret():
        return False
    try:
        conn = real_v5_connect(options="-c statement_timeout=3000")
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
    """签发本地 token（sub = uid，domain 标记数据域）。"""
    secret = _jwt_secret()
    if not secret:
        raise ValueError("V5_JWT_SECRET 未配置")
    ttl_h = float(_setting("V5_JWT_TTL_HOURS", "168") or 168)
    now = dt.datetime.now(dt.timezone.utc)
    payload = {
        "sub": str(user["uid"]),
        "uid": str(user["uid"]),
        "domain": str(user.get("domain") or "synthetic"),
        "iat": now,
        "exp": now + dt.timedelta(hours=ttl_h),
        "iss": JWT_ISSUER,
        "aud": JWT_AUD,
    }
    return jwt.encode(payload, secret, algorithm=JWT_ALG)


def user_from_token(token: str) -> dict | None:
    """验本地 token → 用户行；按 domain 优先查对应域（真实域账号被删/停用立刻失效）。"""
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
    domain = str(claims.get("domain") or "").strip()
    u = get_real_user(uid) if domain == "real" else get_synthetic_user(uid) if domain == "synthetic" else get_user(uid)
    if u:
        u.pop("password_hash", None)
    return u
