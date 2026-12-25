# -*- coding: utf-8 -*-
"""建号（真实域）：identity dict → app_user + 权限 + real_accounts（+ 可选 real_employee）+ agent。

- identity 从哪来都行：real_employee 行、HR 库 adapter、单独使用时用户自己填。
  字段：{uid, name, department, departments?, position?, level?, roles?, employee_id?, manager_id?}
- 一个事务建账号/权限/组织行；完了按身份套「角色模板」生成 agent_profile.persona。
- 现有 real_org.ensure_accounts() 也走同一条 agent 生成（agent_roles.ensure_agent_profile）。
"""

from __future__ import annotations

from . import auth, agent_roles

EXTRA_DDL = """
CREATE TABLE IF NOT EXISTS real_permission_defs (
  perm text PRIMARY KEY, description text NOT NULL
);
CREATE TABLE IF NOT EXISTS real_permission_scopes (
  perm text NOT NULL, scope text NOT NULL, PRIMARY KEY (perm, scope)
);
CREATE TABLE IF NOT EXISTS real_accounts (
  uid text PRIMARY KEY, username text UNIQUE NOT NULL, display_name text NOT NULL,
  dept text, position text, level_band text, is_head boolean DEFAULT false,
  is_supervisor boolean DEFAULT false, governance_roles text, source_doc text,
  status text NOT NULL DEFAULT 'active'
);
CREATE TABLE IF NOT EXISTS real_user_permissions (
  uid text NOT NULL, perm text NOT NULL, granted_at timestamptz NOT NULL DEFAULT now(),
  PRIMARY KEY (uid, perm)
);
CREATE TABLE IF NOT EXISTS real_employee (
  employee_id text PRIMARY KEY,
  uid text UNIQUE,
  display_name text NOT NULL,
  real_name text NOT NULL,
  department text NOT NULL,
  departments text[] NOT NULL DEFAULT '{}',
  position text,
  level text,
  manager_id text,
  roles text[] NOT NULL DEFAULT '{}',
  status text NOT NULL DEFAULT '在职'
);
"""


def _norm(identity: dict) -> dict:
    d = dict(identity or {})
    uid = str(d.get("uid") or "").strip()
    name = str(d.get("name") or d.get("display_name") or uid).strip()
    dept = str(d.get("department") or d.get("dept") or "").strip()
    depts = d.get("departments") or ([dept] if dept else [])
    pos = str(d.get("position") or "").strip()
    level = str(d.get("level") or "").strip()
    if not level:
        level = "经理及以上" if (pos in ("总经理", "部长", "首席科学家", "技术顾问") or "首席" in pos) else "员工"
    roles = list(d.get("roles") or [])
    return {"uid": uid, "name": name, "department": dept, "departments": [str(x) for x in depts],
            "position": pos, "level": level, "roles": [str(x) for x in roles],
            "employee_id": str(d.get("employee_id") or d.get("employeeId") or "").strip(),
            "manager_id": str(d.get("manager_id") or d.get("managerId") or "").strip()}


