# -*- coding: utf-8 -*-
"""每个账号一个 agent（2026-12-24 拆法第一步）：profile、收件箱、可用工具、审批流程表。

表都在 v5 PG（auth.real_v5_connect）：
  agent_profile     每账号一行：display_name（先用账户名称/uid）、persona、allow_tools（附加工具）
  agent_inbox       给这个 agent 的待办/消息（审批待办、以后 agent 互派活）
  approval_request / approval_step / approval_event   审批流程（报销试点，先建着）
"""
from __future__ import annotations

import json
import sys

from . import auth
from . import scenario as S

DDL = """
CREATE TABLE IF NOT EXISTS agent_profile (
    uid text PRIMARY KEY,
    display_name text,
    persona text,
    allow_tools text[],
    status text NOT NULL DEFAULT 'active',
    persona_source text NOT NULL DEFAULT 'auto',
    created_at timestamptz DEFAULT now(),
    updated_at timestamptz DEFAULT now()
);
CREATE TABLE IF NOT EXISTS agent_inbox (
    id bigserial PRIMARY KEY,
    to_uid text NOT NULL,
    from_uid text,
    kind text NOT NULL,
    ref_kind text, ref_id text,
    title text NOT NULL,
    body text,
    payload jsonb,
    status text NOT NULL DEFAULT 'new',
    created_at timestamptz DEFAULT now(), read_at timestamptz, done_at timestamptz
);
CREATE TABLE IF NOT EXISTS approval_request (
    id text PRIMARY KEY,
    kind text NOT NULL DEFAULT 'expense',
    applicant_uid text NOT NULL,
    title text NOT NULL,
    fields jsonb NOT NULL DEFAULT '{}'::jsonb,
    basis jsonb,
    amount numeric,
    status text NOT NULL DEFAULT 'draft',
    created_at timestamptz DEFAULT now(), submitted_at timestamptz, finished_at timestamptz,
    proposed_steps jsonb
);
ALTER TABLE approval_request ADD COLUMN IF NOT EXISTS proposed_steps jsonb;
ALTER TABLE approval_request ADD COLUMN IF NOT EXISTS link_request_id text;
CREATE TABLE IF NOT EXISTS approval_step (
    request_id text NOT NULL REFERENCES approval_request(id),
    seq int NOT NULL,
    approver_uid text,
    approver_emp text,
    role_label text,
    status text NOT NULL DEFAULT 'pending',
    comment text,
    decided_at timestamptz,
    basis jsonb,
    PRIMARY KEY (request_id, seq)
);
ALTER TABLE approval_step ADD COLUMN IF NOT EXISTS basis jsonb;
CREATE TABLE IF NOT EXISTS approval_event (
    id bigserial PRIMARY KEY,
    request_id text,
    at timestamptz DEFAULT now(),
    actor text,
    action text,
    detail text
);
CREATE TABLE IF NOT EXISTS approval_attachment (
    id bigserial PRIMARY KEY,
    request_id text NOT NULL REFERENCES approval_request(id) ON DELETE CASCADE,
    name text NOT NULL,
    kind text,
    added_by text,
    created_at timestamptz NOT NULL DEFAULT now()
);
CREATE TABLE IF NOT EXISTS audit_log (
    id bigserial PRIMARY KEY,
    at timestamptz NOT NULL DEFAULT now(),
    actor text,
    action text,
    target text,
    allowed boolean NOT NULL DEFAULT true,
    reason text,
    domain text NOT NULL DEFAULT 'real'
);
CREATE TABLE IF NOT EXISTS a2a_message (
    id bigserial PRIMARY KEY,
    at timestamptz NOT NULL DEFAULT now(),
    from_uid text,
    to_uid text,
    intent text,
    summary text,
    status text NOT NULL DEFAULT 'delivered',
    domain text NOT NULL DEFAULT 'real'
);
"""

# 哪些工具要什么角色（跟 MCP 里工具自己的权限判断同一口径，这里只是提前从工具表里藏掉）
_TOOL_ROLE_REQUIRED = {"kuzu_query": {"boss"}}


