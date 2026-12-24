# -*- coding: utf-8 -*-
"""管理员接口背后的数据操作（2026-12-24）：权限管理 / inbox 审核队列 / 候选转正。

都是直接写 v5 PG（auth.v5_connect，读 V5_PG_* 或 platform/.env 同名键）：
  - 权限：v5_permission_defs / scopes / tables（定义，只读）；v5_user_permissions（增删授权）
  - inbox 审核：inbox_items.review_status（pending / approved / rejected，可 NULL=不需要审）
              审核通过 → chunk permission = internal（全员可见）；驳回 → rejected（谁都不在 scope 里）
  - 候选转正：entity_candidates.status → confirmed；写 entity_registry（type 可选，默认 candidate）
"""
from __future__ import annotations

import hashlib
import json
import os
import re
import urllib.request
from pathlib import Path

from . import auth
from . import scenario as S

_REVIEW_COLS = (
    ("review_status", "text"),
    ("reviewed_by", "text"),
    ("reviewed_at", "timestamptz"),
    ("review_note", "text"),
)


def _ensure_review_columns(cur) -> None:
    for name, typ in _REVIEW_COLS:
        cur.execute(f"ALTER TABLE inbox_items ADD COLUMN IF NOT EXISTS {name} {typ}")


# ---------------- 权限管理 ----------------

def list_permissions() -> dict:
    """权限包定义 + 用户及其授权。"""
    conn = auth.v5_connect(options="-c statement_timeout=10000")
    try:
        with conn.cursor() as cur:
            defs: dict[str, dict] = {}
            cur.execute("SELECT perm, description FROM v5_permission_defs ORDER BY perm")
            for perm, desc in cur.fetchall():
                defs[str(perm)] = {"description": desc or "", "scopes": [], "tables": []}
            cur.execute("SELECT perm, scope FROM v5_permission_scopes ORDER BY perm, scope")
            for perm, scope in cur.fetchall():
                if str(perm) in defs:
                    defs[str(perm)]["scopes"].append(scope)
            cur.execute("SELECT perm, table_name FROM v5_permission_tables ORDER BY perm, table_name")
            for perm, tb in cur.fetchall():
                if str(perm) in defs:
                    defs[str(perm)]["tables"].append(tb)
            users: dict[str, dict] = {}
            try:
                cur.execute("SELECT uid, username, role, department_id FROM app_user ORDER BY uid")
                for uid, username, role, dept in cur.fetchall():
                    users[str(uid)] = {"uid": str(uid), "username": username or "", "role": role or "",
                                       "departmentId": dept, "perms": []}
            except Exception:  # noqa: BLE001
                conn.rollback()
            cur.execute("SELECT uid, perm FROM v5_user_permissions ORDER BY uid, perm")
            for uid, perm in cur.fetchall():
                u = users.setdefault(str(uid), {"uid": str(uid), "username": "", "role": "",
                                               "departmentId": None, "perms": []})
                u["perms"].append(str(perm))
            return {"defs": defs, "users": list(users.values())}
    finally:
        conn.close()


def set_permission(uid: str, perm: str, action: str) -> dict:
    """grant / revoke 一条 v5_user_permissions。"""
    uid, perm, action = str(uid or "").strip(), str(perm or "").strip(), str(action or "").strip().lower()
    if not uid or not perm:
        return {"error": "uid / perm 不能为空"}
    if action not in ("grant", "revoke"):
        return {"error": "action 只能是 grant / revoke"}
    conn = auth.v5_connect(options="-c statement_timeout=10000")
    try:
        with conn.cursor() as cur:
            cur.execute("SELECT 1 FROM v5_permission_defs WHERE perm=%s", (perm,))
            if not cur.fetchone():
                return {"error": f"没有这个权限包：{perm}"}
            cur.execute("SELECT 1 FROM app_user WHERE uid=%s UNION SELECT 1 FROM v5_user_permissions WHERE uid=%s LIMIT 1",
                        (uid, uid))
            if not cur.fetchone():
                return {"error": f"没有这个账号：{uid}"}
            if action == "grant":
                cur.execute("INSERT INTO v5_user_permissions (uid, perm) VALUES (%s,%s) ON CONFLICT DO NOTHING",
                            (uid, perm))
            else:
                cur.execute("DELETE FROM v5_user_permissions WHERE uid=%s AND perm=%s", (uid, perm))
            changed = cur.rowcount > 0
            conn.commit()
            return {"ok": True, "uid": uid, "perm": perm, "action": action, "changed": changed}
    finally:
        conn.close()


