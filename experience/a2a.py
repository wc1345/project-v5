# -*- coding: utf-8 -*-
"""Agent 之间的异步任务：一律走 v5_real 库表（不直接互聊），全程留痕。

- `a2a_task`：任务本体（from_uid → to_uid, intent, title, payload, status, result）
  status: pending → accepted → done / rejected
- `a2a_message`：流水（谁在什么时候给谁发了什么）
- `agent_inbox`：对方的待办（kind='a2a_task'；完成后给发件人 kind='a2a_result'）

先只开两种 intent：delegate.task（委托办事）、info.request（问信息）。
收件方不会自动跑模型——任务只躺在对方待办里，等对方登录后自己看/自己处理。
"""
from __future__ import annotations

import json

from . import auth

INTENTS = ("delegate.task", "info.request")

DDL = """
CREATE TABLE IF NOT EXISTS a2a_task (
  id bigserial PRIMARY KEY,
  from_uid text NOT NULL,
  to_uid text NOT NULL,
  intent text NOT NULL,
  title text NOT NULL DEFAULT '',
  payload jsonb,
  status text NOT NULL DEFAULT 'pending',
  result jsonb,
  created_at timestamptz NOT NULL DEFAULT now(),
  updated_at timestamptz NOT NULL DEFAULT now(),
  closed_at timestamptz
);
CREATE INDEX IF NOT EXISTS ix_a2a_task_to ON a2a_task(to_uid, status);
CREATE INDEX IF NOT EXISTS ix_a2a_task_from ON a2a_task(from_uid);
"""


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


def _is_real_active(cur, uid: str) -> bool:
    cur.execute(
        "SELECT 1 FROM real_accounts a JOIN real_user_permissions p ON p.uid = a.uid "
        "WHERE a.uid = %s AND a.status = 'active' AND p.perm = 'data:real'", (str(uid),))
    return cur.fetchone() is not None


def _fmt(r) -> dict:
    return {
        "id": int(r[0]), "fromUid": r[1], "toUid": r[2], "intent": r[3], "title": r[4] or "",
        "payload": r[5], "status": r[6], "result": r[7],
        "createdAt": r[8].isoformat() if r[8] else None,
        "updatedAt": r[9].isoformat() if r[9] else None,
        "closedAt": r[10].isoformat() if r[10] else None,
    }


def list_tasks(uid: str, box: str = "inbox", status: str = "") -> dict:
    """box: inbox=发给我的 / outbox=我发出去的。"""
    ensure_schema()
    box = str(box or "inbox").strip().lower()
    if box not in ("inbox", "outbox"):
        return {"error": "box 只能是 inbox / outbox"}
    col = "to_uid" if box == "inbox" else "from_uid"
    sql = ("SELECT id, from_uid, to_uid, intent, title, payload, status, result, created_at, "
           "updated_at, closed_at FROM a2a_task WHERE " + col + "=%s")
    params = [str(uid)]
    if status:
        sql += " AND status=%s"
        params.append(str(status))
    sql += " ORDER BY id DESC LIMIT 50"
    conn = _conn()
    try:
        with conn.cursor() as cur:
            cur.execute(sql, params)
            items = [_fmt(r) for r in cur.fetchall()]
        return {"box": box, "items": items}
    finally:
        conn.close()


