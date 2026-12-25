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
import re
from datetime import datetime

from . import agent as AG
from . import auth
from . import real_org as RO

_NUM_RE = re.compile(r"-?\d+(?:\.\d+)?")


def _emp_of(uid: str) -> str:
    e = RO.by_uid(uid) if uid else None
    return str((e or {}).get("employee_id") or "")


def _uid_of_emp(emp: str) -> str:
    e = RO.by_emp(emp) if emp else None
    return str((e or {}).get("uid") or "")


def _emp_row(cur, emp: str):
    """真实组织员工行：0 eid, 1 display_name, 2 department, 3 position, 4 level, 5 manager_id, 6 roles, 7 status。"""
    cur.execute("SELECT employee_id, display_name, department, position, level, manager_id, roles, status "
                "FROM real_employee WHERE employee_id=%s", (emp,))
    return cur.fetchone()


def _finance_head(cur) -> str:
    cur.execute("SELECT head_emp FROM real_department WHERE name='财务部' LIMIT 1")
    r = cur.fetchone()
    return str(r[0]) if r else ""


# ---- 制度硬规则（12-24：服务端校验，不靠模型自觉）----
POLICY_GAP_KEYWORDS = ("业务招待", "招待费", "公章", "合同章", "请假", "考勤", "采购立项", "合同评审")


def _ceo_emp(cur) -> str:
    cur.execute("SELECT employee_id FROM real_employee WHERE position='总经理' AND status='在职' LIMIT 1")
    r = cur.fetchone()
    return str(r[0]) if r else ""


def _rule_check(cur, kind: str, title: str, fields, amount, chain: list[dict]):
    """服务端硬规则校验（阈值 / 同人双签 / 制度缺口）。返回 (errors, warnings)。
    - POLICY_GAP：业务招待/公章/合同章/请假… 真实制度没规则 → 不自动建链；
    - 报销/付款：≥1000 元需 业务（部门负责人→总经理）+ 资金（财务负责人→总经理）两份总经理签批（同一人签两次）；<1000 至少要有财务负责人；
    - 差旅请款单次≤3000；资金调拨≥10 万加总经理。"""
    errors: list[str] = []
    warns: list[str] = []
    k = str(kind or "").strip().lower()
    text = f"{kind or ''} {title or ''} {json.dumps(fields or {}, ensure_ascii=False)}"
    for kw in POLICY_GAP_KEYWORDS:
        if kw in text or kw in k:
            return [f"POLICY_GAP 制度缺口：真实制度里没有「{kw}」的规则，不自动建链，转人工"], warns
    ceo, fin = _ceo_emp(cur), _finance_head(cur)
    emps = [str(s.get("approver_emp") or "") for s in (chain or [])]
    n_ceo = sum(1 for e in emps if e and e == ceo)
    n_fin = sum(1 for e in emps if e and e == fin)
    amt = float(amount) if amount is not None else None
    is_pay = (k in ("expense", "payment", "reimbursement", "expense_claim", "")
              or "报销" in (title or "") or "付款" in (title or ""))
    if is_pay and amt is not None:
        if amt >= 1000:
            if n_ceo < 2:
                errors.append(f"金额≥1000 元：业务审批（部门负责人→总经理）与资金审批（财务负责人→总经理）要逐级签两次，"
                              f"总经理（{ceo}）在链上只出现 {n_ceo} 次")
            if n_fin < 1:
                errors.append("金额≥1000 元：缺财务负责人（资金审批）")
        elif n_fin < 1:
            errors.append("报销/付款链缺财务负责人（资金审批）")
    if ("请款" in (title or "") or k in ("travel_advance", "advance")) and amt is not None and amt > 3000:
        errors.append("差旅请款单次上限 3000 元（费用报销管理办法 4.5）")
    if ("调拨" in (title or "") or k == "fund_transfer") and amt is not None and amt >= 100000 and n_ceo < 1:
        errors.append("资金调拨≥10 万元需加总经理审批")
    return errors, warns


def _chain_for(cur, eid: str, kind: str = "") -> list[dict]:
    """兜底默认链（草稿没带 steps 才用）：直属上级 → 上一级 → 财务负责人（真实组织 manager 链）。
    travel_application 按差旅制度只走 部门负责人 → 总经理，不加财务负责人；自审自动跳过。"""
    steps: list[dict] = []
    seen: set[str] = {str(eid)}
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
        # 技术顾问按顾问岗处理：不进入审批链，继续向上找管理者
        if str(m[3] or "") == "技术顾问":
            cur_e = mgr
            continue
        label = labels[i]
        if str(kind or "").lower() == "travel_application":
            label = "总经理" if m[3] == "总经理" else "部门负责人"
        steps.append({"approver_uid": _uid_of_emp(mgr) or None, "approver_emp": mgr,
                      "role_label": label, "name": m[1]})
        cur_e = mgr
    if str(kind or "").lower() == "travel_application":
        return steps
    fin = _finance_head(cur)
    if fin and fin != eid and fin not in seen:
        m = _emp_row(cur, fin)
        if m:
            steps.append({"approver_uid": _uid_of_emp(fin) or None, "approver_emp": fin,
                          "role_label": "财务负责人", "name": m[1]})
    return steps


# ---- 差旅标准（差旅费用管理办法 5.1.5/5.1.6 附表；常驻地成都）----
_TRAVEL_TIER0 = ("北京", "上海", "广州", "深圳")
_TRAVEL_TIER1 = ("天津", "重庆", "石家庄", "太原", "呼和浩特", "沈阳", "长春", "哈尔滨", "南京", "杭州",
                 "合肥", "福州", "南昌", "济南", "郑州", "武汉", "长沙", "南宁", "海口", "成都", "贵阳",
                 "昆明", "拉萨", "西安", "兰州", "西宁", "银川", "乌鲁木齐", "大连", "青岛", "宁波",
                 "厦门", "珠海", "汕头", "苏州", "海南")
_SICHUAN_WORDS = ("四川", "成都", "绵阳", "德阳", "乐山", "宜宾", "南充", "泸州", "自贡", "达州", "眉山",
                  "雅安", "广元", "遂宁", "内江", "广安", "攀枝花", "巴中", "资阳", "阿坝", "甘孜", "凉山")


def _travel_hotel_cap(dest: str, level: str) -> int:
    d = str(dest or "")
    mgr = "经理" in str(level or "")
    if any(x in d for x in _TRAVEL_TIER0):
        return 600 if mgr else 450
    if any(x in d for x in _TRAVEL_TIER1):
        return 400 if mgr else 300
    return 300 if mgr else 220


def _travel_meal_rates(dest: str) -> tuple:
    if any(x in str(dest or "") for x in _SICHUAN_WORDS):
        return 30, 20
    return 50, 30


