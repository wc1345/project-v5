# -*- coding: utf-8 -*-
"""账号的 agent 默认职责（persona）由「身份 dict + 角色模板」生成，不再手写 8 条。

- 身份来源：real_employee（真实组织）/ app_user+app_department（本地外账号）；
  以后的 HR 库 / SSO / 单人自填，只要转成同样的 identity dict 即可。
- 模板：experience/agent_roles.json（roles 文案 + rules 匹配规则，可改配置不改代码）。
- 生成结果写 agent_profile.persona，并标 persona_source='auto'（manual 不覆盖）。
"""
from __future__ import annotations

import json
from pathlib import Path

from . import auth

CFG_FILE = Path(__file__).with_name("agent_roles.json")
_cache: dict = {"mtime": None, "cfg": None}


def load_cfg() -> dict:
    try:
        m = CFG_FILE.stat().st_mtime
        if _cache["cfg"] is not None and _cache["mtime"] == m:
            return _cache["cfg"]
        cfg = json.loads(CFG_FILE.read_text(encoding="utf-8"))
        _cache.update({"mtime": m, "cfg": cfg})
        return cfg
    except Exception:  # noqa: BLE001
        return {"roles": {}, "rules": []}


def identity_of(uid: str) -> dict | None:
    """从 v5_real 现有表取身份：先 real_employee，再 app_user+app_department。"""
    uid = str(uid or "").strip()
    if not uid:
        return None
    try:
        conn = auth.real_v5_connect(options="-c statement_timeout=5000")
    except Exception:  # noqa: BLE001
        return None
    try:
        with conn.cursor() as cur:
            cur.execute(
                "SELECT employee_id, uid, display_name, department, departments, position, level, roles, status "
                "FROM real_employee WHERE uid=%s", (uid,))
            r = cur.fetchone()
            if r:
                return {"uid": r[1], "name": r[2] or r[1], "department": r[3] or "",
                        "departments": list(r[4] or []), "position": r[5] or "", "level": r[6] or "",
                        "roles": list(r[7] or []), "status": r[8] or "在职", "employee_id": r[0]}
            cur.execute("SELECT a.username, d.name FROM app_user a "
                        "LEFT JOIN app_department d ON d.id=a.department_id WHERE a.uid=%s", (uid,))
            r2 = cur.fetchone()
            if r2:
                return {"uid": uid, "name": r2[0] or uid, "department": r2[1] or "",
                        "departments": [r2[1]] if r2[1] else [], "position": "", "level": "", "roles": []}
    except Exception:  # noqa: BLE001
        pass
    finally:
        conn.close()
    return None


def _match(when: dict, identity: dict) -> bool:
    if not when:
        return False
    dept = " ".join([identity.get("department") or ""] + [str(x) for x in (identity.get("departments") or [])])
    pos = str(identity.get("position") or "")
    lvl = str(identity.get("level") or "")
    roles = list(identity.get("roles") or [])
    if "position_has" in when and not any(x in pos for x in (when["position_has"] or [])):
        return False
    if "department_has" in when and not any(x in dept for x in (when["department_has"] or [])):
        return False
    if "level" in when and when["level"] != lvl:
        return False
    if "roles_has" in when and not any(x in roles for x in (when["roles_has"] or [])):
        return False
    return True


def roles_for(identity: dict) -> list[str]:
    cfg = load_cfg()
    out: list[str] = []
    for rule in cfg.get("rules") or []:
        if _match(rule.get("when") or {}, identity):
            for r in rule.get("roles") or []:
                if r not in out:
                    out.append(r)
    return out or ["default"]


def build_persona(identity: dict, roles: list[str] | None = None) -> str:
    cfg = load_cfg()
    rs = roles if roles is not None else roles_for(identity)
    rd = cfg.get("roles") or {}
    name = str(identity.get("name") or identity.get("uid") or "").strip()
    dept = str(identity.get("department") or "").strip()
    pos = str(identity.get("position") or "").strip()
    ctx = {"name": name, "uid": identity.get("uid") or "", "dept": dept, "pos": pos,
           "level": identity.get("level") or "", "gov": "/".join(identity.get("roles") or [])}
    chunks = []
    for r in rs:
        t = str((rd.get(r) or {}).get("persona") or "").strip()
        if t:
            try:
                chunks.append(t.format(**ctx))
            except Exception:  # noqa: BLE001
                chunks.append(t)
    if not chunks:
        chunks = [str((rd.get("default") or {}).get("persona") or "按本人权限查制度与数据、办本人的事。")]
    head = f"「{name}」的办事助理" + (f"（{dept}·{pos}）" if (dept or pos) else "") + "。"
    return head + " ".join(chunks)


def persona_for_uid(uid: str) -> str:
    ident = identity_of(uid)
    return build_persona(ident) if ident else ""


def ensure_agent_profile(uid: str, identity: dict | None = None) -> dict | None:
    """确保这个账号有一个 agent_profile；persona 为 auto（或空）时按模板重新生成。
    persona_source='manual' 的（人改过的）不覆盖。"""
    uid = str(uid or "").strip()
    if not uid:
        return None
    ident = identity or identity_of(uid)
    if not ident:
        return None
    persona = build_persona(ident)
    display = str(ident.get("name") or uid)
    conn = auth.real_v5_connect(options="-c statement_timeout=10000")
    try:
        with conn.cursor() as cur:
            cur.execute("SELECT persona, persona_source FROM agent_profile WHERE uid=%s", (uid,))
            r = cur.fetchone()
            if not r:
                cur.execute(
                    "INSERT INTO agent_profile (uid, display_name, persona, status, persona_source) "
                    "VALUES (%s,%s,%s,'active','auto') ON CONFLICT (uid) DO NOTHING",
                    (uid, display, persona))
            else:
                src = str(r[1] or "auto")
                if src != "manual":
                    cur.execute("UPDATE agent_profile SET persona=%s, persona_source='auto', "
                                "display_name=coalesce(nullif(display_name,''), %s), updated_at=now() "
                                "WHERE uid=%s", (persona, display, uid))
        conn.commit()
    finally:
        conn.close()
    return {"uid": uid, "name": display, "persona": persona, "personaSource": "auto"}