def ensure_schema() -> None:
    conn = auth.real_v5_connect(options="-c statement_timeout=10000")
    try:
        with conn.cursor() as cur:
            cur.execute(DDL)
            cur.execute("ALTER TABLE agent_profile ADD COLUMN IF NOT EXISTS persona_source text NOT NULL DEFAULT 'auto'")
            cur.execute(
                "INSERT INTO agent_profile (uid, display_name) "
                "SELECT u.uid, coalesce(nullif(u.username,''), u.uid) FROM app_user u "
                "LEFT JOIN agent_profile p ON p.uid = u.uid WHERE p.uid IS NULL"
            )
        conn.commit()
    finally:
        conn.close()


def get_profile(uid: str) -> dict:
    """这个账号的 agent profile；没有就先建默认的；persona 空就按身份模板补一句。"""
    uid = str(uid or "").strip()
    ensure_schema()
    persona = None
    conn = auth.real_v5_connect(options="-c statement_timeout=5000")
    try:
        with conn.cursor() as cur:
            cur.execute("SELECT display_name, persona, allow_tools, status FROM agent_profile WHERE uid=%s", (uid,))
            row = cur.fetchone()
            if not row:
                cur.execute("SELECT coalesce(nullif(username,''), uid) FROM app_user WHERE uid=%s", (uid,))
                r2 = cur.fetchone()
                name = r2[0] if r2 else uid
                cur.execute("INSERT INTO agent_profile (uid, display_name) VALUES (%s,%s) ON CONFLICT DO NOTHING",
                            (uid, name))
                conn.commit()
                row = (name, None, None, "active")
            if not str(row[1] or "").strip():
                try:
                    from . import agent_roles
                    ident = agent_roles.identity_of(uid)
                    if ident:
                        persona = agent_roles.build_persona(ident)
                        cur.execute("UPDATE agent_profile SET persona=%s, persona_source='auto', updated_at=now() "
                                    "WHERE uid=%s AND (persona IS NULL OR btrim(persona)='')", (persona, uid))
                        conn.commit()
                except Exception:  # noqa: BLE001
                    pass
    finally:
        conn.close()
    return {"uid": uid, "name": str(row[0] or uid), "persona": str(row[1] or persona or ""),
            "allowTools": list(row[2] or []), "status": row[3] or "active"}


def _scopes(uid: str) -> list[str]:
    """真实域 → ['real']（独立库 real_user_permissions）；模拟域走 v5_user_permissions。"""
    try:
        conn = auth.real_v5_connect(options="-c statement_timeout=5000")
        try:
            with conn.cursor() as cur:
                cur.execute(
                    "SELECT DISTINCT s.scope FROM real_user_permissions up "
                    "JOIN real_permission_scopes s ON s.perm = up.perm WHERE up.uid = %s", (uid,))
                scopes = [r[0] for r in cur.fetchall()]
                if scopes:
                    return scopes
        finally:
            conn.close()
    except Exception:  # noqa: BLE001
        pass
    try:
        conn = auth.v5_connect(options="-c statement_timeout=5000")
        try:
            with conn.cursor() as cur:
                cur.execute(
                    "SELECT DISTINCT s.scope FROM v5_user_permissions up "
                    "JOIN v5_permission_scopes s ON s.perm = up.perm WHERE up.uid = %s", (uid,))
                return [r[0] for r in cur.fetchall()]
        finally:
            conn.close()
    except Exception:  # noqa: BLE001
        return []


def _role_of(uid: str) -> str | None:
    scopes = _scopes(uid)
    try:
        root = str(S._v5_root())
        if root not in sys.path:
            sys.path.insert(0, root)
        from retrieval.actor import role_from_scopes  # noqa: PLC0415
        return role_from_scopes(scopes)
    except Exception:  # noqa: BLE001
        return None