def _num(v):
    """数值解析（容忍模型写成长串）：'150' → 150；'省外 50 元/天 × 3 天 = 150 元' → 取 = 后面最后一个数 150；
    没有 = 就取整串最后一个数。"""
    if isinstance(v, bool):
        return None
    if isinstance(v, (int, float)):
        return float(v)
    s = str(v or "").strip()
    if not s:
        return None
    try:
        return float(s)
    except Exception:  # noqa: BLE001
        pass
    tail = s.rsplit("=", 1)[-1] if "=" in s else s
    nums = _NUM_RE.findall(tail) or _NUM_RE.findall(s)
    try:
        return float(nums[-1]) if nums else None
    except Exception:  # noqa: BLE001
        return None


def _travel_amount_check(cur, uid: str, kind: str, title: str, fields, amount):
    """差旅报销（fields 用固定键）按制度标准重算应报金额 + 校验 amount 一致性。返回 (errors, warnings)。"""
    errs, warns = [], []
    k = str(kind or "").lower()
    t = str(title or "")
    f = fields if isinstance(fields, dict) else {}
    if k != "expense" or not any(x in t or x in json.dumps(f, ensure_ascii=False) for x in ("差旅", "出差")):
        return errs, warns
    if not any(x in f for x in ("destination", "days", "nights", "hotel", "meals", "local", "train")):
        return ["差旅报销 fields 必须用固定键（destination/days/nights/hotel/train/meals/local，数值型），服务端要按制度重算应报金额"], warns
    dest = str(f.get("destination") or "").strip()
    days = _num(f.get("days"))
    nights = _num(f.get("nights"))
    hotel = _num(f.get("hotel"))
    train = _num(f.get("train")) or 0.0
    meals = _num(f.get("meals"))
    local = _num(f.get("local"))
    if not dest:
        errs.append("fields 缺 destination（出差城市）")
    if days is None or days <= 0:
        errs.append("fields.days 缺失或不是正数")
    if hotel is None:
        errs.append("fields.hotel 缺失或不是数字（住宿费合计，元）")
    if errs:
        return errs, warns
    if nights is None or nights <= 0:
        nights = days
    cur.execute("SELECT level FROM real_employee WHERE uid=%s", (str(uid),))
    r = cur.fetchone()
    level = r[0] if r else ""
    cap = _travel_hotel_cap(dest, level)
    meal_rate, local_rate = _travel_meal_rates(dest)
    hotel_allowed = min(hotel, cap * nights)
    meals_std = meal_rate * days
    local_std = local_rate * days
    if meals is None:
        meals = meals_std
    elif abs(meals - meals_std) > 0.01:
        warns.append(f"伙食补助填 {meals:.0f}，按标准（{meal_rate}×{days:.0f}天）应为 {meals_std:.0f}")
    if local is None:
        local = local_std
    elif abs(local - local_std) > 0.01:
        warns.append(f"市内交通费填 {local:.0f}，按标准（{local_rate}×{days:.0f}天）应为 {local_std:.0f}")
    expected = hotel_allowed + train + meals + local
    if hotel > hotel_allowed + 0.01:
        warns.append(f"住宿费超标准：{hotel:.0f} 元 > 上限 {cap} 元/晚×{nights:.0f} 晚={cap * nights:.0f} 元，"
                     f"超标 {hotel - hotel_allowed:.0f} 元自理")
    if amount is None:
        errs.append(f"amount 没填；按制度应报 {expected:.0f} 元（住宿 {hotel_allowed:.0f}+城际 {train:.0f}+伙食 {meals:.0f}+市内交通 {local:.0f}）")
    elif abs(float(amount) - expected) > 0.01:
        errs.append(f"amount={float(amount):.0f} 与按制度重算的应报金额 {expected:.0f} 不一致"
                    f"（住宿 {hotel_allowed:.0f}=min({hotel:.0f},{cap}×{nights:.0f}) + 城际交通 {train:.0f} + 伙食 {meals:.0f} + 市内交通 {local:.0f}）")
    return errs, warns


def _needs_travel_link(kind: str, title: str, fields) -> bool:
    """差旅报销 / 差旅请款 必须关联本人已批准的出差申请（差旅费用管理办法 5.1.2 / 6.7）。"""
    k = str(kind or "").strip().lower()
    if k in ("travel_application", "travel_request"):
        return False
    if k not in ("expense", "travel_advance", "advance", "payment", "reimbursement", "expense_claim", ""):
        return False
    text = f"{title or ''} {json.dumps(fields or {}, ensure_ascii=False)}"
    return ("差旅" in text) or ("出差" in text)


def _basis_check(cur, basis):
    """basis 引用校验（防编）：chunkId 必须真实存在（或 grep: 开头），quote 不能太短。返回 (errors, warnings)。"""
    errs, warns = [], []
    items = basis if isinstance(basis, list) else []
    if not items:
        return errs, ["未提供制度依据引用（basis 为空）"]
    for i, b in enumerate(items[:20], 1):
        if not isinstance(b, dict):
            errs.append(f"basis 第{i}项格式不对")
            continue
        cid = str(b.get("chunkId") or "").strip()
        quote = str(b.get("quote") or "").strip()
        if not cid:
            errs.append(f"basis 第{i}项缺 chunkId")
            continue
        if not cid.startswith("grep:"):
            cur.execute("SELECT 1 FROM real_chunks WHERE chunk_id=%s", (cid,))
            if not cur.fetchone():
                errs.append(f"basis 第{i}项引用的 chunk 不存在：{cid}")
                continue
        if len(quote) < 4:
            errs.append(f"basis 第{i}项 quote 太短（要摘原文）")
    return errs, warns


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
    # 草稿允许信息不全：缺的字段写「待补」，用户可在草稿卡片上直接补充/选择；提交时再按制度校验
    conn = auth.real_v5_connect(options="-c statement_timeout=10000")
    try:
        with conn.cursor() as cur:
            day = datetime.now().strftime("%Y%m%d")
            cur.execute("SELECT count(*) FROM approval_request WHERE id LIKE %s", (f"AP-{day}-%",))
            n = int(cur.fetchone()[0]) + 1
            rid = f"AP-{day}-{n:04d}"
            link = str(body.get("link_request_id") or body.get("linkRequestId") or "").strip()[:80] or None
            cur.execute(
                "INSERT INTO approval_request (id, kind, applicant_uid, title, fields, basis, amount, status, proposed_steps, link_request_id) "
                "VALUES (%s,%s,%s,%s,%s::jsonb,%s::jsonb,%s,'draft',%s::jsonb,%s)",
                (rid, kind, str(uid), title, json.dumps(fields, ensure_ascii=False),
                 json.dumps(basis, ensure_ascii=False) if basis is not None else None, amount,
                 json.dumps(steps, ensure_ascii=False) if steps else None, link),
            )
            _event(cur, rid, str(uid), "created", f"建草稿：{title}")
            _audit(cur, str(uid), "approval.create_draft", rid, True, f"建草稿：{title}")
            conn.commit()
            return {"ok": True, "id": rid, "status": "draft"}
    finally:
        conn.close()


