# -*- coding: utf-8 -*-
"""真实组织（B 方案，12-24 晚定）：real_department / real_employee + 脱敏账号。

- 数据来源：v5_chunks 里 dataset='real' 的《人员名单》块（姓名不入代码/文档，只在库里）。
- uid 按「职能前缀_姓拼音」生成（两个胡分开）：总经理 ceo_jiang、技术部长 tech_du、
  财务/人事部长 fin_hu、运营部长 ops_wu、首席科学家 sci_hu、技术顾问 adv_tian、
  产品经理 pm_xia/pm_zhang/pm_gou、工程师 dev_yu/dev_yang/...；
  登录名（app_user.username）用脱敏展示名（蒋总/胡部长/杜部长/吴部长/余工程师…）。
- 每个真实账号只授 data:real（scope=real → role=real）：只看真实域，不混拟造业务表。
"""
from __future__ import annotations

import re
from datetime import datetime

from . import auth

DDL = """
CREATE TABLE IF NOT EXISTS real_department (
    name text PRIMARY KEY,
    head_emp text,
    note text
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

# 只看「姓」，不写全名：姓 → 拼音（账号 uid 用）
_SURNAME_PY = {"蒋": "jiang", "胡": "hu", "杜": "du", "吴": "wu", "余": "yu", "田": "tian",
               "夏": "xia", "张": "zhang", "苟": "gou", "杨": "yang", "赵": "zhao", "易": "yi",
               "刘": "liu", "万": "wan"}

_MANAGER_LEVEL = {"总经理", "部长", "首席科学家", "技术顾问"}

# 真实组织常用的 app_department（登录界面显示用）
_DEPT_APP = {"总经办": "总经办", "财务部": "财务部", "人事部": "人事部", "运营部": "运营部", "技术部": "技术部"}


def _conn():
    return auth.real_v5_connect(options="-c statement_timeout=10000")


def ensure_schema() -> None:
    conn = _conn()
    try:
        with conn.cursor() as cur:
            cur.execute(DDL)
        conn.commit()
    finally:
        conn.close()


def _parse_roster(text: str) -> dict:
    gov = {}
    for k in ("法人", "执行董事", "监事"):
        m = re.search(k + r"[：:]\s*([^\s\n]+)", text or "")
        if m:
            gov[k] = m.group(1).strip()
    rows = []
    for line in (text or "").splitlines():
        if "|" not in line:
            continue
        parts = [p.strip() for p in line.split("|")]
        if len(parts) >= 3 and parts[0] and parts[0] != "姓名":
            rows.append((parts[0], parts[1], parts[2]))
    return {"gov": gov, "rows": rows}


def _derive(parsed: dict) -> list[dict]:
    """名单 → 员工记录（eid / uid / 脱敏名 / 部门 / 岗位 / 级别 / 上级 eid）。"""
    rows = parsed["rows"]
    gov = parsed["gov"]
    # 先定基础字段
    base: list[dict] = []
    for i, (real, dept_s, pos) in enumerate(rows, 1):
        depts = [d.strip() for d in dept_s.replace("，", "、").split("、") if d.strip()]
        surname = real[0] if real else "某"
        py = _SURNAME_PY.get(surname, "emp")
        if pos == "总经理":
            uid0 = "ceo_" + py
            disp0 = surname + "总"
        elif pos == "部长":
            if any(d in ("财务部", "人事部") for d in depts):
                uid0 = "fin_" + py
            elif "技术部" in depts:
                uid0 = "tech_" + py
            elif "运营部" in depts:
                uid0 = "ops_" + py
            else:
                uid0 = "head_" + py
            disp0 = surname + "部长"
        elif pos == "首席科学家":
            uid0 = "sci_" + py
            disp0 = surname + "首席"
        elif pos == "技术顾问":
            uid0 = "adv_" + py
            disp0 = surname + "顾问"
        elif pos == "产品经理":
            uid0 = "pm_" + py
            disp0 = surname + "经理"
        else:
            uid0 = "dev_" + py
            disp0 = surname + ("工程师" if "工程师" in (pos or "") else (pos or "员工"))
        roles = [k for k, v in gov.items() if v == real]
        base.append({
            "employee_id": f"RE-{i:02d}", "uid": uid0, "display_name": disp0,
            "real_name": real, "department": depts[0] if depts else "", "departments": depts,
            "position": pos, "level": "经理及以上" if pos in _MANAGER_LEVEL else "员工",
            "roles": roles, "status": "在职", "_py": py,
        })
    # uid / display 去重（同姓同岗会撞）
    used_uid, used_disp = {}, {}
    for e in base:
        u = e["uid"]
        if u in used_uid:
            n = 2
            while f"{u}{n}" in used_uid:
                n += 1
            u = f"{u}{n}"
        used_uid[u] = e["employee_id"]
        e["uid"] = u
        d = e["display_name"]
        if d in used_disp:
            n = 2
            while f"{d}{n}" in used_disp:
                n += 1
            d = f"{d}{n}"
        used_disp[d] = e["employee_id"]
        e["display_name"] = d
    # 负责人：总经理；各部门的部长
    top = next((e for e in base if e["position"] == "总经理"), None)
    dept_head: dict[str, str] = {}
    for e in base:
        if e["position"] == "部长":
            for d in e["departments"]:
                dept_head.setdefault(d, e["employee_id"])
    for e in base:
        if e["position"] == "总经理":
            e["manager_id"] = None
        elif e["position"] == "部长":
            e["manager_id"] = top["employee_id"] if top else None
        elif "产品经理" in (e["position"] or ""):
            e["manager_id"] = dept_head.get("运营部") or (top["employee_id"] if top else None)
        elif e["department"] == "总经办":
            e["manager_id"] = top["employee_id"] if top else None
        else:
            e["manager_id"] = dept_head.get(e["department"]) or (top["employee_id"] if top else None)
        if e["manager_id"] == e["employee_id"]:
            e["manager_id"] = None
    return base


def seed_from_docs() -> dict:
    """从 v5_chunks 的《人员名单》块重建 real_department / real_employee。幂等。"""
    ensure_schema()
    conn = _conn()
    try:
        with conn.cursor() as cur:
            cur.execute(
                "SELECT text FROM real_chunks WHERE dataset='real' AND "
                "(source_file LIKE '%人员名单%' OR text LIKE '%执行董事：%') ORDER BY chunk_id LIMIT 1")
            row = cur.fetchone()
            if not row:
                return {"error": "v5_chunks 里找不到人员名单块（dataset='real'）"}
            parsed = _parse_roster(row[0])
            emps = _derive(parsed)
            # 部门表：部门名 → 负责 eid
            dept_head = {}
            for e in emps:
                if e["position"] == "部长":
                    for d in e["departments"]:
                        dept_head.setdefault(d, e["employee_id"])
            if emps:
                top = next((e for e in emps if e["position"] == "总经理"), None)
                dept_head.setdefault("总经办", top["employee_id"] if top else None)
            cur.execute("DELETE FROM real_department")
            for name, head in sorted(dept_head.items()):
                cur.execute("INSERT INTO real_department (name, head_emp) VALUES (%s,%s)", (name, head))
            cur.execute("DELETE FROM real_employee")
            for e in emps:
                cur.execute(
                    "INSERT INTO real_employee (employee_id, uid, display_name, real_name, department, "
                    "departments, position, level, manager_id, roles, status) "
                    "VALUES (%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s)",
                    (e["employee_id"], e["uid"], e["display_name"], e["real_name"], e["department"],
                     e["departments"], e["position"], e["level"], e["manager_id"], e["roles"], e["status"]))
        conn.commit()
        return {"ok": True, "employees": len(emps), "departments": len(dept_head),
                "gov": parsed["gov"]}
    finally:
        conn.close()


def _ensure_app_department(cur, name: str) -> int:
    cur.execute("SELECT id FROM app_department WHERE name=%s ORDER BY id LIMIT 1", (name,))
    r = cur.fetchone()
    if r:
        return int(r[0])
    cur.execute("SELECT coalesce(max(id),0)+1 FROM app_department")
    nid = int(cur.fetchone()[0])
    cur.execute("INSERT INTO app_department (id, name) VALUES (%s,%s)", (nid, name))
    return nid


# 一岗位一个真实演示账号：底层 real_employee 保留 17 人，只给 8 个岗位代表开登录账号
REP_UIDS = (
    "ceo_jiang",  # 蒋总：总经理/执行董事（CEO）
    "tech_du",    # 杜部长：技术部部长/监事
    "dev_yu",     # 余工程师：AI 应用开发工程师代表
    "fin_hu",     # 胡部长：财务部/人事部部长/法人
    "ops_wu",     # 吴部长：运营部部长
    "pm_xia",     # 夏经理：产品经理代表
    "sci_hu",     # 胡首席：首席科学家
    "adv_tian",   # 田顾问：技术顾问
)


# 每账号一个 agent：默认职责（写进 agent_profile.persona；已有非空 persona 不覆盖）
AGENT_PERSONAS = {
    "ceo_jiang": "蒋总（总经理/执行董事）的办事助理：终审各类申请、查制度与组织数据、看全局审批与审计；审批对照制度原文与金额标准讲清依据；不替别的岗位起草或代签。",
    "sci_hu": "胡首席（总经办·首席科学家）的办事助理：与总经理同权可看全部审批与审计、可查真实制度与组织资料；重点看制度依据与风险点，不参与出差/业务审批链。",
    "adv_tian": "田顾问（总经办·技术顾问）的办事助理：只查真实制度与组织资料、答制度问询；不参与出差/业务审批链，不代任何人做审批决定。",
    "fin_hu": "胡部长（财务部/人事部部长、法人）的办事助理：财务与人事归口审核——按真实制度核金额、住宿/伙食标准、票据与审批链；严格按制度口径，不替申请人编数。",
    "ops_wu": "吴部长（运营部·部长）的办事助理：替运营部负责人办本部门相关审批与查询，只看本部门事项；按制度把关，不越权批别的部门。",
    "pm_xia": "夏经理（运营部·产品经理）的办事助理：替产品经理起草会议申请等本人申请单、查制度与本人可查数据；业务由本人确认后再提交。",
    "tech_du": "杜部长（技术部·部长、监事）的办事助理：替技术部负责人审批本部门申请；监事可看全部审批与审计；按制度逐级把关、对照依据。",
    "dev_yu": "余工程师（技术部·AI 应用开发工程师）的办事助理：替申请人办出差申请、差旅报销等本人申请——查制度、算清应报金额、出草稿；本人确认后才提交，不替别人办。",
}


def ensure_accounts(password: str = "Demo12345") -> dict:
    """只给 8 个岗位代表建真实域登录账号（v5_real.app_user / real_accounts / real_user_permissions）。"""
    from argon2 import PasswordHasher   # noqa: PLC0415
    auth.ensure_real_auth_schema()
    # 修正 app_user: 兼容旧库
    ph = PasswordHasher()
    conn = _conn()
    made, had = [], []
    try:
        with conn.cursor() as cur:
            cur.execute(
                "SELECT uid, display_name, department, departments, position, level, roles, status "
                "FROM real_employee WHERE status = '在职' ORDER BY employee_id"
            )
            rows = cur.fetchall()
            cur.execute("DELETE FROM real_user_permissions WHERE perm='data:real'")
            cur.execute("DELETE FROM real_accounts")
            cur.execute("INSERT INTO real_permission_defs (perm, description) VALUES ('data:real', "
                        "'真实企业数据域（独立 PG 库 v5_real，仅真实岗位演示账号可读）') "
                        "ON CONFLICT (perm) DO NOTHING")
            cur.execute("INSERT INTO real_permission_scopes (perm, scope) VALUES ('data:real','real') "
                        "ON CONFLICT (perm, scope) DO NOTHING")
            for uid, disp, dept, depts, pos, level, roles, status in rows:
                if uid not in REP_UIDS:
                    continue
                dept_id = _ensure_app_department(cur, _DEPT_APP.get(dept, dept or "默认部门"))
                cur.execute("SELECT 1 FROM app_user WHERE uid=%s", (uid,))
                if cur.fetchone():
                    had.append(uid)
                    cur.execute("UPDATE app_user SET username=%s, department_id=%s, is_deleted=0 WHERE uid=%s",
                                (disp, dept_id, uid))
                else:
                    cur.execute(
                        "INSERT INTO app_user (uid, username, password_hash, role, department_id, is_deleted) "
                        "VALUES (%s,%s,%s,'user',%s,0)", (uid, disp, ph.hash(password), dept_id))
                    made.append(uid)
                cur.execute("INSERT INTO real_user_permissions (uid, perm) VALUES (%s,'data:real') "
                            "ON CONFLICT (uid, perm) DO NOTHING", (uid,))
                roles_list = list(roles or [])
                cur.execute(
                    """INSERT INTO real_accounts
                       (uid, username, display_name, dept, position, level_band, is_head, is_supervisor,
                        governance_roles, source_doc, status)
                       VALUES (%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s)""",
                    (uid, uid, disp, dept, pos, level,
                     bool(pos and ("部长" in pos or pos == "总经理")),
                     bool("监事" in roles_list), ",".join(roles_list), "人员名单.docx", "active"),
                )
        conn.commit()
    finally:
        conn.close()
    try:
        from . import agent as AG   # noqa: PLC0415
        AG.ensure_schema()          # 给新账号补真实域 agent_profile / approval_* 表
        for _uid in AGENT_PERSONAS:
            AG.get_profile(_uid)    # 没行就建一行
        c2 = _conn()
        try:
            with c2.cursor() as cur:
                for _uid, _txt in AGENT_PERSONAS.items():
                    cur.execute("UPDATE agent_profile SET persona=%s WHERE uid=%s "
                                "AND (persona IS NULL OR btrim(persona)='')", (_txt, _uid))
            c2.commit()
        finally:
            c2.close()
    except Exception:  # noqa: BLE001
        pass
    return {"ok": True, "made": made, "had": had, "employees": len(rows), "representatives": len(made) + len(had)}


# ---------------- 读取（审批/提示用） ----------------

def by_uid(uid: str) -> dict | None:
    conn = _conn()
    try:
        with conn.cursor() as cur:
            cur.execute(
                "SELECT employee_id, uid, display_name, real_name, department, departments, position, "
                "level, manager_id, roles, status FROM real_employee WHERE uid=%s", (str(uid),))
            r = cur.fetchone()
            return _row_dict(r) if r else None
    finally:
        conn.close()


def by_emp(emp: str) -> dict | None:
    conn = _conn()
    try:
        with conn.cursor() as cur:
            cur.execute(
                "SELECT employee_id, uid, display_name, real_name, department, departments, position, "
                "level, manager_id, roles, status FROM real_employee WHERE employee_id=%s", (str(emp),))
            r = cur.fetchone()
            return _row_dict(r) if r else None
    finally:
        conn.close()


def _row_dict(r) -> dict:
    return {"employee_id": r[0], "uid": r[1], "display_name": r[2], "real_name": r[3],
            "department": r[4], "departments": list(r[5] or []), "position": r[6], "level": r[7],
            "manager_id": r[8], "roles": list(r[9] or []), "status": r[10]}


def dept_head(dept: str) -> str | None:
    conn = _conn()
    try:
        with conn.cursor() as cur:
            cur.execute("SELECT head_emp FROM real_department WHERE name=%s", (dept,))
            r = cur.fetchone()
            return r[0] if r else None
    finally:
        conn.close()


def roster_text(limit: int = 40) -> str:
    """脱敏花名册（给 planner 提示：display_name、uid、部门、岗位、级别、上级、角色）。"""
    conn = _conn()
    try:
        with conn.cursor() as cur:
            cur.execute(
                "SELECT employee_id, uid, display_name, department, position, level, manager_id, roles "
                "FROM real_employee ORDER BY employee_id")
            rows = cur.fetchall()
    finally:
        conn.close()
    lines = ["employee_id | uid | 展示名 | 部门 | 岗位 | 级别 | 上级 employee_id | 治理角色"]
    for r in rows[:limit]:
        lines.append(" | ".join([str(r[0]), str(r[1]), str(r[2]), str(r[3]), str(r[4]), str(r[5]),
                                 str(r[6] or ""), ",".join(r[7] or [])]))
    return "\n".join(lines)