def send(from_uid: str, to_uid: str, intent: str = "delegate.task", title: str = "",
         payload=None) -> dict:
    ensure_schema()
    f, t = str(from_uid or "").strip(), str(to_uid or "").strip()
    intent = str(intent or "delegate.task").strip()
    if not f or not t:
        return {"error": "缺少 from_uid / to_uid"}
    if f == t:
        return {"error": "不能给发给自己"}
    if intent not in INTENTS:
        return {"error": f"intent 只能是 {' / '.join(INTENTS)}"}
    title = str(title or "").strip()[:200] or intent
    payload = payload if isinstance(payload, dict) else {"text": str(payload or "")}
    conn = _conn()
    try:
        with conn.cursor() as cur:
            if not _is_real_active(cur, f):
                return {"error": f"{f} 不是有效的真实域账号"}
            if not _is_real_active(cur, t):
                return {"error": f"目标账号 {t} 不是有效的真实域账号"}
            cur.execute(
                "INSERT INTO a2a_task (from_uid, to_uid, intent, title, payload, status) "
                "VALUES (%s,%s,%s,%s,%s::jsonb,'pending') RETURNING id, created_at",
                (f, t, intent, title, json.dumps(payload, ensure_ascii=False)),
            )
            tid, cat = cur.fetchone()
            cur.execute(
                "INSERT INTO a2a_message (from_uid, to_uid, intent, summary, status, domain) "
                "VALUES (%s,%s,%s,%s,'delivered','real')",
                (f, t, intent, f"任务 #{tid}：{title}"),
            )
            cur.execute(
                "INSERT INTO agent_inbox (to_uid, from_uid, kind, ref_kind, ref_id, title, body, payload) "
                "VALUES (%s,%s,'a2a_task','a2a_task',%s,%s,%s,%s::jsonb)",
                (t, f, str(tid), f"agent 任务 #{tid}：{title}",
                 str(payload.get("text") or payload.get("question") or "")[:500],
                 json.dumps({"taskId": tid, "intent": intent}, ensure_ascii=False)),
            )
        conn.commit()
        return {"ok": True, "id": int(tid), "fromUid": f, "toUid": t, "intent": intent,
                "title": title, "status": "pending", "createdAt": cat.isoformat() if cat else None}
    finally:
        conn.close()


def reply(uid: str, task_id, action: str = "done", result=None) -> dict:
    """接收方处理任务：accept / done / reject。done/reject 会给发件人写一条 a2a 流水 + 收件箱通知。"""
    ensure_schema()
    action = str(action or "done").strip().lower()
    if action not in ("accept", "done", "reject"):
        return {"error": "action 只能是 accept / done / reject"}
    try:
        tid = int(task_id)
    except Exception:
        return {"error": "task_id 必须是数字"}
    res = result if isinstance(result, dict) else {"text": str(result or "")}
    conn = _conn()
    try:
        with conn.cursor() as cur:
            cur.execute("SELECT from_uid, to_uid, intent, title, status FROM a2a_task WHERE id=%s FOR UPDATE",
                        (tid,))
            r = cur.fetchone()
            if not r:
                return {"error": f"没有这个任务：{tid}"}
            from_uid, to_uid, intent, title, status = r
            if str(to_uid) != str(uid):
                return {"error": "只有接收方可以处理这个任务"}
            if str(status) in ("done", "rejected", "cancelled"):
                return {"error": f"任务已经结束（{status}）"}
            if action == "accept":
                cur.execute("UPDATE a2a_task SET status='accepted', updated_at=now() WHERE id=%s", (tid,))
                new_status = "accepted"
            else:
                new_status = "done" if action == "done" else "rejected"
                cur.execute("UPDATE a2a_task SET status=%s, result=%s::jsonb, updated_at=now(), "
                            "closed_at=now() WHERE id=%s",
                            (new_status, json.dumps(res, ensure_ascii=False), tid))
                word = "已完成" if new_status == "done" else "被拒绝"
                cur.execute(
                    "INSERT INTO a2a_message (from_uid, to_uid, intent, summary, status, domain) "
                    "VALUES (%s,%s,%s,%s,'delivered','real')",
                    (str(uid), from_uid, intent, f"任务 #{tid} {word}：{title}"),
                )
                cur.execute(
                    "INSERT INTO agent_inbox (to_uid, from_uid, kind, ref_kind, ref_id, title, body, payload) "
                    "VALUES (%s,%s,'a2a_result','a2a_task',%s,%s,%s,%s::jsonb)",
                    (from_uid, str(uid), str(tid), f"agent 任务 #{tid} {word}：{title}",
                     str(res.get("text") or "")[:500],
                     json.dumps({"taskId": tid, "intent": intent, "status": new_status}, ensure_ascii=False)),
                )
        conn.commit()
        return {"ok": True, "id": tid, "status": new_status, "result": res if action != "accept" else None}
    finally:
        conn.close()