def update_draft(uid: str, rid: str, body: dict) -> dict:
    """更新本人草稿字段/金额（仅申请人、仅 draft）；返回最新详情（含 fieldSpec / missingFields）。"""
    body = body if isinstance(body, dict) else {}
    conn = auth.real_v5_connect(options="-c statement_timeout=10000")
    try:
        with conn.cursor() as cur:
            cur.execute("SELECT applicant_uid, status, fields, amount FROM approval_request WHERE id=%s FOR UPDATE", (rid,))
            r = cur.fetchone()
            if not r:
                return {"error": f"没有这个申请：{rid}"}
            if str(r[0]) != str(uid):
                return {"error": "只能修改自己的申请草稿"}
            if str(r[1]) != "draft":
                return {"error": f"只有草稿可以修改（当前 {r[1]}）"}
            fields = body.get("fields") if isinstance(body.get("fields"), dict) else (r[2] or {})
            amount = body.get("amount") if "amount" in body else r[3]
            if amount in ("", None):
                amount = None
            else:
                try:
                    amount = float(amount)
                except (TypeError, ValueError):
                    return {"error": "amount 必须是数字"}
            cur.execute("UPDATE approval_request SET fields=%s::jsonb, amount=%s WHERE id=%s",
                        (json.dumps(fields, ensure_ascii=False), amount, rid))
            _event(cur, rid, str(uid), "updated", "更新草稿内容")
            _audit(cur, str(uid), "approval.update_draft", rid, True, "更新草稿内容")
            conn.commit()
    finally:
        conn.close()
    return get_request(uid, rid)


# ---- 可见性（org 角色，12-24）----
_FINANCE_KINDS = ("expense", "payment", "travel_advance", "advance", "fund_transfer",
                  "reimbursement", "expense_claim")
_FINANCE_WORDS = ("报销", "付款", "请款", "调拨", "票据", "印鉴")
_HR_KINDS = ("meeting", "training", "onboarding", "offboarding", "contract")
_HR_WORDS = ("会议", "培训", "入职", "离职", "合同", "协议")
_STATUS_ORDER = ("draft", "submitted", "approved", "rejected", "cancelled")
_STATUS_CN = {"draft": "草稿", "submitted": "审批中", "approved": "已通过",
              "rejected": "已驳回", "cancelled": "已取消"}
_KIND_CN = {
    "travel_application": "出差申请", "expense": "费用报销", "travel_advance": "差旅请款",
    "advance": "差旅请款", "expense_claim": "日常费用报销/请款", "reimbursement": "费用报销",
    "payment": "采购/非采购付款", "fund_transfer": "资金调拨",
    "meeting_application": "会议申请", "meeting": "会议申请", "seal_use": "财务印鉴使用",
    "document_lost": "票据丢失/无据支出", "training_application": "培训申请",
    "training": "培训申请", "onboarding_contract": "入职/合同签署",
    "onboarding": "入职/合同签署", "offboarding_handover": "离职交接",
    "offboarding": "离职交接",
}


def _kind_label(kind: str, title: str = "") -> str:
    k = str(kind or "").strip().lower()
    if k == "expense" and any(w in str(title or "") for w in ("差旅", "出差")):
        return "差旅费用报销"
    return _KIND_CN.get(k, k or "其他审批")


