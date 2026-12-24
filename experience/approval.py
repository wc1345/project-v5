# -*- coding: utf-8 -*-
"""审批流程（报销试点）：approval_request / approval_step / approval_event + agent_inbox。

8787 接口（server.py）：
  POST /api/approvals                 建草稿 {kind,title,fields,basis,amount}
  GET  /api/approvals?box=mine|todo|all
  GET  /api/approvals/{id}
  POST /api/approvals/{id}/submit     草稿→提交：算审批链（直属上级→上一级→财务负责人）、写 step、给第一个审批人发 inbox
  POST /api/approvals/{id}/decision   {action:approve|reject, comment}：只动当前 pending 且指派给自己的 step
"""
from __future__ import annotations

import json
from datetime import datetime

from . import agent as AG
from . import auth
from . import scenario as S

FINANCE_EMP = "EMP-0128"       # 财务负责人（万辉）


def _profiles() -> dict:
    try:
        p = S._v5_root() / "tools" / "permission_packages.json"
        return (json.loads(p.read_text(encoding="utf-8")) or {}).get("profiles") or {}
    except Exception:  # noqa: BLE001
        return {}


def _emp_of(uid: str) -> str:
    return str((_profiles().get(uid) or {}).get("employee_id") or "")


def _uid_of_emp(emp: str) -> str:
    for uid, p in _profiles().items():
        if str((p or {}).get("employee_id") or "") == str(emp):
            return str(uid)
    return ""


def _emp_row(cur, emp: str):
    cur.execute("SELECT employee_id, name, department, position, level, manager_id, status "
                "FROM employee WHERE employee_id=%s", (emp,))
    return cur.fetchone()


def _chain_for(cur, eid: str) -> list[dict]:
    """审批链（第一版）：直属上级 → 上一级（部门负责人）→ 财务负责人。"""
    steps: list[dict] = []
    seen = set()
    cur_e = eid
    labels = ["直属上级", "部门负责人"]
    for i in range(2):
        row = _emp_row(cur, cur_e)
        if not row:
            break
        mgr = row[5]
        if not mgr or mgr in seen:
            break
        seen.add(mgr)
        m = _emp_row(cur, mgr)
        if not m:
            break
        steps.append({"approver_uid": _uid_of_emp(mgr) or None, "approver_emp": mgr,
                      "role_label": labels[i], "name": m[1]})
        cur_e = mgr
    if eid != FINANCE_EMP and FINANCE_EMP not in seen:
        m = _emp_row(cur, FINANCE_EMP)
        if m:
            steps.append({"approver_uid": _uid_of_emp(FINANCE_EMP) or None, "approver_emp": FINANCE_EMP,
                          "role_label": "财务负责人", "name": m[1]})
    return steps


def _event(cur, rid: str, actor: str, action: str, detail: str = "") -> None:
    cur.execute("INSERT INTO approval_event (request_id, actor, action, detail) VALUES (%s,%s,%s,%s)",
                (rid, actor, action, detail))


def _user_name(cur, uid: str) -> str:
    try:
        cur.execute("SELECT coalesce(nullif(username,''), uid) FROM app_user WHERE uid=%s", (str(uid),))
        r = cur.fetchone()
        return r[0] if r else str(uid)
    except Exception:  # noqa: BLE001
        return str(uid)


def _current_step(cur, rid: str):
    cur.execute("SELECT seq, approver_uid, approver_emp, role_label, status FROM approval_step "
                "WHERE request_id=%s AND status='pending' ORDER BY seq LIMIT 1", (rid,))
    return cur.fetchone()


# ---------------- 对外操作 ----------------