# ---------------- inbox 审核队列 ----------------

def _inbox_jsonl() -> Path:
    return S._v5_root() / "data" / "v5" / "chunks" / "inbox_chunks.jsonl"


def _rewrite_inbox_jsonl(doc_id: str, permission: str) -> int:
    """把 inbox_chunks.jsonl 里该 item 的块的 permission 改掉（原子写）；返回改了几行。"""
    p = _inbox_jsonl()
    if not p.exists():
        return 0
    n = 0
    lines = []
    for line in p.read_text(encoding="utf-8").splitlines():
        if not line.strip():
            continue
        try:
            rec = json.loads(line)
        except Exception:  # noqa: BLE001
            lines.append(line)
            continue
        if str(rec.get("doc_id") or "") == doc_id and rec.get("chunk_type") == "inbox":
            rec["permission"] = permission
            n += 1
        lines.append(json.dumps(rec, ensure_ascii=False))
    tmp = p.with_name(p.name + f".{os.getpid()}.tmp")
    tmp.write_text("\n".join(lines) + "\n", encoding="utf-8")
    os.replace(tmp, p)
    return n


def list_inbox(status: str = "pending", limit: int = 100) -> dict:
    """审核队列：review_status 非 NULL 且非 none 的条目（agent 写进来的 inbox 消息）。"""
    status = str(status or "pending").strip().lower()
    conn = auth.v5_connect(options="-c statement_timeout=10000")
    try:
        with conn.cursor() as cur:
            _ensure_review_columns(cur)
            where = "review_status IS NOT NULL AND review_status <> 'none'"
            params: list = []
            if status != "all":
                where += " AND review_status = %s"
                params.append(status)
            cur.execute(
                "SELECT i.item_id, i.kind, i.source, left(coalesce(i.text_content,''), 600), i.permission, "
                "i.status, i.dataset, i.received_at, i.entities, i.review_status, i.reviewed_by, i.reviewed_at, "
                "i.review_note, (SELECT count(*) FROM v5_chunks c WHERE c.doc_id = i.item_id) "
                "FROM inbox_items i WHERE " + where + " ORDER BY i.received_at DESC LIMIT %s",
                (*params, int(limit)),
            )
            items = []
            for r in cur.fetchall():
                items.append({
                    "itemId": r[0], "kind": r[1], "source": r[2], "text": r[3] or "", "permission": r[4],
                    "ingestStatus": r[5], "dataset": r[6],
                    "receivedAt": r[7].isoformat() if r[7] else None,
                    "entities": list(r[8] or []), "status": r[9],
                    "reviewedBy": r[10], "reviewedAt": r[11].isoformat() if r[11] else None,
                    "note": r[12], "chunks": int(r[13] or 0),
                })
            conn.commit()
            return {"status": status, "items": items}
    finally:
        conn.close()