def _field_spec(kind: str, title: str = "", fields=None) -> list[dict]:
    """草稿卡片可编辑字段定义（key/label/type/required/aliases/options/placeholder）。"""
    k = str(kind or "").strip().lower()
    t = str(title or "")
    f = fields if isinstance(fields, dict) else {}

    def item(key, label, typ="text", required=True, aliases=None, options=None, placeholder=""):
        d = {"key": key, "label": label, "type": typ, "required": bool(required)}
        if aliases:
            d["aliases"] = list(aliases)
        if options:
            d["options"] = list(options)
        if placeholder:
            d["placeholder"] = placeholder
        return d

    is_travel_expense = k == "expense" and (
        any(w in t for w in ("差旅", "出差"))
        or any(x in f for x in ("destination", "nights", "hotel", "train", "meals", "local"))
    )
    if k == "travel_application":
        return [
            item("destination", "目的地", aliases=["目的地"], placeholder="如 北京"),
            item("start", "出发日期", "date", aliases=["开始日期", "起止日期"]),
            item("end", "返回日期", "date", aliases=["结束日期", "起止日期"]),
            item("days", "出差天数", "number", aliases=["天数"], placeholder="如 3"),
            item("reason", "出差事由", aliases=["事由"], placeholder="如 客户现场交付"),
        ]
    if is_travel_expense:
        return [
            item("destination", "目的地（城市）", aliases=["目的地"], placeholder="如 北京"),
            item("days", "出差天数", "number", aliases=["天数"], placeholder="如 3"),
            item("nights", "住宿晚数", "number", required=False, aliases=["晚数"], placeholder="默认同天数"),
            item("hotel", "住宿费合计（元）", "number", aliases=["住宿费"], placeholder="如 1500"),
            item("train", "城市间交通费（元）", "number", aliases=["交通费"], placeholder="如 1200"),
            item("meals", "伙食补助（元）", "number", required=False, placeholder="按标准：50元/天"),
            item("local", "市内交通费（元）", "number", required=False, placeholder="按标准：30元/天"),
            item("reason", "出差事由", required=False, aliases=["事由"]),
            item("invoice", "发票情况", "select", required=False, options=["有发票", "无发票", "部分发票"]),
            item("advance_approved", "是否已提前审批", "select", required=False, options=["已提前审批", "未提前审批"]),
        ]
    if k in ("expense", "expense_claim", "reimbursement"):
        return [
            item("expense_type", "费用类型", "select", aliases=["费用类别", "类型"],
                 options=["办公费", "交通费", "培训费", "其他"]),
            item("amount", "报销金额（元）", "number", aliases=["金额"]),
            item("reason", "报销事由", aliases=["事由", "用途"]),
            item("invoice", "发票情况", "select", required=False, options=["有发票", "无发票", "部分发票"]),
            item("date", "发生日期", "date", required=False, aliases=["日期"]),
        ]
    if k in ("travel_advance", "advance"):
        return [
            item("destination", "目的地", aliases=["目的地"]),
            item("days", "出差天数", "number", aliases=["天数"]),
            item("amount", "请款金额（元）", "number", aliases=["金额"]),
            item("purpose", "请款用途", aliases=["用途", "事由"]),
            item("link_request_id", "关联已批出差申请（可选）", required=False, aliases=["关联出差申请"]),
        ]
    if k == "payment":
        return [
            item("amount", "付款金额（元）", "number", aliases=["金额"]),
            item("payee", "收款方", aliases=["收款单位"]),
            item("purpose", "付款用途", aliases=["用途"]),
            item("has_contract", "是否有合同", "select", options=["有合同", "无合同"]),
            item("invoice", "发票情况", "select", required=False, options=["有发票", "无发票", "部分发票"]),
        ]
    if k == "fund_transfer":
        return [
            item("amount", "调拨金额（元）", "number", aliases=["金额"]),
            item("from_account", "转出账户", aliases=["转出账户"]),
            item("to_account", "转入账户", aliases=["转入账户"]),
            item("purpose", "用途", aliases=["用途", "事由"]),
        ]
    if k in ("meeting_application", "meeting"):
        return [
            item("meeting_name", "会议名称", aliases=["会议名称", "会议主题"]),
            item("date", "会议日期", "date", aliases=["会议时间", "日期"]),
            item("attendees", "参会人数", "number", aliases=["参会人员", "人数"]),
            item("budget", "费用预算（元）", "number", aliases=["费用预算", "预算"]),
            item("location", "会议地点", aliases=["会议地点", "地点"]),
            item("host", "主持人", required=False, aliases=["主持人"]),
            item("agenda", "会议议程", required=False, aliases=["会议议程"]),
            item("contact", "联系电话", required=False, aliases=["联系电话"]),
        ]
    if k == "seal_use":
        return [
            item("seal_type", "印章类型", "select", aliases=["印章"], options=["财务专用章", "人名章"]),
            item("reason", "用印事由", aliases=["事由"]),
            item("take_out", "是否带离办公场所", "select", aliases=["带离"],
                 options=["带离办公场所", "不带离"]),
        ]
    if k == "document_lost":
        return [
            item("doc_type", "票据类型", "select", aliases=["票据"],
                 options=["车票", "住宿发票", "会务发票", "其他"]),
            item("amount", "金额（元）", "number", aliases=["金额"]),
            item("reason", "丢失/无据原因", aliases=["原因"]),
        ]
    if k in ("training_application", "training"):
        return [
            item("training_name", "培训名称", aliases=["培训名称"]),
            item("date", "培训日期", "date", aliases=["日期"]),
            item("days", "培训天数", "number", aliases=["天数"]),
            item("fee", "培训费用（元）", "number", aliases=["费用"]),
            item("purpose", "培训目的", aliases=["目的", "事由"]),
            item("approved", "签批情况", "select", required=False, aliases=["是否签批"],
                 options=["已签批", "未签批"]),
        ]
    if k in ("onboarding_contract", "onboarding"):
        return [
            item("candidate", "候选人", aliases=["候选人", "姓名"]),
            item("position", "岗位"),
            item("contract_type", "合同/协议类型", "select", aliases=["合同类型"],
                 options=["劳动合同", "实习协议", "保密协议", "竞业限制协议", "顾问协议"]),
            item("date", "生效/入职日期", "date", aliases=["日期"]),
        ]
    if k in ("offboarding_handover", "offboarding"):
        return [
            item("employee", "离职员工", aliases=["员工", "姓名"]),
            item("last_day", "最后工作日", "date", aliases=["最后工作日"]),
            item("handover_done", "交接完成情况", "select", aliases=["交接情况"],
                 options=["已完成", "未完成"]),
            item("confidentiality", "保密确认书", "select", options=["已签", "未签"]),
            item("permissions", "需回收权限", required=False, aliases=["权限回收"]),
        ]
    return []


def _blank_value(v) -> bool:
    s = str(v if v is not None else "").strip()
    return (not s) or ("待补" in s)


def _missing_fields(fields, spec: list[dict]) -> list[str]:
    f = fields if isinstance(fields, dict) else {}
    out: list[str] = []
    for s in spec or []:
        if not s.get("required"):
            continue
        found = False
        for key in [s.get("key")] + list(s.get("aliases") or []):
            if key and key in f and not _blank_value(f.get(key)):
                found = True
                break
        if not found:
            out.append(str(s.get("label") or s.get("key")))
    return out


def _org_viewer(cur, uid: str) -> dict:
    """组织可见性身份：总经理/执行董事/监事 → all；部门负责人 → depts；财务部/人事部负责人 → finance/hr。"""
    v = {"all": False, "finance": False, "hr": False, "depts": set()}
    cur.execute("SELECT employee_id, position, roles FROM real_employee WHERE uid=%s", (str(uid),))
    r = cur.fetchone()
    if not r:
        return v
    eid, pos, roles = r[0], r[1], (r[2] or [])
    # 总经理 / 首席科学家（与总经理同权）/ 执行董事 / 监事：可查看全部真实审批
    if pos in ("总经理", "首席科学家") or "执行董事" in roles or "监事" in roles:
        v["all"] = True
    cur.execute("SELECT name FROM real_department WHERE head_emp=%s", (eid,))
    heads = {x[0] for x in cur.fetchall()}
    v["depts"] = heads
    v["finance"] = "财务部" in heads
    v["hr"] = "人事部" in heads
    return v


def _required_attachments(kind: str, title: str = "") -> list[str]:
    """与前端一致的必备资料清单（真实后端返回给界面做缺失提示）。"""
    k = str(kind or "").lower()
    t = str(title or "")
    if k == "travel_application":
        return ["出差申请单"]
    if k == "expense":
        return ["差旅费用报销单", "发票/行程单"] if any(x in t for x in ("差旅", "出差")) else ["报销单", "发票"]
    if k in ("travel_advance", "advance"):
        return ["请款单", "出差申请单"]
    if k == "expense_claim":
        return ["报销单", "发票"]
    if k == "payment":
        return ["付款申请单", "合同/发票"]
    if k == "fund_transfer":
        return ["调拨申请单"]
    if k in ("meeting_application", "meeting"):
        return ["会议申请表"]
    if k == "seal_use":
        return ["用印申请单"]
    if k == "document_lost":
        return ["无据支出审批单", "情况说明"]
    if k in ("training_application", "training"):
        return ["培训通知"]
    if k in ("onboarding_contract", "onboarding"):
        return ["合同/协议文本", "入职审批单"]
    if k in ("offboarding_handover", "offboarding"):
        return ["离职交接单", "保密确认书", "权限回收清单"]
    return []


