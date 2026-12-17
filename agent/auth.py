"""V5 个人账号：PBKDF2 密码校验和 app_user 读取。

旧的 demo 角色账号（boss / sales / admin / rd）仍由 server.py 兼容；
这里的 app_user 主要用于绑定 employee_id 的个人账号，例如 sales_0096。
"""
from __future__ import annotations

import base64
import hashlib
import hmac
import os
from typing import Any

import psycopg2

from retrieval.tables_v5 import DB_KW

PBKDF2_ITERATIONS = 200_000


def hash_password(
    password: str,
    salt: bytes | None = None,
    iterations: int = PBKDF2_ITERATIONS,
) -> str:
    salt = salt or os.urandom(16)
    digest = hashlib.pbkdf2_hmac(
        "sha256", password.encode("utf-8"), salt, iterations
    )
    return "pbkdf2_sha256${}${}${}".format(
        iterations,
        base64.b64encode(salt).decode("ascii"),
        base64.b64encode(digest).decode("ascii"),
    )


def verify_password(password: str, stored: str) -> bool:
    try:
        algorithm, iterations, salt_b64, digest_b64 = str(stored).split("$", 3)
        if algorithm != "pbkdf2_sha256":
            return False
        salt = base64.b64decode(salt_b64)
        expected = base64.b64decode(digest_b64)
        actual = hashlib.pbkdf2_hmac(
            "sha256", password.encode("utf-8"), salt, int(iterations)
        )
        return hmac.compare_digest(actual, expected)
    except Exception:
        return False


def get_app_user(username: str) -> dict[str, Any] | None:
    try:
        conn = psycopg2.connect(**DB_KW)
        try:
            with conn.cursor() as cur:
                cur.execute(
                    """
                    SELECT username, display_name, role_key, employee_id,
                           password_hash, status
                    FROM app_user
                    WHERE username = %s
                    """,
                    (username,),
                )
                row = cur.fetchone()
        finally:
            conn.close()
    except psycopg2.Error:
        # 尚未执行 scripts/init_app_users.py 时，旧角色账号仍可登录。
        return None
    if not row:
        return None
    return {
        "username": row[0],
        "display_name": row[1],
        "role_key": row[2],
        "employee_id": row[3] or "",
        "password_hash": row[4],
        "status": row[5],
    }