def tool_policy(uid: str) -> dict:
    """工具表按权限提前过滤：返回 {"deny": [...], "extra": [...]}。
    deny = 这个账号的角色不够的工具；extra = agent_profile.allow_tools 里额外给的。"""
    role = _role_of(uid)
    deny = sorted(n for n, need in _TOOL_ROLE_REQUIRED.items() if role not in need)
    try:
        prof = get_profile(uid)
        extra = list(prof.get("allowTools") or [])
    except Exception:  # noqa: BLE001
        extra = []
    return {"deny": deny, "extra": extra}


# ---------------- agent_inbox（待办/消息） ----------------

def list_inbox(uid: str, status: str = "new", limit: int = 50) -> dict:
    status = str(status or "new").strip().lower()
    conn = auth.real_v5_connect(options="-c statement_timeout=5000")
    try:
        with conn.cursor() as cur:
            where, params = "to_uid = %s", [str(uid)]
            if status != "all":
                where += " AND status = %s"
                params.append(status)
            cur.execute(
                "SELECT id, from_uid, kind, ref_kind, ref_id, title, body, payload, status, created_at "
                "FROM agent_inbox WHERE " + where + " ORDER BY created_at DESC, id DESC LIMIT %s",
                (*params, int(limit)),
            )
            items = [{
                "id": r[0], "fromUid": r[1], "kind": r[2], "refKind": r[3], "refId": r[4],
                "title": r[5], "body": r[6], "payload": r[7], "status": r[8],
                "createdAt": r[9].isoformat() if r[9] else None,
            } for r in cur.fetchall()]
            return {"status": status, "items": items}
    finally:
        conn.close()


def inbox_new_count(uid: str) -> int:
    try:
        conn = auth.real_v5_connect(options="-c statement_timeout=5000")
        try:
            with conn.cursor() as cur:
                cur.execute("SELECT count(*) FROM agent_inbox WHERE to_uid=%s AND status='new'", (str(uid),))
                return int(cur.fetchone()[0])
        finally:
            conn.close()
    except Exception:  # noqa: BLE001
        return 0


def add_inbox(to_uid: str, *, from_uid: str | None = None, kind: str = "notice", title: str = "",
              body: str = "", ref_kind: str | None = None, ref_id: str | None = None,
              payload: dict | None = None) -> int | None:
    """往某个账号的 inbox 写一条（审批待办 / 结果通知 / 以后 agent 互派活）。"""
    to_uid = str(to_uid or "").strip()
    if not to_uid:
        return None
    conn = auth.real_v5_connect(options="-c statement_timeout=5000")
    try:
        with conn.cursor() as cur:
            cur.execute(
                "INSERT INTO agent_inbox (to_uid, from_uid, kind, ref_kind, ref_id, title, body, payload) "
                "VALUES (%s,%s,%s,%s,%s,%s,%s,%s::jsonb) RETURNING id",
                (to_uid, from_uid, kind, ref_kind, ref_id, title,
                 body, json.dumps(payload, ensure_ascii=False) if payload is not None else None),
            )
            new_id = int(cur.fetchone()[0])
        conn.commit()
        return new_id
    finally:
        conn.close()


def mark_inbox(uid: str, item_id, action: str) -> dict:
    """action: read → status=read；done → status=done。只能动自己 inbox 里的。"""
    action = str(action or "").strip().lower()
    if action not in ("read", "done"):
        return {"error": "action 只能是 read / done"}
    conn = auth.real_v5_connect(options="-c statement_timeout=5000")
    try:
        with conn.cursor() as cur:
            if action == "read":
                cur.execute("UPDATE agent_inbox SET status='read', read_at=now() "
                            "WHERE id=%s AND to_uid=%s AND status='new'", (int(item_id), str(uid)))
            else:
                cur.execute("UPDATE agent_inbox SET status='done', done_at=now() "
                            "WHERE id=%s AND to_uid=%s AND status IN ('new','read')", (int(item_id), str(uid)))
            changed = cur.rowcount > 0
            conn.commit()
            return {"ok": True, "id": int(item_id), "action": action, "changed": changed}
    finally:
        conn.close()