def review_inbox(item_id: str, action: str, reviewer: str, note: str = "", scope: str = "") -> dict:
    """approve → permission=<scope>（默认 internal，全员 data:internal 可见）；
    reject → permission=rejected（不在任何 scope 里 → 谁都不见）。"""
    item_id, action = str(item_id or "").strip(), str(action or "").strip().lower()
    if action not in ("approve", "reject"):
        return {"error": "action 只能是 approve / reject"}
    scope = str(scope or "").strip().lower()
    if action == "approve":
        if not scope:
            scope = "internal"
        if scope.startswith("inbox:") or scope in ("rejected", "unclassified"):
            return {"error": f"scope 不能是 {scope}（可用的：internal / sales / rd / admin / hr / real）"}
    new_perm = scope if action == "approve" else "rejected"
    new_status = "approved" if action == "approve" else "rejected"
    conn = auth.v5_connect(options="-c statement_timeout=10000")
    try:
        with conn.cursor() as cur:
            _ensure_review_columns(cur)
            cur.execute("SELECT review_status FROM inbox_items WHERE item_id=%s", (item_id,))
            row = cur.fetchone()
            if not row:
                return {"error": f"没有这条 inbox 条目：{item_id}"}
            if row[0] in ("approved", "rejected"):
                return {"error": f"这条已经审过了（{row[0]}）"}
            if action == "approve":
                cur.execute("SELECT 1 FROM v5_permission_scopes WHERE scope=%s LIMIT 1", (scope,))
                if not cur.fetchone():
                    return {"error": f"没有这个 scope：{scope}（可用的：internal / sales / rd / admin / hr / real）"}
            cur.execute(
                "UPDATE inbox_items SET permission=%s, review_status=%s, reviewed_by=%s, reviewed_at=now(), "
                "review_note=%s WHERE item_id=%s",
                (new_perm, new_status, str(reviewer or ""), str(note or "")[:200], item_id),
            )
            if item_id.startswith("msg:"):
                try:
                    mid = int(item_id.split(":", 1)[1])
                    cur.execute("UPDATE inbox_messages SET permission=%s WHERE id=%s", (new_perm, mid))
                except Exception:  # noqa: BLE001
                    pass
            cur.execute("UPDATE v5_chunks SET permission=%s WHERE doc_id=%s", (new_perm, item_id))
            n_chunks = cur.rowcount
            conn.commit()
    finally:
        conn.close()
    try:
        n_jsonl = _rewrite_inbox_jsonl(item_id, new_perm)
    except Exception as e:  # noqa: BLE001
        return {"ok": True, "itemId": item_id, "action": action, "status": new_status,
                "chunks": int(n_chunks), "jsonlWarn": f"{type(e).__name__}: {str(e)[:120]}"}
    return {"ok": True, "itemId": item_id, "action": action, "status": new_status,
            "chunks": int(n_chunks), "jsonl": n_jsonl}


# ---------------- 候选实体转正 ----------------

_ID_RE = re.compile(r"^[a-z_][a-z0-9_]*$")


def _candidate_id(cur, name: str) -> str:
    base = "CAND-" + hashlib.sha1(name.encode("utf-8")).hexdigest()[:8].upper()
    cid, i = base, 0
    while True:
        cur.execute("SELECT 1 FROM entity_registry WHERE id=%s", (cid,))
        if not cur.fetchone():
            return cid
        i += 1
        cid = f"{base}-{i}"


def list_candidates(status: str = "candidate", limit: int = 200) -> dict:
    status = str(status or "candidate").strip().lower()
    conn = auth.v5_connect(options="-c statement_timeout=10000")
    try:
        with conn.cursor() as cur:
            where, params = "", []
            if status != "all":
                where = "WHERE status = %s"
                params.append(status)
            cur.execute(
                "SELECT name, n, evidence, status, first_seen, last_seen FROM entity_candidates "
                + where + " ORDER BY n DESC, name LIMIT %s", (*params, int(limit)),
            )
            out = [{
                "name": r[0], "n": int(r[1] or 0), "evidence": r[2] or "", "status": r[3],
                "firstSeen": r[4].isoformat() if r[4] else None,
                "lastSeen": r[5].isoformat() if r[5] else None,
            } for r in cur.fetchall()]
            return {"status": status, "candidates": out}
    finally:
        conn.close()