def _audit(cur, actor: str, action: str, target: str, allowed: bool = True, reason: str = "") -> None:
    cur.execute(
        "INSERT INTO audit_log (actor, action, target, allowed, reason, domain) VALUES (%s,%s,%s,%s,%s,'real')",
        (str(actor or ""), str(action or ""), str(target or ""), bool(allowed), str(reason or "")[:500]),
    )


def _a2a(cur, from_uid: str, to_uid: str, intent: str, summary: str, status: str = "delivered") -> None:
    if not to_uid:
        return
    cur.execute(
        "INSERT INTO a2a_message (from_uid, to_uid, intent, summary, status, domain) VALUES (%s,%s,%s,%s,%s,'real')",
        (str(from_uid or ""), str(to_uid), str(intent), str(summary or "")[:500], str(status)),
    )


def add_attachment(uid: str, rid: str, name: str, kind: str = "") -> dict:
    """申请人给草稿/审批中的申请补充附件（真实库 v5_real，元数据记录）。"""
    clean = str(name or "").strip()[:200]
    if not clean:
        return {"error": "附件名称不能为空"}
    conn = auth.real_v5_connect(options="-c statement_timeout=10000")
    try:
        with conn.cursor() as cur:
            cur.execute("SELECT applicant_uid, status, title FROM approval_request WHERE id=%s FOR UPDATE", (rid,))
            r = cur.fetchone()
            if not r:
                return {"error": f"没有这个申请：{rid}"}
            if str(r[0]) != str(uid):
                return {"error": "只有申请人本人可以补充资料"}
            if str(r[1]) not in ("draft", "submitted"):
                return {"error": f"当前状态（{r[1]}）不能补充资料"}
            cur.execute(
                "INSERT INTO approval_attachment (request_id, name, kind, added_by) VALUES (%s,%s,%s,%s) "
                "RETURNING id, created_at",
                (rid, clean, str(kind or "补充资料")[:120], str(uid)),
            )
            aid, at = cur.fetchone()
            _event(cur, rid, uid, "attachment", f"补充附件：{clean}")
            _audit(cur, uid, "approval.attachment", rid, True, f"补充附件：{clean}")
            conn.commit()
            return {"ok": True, "id": aid, "requestId": rid, "name": clean,
                    "kind": str(kind or "补充资料"), "addedBy": str(uid),
                    "createdAt": at.isoformat() if at else None}
    finally:
        conn.close()


def list_audit_a2a(uid: str, limit: int = 100) -> dict:
    """管理角色（总经理/首席科学家/执行董事/监事）可读真实域审计日志与 A2A 消息。"""
    conn = auth.real_v5_connect(options="-c statement_timeout=10000")
    try:
        with conn.cursor() as cur:
            v = _org_viewer(cur, uid)
            if not v.get("all"):
                return {"error": "只有总经理/首席科学家/执行董事/监事可以查看审计与 A2A 消息"}
            cur.execute(
                "SELECT id, at, actor, action, target, allowed, reason FROM audit_log "
                "WHERE domain='real' ORDER BY id DESC LIMIT %s", (int(limit),))
            audit = [{
                "id": f"RL-AU-{r[0]}", "at": r[1].isoformat() if r[1] else None,
                "actor": r[2] or "", "action": r[3] or "", "target": r[4] or "",
                "allowed": bool(r[5]), "reason": r[6] or "",
            } for r in cur.fetchall()]
            cur.execute(
                "SELECT id, at, from_uid, to_uid, intent, summary, status FROM a2a_message "
                "WHERE domain='real' ORDER BY id DESC LIMIT %s", (int(limit),))
            a2a = [{
                "id": f"RL-M-{r[0]}", "at": r[1].isoformat() if r[1] else None,
                "from": r[2] or "", "to": r[3] or "", "intent": r[4] or "",
                "summary": r[5] or "", "status": r[6] or "delivered",
                "createdAt": r[1].isoformat() if r[1] else None,
            } for r in cur.fetchall()]
            return {"audit": audit, "a2a": a2a}
    finally:
        conn.close()


def _enrich_basis(cur, raw) -> list[dict]:
    """把 basis 的 chunkId 补成可读的 doc（制度标题），保留 quote 原文。"""
    items = raw if isinstance(raw, list) else []
    out = []
    for it in items:
        if not isinstance(it, dict):
            continue
        d = dict(it)
        cid = str(d.get("chunkId") or "")
        if cid and not cid.startswith("grep:"):
            try:
                cur.execute("SELECT title FROM real_chunks WHERE chunk_id=%s LIMIT 1", (cid,))
                r = cur.fetchone()
                if r and r[0]:
                    d.setdefault("doc", str(r[0]))
            except Exception:  # noqa: BLE001
                pass
        out.append(d)
    return out


def _can_view(cur, uid: str, applicant_uid: str, kind: str, title: str) -> bool:
    """组织角色能否看这张单：总经理/执行董事/监事=全部；部门负责人=本部门；财务/人事负责人=归口类别。"""
    if str(uid) == str(applicant_uid):
        return True
    v = _org_viewer(cur, uid)
    if v["all"]:
        return True
    k = str(kind or "").lower()
    t = str(title or "")
    if v["finance"] and (k in _FINANCE_KINDS or any(w in t for w in _FINANCE_WORDS)):
        return True
    if v["hr"] and (k in _HR_KINDS or any(w in t for w in _HR_WORDS)):
        return True
    if v["depts"]:
        cur.execute("SELECT department FROM real_employee WHERE uid=%s", (str(applicant_uid),))
        ar = cur.fetchone()
        if ar and ar[0] in v["depts"]:
            return True
    return False