def create_draft(uid: str, body: dict) -> dict:
    title = str((body or {}).get("title") or "").strip()
    if not title:
        return {"error": "title 不能为空"}
    kind = str((body or {}).get("kind") or "expense").strip().lower() or "expense"
    fields = body.get("fields") if isinstance(body.get("fields"), dict) else {}
    basis = body.get("basis")
    amount = body.get("amount")
    steps = body.get("steps") if isinstance(body.get("steps"), list) else None
    conn = auth.v5_connect(options="-c statement_timeout=10000")
    try:
        with conn.cursor() as cur:
            day = datetime.now().strftime("%Y%m%d")
            cur.execute("SELECT count(*) FROM approval_request WHERE id LIKE %s", (f"AP-{day}-%",))
            n = int(cur.fetchone()[0]) + 1
            rid = f"AP-{day}-{n:04d}"
            cur.execute(
                "INSERT INTO approval_request (id, kind, applicant_uid, title, fields, basis, amount, status, proposed_steps) "
                "VALUES (%s,%s,%s,%s,%s::jsonb,%s::jsonb,%s,'draft',%s::jsonb)",
                (rid, kind, str(uid), title, json.dumps(fields, ensure_ascii=False),
                 json.dumps(basis, ensure_ascii=False) if basis is not None else None, amount,
                 json.dumps(steps, ensure_ascii=False) if steps else None),
            )
            _event(cur, rid, str(uid), "created", f"建草稿：{title}")
            conn.commit()
            return {"ok": True, "id": rid, "status": "draft"}
    finally:
        conn.close()


def list_requests(uid: str, box: str = "mine", is_boss: bool = False, limit: int = 100) -> dict:
    box = str(box or "mine").strip().lower()
    if box not in ("mine", "todo", "all"):
        box = "mine"
    if box == "all" and not is_boss:
        return {"error": "box=all 只有 boss 能看"}
    conn = auth.v5_connect(options="-c statement_timeout=10000")
    try:
        with conn.cursor() as cur:
            where, params = "", []
            if box == "mine":
                where = "WHERE r.applicant_uid = %s"
                params = [str(uid)]
            elif box == "todo":
                where = ("WHERE r.status = 'submitted' AND EXISTS (SELECT 1 FROM approval_step s0 "
                         "WHERE s0.request_id=r.id AND s0.approver_uid=%s AND s0.status='pending' "
                         "AND s0.seq = (SELECT min(s.seq) FROM approval_step s WHERE s.request_id=r.id AND s.status='pending'))")
                params = [str(uid)]
            cur.execute(
                "SELECT r.id, r.kind, r.title, r.applicant_uid, coalesce(u.username, r.applicant_uid), "
                "r.amount, r.status, r.created_at, r.submitted_at "
                "FROM approval_request r LEFT JOIN app_user u ON u.uid = r.applicant_uid "
                + where + " ORDER BY r.created_at DESC LIMIT %s", (*params, int(limit)),
            )
            rows = cur.fetchall()
            items = []
            for r in rows:
                cs = _current_step(cur, r[0])
                items.append({
                    "id": r[0], "kind": r[1], "title": r[2],
                    "applicantUid": r[3], "applicantName": r[4],
                    "amount": float(r[5]) if r[5] is not None else None,
                    "status": r[6],
                    "currentSeq": cs[0] if cs else None,
                    "currentApprover": (_user_name(cur, cs[1]) if cs and cs[1] else (cs[2] if cs else None)),
                    "currentApproverUid": cs[1] if cs else None,
                    "currentRole": cs[3] if cs else None,
                    "createdAt": r[7].isoformat() if r[7] else None,
                    "submittedAt": r[8].isoformat() if r[8] else None,
                })
            return {"box": box, "items": items}
    finally:
        conn.close()


def get_request(uid: str, rid: str, is_boss: bool = False) -> dict:
    conn = auth.v5_connect(options="-c statement_timeout=10000")
    try:
        with conn.cursor() as cur:
            cur.execute(
                "SELECT r.id, r.kind, r.applicant_uid, coalesce(u.username, r.applicant_uid), r.title, "
                "r.fields, r.basis, r.amount, r.status, r.created_at, r.submitted_at, r.finished_at "
                "FROM approval_request r LEFT JOIN app_user u ON u.uid = r.applicant_uid WHERE r.id=%s", (rid,))
            r = cur.fetchone()
            if not r:
                return {"error": f"没有这个申请：{rid}"}
            cur.execute("SELECT seq, approver_uid, approver_emp, coalesce(a.username,''), role_label, status, "
                        "comment, decided_at FROM approval_step s LEFT JOIN app_user a ON a.uid=s.approver_uid "
                        "WHERE s.request_id=%s ORDER BY s.seq", (rid,))
            steps = [{"seq": s[0], "approverUid": s[1], "approverEmp": s[2],
                      "approverName": s[3] or s[2] or "", "roleLabel": s[4], "status": s[5],
                      "comment": s[6], "decidedAt": s[7].isoformat() if s[7] else None}
                     for s in cur.fetchall()]
            allowed = is_boss or r[2] == uid or any(s["approverUid"] == uid for s in steps)
            if not allowed:
                return {"error": "无权查看这条申请"}
            cur.execute("SELECT at, actor, action, detail FROM approval_event WHERE request_id=%s ORDER BY id", (rid,))
            events = [{"at": e[0].isoformat() if e[0] else None, "actor": e[1], "action": e[2], "detail": e[3]}
                      for e in cur.fetchall()]
            return {"id": r[0], "kind": r[1], "applicantUid": r[2], "applicantName": r[3], "title": r[4],
                    "fields": r[5] or {}, "basis": r[6] or [], "amount": float(r[7]) if r[7] is not None else None,
                    "status": r[8], "createdAt": r[9].isoformat() if r[9] else None,
                    "submittedAt": r[10].isoformat() if r[10] else None,
                    "finishedAt": r[11].isoformat() if r[11] else None,
                    "steps": steps, "events": events}
    finally:
        conn.close()