def provision_account(identity: dict, password: str = "Demo12345",
                      perms: tuple[str, ...] = ("data:real",), with_employee: bool = False) -> dict:
    """建一个真实域账号，并自动建它的 agent（persona 由身份模板生成）。幂等。"""
    ident = _norm(identity)
    uid = ident["uid"]
    if not uid:
        return {"error": "缺少 uid"}
    name = ident["name"] or uid
    dept = ident["department"]

    auth.ensure_real_auth_schema()
    from . import agent as AG
    AG.ensure_schema()

    conn = auth.real_v5_connect(options="-c statement_timeout=15000")
    try:
        with conn.cursor() as cur:
            cur.execute(EXTRA_DDL)
            # 部门
            dept_id = None
            if dept:
                cur.execute("SELECT id FROM app_department WHERE name=%s ORDER BY id LIMIT 1", (dept,))
                r = cur.fetchone()
                if r:
                    dept_id = int(r[0])
                else:
                    cur.execute("SELECT coalesce(max(id),0)+1 FROM app_department")
                    nid = int(cur.fetchone()[0])
                    cur.execute("INSERT INTO app_department (id, name) VALUES (%s,%s)", (nid, dept))
                    dept_id = nid
            # app_user
            cur.execute("SELECT 1 FROM app_user WHERE uid=%s", (uid,))
            existed = cur.fetchone() is not None
            if existed:
                cur.execute("UPDATE app_user SET username=%s, department_id=%s, is_deleted=0 WHERE uid=%s",
                            (name, dept_id, uid))
            else:
                from argon2 import PasswordHasher
                cur.execute(
                    "INSERT INTO app_user (uid, username, password_hash, role, department_id, is_deleted) "
                    "VALUES (%s,%s,%s,'user',%s,0)",
                    (uid, name, PasswordHasher().hash(password), dept_id))
            # real_accounts + 权限
            cur.execute(
                """INSERT INTO real_accounts
                   (uid, username, display_name, dept, position, level_band, is_head, is_supervisor,
                    governance_roles, source_doc, status)
                   VALUES (%s,%s,%s,%s,%s,%s,%s,%s,%s,'account_provision','active')
                   ON CONFLICT (uid) DO UPDATE SET username=EXCLUDED.username,
                     display_name=EXCLUDED.display_name, dept=EXCLUDED.dept, position=EXCLUDED.position,
                     level_band=EXCLUDED.level_band, is_head=EXCLUDED.is_head,
                     is_supervisor=EXCLUDED.is_supervisor, governance_roles=EXCLUDED.governance_roles,
                     status='active'""",
                (uid, uid, name, dept, ident["position"], ident["level"],
                 bool(ident["position"] in ("总经理", "部长") or "部长" in ident["position"]),
                 bool("监事" in ident["roles"]), ",".join(ident["roles"])))
            cur.execute("INSERT INTO real_permission_defs (perm, description) VALUES ('data:real', "
                        "'真实企业数据域') ON CONFLICT (perm) DO NOTHING")
            cur.execute("INSERT INTO real_permission_scopes (perm, scope) VALUES ('data:real','real') "
                        "ON CONFLICT (perm, scope) DO NOTHING")
            for p in perms:
                cur.execute("INSERT INTO real_user_permissions (uid, perm) VALUES (%s,%s) "
                            "ON CONFLICT (uid, perm) DO NOTHING", (uid, p))
            # 可选：同时建员工行（单人/新员工用；公司场景由 HR/组织库同步来）
            if with_employee:
                emp = ident["employee_id"] or f"U-{uid}"
                cur.execute(
                    """INSERT INTO real_employee
                       (employee_id, uid, display_name, real_name, department, departments, position,
                        level, manager_id, roles, status)
                       VALUES (%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,'在职')
                       ON CONFLICT (employee_id) DO UPDATE SET uid=EXCLUDED.uid,
                         display_name=EXCLUDED.display_name, department=EXCLUDED.department,
                         departments=EXCLUDED.departments, position=EXCLUDED.position,
                         level=EXCLUDED.level, manager_id=EXCLUDED.manager_id, roles=EXCLUDED.roles,
                         status='在职'""",
                    (emp, uid, name, name, dept or "未分组", ident["departments"] or ([dept] if dept else []),
                     ident["position"], ident["level"], ident["manager_id"] or None, ident["roles"]))
            # 审计
            try:
                cur.execute(
                    "INSERT INTO audit_log (actor, action, target, allowed, reason, domain) "
                    "VALUES (%s,'account.create',%s,true,%s,'real')",
                    ("provision", uid, f"建号：{name}（{dept}·{ident['position']}）"))
            except Exception:  # noqa: BLE001
                conn.rollback()
                raise
        conn.commit()
    except Exception:
        conn.rollback()
        raise
    finally:
        conn.close()

    ident_for_roles = {"uid": uid, "name": name, "department": dept,
                       "departments": ident["departments"], "position": ident["position"],
                       "level": ident["level"], "roles": ident["roles"]}
    agent = agent_roles.ensure_agent_profile(uid, ident_for_roles)
    return {"ok": True, "uid": uid, "name": name, "created": not existed,
            "agent": agent, "permissions": list(perms)}