def review_candidate(name: str, action: str, ctype: str = "", reviewer: str = "") -> dict:
    """promote：进 entity_registry（status=confirmed，id=CAND-xxxxxxxx）+ 候选标 confirmed；
    reject：候选标 rejected。type 不给就写 candidate。"""
    name, action = str(name or "").strip(), str(action or "").strip().lower()
    if not name:
        return {"error": "name 不能为空"}
    if action not in ("promote", "reject"):
        return {"error": "action 只能是 promote / reject"}
    ctype = str(ctype or "").strip().lower() or "candidate"
    if not _ID_RE.match(ctype):
        return {"error": "type 只能是小写字母/数字/下划线（如 candidate / employee / customer）"}
    conn = auth.v5_connect(options="-c statement_timeout=10000")
    try:
        with conn.cursor() as cur:
            cur.execute("SELECT status FROM entity_candidates WHERE name=%s", (name,))
            row = cur.fetchone()
            if not row:
                return {"error": f"没有这个候选：{name}"}
            if action == "reject":
                cur.execute("UPDATE entity_candidates SET status='rejected' WHERE name=%s", (name,))
                conn.commit()
                return {"ok": True, "name": name, "action": "reject", "status": "rejected"}
            # promote
            cur.execute("SELECT id, type, status FROM entity_registry WHERE name=%s LIMIT 1", (name,))
            ex = cur.fetchone()
            if ex and str(ex[2] or "") == "confirmed":
                cur.execute("UPDATE entity_candidates SET status='confirmed' WHERE name=%s", (name,))
                conn.commit()
                return {"ok": True, "name": name, "action": "promote", "id": ex[0], "type": ex[1],
                        "already": True}
            cid = _candidate_id(cur, name)
            cur.execute(
                "INSERT INTO entity_registry (id, type, name, source_table, status) VALUES (%s,%s,%s,%s,%s)",
                (cid, ctype, name, "inbox", "confirmed"),
            )
            cur.execute("UPDATE entity_candidates SET status='confirmed' WHERE name=%s", (name,))
            conn.commit()
    finally:
        conn.close()
    # 写进 Kùzu 图（节点表名 = type；MCP 负责关只读连接、开读写、建/插节点）；失败只警告
    node = _mcp_post("/admin/candidate_node", {"id": cid, "name": name, "type": ctype})
    return {"ok": True, "name": name, "action": "promote", "id": cid, "type": ctype,
            "reviewedBy": reviewer, "node": node}


# ---------------- 通知 MCP 重建 SQL 角色 / 清缓存 ----------------

def _mcp_token() -> str:
    tok = os.environ.get("V5_MCP_TOKEN", "").strip()
    if tok:
        return tok
    try:
        p = Path.home() / ".v5_mcp_token"
        if p.exists():
            return p.read_text(encoding="utf-8").strip()
    except Exception:  # noqa: BLE001
        pass
    return ""


def _mcp_post(path: str, payload: dict | None = None, timeout: float = 20.0) -> dict:
    base = S.MCP_URL.replace("/mcp", "")
    url = os.environ.get("V5_MCP_BASE", base).rstrip("/") + path
    try:
        body = json.dumps(payload or {}, ensure_ascii=False).encode("utf-8")
        req = urllib.request.Request(url, data=body, method="POST",
                                     headers={"Content-Type": "application/json",
                                              "X-V5-Token": _mcp_token()})
        with urllib.request.urlopen(req, timeout=timeout) as r:
            return json.loads(r.read().decode("utf-8", "replace"))
    except Exception as e:  # noqa: BLE001
        return {"warn": f"MCP 没清到（没起/不可达）：{type(e).__name__}: {str(e)[:100]}"}


def clear_mcp_caches() -> dict:
    """审核/改权限后让 MCP 清掉进程内结果缓存（搜索缓存按 scope 存，授/驳不换 key）。"""
    return _mcp_post("/cache/clear")


def rebuild_mcp_roles() -> dict:
    """改权限后让 MCP 重算每用户 v5_u_<uid> 的 GRANT + 清缓存；MCP 没起就返回 warn。"""
    out = _mcp_post("/roles/rebuild", timeout=30.0)
    if "warn" in out:
        out["warn"] += "；重启 MCP 时也会重建"
    return out