def _steps_from_proposal(cur, raw, applicant_uid: str) -> tuple[list[dict], list[str]]:
    """校验草稿里给的审批链（agent 读制度 + 组织架构得出来的）：
    approver 必须在 employee 表里、不是申请人、要能对到有账号的 uid（profiles 反查）。
    返回 (ok_steps, bad)：bad 是没通过的步骤说明（角色/原因），有 bad 时 submit 拒收，不静默丢步。"""
    out: list[dict] = []
    bad: list[str] = []
    seen: set[str] = set()
    for i, s in enumerate((raw or [])[:10], 1):
        if not isinstance(s, dict):
            bad.append(f"第{i}步不是对象")
            continue
        label = str(s.get("role_label") or "").strip()[:30] or f"第{i}步"
        emp = str(s.get("approver_emp") or "").strip()
        au = str(s.get("approver_uid") or "").strip()
        if not emp and au:
            emp = _emp_of(au)
        if not emp:
            bad.append(f"{label}：没填审批人（approver_emp）")
            continue
        row = _emp_row(cur, emp)
        if not row:
            bad.append(f"{label}：employee 里没有 {emp}")
            continue
        if not au:
            au = _uid_of_emp(emp)
        if not au:
            bad.append(f"{label}：{emp} 没有对应账号（app_user）")
            continue
        cur.execute("SELECT 1 FROM app_user WHERE uid=%s", (au,))
        if not cur.fetchone():
            bad.append(f"{label}：账号 {au} 不存在")
            continue
        if au == applicant_uid:
            bad.append(f"{label}：审批人是申请人自己")
            continue
        if au in seen:
            bad.append(f"{label}：审批人重复")
            continue
        seen.add(au)
        basis = s.get("basis") if isinstance(s.get("basis"), (dict, list)) else None
        out.append({"approver_uid": au, "approver_emp": emp,
                    "role_label": str(s.get("role_label") or row[3] or "")[:40], "basis": basis})
    return out, bad