def list_requests(uid: str, box: str = "mine", is_boss: bool = False, limit: int = 100) -> dict:
    box = str(box or "mine").strip().lower()
    if box not in ("mine", "todo", "done", "all"):
        box = "mine"
    conn = auth.real_v5_connect(options="-c statement_timeout=10000")
    try:
        with conn.cursor() as cur:
            filter_view = False
            if box == "all" and not is_boss:
                v = _org_viewer(cur, uid)
                if not (v["all"] or v["finance"] or v["hr"] or v["depts"]):
                    return {"error": "box=all 只有 boss / 总经理 / 监事 / 部门负责人（财务/人事）能看"}
                filter_view = not v["all"]
            where, params = "", []
            if box == "mine":
                where = "WHERE r.applicant_uid = %s"
                params = [str(uid)]
            elif box == "todo":
                where = ("WHERE r.status = 'submitted' AND EXISTS (SELECT 1 FROM approval_step s0 "
                         "WHERE s0.request_id=r.id AND s0.approver_uid=%s AND s0.status='pending' "
                         "AND s0.seq = (SELECT min(s.seq) FROM approval_step s WHERE s.request_id=r.id AND s.status='pending'))")
                params = [str(uid)]
            elif box == "done":
                where = ("WHERE EXISTS (SELECT 1 FROM approval_step s1 WHERE s1.request_id=r.id "
                         "AND s1.approver_uid=%s AND s1.status IN ('approved','rejected'))")
                params = [str(uid)]
            sql_limit = 300 if filter_view else int(limit)
            cur.execute(
                "SELECT r.id, r.kind, r.title, r.applicant_uid, coalesce(u.username, r.applicant_uid), "
                "r.amount, r.status, r.created_at, r.submitted_at, r.finished_at, "
                "coalesce((SELECT e.department FROM real_employee e WHERE e.uid = r.applicant_uid LIMIT 1), '') "
                "FROM approval_request r LEFT JOIN app_user u ON u.uid = r.applicant_uid "
                + where + " ORDER BY r.created_at DESC LIMIT %s", (*params, sql_limit),
            )
            rows = cur.fetchall()
            if filter_view:
                rows = [x for x in rows if _can_view(cur, uid, x[3], x[1], x[2])][:int(limit)]
            items = []
            for r in rows:
                cs = _current_step(cur, r[0])
                items.append({
                    "id": r[0], "kind": r[1], "title": r[2],
                    "kindName": _kind_label(r[1], r[2]),
                    "applicantUid": r[3], "applicantName": r[4],
                    "amount": float(r[5]) if r[5] is not None else None,
                    "status": r[6],
                    "currentSeq": cs[0] if cs else None,
                    "currentApprover": (_user_name(cur, cs[1]) if cs and cs[1] else (cs[2] if cs else None)),
                    "currentApproverUid": cs[1] if cs else None,
                    "currentRole": cs[3] if cs else None,
                    "applicantDept": r[10] or "",
                    "createdAt": r[7].isoformat() if r[7] else None,
                    "submittedAt": r[8].isoformat() if r[8] else None,
                    "finishedAt": r[9].isoformat() if r[9] else None,
                })
            return {"box": box, "items": items}
    finally:
        conn.close()


def stats(uid: str, box: str = "") -> dict:
    """真实审批统计（按当前账号可见范围）：状态/类型/部门分布、待办数、通过率、平均办结耗时。
    box 为空时：可看全部的角色看「全部可见申请」，其他账号退回「我提交的申请」。"""
    box0 = str(box or "").strip().lower()
    if box0 in ("", "all", "全部"):
        res = list_requests(uid, "all", is_boss=False, limit=500)
        if res.get("error"):
            box_used, scope = "mine", "我提交的申请"
            res = list_requests(uid, "mine", is_boss=False, limit=500)
        else:
            box_used, scope = "all", "全部可见申请"
    else:
        box_used = box0 if box0 in ("mine", "todo", "done") else "mine"
        scope = {"mine": "我提交的申请", "todo": "待我审批", "done": "我已审批"}[box_used]
        res = list_requests(uid, box_used, is_boss=False, limit=500)
    if res.get("error"):
        return res
    items = list(res.get("items") or [])
    from collections import Counter

    sc = Counter(str(x.get("status") or "") for x in items)
    by_status = [
        {"status": key, "label": _STATUS_CN.get(key, key), "count": int(sc.get(key, 0))}
        for key in _STATUS_ORDER
    ]
    kc = Counter(_kind_label(x.get("kind") or "", x.get("title") or "") for x in items)
    by_kind = [
        {"kind": k, "label": k, "count": int(v)}
        for k, v in sorted(kc.items(), key=lambda kv: (-kv[1], kv[0]))
    ]
    dc = Counter((str(x.get("applicantDept") or "").strip() or "未设置") for x in items)
    by_dept = [
        {"dept": k, "count": int(v)}
        for k, v in sorted(dc.items(), key=lambda kv: (-kv[1], kv[0]))
    ]

    def _dt(value):
        try:
            return datetime.fromisoformat(str(value).replace("Z", "+00:00")) if value else None
        except Exception:  # noqa: BLE001
            return None

    hours = []
    for x in items:
        if x.get("status") not in ("approved", "rejected"):
            continue
        a, b = _dt(x.get("submittedAt")), _dt(x.get("finishedAt"))
        if a and b and b >= a:
            hours.append((b - a).total_seconds() / 3600.0)
    approved, rejected = int(sc.get("approved", 0)), int(sc.get("rejected", 0))
    finished = approved + rejected
    todo = list_requests(uid, "todo", is_boss=False, limit=500)
    mine = list_requests(uid, "mine", is_boss=False, limit=500)
    total_amount = round(sum(float(x.get("amount") or 0) for x in items), 2)
    return {
        "box": box_used,
        "scope": scope,
        "total": len(items),
        "pending": int(sc.get("submitted", 0)),
        "draft": int(sc.get("draft", 0)),
        "approved": approved,
        "rejected": rejected,
        "cancelled": int(sc.get("cancelled", 0)),
        "approvalRate": round((approved / finished) * 100.0, 1) if finished else 0.0,
        "avgHours": round(sum(hours) / len(hours), 1) if hours else 0.0,
        "totalAmount": total_amount,
        "todoCount": len(todo.get("items") or []) if not todo.get("error") else 0,
        "mineCount": len(mine.get("items") or []) if not mine.get("error") else 0,
        "byStatus": by_status,
        "byKind": by_kind,
        "byDept": by_dept,
        "recent": [
            {
                "id": x.get("id"), "kind": x.get("kind"), "kindName": x.get("kindName"),
                "title": x.get("title"), "status": x.get("status"),
                "statusLabel": _STATUS_CN.get(str(x.get("status") or ""), x.get("status")),
                "amount": x.get("amount"), "applicantName": x.get("applicantName"),
                "applicantDept": x.get("applicantDept"),
                "currentApprover": x.get("currentApprover"),
                "createdAt": x.get("createdAt"),
            }
            for x in items[:10]
        ],
    }


