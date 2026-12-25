#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""把 V5 这一套在砚台里的配置灌进砚台库（幂等）。

读同目录的 seed_v5.json：
  - 部门：销售部 / 人事行政部 / 总经办
  - 四个演示账号：demo_sales(朱洋) / demo_hr(钟亮) / demo_rd(研发演示) / demo_boss(孟霖, superadmin)
    · 账号不存在 → 用种子里的密码（argon2 哈希）创建
    · 已存在 → 只更新显示名/角色/部门，不改密码
  - 智能体 v5「V5 数据助手」：system_prompt（13 工具版）+ mcps:["v5-data"] + max_tool_calls=12
  - MCP 服务器 v5-data：http://host.docker.internal:8771/mcp，auth_mode=delegation，
    鉴权头 X-V5-Token = --mcp-token（要和 v5 仓库 .env 的 V5_MCP_TOKEN / ~/.v5_mcp_token 一样）

用法（在 platform 目录，砚台已 init 且 docker compose up 起来之后）：
    pip install argon2-cffi psycopg2-binary
    python scripts/seed_v5.py --mcp-token <token>
    python scripts/seed_v5.py --mcp-token <token> --dry-run      # 只看会改什么，不提交

库连接默认读 platform/.env 的 POSTGRES_PASSWORD / YUXI_POSTGRES_PORT；也可 --pg-host/--pg-port/--pg-password。
"""
from __future__ import annotations

import argparse
import json
import os
import sys
from pathlib import Path

HERE = Path(__file__).resolve().parent
ROOT = HERE.parent


def _load_env() -> None:
    p = ROOT / ".env"
    if not p.exists():
        return
    data = p.read_bytes()
    text = None
    for enc in ("utf-8-sig", "gbk", "latin-1"):
        try:
            text = data.decode(enc)
            break
        except UnicodeDecodeError:
            continue
    if text is None:
        return
    for raw in text.splitlines():
        line = raw.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        k, v = line.split("=", 1)
        os.environ.setdefault(k.strip(), v.strip().strip('"').strip("'"))


def main() -> int:
    _load_env()
    ap = argparse.ArgumentParser()
    ap.add_argument("--mcp-token", default=os.environ.get("V5_MCP_TOKEN", ""), help="X-V5-Token，和 v5 .env 的 V5_MCP_TOKEN 一致")
    ap.add_argument("--password", default="", help="三个账号的统一初始密码（只对新建账号生效；不传就用 seed_v5.json 里的）")
    ap.add_argument("--pg-host", default=os.environ.get("YUXI_PG_HOST", "127.0.0.1"))
    ap.add_argument("--pg-port", type=int, default=int(os.environ.get("YUXI_POSTGRES_PORT", "5433")))
    ap.add_argument("--pg-db", default=os.environ.get("YUXI_PG_DB", "yuxi"))
    ap.add_argument("--pg-user", default=os.environ.get("POSTGRES_USER", "postgres"))
    ap.add_argument("--pg-password", default=os.environ.get("POSTGRES_PASSWORD", ""))
    ap.add_argument("--dry-run", action="store_true")
    args = ap.parse_args()

    if not args.mcp_token:
        print("缺少 --mcp-token（要和 v5 仓库 .env 的 V5_MCP_TOKEN 一样）", file=sys.stderr)
        return 1
    try:
        import psycopg2
        from psycopg2.extras import Json
        from argon2 import PasswordHasher
    except ImportError as e:
        print("缺依赖：%s；先 pip install argon2-cffi psycopg2-binary" % e, file=sys.stderr)
        return 1

    seed = json.loads((HERE / "seed_v5.json").read_text(encoding="utf-8"))
    conn = psycopg2.connect(dbname=args.pg_db, user=args.pg_user, host=args.pg_host,
                            port=args.pg_port, password=args.pg_password or None)
    cur = conn.cursor()
    ph = PasswordHasher()

    # 1) 部门
    dept_ids: dict[str, int] = {}
    for name in seed["departments"]:
        cur.execute("SELECT id FROM departments WHERE name=%s ORDER BY id LIMIT 1", (name,))
        row = cur.fetchone()
        if row:
            dept_ids[name] = row[0]
            print("= department", name, row[0])
        else:
            cur.execute("INSERT INTO departments (name, created_at) VALUES (%s, now()) RETURNING id", (name,))
            dept_ids[name] = cur.fetchone()[0]
            print("+ department", name, dept_ids[name])

    # 2) 账号
    for u in seed["users"]:
        uid = u["uid"]
        dept_id = dept_ids.get(u.get("department") or "")
        cur.execute("SELECT id FROM users WHERE uid=%s", (uid,))
        row = cur.fetchone()
        if row:
            cur.execute(
                "UPDATE users SET username=%s, role=%s, department_id=%s, is_deleted=0 WHERE id=%s",
                (u["username"], u["role"], dept_id, row[0]),
            )
            print("= user", uid, u["username"], "（已存在，只更新显示名/角色/部门，不改密码）")
        else:
            pw = args.password or u.get("password") or "Demo12345"
            cur.execute(
                "INSERT INTO users (username, uid, password_hash, role, user_kind, department_id,"
                " login_failed_count, is_deleted, created_at)"
                " VALUES (%s,%s,%s,%s,'human',%s,0,0,now())",
                (u["username"], uid, ph.hash(pw), u["role"], dept_id),
            )
            print("+ user", uid, u["username"], u["role"], "dept=%s" % u.get("department"))

    # 3) 智能体 v5
    a = seed["agent"]
    cur.execute("SELECT id FROM agents WHERE slug=%s", (a["slug"],))
    row = cur.fetchone()
    if row:
        cur.execute(
            "UPDATE agents SET backend_id=%s, name=%s, description=%s, config_json=%s, share_config=%s,"
            " visibility=%s, is_builtin=%s, is_default=%s, updated_by=%s, updated_at=now() WHERE id=%s",
            (a["backend_id"], a["name"], a.get("description"), Json(a["config_json"]), Json(a["share_config"]),
             a["visibility"], bool(a.get("is_builtin")), bool(a.get("is_default")), "demo_boss", row[0]),
        )
        print("= agent", a["slug"], "（已存在，更新提示词/配置）")
    else:
        cur.execute(
            "INSERT INTO agents (slug, backend_id, name, description, pics, config_json, share_config,"
            " visibility, is_builtin, is_default, created_by, updated_by, created_at, updated_at)"
            " VALUES (%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,now(),now())",
            (a["slug"], a["backend_id"], a["name"], a.get("description"), Json(a.get("pics") or []),
             Json(a["config_json"]), Json(a["share_config"]), a["visibility"],
             bool(a.get("is_builtin")), bool(a.get("is_default")), "demo_boss", "demo_boss"),
        )
        print("+ agent", a["slug"])

    # 4) MCP 服务器 v5-data
    m = seed["mcp_server"]
    headers = {"X-V5-Token": args.mcp_token}
    cur.execute("SELECT id FROM mcp_servers WHERE slug=%s", (m["slug"],))
    row = cur.fetchone()
    if row:
        cur.execute(
            "UPDATE mcp_servers SET name=%s, description=%s, transport=%s, url=%s, headers=%s, timeout=%s,"
            " sse_read_timeout=%s, auth_mode=%s, enabled=%s, disabled_tools=%s, updated_by=%s, updated_at=now()"
            " WHERE id=%s",
            (m["name"], m.get("description"), m["transport"], m["url"], Json(headers), m.get("timeout"),
             m.get("sse_read_timeout"), m["auth_mode"], 1 if m.get("enabled", True) else 0,
             Json(m.get("disabled_tools") or []), "demo_boss", row[0]),
        )
        print("= mcp_server", m["slug"], "（已存在，更新 url/header）")
    else:
        cur.execute(
            "INSERT INTO mcp_servers (slug, name, description, transport, url, headers, timeout, sse_read_timeout,"
            " auth_mode, enabled, disabled_tools, created_by, updated_by, created_at, updated_at)"
            " VALUES (%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,now(),now())",
            (m["slug"], m["name"], m.get("description"), m["transport"], m["url"], Json(headers),
             m.get("timeout"), m.get("sse_read_timeout"), m["auth_mode"], 1 if m.get("enabled", True) else 0,
             Json(m.get("disabled_tools") or []), "demo_boss", "demo_boss"),
        )
        print("+ mcp_server", m["slug"])

    if args.dry_run:
        conn.rollback()
        print("dry-run：已回滚，未写入")
    else:
        conn.commit()
        print("done：砚台配置已写入（重启 yuxi-api-1 / yuxi-worker-1 让智能体配置生效）")
    conn.close()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