def submit(uid: str, rid: str) -> dict:
    conn = auth.v5_connect(options="-c statement_timeout=10000")
    try:
        with conn.cursor() as cur:
            cur.execute("SELECT applicant_uid, status, title, amount, proposed_steps FROM approval_request WHERE id=%s FOR UPDATE", (rid,))
            r = cur.fetchone()
            if not r:
                return {"error": f"没有这个申请：{rid}"}
            if r[0] != uid:
                return {"error": "只能提交自己的申请"}
            if r[1] != "draft":
                return {"error": f"这个申请不是草稿（当前 {r[1]}），不能重复提交"}
            proposal = r[4] if isinstance(r[4], list) else []
            chain: list[dict] = []
            if proposal:
                chain, bad = _steps_from_proposal(cur, proposal, uid)
                if bad:
                    # 审批链里有不合格的一步（比如「待补」）→ 整张不能提交，要求把审批人补全
                    return {"error": "草稿的审批链有问题，不能提交：" + "；".join(bad[:4])}
            if not chain:
                # 草稿没带审批链（手动建的 / 前端没传 steps）→ 退回默认链（报销：直属上级→上一级→财务负责人）
                eid = _emp_of(uid)
                if not eid:
                    return {"error": f"账号 {uid} 没有绑定员工，算不了审批链"}
                chain = [{**s, "basis": None} for s in _chain_for(cur, eid)]
            if not chain:
                return {"error": "没有算出审批链（组织架构里找不到上级或财务负责人）"}
            cur.execute("DELETE FROM approval_step WHERE request_id=%s", (rid,))
            for i, st in enumerate(chain, 1):
                cur.execute("INSERT INTO approval_step (request_id, seq, approver_uid, approver_emp, role_label, basis) "
                            "VALUES (%s,%s,%s,%s,%s,%s::jsonb)",
                            (rid, i, st["approver_uid"], st["approver_emp"], st["role_label"],
                             json.dumps(st.get("basis"), ensure_ascii=False) if st.get("basis") is not None else None))
            cur.execute("UPDATE approval_request SET status='submitted', submitted_at=now() WHERE id=%s", (rid,))
            _event(cur, rid, uid, "submitted", "提交申请")
            first = chain[0]
            if first.get("approver_uid"):
                AG.add_inbox(
                    first["approver_uid"], from_uid=uid, kind="approval", ref_kind="approval_request", ref_id=rid,
                    title=f"{_user_name(cur, uid)} 的申请待审批：{r[2]}",
                    body=f"金额 {r[3]}" if r[3] is not None else "", payload={"amount": float(r[3]) if r[3] is not None else None})
            conn.commit()
            def _aname(s):
                if s.get("name"):
                    return s["name"]
                er = _emp_row(cur, s.get("approver_emp") or "") if s.get("approver_emp") else None
                return er[1] if er else (s.get("approver_emp") or "")
            return {"ok": True, "id": rid, "status": "submitted",
                    "steps": [{"seq": i, "approverUid": s["approver_uid"], "approverName": _aname(s),
                               "roleLabel": s["role_label"]} for i, s in enumerate(chain, 1)]}
    finally:
        conn.close()


def decide(uid: str, rid: str, action: str, comment: str = "") -> dict:
    action = str(action or "").strip().lower()
    if action not in ("approve", "reject"):
        return {"error": "action 只能是 approve / reject"}
    conn = auth.v5_connect(options="-c statement_timeout=10000")
    try:
        with conn.cursor() as cur:
            cur.execute("SELECT applicant_uid, status, title FROM approval_request WHERE id=%s FOR UPDATE", (rid,))
            r = cur.fetchone()
            if not r:
                return {"error": f"没有这个申请：{rid}"}
            if r[1] != "submitted":
                return {"error": f"这个申请不是待审批状态（当前 {r[1]}）"}
            cs = _current_step(cur, rid)
            if not cs:
                return {"error": "没有待处理的审批步"}
            if cs[1] != uid:
                return {"error": "还没轮到你审（或不是指派给你的）"}
            seq, comment = cs[0], str(comment or "")[:500]
            if action == "approve":
                cur.execute("UPDATE approval_step SET status='approved', comment=%s, decided_at=now() "
                            "WHERE request_id=%s AND seq=%s", (comment, rid, seq))
                _event(cur, rid, uid, "approved", comment or "通过")
                nxt = _current_step(cur, rid)
                if nxt:
                    if nxt[1]:
                        AG.add_inbox(nxt[1], from_uid=uid, kind="approval", ref_kind="approval_request", ref_id=rid,
                                     title=f"{_user_name(cur, r[0])} 的申请待审批：{r[2]}", body="上一级已通过")
                    new_status, finished = "submitted", False
                else:
                    cur.execute("UPDATE approval_request SET status='approved', finished_at=now() WHERE id=%s", (rid,))
                    new_status, finished = "approved", True
            else:
                cur.execute("UPDATE approval_step SET status='rejected', comment=%s, decided_at=now() "
                            "WHERE request_id=%s AND seq=%s", (comment, rid, seq))
                cur.execute("UPDATE approval_step SET status='skipped' WHERE request_id=%s AND status='pending'", (rid,))
                cur.execute("UPDATE approval_request SET status='rejected', finished_at=now() WHERE id=%s", (rid,))
                _event(cur, rid, uid, "rejected", comment or "驳回")
                new_status, finished = "rejected", True
            if finished:
                AG.add_inbox(r[0], from_uid=uid, kind="notice", ref_kind="approval_request", ref_id=rid,
                             title=("申请已通过：" if new_status == "approved" else "申请被驳回：") + r[2],
                             body=comment or "")
            conn.commit()
            return {"ok": True, "id": rid, "status": new_status, "seq": seq}
    finally:
        conn.close()