def get_request(uid: str, rid: str, is_boss: bool = False) -> dict:
    conn = auth.real_v5_connect(options="-c statement_timeout=10000")
    try:
        with conn.cursor() as cur:
            cur.execute(
                "SELECT r.id, r.kind, r.applicant_uid, coalesce(u.username, r.applicant_uid), r.title, "
                "r.fields, r.basis, r.amount, r.status, r.created_at, r.submitted_at, r.finished_at, r.link_request_id, "
                "coalesce((SELECT e.department FROM real_employee e WHERE e.uid = r.applicant_uid LIMIT 1), ''), "
                "r.proposed_steps "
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
            # 草稿还没进审批（approval_step 为空）：给草稿卡片预演审批链（优先草稿提议链，否则默认链）
            if not steps and r[8] == "draft":
                raw_ps = r[14] if isinstance(r[14], list) else []
                for i, s in enumerate(raw_ps, 1):
                    if not isinstance(s, dict):
                        continue
                    emp = str(s.get("approver_emp") or s.get("approverEmp") or "")
                    au = str(s.get("approver_uid") or s.get("approverUid") or "") or (_uid_of_emp(emp) if emp else "")
                    role = str(s.get("role_label") or s.get("roleLabel") or "") or "审批人"
                    name = str(s.get("name") or "")
                    if not name:
                        if emp:
                            er = _emp_row(cur, emp)
                            name = er[1] if er else emp
                        elif au:
                            cur.execute("SELECT username FROM app_user WHERE uid=%s", (au,))
                            nr = cur.fetchone()
                            name = nr[0] if nr else au
                    steps.append({"seq": i, "approverUid": au or None, "approverEmp": emp or None,
                                  "approverName": name or au or emp, "roleLabel": role,
                                  "status": "pending", "comment": None, "decidedAt": None})
                if not steps:
                    eid = _emp_of(r[2])
                    if eid:
                        prev = _chain_for(cur, eid, r[1])
                        steps = [{"seq": i, "approverUid": s.get("approver_uid"),
                                  "approverEmp": s.get("approver_emp"),
                                  "approverName": s.get("name") or s.get("approver_emp") or "",
                                  "roleLabel": s.get("role_label") or "审批人",
                                  "status": "pending", "comment": None, "decidedAt": None}
                                 for i, s in enumerate(prev, 1)]
            allowed = (is_boss or r[2] == uid or any(s["approverUid"] == uid for s in steps)
                       or _can_view(cur, uid, r[2], r[1], r[4]))
            if not allowed:
                return {"error": "无权查看这条申请"}
            cur.execute("SELECT at, actor, action, detail FROM approval_event WHERE request_id=%s ORDER BY id", (rid,))
            events = [{"at": e[0].isoformat() if e[0] else None, "actor": e[1], "action": e[2], "detail": e[3]}
                      for e in cur.fetchall()]
            cur.execute(
                "SELECT id, name, kind, added_by, created_at FROM approval_attachment "
                "WHERE request_id=%s ORDER BY id", (rid,))
            attachments = [{
                "id": f"RA-{a[0]}", "name": a[1] or "", "kind": a[2] or "附件",
                "addedBy": a[3] or "", "addedAt": a[4].isoformat() if a[4] else None,
            } for a in cur.fetchall()]
            spec = _field_spec(r[1], r[4], r[5] or {})
            return {"id": r[0], "kind": r[1], "applicantUid": r[2], "applicantName": r[3],
                    "applicantDept": r[13] or "", "title": r[4],
                    "fields": r[5] or {}, "basis": _enrich_basis(cur, r[6]), "amount": float(r[7]) if r[7] is not None else None,
                    "status": r[8], "createdAt": r[9].isoformat() if r[9] else None,
                    "submittedAt": r[10].isoformat() if r[10] else None,
                    "finishedAt": r[11].isoformat() if r[11] else None,
                    "linkRequestId": r[12],
                    "steps": steps, "events": events, "attachments": attachments,
                    "requiredAttachments": _required_attachments(r[1], r[4]),
                    "fieldSpec": spec, "missingFields": _missing_fields(r[5] or {}, spec)}
    finally:
        conn.close()


def _steps_from_proposal(cur, raw, applicant_uid: str):
    """校验草稿里给的审批链（agent 读制度 + 真实组织 real_employee 得出来的）：
    approver 必须在 real_employee 表里、对得到有账号的 uid；
    返回 (ok_steps, bad, skipped)——
      bad：没通过的步骤（角色/原因），有 bad 时 submit 拒收，不静默丢步；
      skipped：自审回避跳过的步骤（申请人=审批人时跳过，不报错）。
    同一个人可以在不同角色里出现两次（如 ≥1000 元：业务审批的总经理 + 资金审批的总经理，逐级签两次不合并）；
    同一 (审批人, 角色) 才判重复。"""
    out: list[dict] = []
    bad: list[str] = []
    skipped: list[str] = []
    seen: set[tuple[str, str]] = set()
    for i, s in enumerate((raw or [])[:12], 1):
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
            # 容忍 approver_emp 误填成 uid（dev_yu/tech_du…）：按 uid 找回真实员工，归一到 employee_id
            cur.execute("SELECT employee_id, display_name, department, position, level, manager_id, roles, status "
                        "FROM real_employee WHERE uid=%s", (emp,))
            row = cur.fetchone()
        if not row:
            bad.append(f"{label}：真实组织里没有 {emp}")
            continue
        if str(row[3] or "") == "技术顾问":
            bad.append(f"{label}：技术顾问不参与出差/业务审批链")
            continue
        emp = row[0]
        if not au:
            au = _uid_of_emp(emp)
        if not au:
            bad.append(f"{label}：{emp} 没有对应账号（app_user）")
            continue
        cur.execute("SELECT 1 FROM app_user WHERE uid=%s", (au,))
        if not cur.fetchone():
            bad.append(f"{label}：账号 {au} 不存在")
            continue
        role_label = str(s.get("role_label") or row[3] or "")[:40]
        if au == applicant_uid:
            skipped.append(f"{label}（申请人本人，自审回避）")
            continue
        key = (au, role_label)
        if key in seen:
            bad.append(f"{label}：同一审批人同一角色重复")
            continue
        seen.add(key)
        basis = s.get("basis") if isinstance(s.get("basis"), (dict, list)) else None
        out.append({"approver_uid": au, "approver_emp": emp,
                    "role_label": role_label, "basis": basis})
    return out, bad, skipped


def submit(uid: str, rid: str) -> dict:
    conn = auth.real_v5_connect(options="-c statement_timeout=10000")
    try:
        with conn.cursor() as cur:
            cur.execute("SELECT applicant_uid, status, title, amount, proposed_steps, fields, kind, link_request_id, basis "
                        "FROM approval_request WHERE id=%s FOR UPDATE", (rid,))
            r = cur.fetchone()
            if not r:
                return {"error": f"没有这个申请：{rid}"}
            if r[0] != uid:
                return {"error": "只能提交自己的申请"}
            if r[1] != "draft":
                return {"error": f"这个申请不是草稿（当前 {r[1]}），不能重复提交"}
            _spec = _field_spec(r[6], r[2], r[5])
            _missing = _missing_fields(r[5], _spec)
            if _missing:
                return {"error": "还有必填项未填写：" + "、".join(_missing) + "。请在草稿卡片上补全后再提交"}
            proposal = r[4] if isinstance(r[4], list) else []
            chain: list[dict] = []
            skipped: list[str] = []
            if proposal:
                chain, bad, skipped = _steps_from_proposal(cur, proposal, uid)
                if bad:
                    # 审批链里有不合格的一步（比如「待补」）→ 整张不能提交，要求把审批人补全
                    return {"error": "草稿的审批链有问题，不能提交：" + "；".join(bad[:4])}
                if not chain and skipped:
                    return {"error": "审批链里只剩申请人自己（自审回避后没有可审批的人，需补充规则）：" + "；".join(skipped[:3])}
            if not chain:
                # 草稿没带审批链（手动建的 / 前端没传 steps）→ 退回默认链（直属上级→上一级→财务负责人）
                eid = _emp_of(uid)
                if not eid:
                    return {"error": f"账号 {uid} 没有绑定真实组织员工（real_employee），算不了审批链"}
                chain = [{**s, "basis": None} for s in _chain_for(cur, eid, r[6])]
            if not chain:
                return {"error": "没有算出审批链（真实组织里找不到上级或财务负责人）"}
            # 制度硬规则（阈值/双签/制度缺口）——服务端校验，不过就不让提交
            errs, warns = _rule_check(cur, r[6], r[2], r[5], r[3], chain)
            if errs:
                return {"error": "制度校验不通过，不能提交：" + "；".join(errs[:3])}
            # 差旅报销/请款：必须关联本人已批准的出差申请（没传 link_request_id 就自动找最近一条已批准的）
            if _needs_travel_link(r[6], r[2], r[5]):
                link_id = str(r[7] or "").strip()
                if link_id:
                    cur.execute("SELECT applicant_uid, kind, status FROM approval_request WHERE id=%s", (link_id,))
                    lr = cur.fetchone()
                    if (not lr or str(lr[0]) != str(uid) or str(lr[1]) != "travel_application"
                            or str(lr[2]) != "approved"):
                        return {"error": f"制度校验不通过，不能提交：关联的出差申请 {link_id} 无效（须本人、"
                                         f"kind=travel_application、已 approved）"}
                else:
                    cur.execute(
                        "SELECT id FROM approval_request WHERE applicant_uid=%s AND kind='travel_application' "
                        "AND status='approved' ORDER BY finished_at DESC NULLS LAST, created_at DESC LIMIT 1",
                        (str(uid),))
                    lr2 = cur.fetchone()
                    if not lr2:
                        return {"error": "制度校验不通过，不能提交：差旅报销/请款须关联本人已批准的出差申请"
                                         "（差旅费用管理办法 5.1.2 / 6.7）——先走出差申请审批（kind=travel_application），"
                                         "或在草稿里传 link_request_id"}
                    link_id = str(lr2[0])
                    cur.execute("UPDATE approval_request SET link_request_id=%s WHERE id=%s", (link_id, rid))
            # basis 引用校验（防编）
            berr, bwarn = _basis_check(cur, r[8])
            if berr:
                return {"error": "制度校验不通过，不能提交：" + "；".join(berr[:3])}
            warns = list(warns or []) + list(bwarn or [])
            # 差旅报销：按制度标准重算应报金额（amount 不信客户端）
            aerr, awarn = _travel_amount_check(cur, uid, r[6], r[2], r[5], r[3])
            if aerr:
                return {"error": "制度校验不通过，不能提交：" + "；".join(aerr[:3])}
            warns = list(warns) + list(awarn)
            cur.execute("DELETE FROM approval_step WHERE request_id=%s", (rid,))
            for i, st in enumerate(chain, 1):
                cur.execute("INSERT INTO approval_step (request_id, seq, approver_uid, approver_emp, role_label, basis) "
                            "VALUES (%s,%s,%s,%s,%s,%s::jsonb)",
                            (rid, i, st["approver_uid"], st["approver_emp"], st["role_label"],
                             json.dumps(st.get("basis"), ensure_ascii=False) if st.get("basis") is not None else None))
            cur.execute("UPDATE approval_request SET status='submitted', submitted_at=now() WHERE id=%s", (rid,))
            _event(cur, rid, uid, "submitted",
                   "提交申请" + (f"（自审回避跳过 {len(skipped)} 步）" if skipped else ""))
            _audit(cur, uid, "approval.submit", rid, True,
                   "提交申请" + (f"（自审回避跳过 {len(skipped)} 步）" if skipped else ""))
            first = chain[0]
            if first.get("approver_uid"):
                _a2a(cur, uid, first["approver_uid"], "approval.task",
                     f"{rid} 待 {first.get('role_label')} 审批：{r[2]}")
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
                               "roleLabel": s["role_label"]} for i, s in enumerate(chain, 1)],
                    "warnings": warns}
    finally:
        conn.close()


