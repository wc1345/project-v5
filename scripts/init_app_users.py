"""初始化 V5 个人账号表，并给销售部在职员工生成个人账号。

用法（项目根目录）：
    .venv\Scripts\python.exe scripts\init_app_users.py
    .venv\Scripts\python.exe scripts\init_app_users.py --password demo

账号命名：sales_<工号数字>，例如 EMP-0096 -> sales_0096。
脚本幂等；已存在账号不会重置密码，方便后续修改密码后保留。
"""
from __future__ import annotations

import argparse
import base64
import hashlib
import os
import re
import sys
from pathlib import Path

import psycopg2

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from retrieval.tables_v5 import DB_KW  # noqa: E402


def hash_password(password: str, salt: bytes | None = None, iterations: int = 200_000) -> str:
    """PBKDF2-SHA256 密码哈希（原 agent.auth.hash_password，2026-12-23 随 agent/ 废案迁来）。"""
    salt = salt or os.urandom(16)
    digest = hashlib.pbkdf2_hmac("sha256", password.encode("utf-8"), salt, iterations)
    return "pbkdf2_sha256${}${}${}".format(
        iterations,
        base64.b64encode(salt).decode("ascii"),
        base64.b64encode(digest).decode("ascii"),
    )


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--password", default="demo")
    args = parser.parse_args()
    conn = psycopg2.connect(**DB_KW)
    created = 0
    updated = 0
    try:
        with conn.cursor() as cur:
            cur.execute(
                """
                CREATE TABLE IF NOT EXISTS app_user (
                    username text PRIMARY KEY,
                    display_name text NOT NULL,
                    role_key text NOT NULL,
                    employee_id text,
                    password_hash text NOT NULL,
                    status text NOT NULL DEFAULT 'active',
                    created_at timestamptz NOT NULL DEFAULT now()
                )
                """
            )
            cur.execute(
                """
                SELECT employee_id, name
                FROM employee
                WHERE department = '销售部' AND status = '在职'
                ORDER BY employee_id
                """
            )
            employees = cur.fetchall()
            for employee_id, name in employees:
                digits = re.sub(r"\D", "", str(employee_id))
                username = f"sales_{digits}"
                cur.execute(
                    """
                    INSERT INTO app_user
                        (username, display_name, role_key, employee_id, password_hash)
                    VALUES (%s, %s, 'sales', %s, %s)
                    ON CONFLICT (username) DO UPDATE SET
                        display_name = EXCLUDED.display_name,
                        role_key = EXCLUDED.role_key,
                        employee_id = EXCLUDED.employee_id,
                        status = 'active'
                    RETURNING (xmax = 0) AS inserted
                    """,
                    (username, name, employee_id, hash_password(args.password)),
                )
                inserted = cur.fetchone()
                if inserted and inserted[0]:
                    created += 1
                else:
                    updated += 1
        conn.commit()
    finally:
        conn.close()
    print(f"app_user 已就绪：新增 {created}，更新 {updated}。")
    print("个人销售账号示例：sales_0096 / " + args.password + "（登录页用户名可自行填写）")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