def decide(uid: str, rid: str, action: str, comment: str = "") -> dict:
    action = str(action or "").strip().lower()
    if action not in ("approve", "reject"):
        return {"error": "action 只能是 approve / reject"}
    conn = auth.real_v5_connect(options="-c statement_timeout=10000")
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
                        _a2a(cur, uid, nxt[1], "approval.task",
                             f"{rid} 上一级已通过，待 {nxt[3] or '下一节点'} 审批")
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
                _a2a(cur, uid, r[0], "approval.result",
                     f"{rid} {'已通过' if new_status == 'approved' else '被驳回'}：{r[2]}")
                AG.add_inbox(r[0], from_uid=uid, kind="notice", ref_kind="approval_request", ref_id=rid,
                             title=("申请已通过：" if new_status == "approved" else "申请被驳回：") + r[2],
                             body=comment or "")
            _audit(cur, uid, "approval.decide", rid, True,
                   ("通过" if action == "approve" else "驳回") + (f"：{comment}" if comment else ""))
            conn.commit()
            return {"ok": True, "id": rid, "status": new_status, "seq": seq}
    finally:
        conn.close()


def cancel(uid: str, rid: str) -> dict:
    """取消草稿（仅申请人本人、仅 draft）。"""
    conn = auth.real_v5_connect(options="-c statement_timeout=10000")
    try:
        with conn.cursor() as cur:
            cur.execute("SELECT applicant_uid, status FROM approval_request WHERE id=%s FOR UPDATE", (rid,))
            r = cur.fetchone()
            if not r:
                return {"error": f"没有这个申请：{rid}"}
            if r[0] != uid:
                return {"error": "只能取消自己的申请"}
            if r[1] != "draft":
                return {"error": f"只有草稿可以取消（当前 {r[1]}）"}
            cur.execute("UPDATE approval_request SET status='cancelled', finished_at=now() WHERE id=%s", (rid,))
            _event(cur, rid, uid, "cancelled", "取消草稿")
            _audit(cur, uid, "approval.cancel", rid, True, "取消草稿")
            conn.commit()
            return {"ok": True, "id": rid, "status": "cancelled"}
    finally:
        conn.close()
