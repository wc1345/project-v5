# -*- coding: utf-8 -*-
"""问答引擎：规划器、严格模式生成、置信度、口径标签。

从 main.py 拆出（单文件 3200 行已到维护极限）。
"""
from __future__ import annotations

import contextvars
import json
import os
import re
import sqlite3
import time
import urllib.request
from collections import defaultdict
from datetime import date, datetime
from pathlib import Path
from typing import Any
from .kg_config import (DATE_AXIS, DISPLAY_RULES, METRICS, ROLE_CONFIG, ROLE_VISIBLE,
                            PROCESS_TYPES, TYPE_DOMAIN, _ROLE_VAR, _has_explicit_time,
                            display_name, guard, metric_for, perm_clause, rel_cn,
                            type_cn, visible_types)
from .kg_store import (aggregate_metric, get_db, query_object, rank_objects,
                       search_object_by_name, walk_edges)
from .kg_nlu import (classify_intent, extract_entities, parse_question, parse_time)
from .kg_planner_extra import qp_ext
from .kg_llm import (CALIBER_NOTE_PREFIX, caliber_of, llm_config, llm_fallback, llm_plan,
                     score_confidence)
from .kg_spec import follow_relation, spec_from_question as _spec_from_question
from .kg_tools import kg_walk
from .kg_spec import run as _spec_run
from .kg_viz import build_viz


def generate_answer(parsed: dict, query_result: dict) -> dict:
    """
    严格模式：只依据查询结果回答。
    query_result 结构：{success, data, evidence, query_trace}
    """
    if not query_result.get("success"):
        return {
            "answer": f"抱歉，知识图谱中没有找到与「{parsed['question']}」相关的数据。",
            "evidence": [],
            "confidence": 0.0,
            "query_trace": query_result.get("query_trace", {}),
            "suggestion": "您可以尝试问其他相关问题，比如：Q3营收、Top客户、研发部人员等。",
        }

    data = query_result["data"]
    evidence = query_result.get("evidence", [])
    intent = parsed["intent"]

    # 规划器已生成好答案（指标/类型驱动的分支自己负责措辞）
    if query_result.get("answer_override"):
        return {
            "answer": query_result["answer_override"],
            "evidence": evidence[:20],
            "aggregate_basis": bool(query_result.get("aggregate_basis")),
            "confidence": (query_result["confidence_override"]
                           if "confidence_override" in query_result
                           else (0.9 if query_result.get("aggregate_basis")
                                 else (0.95 if evidence else 0.8))),
            "query_trace": query_result.get("query_trace", {}),
            "visualization": query_result.get("visualization"),
        }

    answer_lines = []

    # 部门人数（策略 3 的产物）也要好好排版，不能直接把 dict 打印给用户
    if intent in ("aggregate_count_emp", "aggregate_count_bug") and isinstance(data, list) \
            and data and isinstance(data[0], dict) and "group" in data[0]:
        unit = "人" if intent == "aggregate_count_emp" else "条"
        title = "各部门人数" if intent == "aggregate_count_emp" else "Bug 分布"
        answer_lines.append(f"📊 {title}：")
        for row in data[:15]:
            val = row.get("value", 0)
            answer_lines.append(f"  {row.get('group') or '未标注'}：{val} {unit}")
        return {
            "answer": "\n".join(answer_lines),
            "evidence": evidence[:20],
            "confidence": 0.85,
            "aggregate_basis": True,
            "query_trace": query_result.get("query_trace", {}),
            "visualization": query_result.get("visualization"),
        }

    if intent in ("aggregate_finance", "aggregate_time") and isinstance(data, list):
        _unit = query_result.get("agg_unit") or "元"
        for row in data:
            val = row.get("value", 0)
            grp = row.get("group", "") or ""
            if _unit == "%" and isinstance(val, (int, float)):
                val_fmt = f"{val:.1f}%"          # 毛利率这类按百分比呈现，不能当金额
            elif isinstance(val, (int, float)):
                val_fmt = fmt_money(val)
            else:
                val_fmt = val
            answer_lines.append(f"  {grp + '：' if grp else ''}{val_fmt}")
        if answer_lines:
            answer_lines.insert(0, "根据知识图谱数据，统计结果如下：")
            answer_lines.append(f"\n📊 共 {len(data)} 条记录")
            if evidence:
                answer_lines.append(f"🔍 数据来源：{len(evidence)} 个图谱节点")

    elif intent == "ranking" and isinstance(data, list):
        answer_lines.append("🏆 排名 Top：")
        for i, row in enumerate(data, 1):
            val = row.get("value", 0)
            name = row.get("name", row.get("group", ""))
            val_fmt = fmt_money(val) if isinstance(val, (int, float)) else val
            answer_lines.append(f"  {i}. {name} — {val_fmt}")

    elif intent == "lookup":
        if isinstance(data, dict) and "name" in data:
            props = data.get("properties", {})
            answer_lines.append(f"📋 {data['name']} ({data['id']})")
            for k, v in list(props.items())[:10]:
                answer_lines.append(f"  {k}: {v}")
        elif isinstance(data, list):
            answer_lines.append(f"📋 共找到 {len(data)} 条相关记录")
            for item in data[:10]:
                answer_lines.append(f"  - {item.get('name', item.get('id',''))}")

    elif intent == "path" and isinstance(data, list):
        answer_lines.append("🔗 关系路径：")
        for row in data[:15]:
            answer_lines.append(f"  深度 {row['depth']}: {row.get('relation','')} → {row.get('name','')} ({row['type']}:{row['id']})")

    elif isinstance(data, list):
        for row in data[:15]:
            answer_lines.append(f"  {row}")

    else:
        # 别把原始 dict 直接甩给用户（曾出现 "{'type': 'customer', 'id': …}" 这种输出）
        if isinstance(data, dict):
            answer_lines.append("📋 查询结果：")
            for k, v in list(data.items())[:10]:
                if isinstance(v, (dict, list)):
                    v = json.dumps(v, ensure_ascii=False)[:80]
                answer_lines.append(f"  {k}: {v}")
        elif isinstance(data, list):
            for row in data[:10]:
                answer_lines.append(f"  · {row}")
        else:
            answer_lines.append(f"查询结果：{data}")

    return {
        "answer": "\n".join(answer_lines),
        "evidence": evidence[:20],
        # 聚合类答案没有"证据节点"（证据就是聚合结果本身），
        # 早先用 evidence 判置信度会让 441 亿的确定答案显示成 0.50，像没查到。
        "confidence": (max(0.9, 0.95 if evidence else 0.9)
                       if intent in ("aggregate_finance", "aggregate_time",
                                     "aggregate_count_emp", "aggregate_count_bug",
                                     "aggregate", "ranking") and data
                       else (0.95 if evidence else 0.5)),
        "aggregate_basis": intent.startswith("aggregate"),
        "query_trace": query_result.get("query_trace", {}),
        "visualization": query_result.get("visualization"),
    }

EXPIRY_WORDS = ("到期", "过期", "expiry", "expire")
FUNNEL_WORDS = ("漏斗", "转化率", "转化")
MONEY_WORDS = ("金额", "营收", "收入", "利润", "盈利", "成本", "花费", "费用",
               "预算", "总额", "佣金", "薪资", "工资", "回款", "开票", "花了",
               "多少钱", "账单", "钱")
SEVERITY_ORDER = ("紧急", "高", "中", "低")
CONTRACT_DEAD_STATUS = ("已取消", "已终止")

# 各类型"金额"字段的探测顺序（METRICS 没覆盖时用）
AMOUNT_FIELDS = ("$.total_amount", "$.amount", "$.total", "$.cost",
                 "$.estimated_value", "$.cost_total", "$.base_amount")


def fmt_money(v) -> str:
    try:
        v = float(v or 0)
    except (TypeError, ValueError):
        return str(v)
    if abs(v) >= 1e8:
        return f"{v / 1e8:,.2f} 亿元"
    if abs(v) >= 1e4:
        return f"{v / 1e4:,.2f} 万元"
    return f"{v:,.0f} 元"


def _unused_has_explicit_time_moved() -> None:
    """_has_explicit_time 已移到 kg_config（kg_llm 也要用，避免循环依赖）。"""


def _qp_rows(otype: str, role: str, where: str = "", params: tuple = (),
             limit: int = 20, order: str | None = None) -> list[dict]:
    """按类型取数：类型可见性闸门 + 统一取名。"""
    if otype not in visible_types(role):
        return []
    order_sql = order or "COALESCE(effective_from,'') DESC, object_id DESC"
    p_clause, p_params = perm_clause()
    con = get_db()
    try:
        rows = con.execute(
            f"SELECT object_id,name,properties,effective_from FROM object_instance "
            f"WHERE object_type=? AND {p_clause} {where} ORDER BY {order_sql} LIMIT ?",
            (otype, *p_params, *params, limit)).fetchall()
    finally:
        con.close()
    out = []
    for r in rows:
        props = json.loads(r["properties"] or "{}")
        out.append({"type": otype, "id": r["object_id"],
                    "name": display_name(otype, r["object_id"], r["name"], props),
                    "properties": props, "date": r["effective_from"]})
    return out


def _customer_name(cust_id: str) -> str:
    con = get_db()
    try:
        r = con.execute(
            "SELECT name, properties FROM object_instance WHERE object_type='customer' AND object_id=?",
            (cust_id,)).fetchone()
    finally:
        con.close()
    if not r:
        return cust_id
    return display_name("customer", cust_id, r["name"], json.loads(r["properties"] or "{}"))


# ---- A. 具名人物 + 属性表（薪资 / 考勤）----
PERSON_STOPWORDS = ("员工", "全体", "公司", "部门", "团队", "大家", "平均", "我的",
                    "他的", "她的", "这个", "那个", "每个", "所有", "研发", "销售",
                    "行政", "老板", "我们", "你们", "公司", "新人", "离职")


def _guess_person_name(question: str) -> str | None:
    """从「张三薪资 / 田超的工资」里抠出人名（名字表里没有的人也要能识别）

    必须排除数量词：「有多少条考勤记录」里的「多少条」不是人名，
    早先会拿它去查员工，回一句"没有名为「有多少条」的员工"。
    """
    NOT_NAME = ("多少", "几", "条", "个", "次", "份", "位", "名", "每条", "这条", "那条")
    for m in re.finditer(r"([\u4e00-\u9fa5]{2,4})(?:的)?(?:薪资|工资|薪酬|考勤)", question):
        cand = m.group(1)
        # 贪婪匹配会把部门名一起吃进来："研发部李工的薪资" → 「发部李工」
        cand = re.sub(r"^.*?(?:部|科|处|中心|事业群|团队|组)", "", cand).rstrip("的") or cand
        # "战略投资部薪资" 这类没有具体人名：整个词以部门后缀结尾，直接跳过，
        # 否则会去查一个叫「略投资部」的员工
        if re.search(r"(部|科|处|中心|事业群|团队|组)$", cand):
            continue
        if len(cand) < 2:
            continue
        if any(stop in cand for stop in PERSON_STOPWORDS):
            continue
        if any(w in cand for w in NOT_NAME):
            continue
        return cand
    return None


def qp_person_attr(role: str, person: str, target_type: str) -> dict | None:
    """employee.properties.name → EMP id → 目标表 name 列（薪资表没有 employee 关系边）"""
    # 实体抽取会把"研发部李工"整段当成姓名 → 去掉前面的部门词
    person = re.sub(r"^.*?(部|科|处|中心|事业群|团队)", "", str(person)) or str(person)
    vis = visible_types(role)
    if "employee" not in vis or target_type not in vis:
        return None
    con = get_db()
    try:
        rows = con.execute(
            "SELECT object_id, properties FROM object_instance WHERE object_type='employee' "
            "AND (json_extract(properties,'$.name')=? OR name=? "
            "     OR json_extract(properties,'$.name') LIKE ?) LIMIT 5",
            (person, person, f"%{person}%")).fetchall()
        if not rows:
            return None
        emp_ids = [r["object_id"] for r in rows]
        emp_name = json.loads(rows[0]["properties"] or "{}").get("name") or emp_ids[0]
        marks = ",".join("?" * len(emp_ids))
        p_clause, p_params = perm_clause()
        recs = con.execute(
            f"SELECT object_id,name,properties,effective_from FROM object_instance "
            f"WHERE object_type=? AND name IN ({marks}) AND {p_clause} "
            f"ORDER BY COALESCE(effective_from,'') DESC LIMIT 24",
            (target_type, *emp_ids, *p_params)).fetchall()
        if not recs:
            # 记录存在但全被权限挡掉 → 要明确说"无权"，不能说"没这个人"
            total = con.execute(
                f"SELECT COUNT(*) FROM object_instance WHERE object_type=? "
                f"AND name IN ({marks})", (target_type, *emp_ids)).fetchone()[0]
            if total:
                return {"success": True, "denied": True, "evidence": [],
                        "confidence_override": 0.0,
                        "answer_override": f"🚫 当前角色（{ROLE_CONFIG[role]['label']}）"
                                           f"无权查看「{emp_name}」的{('薪资' if target_type == 'salary_record' else '考勤')}记录。"}
    finally:
        con.close()
    if not recs:
        return None

    is_salary = target_type == "salary_record"
    label = "薪资" if is_salary else "考勤"
    data = [{"id": r["object_id"], "name": r["name"], "type": target_type,
             "properties": json.loads(r["properties"] or "{}"),
             "date": r["effective_from"]} for r in recs]
    lines = [f"📋 {emp_name}（{emp_ids[0]}）的{label}记录，共 {len(recs)} 条："]
    total = 0.0
    for r in recs[:12]:
        p = data[recs.index(r)]["properties"]
        ym = f"{p.get('year')}-{int(p.get('month') or 0):02d}"
        if is_salary:
            amt = float(p.get("total") or 0)
            total += amt
            lines.append(f"  {ym}  应发 {fmt_money(amt)}"
                         f"（基本 {p.get('base_salary')} + 奖金 {p.get('bonus')} - 扣款 {p.get('deduction')}）")
        else:
            lines.append(f"  {ym}  出勤 {p.get('work_days')} 天 / 请假 {p.get('leave_days')} 天"
                         f" / 加班 {p.get('overtime_h')}h / 迟到 {p.get('late_count')} 次")
    if is_salary and len(recs) <= 12:
        lines.append(f"  ── 合计：{fmt_money(total)}")
    return {"success": True, "data": data, "evidence": data[:12],
            "answer_override": "\n".join(lines)}


# ---- B. 合同到期 ----
def qp_expiring_contracts(role: str, limit: int = 15) -> dict | None:
    where = ("AND COALESCE(json_extract(properties,'$.expiry_date'),'') >= date('now') "
             "AND COALESCE(json_extract(properties,'$.status'),'') NOT IN (?,?)")
    rows = _qp_rows(
        "contract", role, where=where,
        params=CONTRACT_DEAD_STATUS, limit=limit,
        order="json_extract(properties,'$.expiry_date') ASC")
    if not rows:
        return None
    # 总数单独算：列表有 LIMIT，拿 len(rows) 当总数会把 177 份说成 15 份
    clause, cparams = perm_clause()
    con = get_db()
    try:
        total = con.execute(
            f"SELECT COUNT(*) FROM object_instance WHERE object_type='contract' "
            f"AND {clause} {where}", (*cparams, *CONTRACT_DEAD_STATUS)).fetchone()[0]
    finally:
        con.close()
    today = date.today()
    shown = len(rows)
    lines = [f"📅 未来到期合同 {total} 份（已排除取消/终止）" +
             (f"，按到期时间显示前 {shown} 份：" if total > shown else "：")]
    evidence = []
    for r in rows:
        p = r["properties"]
        exp = p.get("expiry_date") or ""
        days = ""
        try:
            days = f"，剩 {(date.fromisoformat(exp) - today).days} 天"
        except ValueError:
            pass
        cust = _customer_name(p.get("cust_code", "")) if p.get("cust_code") else ""
        lines.append(f"  {r['name']}  {fmt_money(p.get('total_amount'))}  "
                     f"客户 {cust}  到期 {exp}{days}  [{p.get('status')}]")
        evidence.append(r)
    return {"success": True, "data": rows, "evidence": evidence[:15],
            "answer_override": "\n".join(lines)}


# ---- C. 销售漏斗 ----
def qp_funnel(role: str) -> dict | None:
    if role != "sales":
        return None
    vis = visible_types(role)
    stages = [("lead", "线索"), ("opportunity", "商机"), ("proposal", "报价"),
              ("contract", "合同"), ("order", "订单")]
    con = get_db()
    try:
        data = []
        for otype, label in stages:
            if otype not in vis:
                continue
            n = con.execute("SELECT COUNT(*) FROM object_instance WHERE object_type=?",
                            (otype,)).fetchone()[0]
            data.append({"group": label, "type": otype, "value": n})
        # 商机阶段分布（真正的"漏斗各阶段"）
        sub = []
        if "opportunity" in vis:
            for r in con.execute(
                    "SELECT json_extract(properties,'$.stage') AS s, COUNT(*) n "
                    "FROM object_instance WHERE object_type='opportunity' GROUP BY s ORDER BY n DESC"):
                sub.append({"group": r["s"], "value": r["n"]})
    finally:
        con.close()
    if not data:
        return None
    lines = ["🕳 销售漏斗各阶段对象数量："]
    for d in data:
        lines.append(f"  {d['group']:<4} {d['value']:>5} 条  （{d['type']}）")
    if sub:
        lines.append("\n商机阶段分布：")
        for s in sub:
            lines.append(f"  {s['group']}：{s['value']} 个")
    return {"success": True, "data": data + sub, "evidence": [],
            "answer_override": "\n".join(lines)}


# ---- C2. 分布 / 计数：按某个维度分组统计 ----
# 为什么要有这一步：问"各类风险等级的客户数量"时，旧路由会命中"风险"分支返回一张
# 风险清单（形状就不对），而且规则引擎一旦命中，LLM 兜底根本没机会介入。
# 与其让 LLM 去猜口径，不如规则引擎自己分组统计 —— 确定性、可解释、不吃网络。
DIST_FIELDS = ("severity", "level", "status", "stage", "risk_type", "category",
               "type", "cont_type", "asset_type", "source", "channel", "region",
               "industry", "position", "salary_grade", "provider", "priority")

GROUP_HINTS = [
    ("严重", ("severity", "level")),
    ("等级", ("severity", "level", "salary_grade")),
    ("状态", ("status",)),
    ("阶段", ("stage",)),
    ("类型", ("risk_type", "cont_type", "asset_type", "category", "type")),
    ("渠道", ("channel",)),
    ("来源", ("source",)),
    ("区域", ("region",)),
    ("行业", ("industry",)),
    ("部门", ("owner_dept", "dept_code")),
]


def asks_distribution(q: str) -> bool:
    """问的是"分布/各…数量/多少家"，不是"有哪些"。"""
    # 注意：不要用「总数」判定分布 —— "员工总数是多少"问的是总数，
    # 按状态分组会答成分布。分布必须有分组语义（分布/各/按/占比）。
    return bool(re.search(
        r"分布|占比|构成|各自?的?数量|各.{1,8}的?(数量|个数)|按.{1,8}(分组|分布|统计)"
        r"|多少(个|条|家|份|人)|数量$", q))


def pick_group_field(q: str, keys: set[str]) -> str | None:
    for word, cands in GROUP_HINTS:
        if word in q:
            for c in cands:
                if c in keys:
                    return c
    for f in DIST_FIELDS:
        if f in keys:
            return f
    return None


def _hinted_field(q: str, keys: set[str]) -> str | None:
    """只有问题里明说了维度（等级/状态/阶段…）才算命中，避免随便挑个字段凑数。"""
    for word, cands in GROUP_HINTS:
        if word in q:
            for c in cands:
                if c in keys:
                    return c
    return None


def qp_group_count(role: str, candidates: list[str], question: str) -> dict | None:
    """按维度分组计数。问"客户数量"时按客户去重，问"合同数量"时按记录数。

    candidates 来自问题里所有类型词，按"问题点名的维度"挑最合适的那个类型：
      "各类风险等级的客户数量" → customer 没有等级字段，customer_risk 有 severity
      → 选 customer_risk（否则会把客户表按 source 分组，主体跑偏）
    """
    from .kg_llm import _type_fields
    q = question

    otype = field = None
    for t in candidates:                       # 先找"问题点名维度"能对上的类型
        if t not in visible_types(role):
            continue
        hf = _hinted_field(q, _type_fields(t))
        if hf:
            otype, field = t, hf
            break
    if not otype:                              # 再退回各类型自己的首选字段
        for t in candidates:
            if t not in visible_types(role):
                continue
            f = pick_group_field(q, _type_fields(t))
            if f:
                otype, field = t, f
                break
    if not otype or not field:
        return None

    by_customer = bool(re.search(r"客户|多少家", q)) and otype in (
        "customer_risk", "contract", "order", "invoice", "receipt",
        "opportunity", "lead", "proposal", "customer_followup")
    extra = ""
    if re.search(r"活跃|未关闭|未解决|未修复|待处理|待修复", q):
        extra = " AND COALESCE(json_extract(properties,'$.status'),'') NOT IN ('Closed','Cancelled')"

    clause, params = perm_clause()
    agg = "COUNT(DISTINCT name)" if by_customer else "COUNT(*)"
    con = get_db()
    try:
        rows = con.execute(
            f"SELECT json_extract(properties,'$.{field}') AS g, {agg} AS n "
            f"FROM object_instance WHERE object_type=? AND {clause}{extra} "
            f"GROUP BY g ORDER BY n DESC", (otype, *params)).fetchall()
    finally:
        con.close()
    rows = [(r["g"], r["n"]) for r in rows]
    if not rows:
        return None

    total = sum(n for _, n in rows)
    unit = "个客户" if by_customer else "条"
    label = type_cn(otype)
    # 部门编码翻译成中文名：用户不该看到 DEP-004
    if field in ("dept_code", "owner_dept"):
        con = get_db()
        try:
            name_map = {r[0]: r[1] for r in con.execute(
                "SELECT object_id, name FROM object_instance WHERE object_type='department'")}
        finally:
            con.close()
        rows = [(name_map.get(g, g), n) for g, n in rows]
    lines = [f"📊 {label}按「{field}」分布（共 {total:,} {unit}）："]
    for g, n in rows[:12]:
        share = (n / total * 100) if total else 0
        lines.append(f"  {g or '未标注'}：{n:,} {unit}（{share:.1f}%）")
    return {"success": True, "data": [{"group": g, "value": n} for g, n in rows],
            "evidence": [], "aggregate_basis": True,
            "agg_label": f"{label}·{field}", "agg_unit": "条",
            "answer_override": "\n".join(lines)}


# ---- 引擎实验开关（A/B 用）----
# 上一轮直接改行为导致校准从 84.7% 掉到 83.7%，所以这里改成"默认关闭 + 可独立开关"，
# 先用 dsh/calibrate_confidence.py --compare 逐条对比，净提升才转正。
# 校准 A/B 结论（dsh/calibrate_confidence.py --compare，98 条）：
#   条件过滤 净 +2、哪个最多 净 +1、两者都开 净 +3 且零退步 → 已默认开启。
# 要回退可设 KG_V2_FILTER=0 / KG_V2_TOP=0。
ENGINE_V2_FILTER = os.environ.get("KG_V2_FILTER", "1") == "1"   # 数量条件过滤
ENGINE_V2_TOP = os.environ.get("KG_V2_TOP", "1") == "1"          # 哪个X最多


# ---- C3. 数量条件过滤：超过/大于 N 万 ----
FILTER_RE = re.compile(r"(超过|大于|高于|不低于|至少|少于|小于|低于|不超过)\s*(\d+(?:\.\d+)?)\s*(万|亿)?")
AMOUNT_KEYS = ("total_amount", "amount", "cost", "total", "budget", "estimated_value")


def qp_filtered(role: str, candidates: list[str], question: str) -> dict | None:
    m = FILTER_RE.search(question)
    if not m or not candidates:
        return None
    op_raw = m.group(1)
    num = float(m.group(2)) * {"万": 1e4, "亿": 1e8}.get(m.group(3) or "", 1)
    op = ">" if op_raw in ("超过", "大于", "高于") else \
         ">=" if op_raw in ("不低于", "至少") else \
         "<" if op_raw in ("少于", "小于", "低于") else "<="

    from .kg_llm import _type_fields
    otype = field = None
    for t in candidates:
        if t not in visible_types(role):
            continue
        keys = _type_fields(t)
        f = next((k for k in AMOUNT_KEYS if k in keys), None)
        if f:
            otype, field = t, f
            break
    if not otype:
        return None

    clause, params = perm_clause()
    con = get_db()
    try:
        rows = [dict(x) for x in con.execute(
            f"SELECT object_id, name, properties FROM object_instance "
            f"WHERE object_type=? AND {clause} "
            f"AND CAST(json_extract(properties,'$.{field}') AS REAL) {op} ? "
            f"ORDER BY CAST(json_extract(properties,'$.{field}') AS REAL) DESC LIMIT 20",
            (otype, *params, num)).fetchall()]
        # 总数单独算：列表有 LIMIT 20，不能当总数（曾把 312 条说成 20 条）
        total = con.execute(
            f"SELECT COUNT(*) FROM object_instance "
            f"WHERE object_type=? AND {clause} "
            f"AND CAST(json_extract(properties,'$.{field}') AS REAL) {op} ?",
            (otype, *params, num)).fetchone()[0]
    finally:
        con.close()
    if not rows:
        return None

    label = type_cn(otype)
    unit = "亿" if num >= 1e8 else "万"
    div = 1e8 if unit == "亿" else 1e4
    shown = min(len(rows), 12)
    lines = [f"📋 {label}（{field} {op_raw} {num / div:,.2f} {unit}）共 {total} 条" +
             (f"，显示前 {shown} 条：" if total > shown else "：")]
    for r in rows[:12]:
        p = json.loads(r["properties"] or "{}")
        lines.append(f"  · {display_name(otype, r['object_id'], r['name'], p)}  "
                     f"{float(p.get(field) or 0) / div:,.2f} {unit}")
    return {"success": True, "data": rows, "evidence": rows[:12],
            "answer_override": "\n".join(lines)}


# ---- C4. "哪个X最多"：按维度分组取 Top ----
TOP_DIM_HINTS = [("城市", ("location", "city", "region")), ("地区", ("region", "location")),
                 ("行业", ("industry",)), ("部门", ("owner_dept", "dept_code")),
                 ("渠道", ("channel",)), ("来源", ("source",)),
                 ("作者", ("author_emp",)), ("厂商", ("provider",)),
                 ("提交", ("author_emp",)), ("代码", ("author_emp",))]


def qp_top_dimension(role: str, candidates: list[str], question: str) -> dict | None:
    if not re.search(r"哪个.{0,8}最多|哪家.{0,8}最多|最多的是谁|谁最多", question):
        return None
    from .kg_llm import _type_fields
    otype = field = None
    for t in candidates:
        if t not in visible_types(role):
            continue
        keys = _type_fields(t)
        for word, cands in TOP_DIM_HINTS:
            if word in question:
                f = next((c for c in cands if c in keys), None)
                if f:
                    otype, field = t, f
                    break
        if otype:
            break
    if not otype:
        return None

    clause, params = perm_clause()
    con = get_db()
    try:
        rows = [(r["g"], r["n"]) for r in con.execute(
            f"SELECT json_extract(properties,'$.{field}') AS g, COUNT(*) AS n "
            f"FROM object_instance WHERE object_type=? AND {clause} "
            f"GROUP BY g ORDER BY n DESC LIMIT 5", (otype, *params)).fetchall()
            if r["g"]]
    finally:
        con.close()
    if not rows:
        return None

    lines = [f"📊 {type_cn(otype)}按「{field}」最多的是：{rows[0][0]}（{rows[0][1]:,} 条）"]
    for g, n in rows:
        lines.append(f"  {g}：{n:,} 条")
    return {"success": True, "data": [{"group": g, "value": n} for g, n in rows],
            "evidence": [], "aggregate_basis": True,
            "agg_label": f"{type_cn(otype)}·{field}", "agg_unit": "条",
            "answer_override": "\n".join(lines)}


ENGINE_V2_GROUPFILTER = os.environ.get("KG_V2_GROUPFILTER", "1") == "1"   # 分组计数 + 阈值（已转正）
ENGINE_V2_REVERSE = os.environ.get("KG_V2_REVERSE", "0") == "1"          # 数据集→实验→模型 反向链路
ENGINE_V2_PLAN = os.environ.get("KG_V2_PLAN", "0") == "1"                # 多步查询规划（P0）
ENGINE_V2_SPEC = os.environ.get("KG_V2_SPEC", "0") == "1"                # QuerySpec 语义层（全局）
# 逐类型迁移：只让列出的类型走 spec，其余照旧
# 默认只放已经过 A/B 的两个类型（model / contract）；设成空串可全部关闭
_SPEC_ENV = os.environ.get("KG_V2_SPEC_TYPES")
SPEC_TYPES = ({"model", "contract", "order", "employee", "commission", "revenue_monthly",
               "customer", "experiment", "bug", "asset", "incident", "project",
               "department", "product", "gpu_usage"}
              if _SPEC_ENV is None
              else {t.strip() for t in _SPEC_ENV.split(",") if t.strip()})
ENGINE_V2_CMP = os.environ.get("KG_V2_CMP", "1") == "1"                  # 对比 / 趋势（已转正）


def _periods_in_question(q: str) -> list[dict]:
    """从问题里抽出 2 个以上时间区间（今年/去年/Q1/Q3/上半年…）"""
    found: list[dict] = []
    seen: set[str] = set()

    def add(key: str, tf: dict):
        if key not in seen:
            seen.add(key)
            found.append({"key": key, **tf})

    import datetime as _dt
    now_year = _dt.date.today().year
    for word, dy in (("今年", 0), ("去年", -1), ("前年", -2)):
        if word in q:
            add(word, {"year": now_year + dy})
    for qn in ("Q1", "Q2", "Q3", "Q4"):
        if qn in q.upper():
            add(qn, {"year": now_year, "quarter": qn})
    for word in ("上半年", "下半年"):
        if word in q:
            add(word, {"year": now_year, "half": word})
    return found


def qp_compare(role: str, question: str, parsed: dict) -> dict | None:
    """两期对比：'今年和去年营收对比' → 两个数 + 差值"""
    periods = _periods_in_question(question)
    # 口语里常把"对比"说成"和去年比 / 跟Q1比"，只认"对比/比较"会漏掉后者
    _cmp = (re.search(r"对比|比较|相比|vs|差异", question, re.I)
            or re.search(r"(和|与|跟).{0,8}(今年|去年|前年|上半年|下半年|[Qq][1-4]).{0,4}比", question))
    if len(periods) < 2 or not _cmp:
        return None
    # 按时间正序排，否则"今年和去年比"会输出"去年→今年 +12.67 亿"这种反号结论
    _sub = {"Q1": 1, "Q2": 4, "Q3": 7, "Q4": 10, "上半年": 0, "下半年": 6}
    periods = sorted(periods, key=lambda p: (
        p.get("year") or 0, _sub.get(p.get("quarter") or p.get("half"), 0)))
    metric = "$.profit" if re.search(r"利润|盈利|赚", question) else "$.total_amount"
    label = "利润" if metric == "$.profit" else ("合同金额" if "合同" in question else "营收")
    use_contract = "合同" in question and "金额" in question

    vals = []
    for p in periods[:2]:
        tf = {k: v for k, v in p.items() if k != "key"}
        if use_contract:
            # "合同金额对比" 必须查合同表，不能拿营收顶替
            con = get_db()
            try:
                qn = int(tf["quarter"][1]) if tf.get("quarter") else None
                sql = ("SELECT SUM(CAST(json_extract(properties,'$.total_amount') AS REAL)) "
                       "FROM object_instance WHERE object_type='contract' "
                       "AND effective_from LIKE ?")
                args = [f"{tf['year']}%"]
                if qn:
                    sql += (" AND SUBSTR(effective_from,6,2) BETWEEN ? AND ?")
                    args += [f"{(qn - 1) * 3 + 1:02d}", f"{qn * 3:02d}"]
                v = con.execute(sql, args).fetchone()[0] or 0
            finally:
                con.close()
            vals.append((p["key"], v))
            continue
        if "half" in tf:
            months = range(1, 7) if tf["half"] == "上半年" else range(7, 13)
            rows = aggregate_metric("revenue_monthly", metric, "SUM",
                                    {"year": tf["year"]}, {}, None,
                                    allowed_types=visible_types(role)) or []
            total = 0.0
            con = get_db()
            try:
                for m in months:
                    v = con.execute(
                        "SELECT SUM(CAST(json_extract(properties," + f"'{metric}'" +
                        ") AS REAL)) FROM object_instance WHERE object_type='revenue_monthly' "
                        "AND json_extract(properties,'$.year')=? "
                        "AND CAST(json_extract(properties,'$.month') AS INTEGER)=?",
                        (str(tf["year"]), m)).fetchone()[0]
                    total += v or 0
            finally:
                con.close()
            vals.append((tf["half"], total))
        else:
            rows = aggregate_metric("revenue_monthly", metric, "SUM", tf, {}, None,
                                    allowed_types=visible_types(role)) or []
            vals.append((p["key"], sum(r.get("value") or 0 for r in rows)))
            # 按季度过滤需要自己算
            if tf.get("quarter"):
                con = get_db()
                try:
                    qn = int(tf["quarter"][1])
                    v = con.execute(
                        "SELECT SUM(CAST(json_extract(properties, ?) AS REAL)) "
                        "FROM object_instance WHERE object_type='revenue_monthly' "
                        "AND json_extract(properties,'$.year')=? "
                        "AND CAST(json_extract(properties,'$.month') AS INTEGER) BETWEEN ? AND ?",
                        (metric, str(tf["year"]), (qn - 1) * 3 + 1, qn * 3)).fetchone()[0]
                finally:
                    con.close()
                vals[-1] = (p["key"], v or 0)

    if not vals or all(v == 0 for _, v in vals):
        return None
    (k1, v1), (k2, v2) = vals[0], vals[1]
    diff = v2 - v1
    pct = (diff / v1 * 100) if v1 else 0
    lines = [f"📊 {label}对比：",
             f"  {k1}：{v1 / 1e8:.2f} 亿元",
             f"  {k2}：{v2 / 1e8:.2f} 亿元",
             f"  {k1} → {k2}：{diff / 1e8:+.2f} 亿元（{pct:+.1f}%）"]
    return {"success": True, "data": [{"group": k1, "value": v1},
                                      {"group": k2, "value": v2}],
            "evidence": [], "aggregate_basis": True,
            "answer_override": "\n".join(lines)}


def qp_trend(role: str, question: str, parsed: dict) -> dict | None:
    """月度趋势：'今年营收趋势' → 12 个月序列 + 首末变化"""
    if "趋势" not in question and "走势" not in question:
        return None
    metric = "$.profit" if re.search(r"利润|盈利", question) else "$.total_amount"
    year = (parsed.get("time_filter") or {}).get("year") or date.today().year
    con = get_db()
    try:
        rows = con.execute(
            "SELECT CAST(json_extract(properties,'$.month') AS INTEGER) m, "
            f"SUM(CAST(json_extract(properties,{metric!r}) AS REAL)) v "
            "FROM object_instance WHERE object_type='revenue_monthly' "
            "AND json_extract(properties,'$.year')=? GROUP BY m ORDER BY m",
            (str(year),)).fetchall()
    finally:
        con.close()
    if not rows:
        return None
    vals = [(r["m"], r["v"] or 0) for r in rows]
    first, last = vals[0][1], vals[-1][1]
    peak = max(vals, key=lambda x: x[1])
    lines = [f"📈 {year} 年月度趋势（共 {len(vals)} 个月）："]
    lines += [f"  {m} 月：{v / 1e8:.2f} 亿元" for m, v in vals]
    lines.append(f"  首月 {first / 1e8:.2f} → 末月 {last / 1e8:.2f} 亿元；"
                 f"峰值 {peak[0]} 月 {peak[1] / 1e8:.2f} 亿元")
    return {"success": True, "data": [{"group": f"{m}月", "value": v} for m, v in vals],
            "evidence": [], "aggregate_basis": True,
            "answer_override": "\n".join(lines)}
ENGINE_V2_DEPT = os.environ.get("KG_V2_DEPT", "1") == "1"     # 指定部门的人数（已修正在职口径，转正）


def qp_group_threshold(role: str, candidates: list[str], question: str) -> dict | None:
    """'Bug 数量超过 100 条的模块' —— 先按维度 GROUP BY 计数，再筛阈值。"""
    m = re.search(r"(超过|大于|高于)\s*(\d+)\s*(条|个)?", question)
    if not m or not candidates:
        return None
    limit = int(m.group(2))

    from .kg_llm import _type_fields
    otype = field = None
    for t in candidates:
        if t not in visible_types(role):
            continue
        keys = _type_fields(t)
        f = _hinted_field(question, keys)          # 问题点名的维度
        if f is None:                              # 没点名就退到项目/类型这类天然分组字段
            f = next((k for k in ("proj_code", "bug_type", "type", "category") if k in keys), None)
        if f:
            otype, field = t, f
            break
    if not otype:
        return None

    clause, params = perm_clause()
    con = get_db()
    try:
        rows = [(r["g"], r["n"]) for r in con.execute(
            f"SELECT json_extract(properties,'$.{field}') AS g, COUNT(*) AS n "
            f"FROM object_instance WHERE object_type=? AND {clause} "
            f"GROUP BY g HAVING n > ? ORDER BY n DESC", (otype, *params, limit)).fetchall()
            if r["g"]]
    finally:
        con.close()
    if not rows:
        # 空结果也是结论：没有任何一组超过阈值，不能交回旧策略答成"分布"
        _label = type_cn(otype)
        return {"success": True, "data": [], "evidence": [], "aggregate_basis": True,
                "agg_label": f"{_label}·{field}", "agg_unit": "条",
                "answer_override": f"📊 {_label}按「{field}」分组，共 0 组数量 > {limit}。"}

    label = type_cn(otype)
    lines = [f"📊 {label}按「{field}」分组，数量 > {limit} 的有 {len(rows)} 组："]
    for g, n in rows[:10]:
        lines.append(f"  {g}：{n:,} 条")
    if field != "module" and "模块" in question:
        lines.append(f"  （注：图谱里没有「模块」维度，这里按「{field}」统计）")
    return {"success": True, "data": [{"group": g, "value": n} for g, n in rows],
            "evidence": [], "aggregate_basis": True,
            "agg_label": f"{label}·{field}", "agg_unit": "条",
            "answer_override": "\n".join(lines)}


def qp_reverse_dataset_models(role: str, question: str, parsed: dict) -> dict | None:
    """'哪些模型用了通用中文语料' —— dataset ←uses← experiment →trains→ model 反向走。"""
    if "模型" not in question or not re.search(r"用了|使用|训练", question):
        return None
    vis = visible_types(role)
    if not ({"model", "experiment", "dataset"} <= vis):
        return None

    # 从问题里取数据集关键词：优先"用了/使用"后面的短语，否则退到 dataset 类型词
    m = re.search(r"(?:用了|使用|基于)\s*([\u4e00-\u9fa5A-Za-z0-9\-]{2,12})", question)
    keyword = m.group(1) if m else None
    if not keyword:
        return None

    con = get_db()
    try:
        ds_ids = [r[0] for r in con.execute(
            "SELECT object_id FROM object_instance WHERE object_type='dataset' "
            "AND (name LIKE ? OR json_extract(properties,'$.category') LIKE ?) LIMIT 200",
            (f"%{keyword}%", f"%{keyword}%")).fetchall()]
        if not ds_ids:
            return None
        marks = ",".join("?" * len(ds_ids))
        exp_ids = [r[0] for r in con.execute(
            f"SELECT DISTINCT from_id FROM relation_instance WHERE relation_type='uses' "
            f"AND from_type='experiment' AND to_type='dataset' AND to_id IN ({marks})",
            ds_ids).fetchall()]
        if not exp_ids:
            return None
        marks_e = ",".join("?" * len(exp_ids))
        model_ids = [r[0] for r in con.execute(
            f"SELECT DISTINCT to_id FROM relation_instance WHERE relation_type='trains' "
            f"AND from_type='experiment' AND to_type='model' AND from_id IN ({marks_e})",
            exp_ids).fetchall()]
        models = []
        for mid in model_ids[:20]:
            r = con.execute("SELECT name, properties FROM object_instance "
                            "WHERE object_type='model' AND object_id=?", (mid,)).fetchone()
            if r:
                models.append((mid, r[0]))
    finally:
        con.close()
    if not models:
        return None

    lines = [f"🔗 用了「{keyword}」类数据集的模型（经 实验→模型 链路）：共 {len(models)} 个"]
    for mid, name in models[:10]:
        lines.append(f"  · {name}（{mid}）")
    lines.append(f"  （链路：{len(ds_ids)} 个数据集 → {len(exp_ids)} 个实验 → {len(models)} 个模型）")
    return {"success": True, "data": [{"name": n, "value": 1} for _, n in models],
            "evidence": [], "answer_override": "\n".join(lines)}
ENGINE_V2_GUARD = os.environ.get("KG_V2_GUARD", "1") == "1"   # 防编造：库里没有的概念直接说没有（净 +2，已转正）

# 图谱里压根没有的概念。校准发现问「员工满意度」「客户 NPS」时，
# 引擎会顺着"员工""客户"几个字硬答出一堆无关记录，且给 0.85 高分 —— 这是编造。
UNSUPPORTED_CONCEPTS = ("满意度", "NPS", "净推荐", "财报", "市场份额", "专利数", "股票")


def qp_unsupported(role: str, question: str) -> dict | None:
    hit = next((w for w in UNSUPPORTED_CONCEPTS if w in question), None)
    if not hit:
        return None
    return {"success": True, "evidence": [], "confidence_override": 0.0,
            "answer_override": f"抱歉，知识图谱中没有找到与「{hit}」相关的数据"
                               f"（严格模式不做推测）。"}


def qp_dept_headcount(role: str, question: str) -> dict | None:
    """'研发中心有多少人' —— 原来只按部门列出所有人，不针对具体部门。"""
    if not re.search(r"多少|几个人|几名|人数", question):
        return None
    if "employee" not in visible_types(role) or "department" not in visible_types(role):
        return None
    con = get_db()
    try:
        depts = con.execute(
            "SELECT object_id, name FROM object_instance WHERE object_type='department'").fetchall()
        hit = next(((r["object_id"], r["name"]) for r in depts
                    if r["name"] and r["name"] in question), None)
        if not hit:
            return None
        dept_id, dept_name = hit
        clause, cparams = perm_clause(alias="e")
        n = con.execute(
            "SELECT COUNT(*) FROM object_instance e "
            "JOIN relation_instance r ON r.from_type='employee' AND r.from_id=e.object_id "
            "AND r.relation_type='belongs_to' AND r.to_type='department' AND r.to_id=? "
            f"WHERE e.object_type='employee' AND json_extract(e.properties,'$.status')='在职' "
            f"AND {clause}", (dept_id, *cparams)).fetchone()[0]
    finally:
        con.close()
    if not n:
        return None
    return {"success": True, "data": [{"group": dept_name, "value": n}],
            "evidence": [], "aggregate_basis": True,
            "agg_label": dept_name, "agg_unit": "人",
            "answer_override": f"👥 {dept_name} 在职 {n} 人（按 belongs_to 关系统计）"}


# ---- D. 客户风险 ----
def qp_risk_top(role: str, limit: int = 10) -> dict | None:
    rows = _qp_rows("customer_risk", role, limit=400,
                    order="COALESCE(effective_from,'') DESC")
    if not rows:
        return None
    rank = {s: i for i, s in enumerate(SEVERITY_ORDER)}
    rows.sort(key=lambda r: (rank.get(r["properties"].get("severity"), 99),
                             r["properties"].get("found_date") or ""))
    top = rows[:limit]
    lines = [f"⚠️ 客户风险 Top {len(top)}（按严重度 紧急>高>中>低 排序）："]
    for i, r in enumerate(top, 1):
        p = r["properties"]
        cust = _customer_name(r["name"]) if r["name"].startswith("CUST-") else r["name"]
        lines.append(f"  {i}. [{p.get('severity')}] {cust}  {p.get('risk_type')}  "
                     f"{p.get('status')}  {p.get('found_date')}")
    return {"success": True, "data": top, "evidence": top,
            "answer_override": "\n".join(lines)}


# ---- E. 模型版本 → 数据集（跨域关系链）----
def qp_model_datasets(role: str, version_hint: str | None, model_hint: str | None = None) -> dict | None:
    vis = visible_types(role)
    if "dataset" not in vis or not ({"model", "model_version", "experiment"} & vis):
        return None
    # 先按模型名把范围收窄：库里 v2.0 有 5 个（MDL-001..005），
    # 只按版本号取第一行会串到别的模型上（"DeepMind Pro v2.0" 答成 Skywork-M v2.0）
    hint_code = None
    if model_hint:
        # 先精确匹配名字：LIKE '%DeepMind Pro%' 会把 "DeepMind Pro V2" 一起命中，
        # 而默认按时间倒序排序，结果反而选中了更长的那个模型
        ms = _qp_rows("model", role, where="AND name=?", params=(model_hint,), limit=1)
        if not ms:
            ms = _qp_rows("model", role, where="AND name LIKE ?",
                          params=(f"%{model_hint}%",), limit=1)
        if ms:
            hint_code = ms[0]["id"]
    mv = None
    if version_hint:
        where = "AND json_extract(properties,'$.version')=?"
        params: list = [version_hint]
        if hint_code:
            where += " AND json_extract(properties,'$.model_code')=?"
            params.append(hint_code)
        rows = _qp_rows("model_version", role, where=where, params=tuple(params))
        if not rows:
            params[0] = f"%{version_hint}%"
            rows = _qp_rows(
                "model_version", role,
                where="AND json_extract(properties,'$.version') LIKE ?"
                      + (" AND json_extract(properties,'$.model_code')=?" if hint_code else ""),
                params=tuple(params))
        mv = rows[0] if rows else None
    model_code = (mv or {}).get("properties", {}).get("model_code") or hint_code
    if not model_code:
        return None

    con = get_db()
    try:
        exps = con.execute(
            "SELECT object_id,name,properties,effective_from FROM object_instance "
            "WHERE object_type='experiment' AND json_extract(properties,'$.model_code')=? "
            "ORDER BY COALESCE(effective_from,'') DESC LIMIT 50", (model_code,)).fetchall()
        ds_ids = [r[0] for r in con.execute(
            "SELECT DISTINCT to_id FROM relation_instance "
            "WHERE relation_type='uses' AND to_type='dataset' AND from_type='experiment' "
            "AND from_id IN (SELECT object_id FROM object_instance WHERE object_type='experiment' "
            "AND json_extract(properties,'$.model_code')=?)", (model_code,))]
        datasets = []
        for ds in ds_ids[:12]:
            o = con.execute("SELECT name, properties FROM object_instance "
                            "WHERE object_type='dataset' AND object_id=?", (ds,)).fetchone()
            if o:
                props = json.loads(o["properties"] or "{}")
                datasets.append({"type": "dataset", "id": ds,
                                 "name": display_name("dataset", ds, o["name"], props),
                                 "properties": props})
    finally:
        con.close()
    if not datasets:
        return None

    head = (mv or {}).get("name") or model_code
    # 版本自身只有 "v2.0 · MDL-001"，补上模型名更好读
    if model_code:
        mm = _qp_rows("model", role, where="AND object_id=?", params=(model_code,), limit=1)
        if mm:
            head = f"{mm[0]['name']} {(mv or {}).get('properties', {}).get('version', '')}".strip()
    lines = [f"🔗 {head} 训练用到的数据集（经实验 experiment --uses--> dataset）：",
             f"  关联实验 {len(exps)} 个，数据集 {len(datasets)} 个："]
    for d in datasets[:10]:
        p = d["properties"]
        lines.append(f"  · {d['name']}（{d['id']}） 类型 {p.get('category')}  "
                     f"规模 {p.get('size_k')}K  {p.get('status')}")
    return {"success": True, "data": {"version": head, "experiments": len(exps),
                                      "datasets": datasets},
            "evidence": datasets[:10], "answer_override": "\n".join(lines)}


# ---- E2. 客户级营收（sales 看不到 revenue_monthly，只能走订单）----
def qp_customer_revenue(role: str, cust_name: str, tf: dict, question: str) -> dict | None:
    vis = visible_types(role)
    if "customer" not in vis or "order" not in vis:
        return None
    con = get_db()
    try:
        c = con.execute(
            "SELECT object_id, name, properties FROM object_instance WHERE object_type='customer' "
            "AND (json_extract(properties,'$.name')=? OR json_extract(properties,'$.name') LIKE ?) LIMIT 1",
            (cust_name, f"%{cust_name}%")).fetchone()
        if not c:
            return None
        cust_id = c["object_id"]
        year = tf.get("year") if _has_explicit_time(question) else None
        where, params = "", []
        if year:
            where = "AND (o.effective_from LIKE ?)"
            params.append(f"{int(year)}%")
        rows = con.execute(
            "SELECT o.object_id, o.properties, o.effective_from FROM relation_instance r "
            "JOIN object_instance o ON o.object_type='order' AND o.object_id=r.from_id "
            "WHERE r.relation_type='for' AND r.to_type='customer' AND r.to_id=? "
            + ("AND o.effective_from LIKE ? " if year else "")
            + "ORDER BY o.object_id", (cust_id, *params)).fetchall()
    finally:
        con.close()
    if not rows:
        return None
    total = 0.0
    for r in rows:
        total += float(json.loads(r["properties"] or "{}").get("total_amount") or 0)
    cust_display = display_name("customer", cust_id, c["name"], json.loads(c["properties"] or "{}"))
    scope = f"{year} 年" if year else "全部年份"
    lines = [f"💰 {cust_display}（{cust_id}）{scope}订单营收：{fmt_money(total)}",
             f"   订单 {len(rows)} 笔"]
    for r in rows[:5]:
        p = json.loads(r["properties"] or "{}")
        lines.append(f"   · {r['object_id']}  {fmt_money(p.get('total_amount'))}  "
                     f"{p.get('status', '')}  {r['effective_from'] or ''}")
    return {"success": True, "data": {"customer": cust_display, "total": total,
                                      "orders": len(rows)},
            "evidence": [], "answer_override": "\n".join(lines)}


# ---- G. 通用聚合（指标驱动，不再维护类型白名单）----
def qp_generic_aggregate(role: str, otype: str, question: str, tf: dict) -> dict | None:
    vis = visible_types(role)
    if otype not in vis:
        return None
    q = question.lower()
    explicit = _has_explicit_time(q)
    time_filter = tf if explicit else None

    spec = metric_for(question)
    # "签了多少合同 / 有多少实验" 问的是条数，不是金额。
    # METRICS 里 "签了多少合同" 这个别名挂在 contract_amount(SUM) 上，
    # 直接采纳会答成"41.46 亿元"，所以数量词优先于指标别名。
    # "有多少X记录/几条" 问的是条数，不许被"预算/成本"这类金额词带去查营收
    countish = bool(re.search(r"多少|几个|几份|几条|几家|几名|数量|总数", q))
    force_count = bool(re.search(r"有多少|多少个|几条|几份|记录数", q))
    moneyish = any(w in q for w in MONEY_WORDS)
    metric_field, agg, unit, how = None, "COUNT", "", "条"
    if force_count:
        pass                                   # 明确问条数
    elif spec and spec[1].get("object_type") == otype and not (countish and not moneyish):
        metric_field = "$." + spec[1]["field"]
        agg = spec[1].get("agg", "SUM")
        unit = spec[1].get("unit", "")
        how = "元"
    elif moneyish:
        for f in AMOUNT_FIELDS:
            probe = aggregate_metric(otype, f, "SUM", time_filter, allowed_types=vis)
            if probe and probe[0]["value"]:
                metric_field, agg, how = f, "SUM", "元"
                break
        if not metric_field:
            return None      # 问金额但这类型没金额字段 → 交回旧策略
    rows = aggregate_metric(otype, metric_field, agg, time_filter, allowed_types=vis)
    if not rows:
        return None
    val = rows[0]["value"] or 0
    label = DISPLAY_RULES.get("labels", {}).get(otype, otype) if isinstance(DISPLAY_RULES, dict) else otype
    when = ""
    if time_filter:
        when = f"{time_filter.get('year', '')} 年" + (time_filter.get("quarter") or "")
        if time_filter.get("month") and not time_filter.get("quarter"):
            when += f"{time_filter['month']} 月"
    if agg.upper() == "COUNT":
        lines = [f"📊 {when}{label}共 {int(val):,} 条"]
    elif unit and unit != "元":
        # K / % 这类单位不能走 fmt_money，否则 12 万 K 会被写成"亿元"
        lines = [f"📊 {when}{label}{'合计' if agg.upper() == 'SUM' else agg}："
                 f"{val:,.0f} {unit}"]
    else:
        lines = [f"📊 {when}{label}{'合计' if agg.upper() == 'SUM' else agg}：{fmt_money(val)}"]
    return {"success": True, "data": rows, "evidence": [],
            "aggregate_basis": True,
            "agg_label": label,
            "agg_unit": "条" if agg.upper() == "COUNT" else (unit or "元"),
            "answer_override": "\n".join(lines)}


# ---- H. 按类型列举 ----
def qp_list_type(role: str, otype: str, question: str, tf: dict) -> dict | None:
    q = question.lower()
    # 问句里带数量条件（超过/大于/少于…）时，本分支只会"列举最近 N 条"，
    # 并没有真的按条件过滤 —— 标记出来，让置信度降权，别让用户以为它筛过了。
    unhandled = bool(re.search(r"(超过|大于|高于|不低于|少于|低于|小于|不超过|至少|最多)\s*\d", question))
    explicit = _has_explicit_time(q)
    where, params = "", ()
    if explicit and tf.get("year"):
        where = "AND (effective_from LIKE ? OR json_extract(properties,'$.year')=?)"
        params = (f"{int(tf['year'])}%", str(int(tf["year"])))
    # 单月过滤（"本月/9月"）：没有它，"本月新增线索"会把全年 300 条都列出来
    if explicit and tf.get("month") and not tf.get("quarter"):
        where += " AND SUBSTR(effective_from,6,2)=?"
        params = (*params, f"{int(tf['month']):02d}")
    # 状态过滤：'已交付的项目有哪些' 这类问题必须真的筛选，不能列全部再截断
    con0 = get_db()
    try:
        _vals = [r[0] for r in con0.execute(
            "SELECT DISTINCT json_extract(properties,'$.status') FROM object_instance "
            "WHERE object_type=? AND json_extract(properties,'$.status') IS NOT NULL", (otype,))]
    finally:
        con0.close()
    _hit_status = next((v for v in _vals if v and v in question), None)
    if _hit_status:
        where += " AND json_extract(properties,'$.status')=?"
        params = (*params, _hit_status)
    label = (DISPLAY_RULES.get("labels", {}) or {}).get(otype) or otype
    rows = _qp_rows(otype, role, where=where, params=params, limit=20)
    if not rows:
        # 显式时间过滤后为空 = 该时间段真的没有，不能退回"列全部"造成假象
        if explicit and (tf.get("month") or tf.get("year")):
            when = f"{tf.get('year', '')} 年" + (f"{tf.get('month')} 月" if tf.get("month") else "")
            return {"success": True, "data": [], "evidence": [], "total": 0,
                    "answer_override": f"📋 {label}：{when}暂无新增记录。"}
        return None
    # 总数单独查：列表有 LIMIT 20，不能拿它当总数
    # （曾出现"模型：共 20 条"，而库里其实有 35 个模型）
    _clause, _cparams = perm_clause()
    _con = get_db()
    try:
        total = _con.execute(
            f"SELECT COUNT(*) FROM object_instance WHERE object_type=? "
            f"AND {_clause} {where}", (otype, *_cparams, *params)).fetchone()[0]
    finally:
        _con.close()
    shown = min(len(rows), 12)
    lines = [f"📋 {label}：共 {total} 条" +
             (f"（按时间倒序，显示前 {shown} 条）" if total > shown else "")]
    for r in rows[:12]:
        p = r["properties"]
        bits = []
        for k in ("status", "severity", "category", "asset_type", "cont_type",
                  "total_amount", "amount", "cost"):
            if p.get(k):
                bits.append(f"{k}={p[k]}")
        lines.append(f"  · {r['name']}（{r['id']}） {r['date'] or ''} "
                     f"{'  '.join(bits[:3])}")
    return {"success": True, "data": rows, "evidence": rows[:12],
            "unhandled_constraint": unhandled, "total": total,
            "answer_override": "\n".join(lines)}


# ---- P0 正确性补充：排名/对比/计数类问法的专用分支 ----
# 旧逻辑遇到这些问法会掉进通用 ranking，统一答成"客户营收榜"（比亚迪 2.25 亿…），
# 置信度还很高。这里按问法落到正确的对象和度量上。

def qp_month_metric_rank(role: str, question: str, parsed: dict) -> dict | None:
    """'利润最高的月份 / 毛利率最低的月份' → 按月聚合后取 Top/Bottom。"""
    if "月" not in question:
        return None
    if not re.search(r"最高|最低|最大|最小|最好|最差", question):
        return None
    if "revenue_monthly" not in visible_types(role):
        return None
    if "毛利率" in question:
        field, agg, unit, label = "gm_pct", "AVG", "%", "毛利率"
    else:
        spec = metric_for(question)
        if spec and spec[1].get("object_type") == "revenue_monthly":
            field, agg = spec[1]["field"], spec[1].get("agg", "SUM")
            unit = spec[1].get("unit", "元")
            label = (spec[1].get("aliases") or [field])[0]
        elif re.search(r"利润|盈利|赚", question):
            field, agg, unit, label = "profit", "SUM", "元", "利润"
        else:
            field, agg, unit, label = "total_amount", "SUM", "元", "营收"
    tf = parsed.get("time_filter") or {}
    year = tf.get("year") if _has_explicit_time(question) else date.today().year
    order = "ASC" if re.search(r"最低|最小|最差", question) else "DESC"
    con = get_db()
    try:
        rows = con.execute(
            "SELECT CAST(json_extract(properties,'$.year') AS INTEGER) AS y, "
            "CAST(json_extract(properties,'$.month') AS INTEGER) AS m, "
            f"{agg}(CAST(json_extract(properties,'$.{field}') AS REAL)) AS v "
            "FROM object_instance WHERE object_type='revenue_monthly' "
            "AND CAST(json_extract(properties,'$.year') AS INTEGER)=? "
            f"GROUP BY y, m ORDER BY v {order} LIMIT 5", (int(year),)).fetchall()
    finally:
        con.close()
    if not rows:
        return None
    lines = [f"🏆 {year} 年{label}{'最高' if order == 'DESC' else '最低'}的月份："]
    data = []
    for i, r in enumerate(rows, 1):
        v = float(r["v"] or 0)
        data.append({"group": f"{r['y']}-{int(r['m']):02d}", "value": v})
        vtxt = f"{v:.1f}%" if unit == "%" else fmt_money(v)
        lines.append(f"  {i}. {r['y']}-{int(r['m']):02d} — {vtxt}")
    return {"success": True, "data": data, "evidence": [],
            "aggregate_basis": True, "agg_label": f"月度{label}", "agg_unit": unit,
            "answer_override": "\n".join(lines)}


def qp_customer_top(role: str, question: str) -> dict | None:
    """'前三大客户营收' → 按客户汇总订单金额取 TopN（不是全公司总营收）。"""
    m = re.search(r"(?:前|top)\s*([0-9一二三四五六七八九十]+)\s*(?:大|名)?\s*客户", question, re.I)
    if not m:
        return None
    _raw = m.group(1)
    if _raw.isdigit():
        _n = int(_raw)
    else:
        _cn = {"一": 1, "二": 2, "三": 3, "四": 4, "五": 5,
               "六": 6, "七": 7, "八": 8, "九": 9, "十": 10}
        _n = _cn.get(_raw, 0)
    if not any(w in question for w in ("营收", "收入", "订单", "金额", "贡献", "销售")):
        return None
    vis = visible_types(role)
    if "customer" not in vis or "order" not in vis:
        return None
    n = max(1, min(_n, 20))
    oc, op = perm_clause(alias="o")
    cc, cp = perm_clause(alias="c")
    con = get_db()
    try:
        rows = con.execute(
            "SELECT COALESCE(json_extract(c.properties,'$.name'), c.name) AS g, "
            "SUM(CAST(json_extract(o.properties,'$.total_amount') AS REAL)) AS v, "
            "COUNT(*) AS n "
            "FROM relation_instance r "
            "JOIN object_instance c ON c.object_type='customer' AND c.object_id=r.to_id "
            "JOIN object_instance o ON o.object_type='order' AND o.object_id=r.from_id "
            f"WHERE r.relation_type='for' AND {oc} AND {cc} "
            "GROUP BY c.object_id ORDER BY v DESC LIMIT ?", (*op, *cp, n)).fetchall()
    finally:
        con.close()
    if not rows:
        return None
    lines = [f"🏆 客户订单营收 Top{n}（口径：order.total_amount 按客户汇总）："]
    for i, r in enumerate(rows, 1):
        lines.append(f"  {i}. {r['g']} — {fmt_money(r['v'])}（{r['n']} 单）")
    return {"success": True, "data": [{"group": r["g"], "value": r["v"]} for r in rows],
            "evidence": [], "aggregate_basis": True,
            "agg_label": "客户订单营收", "agg_unit": "元",
            "answer_override": "\n".join(lines)}


def qp_order_count_top(role: str, question: str) -> dict | None:
    """'哪个客户订单最多' → 按订单笔数排（不是按订单金额排）。"""
    if "客户" not in question or "订单" not in question:
        return None
    if not re.search(r"最多|数量|几单|几个", question):
        return None
    if re.search(r"金额|营收|收入|贡献|总额", question):
        return None
    vis = visible_types(role)
    if "customer" not in vis or "order" not in vis:
        return None
    oc, op = perm_clause(alias="o")
    cc, cp = perm_clause(alias="c")
    con = get_db()
    try:
        rows = con.execute(
            "SELECT COALESCE(json_extract(c.properties,'$.name'), c.name) AS g, "
            "COUNT(*) AS n "
            "FROM relation_instance r "
            "JOIN object_instance c ON c.object_type='customer' AND c.object_id=r.to_id "
            "JOIN object_instance o ON o.object_type='order' AND o.object_id=r.from_id "
            f"WHERE r.relation_type='for' AND {oc} AND {cc} "
            "GROUP BY c.object_id ORDER BY n DESC LIMIT 5", (*op, *cp)).fetchall()
    finally:
        con.close()
    if not rows:
        return None
    lines = ["🏆 客户订单数 Top5（按订单笔数）："]
    for i, r in enumerate(rows, 1):
        lines.append(f"  {i}. {r['g']} — {r['n']} 单")
    return {"success": True, "data": [{"group": r["g"], "value": r["n"]} for r in rows],
            "evidence": [], "aggregate_basis": True,
            "agg_label": "客户订单数", "agg_unit": "单",
            "answer_override": "\n".join(lines)}


def qp_dept_top(role: str, question: str) -> dict | None:
    """'哪个部门人最多 / 员工最多的部门' → 部门在职人数排行。"""
    if "部门" not in question:
        return None
    if not re.search(r"哪", question) or not re.search(r"最多", question):
        return None
    vis = visible_types(role)
    if "employee" not in vis or "department" not in vis:
        return None
    ec, ep = perm_clause(alias="e")
    con = get_db()
    try:
        rows = con.execute(
            "SELECT d.name AS g, COUNT(*) AS n "
            "FROM object_instance e "
            "JOIN relation_instance r ON r.from_type='employee' AND r.from_id=e.object_id "
            "AND r.relation_type='belongs_to' AND r.to_type='department' "
            "JOIN object_instance d ON d.object_type='department' AND d.object_id=r.to_id "
            "WHERE e.object_type='employee' "
            "AND json_extract(e.properties,'$.status')='在职' "
            f"AND {ec} GROUP BY d.object_id ORDER BY n DESC LIMIT 5", (*ep,)).fetchall()
    finally:
        con.close()
    if not rows:
        return None
    lines = ["🏆 在职人数最多的部门："]
    for i, r in enumerate(rows, 1):
        lines.append(f"  {i}. {r['g']} — {r['n']} 人")
    return {"success": True, "data": [{"group": r["g"], "value": r["n"]} for r in rows],
            "evidence": [], "aggregate_basis": True,
            "agg_label": "部门在职人数", "agg_unit": "人",
            "answer_override": "\n".join(lines)}


def qp_bug_project_top(role: str, question: str) -> dict | None:
    """'哪个项目 bug 最多' → 按项目统计 Bug 数（旧逻辑答成 None—0 元）。"""
    if "项目" not in question or not re.search(r"bug|缺陷", question, re.I):
        return None
    if "最多" not in question:
        return None
    vis = visible_types(role)
    if "bug" not in vis or "project" not in vis:
        return None
    bc, bp = perm_clause(alias="b")
    # 「活跃 Bug」= status NOT IN (Closed, Cancelled)；不加这个口径会把
    # 已关闭的 Bug 一起算进"最多"，排序结果和研发口径对不上
    active = any(w in question for w in ("活跃", "未关闭", "未修复"))
    active_sql = (" AND json_extract(b.properties,'$.status') "
                  "NOT IN ('Closed','Cancelled')") if active else ""
    con = get_db()
    try:
        rows = con.execute(
            "SELECT json_extract(b.properties,'$.proj_code') AS g, COUNT(*) AS n "
            "FROM object_instance b WHERE b.object_type='bug' "
            "AND json_extract(b.properties,'$.proj_code') IS NOT NULL "
            f"{active_sql} AND {bc} GROUP BY g ORDER BY n DESC LIMIT 5", (*bp,)).fetchall()
        if not rows:
            return None
        names = {r[0]: r[1] for r in con.execute(
            "SELECT object_id, name FROM object_instance WHERE object_type='project'")}
    finally:
        con.close()
    lines = ["🏆 Bug 数量最多的项目" +
             ("（活跃口径：不含 Closed/Cancelled）" if active else "") + "："]
    data = []
    for i, r in enumerate(rows, 1):
        nm = names.get(r["g"], r["g"])
        data.append({"group": nm, "value": r["n"]})
        lines.append(f"  {i}. {nm} — {r['n']} 个 Bug")
    return {"success": True, "data": data, "evidence": [],
            "aggregate_basis": True, "agg_label": "项目Bug数", "agg_unit": "个",
            "answer_override": "\n".join(lines)}


def qp_dept_salary(role: str, question: str, parsed: dict) -> dict | None:
    """'战略投资部薪资' → 该部门薪资合计（sensitive 行仍按角色过滤）。"""
    if not re.search(r"薪资|工资", question):
        return None
    vis = visible_types(role)
    if "salary_record" not in vis or "department" not in vis or "employee" not in vis:
        return None
    dept = _dept_in_question(question, vis)
    if not dept:
        return None
    dept_id, dept_name = dept["id"], dept["name"]
    ec, ep = perm_clause(alias="e")
    sc, sp = perm_clause(alias="s")
    con = get_db()
    try:
        emps = [r[0] for r in con.execute(
            "SELECT e.object_id FROM object_instance e "
            "JOIN relation_instance r ON r.from_type='employee' AND r.from_id=e.object_id "
            "AND r.relation_type='belongs_to' AND r.to_type='department' AND r.to_id=? "
            f"WHERE e.object_type='employee' AND {ec}", (dept_id, *ep))]
        if not emps:
            return None
        marks = ",".join("?" * len(emps))
        # 原始条数（不带权限）：用来区分"这个部门本来就没记录"和"有记录但被行级权限挡住"
        raw_n = con.execute(
            f"SELECT COUNT(*) FROM object_instance WHERE object_type='salary_record' "
            f"AND name IN ({marks})", (*emps,)).fetchone()[0]
        row = con.execute(
            "SELECT COUNT(*) AS n, SUM(CAST(json_extract(s.properties,'$.total') AS REAL)) AS v "
            f"FROM object_instance s WHERE s.object_type='salary_record' "
            # 薪资表没有 emp_code 属性，员工编码存在 name 列（SAL.name = EMP-0001）
            f"AND s.name IN ({marks}) AND {sc}",
            (*emps, *sp)).fetchone()
    finally:
        con.close()
    n, total = int(row["n"] or 0), float(row["v"] or 0)
    if n == 0:
        if raw_n > 0:
            # 有数据但一行都取不到 = 行级权限拒绝（sensitive 只有老板能看）
            return {"success": True, "data": [], "evidence": [], "denied": True,
                    "answer_override": f"🚫 {dept_name} 的薪资记录当前角色无权查看。"}
        return {"success": True, "data": [], "evidence": [],
                "answer_override": f"📋 {dept_name} 暂无薪资记录。"}
    return {"success": True, "data": [{"group": dept_name, "value": total}],
            "evidence": [], "aggregate_basis": True,
            "agg_label": f"{dept_name}薪资", "agg_unit": "元",
            "answer_override": f"📊 {dept_name} 薪资合计：{fmt_money(total)}（{n} 条记录，{len(emps)} 名员工）"}


def plan_query(question: str, role: str, parsed: dict) -> dict | None:
    """规划器主入口：命中就返回结果，未命中返回 None 交给旧策略。"""
    q = question.lower()
    intent = parsed["intent"]
    vis = visible_types(role)
    named = [e for e in (parsed.get("named") or []) if e["type"] in vis]
    if not named:
        _d = _dept_in_question(question, vis)
        if _d:
            named = [_d]
            parsed["named"] = [_d]
    tps = [e for e in (parsed.get("type_words") or []) if e["type"] in vis]
    type_hint = parsed.get("type_hint") if parsed.get("type_hint") in vis else None
    tf = parsed.get("time_filter") or {}

    # A0- LLM 翻译层：只出受约束 spec，失败自动回退规则（KG_LLM_SPEC=1 才启用）
    r = qp_by_translator(role, question, parsed)
    if r:
        return r

    # A0- 补充策略：季度同比差额 / 平均值 / 阈值清单 / 分组度量 Top /
    #     客户双指标对比 / 具名实体+状态+度量（见 kg_planner_extra）
    r = qp_ext(role, question, parsed)
    if r:
        return r

    # A0- 先限定范围再排名：「研发中心负责的项目里预算最高的三个」
    # 必须排在 A0 之前，否则会被"具名实体 + 目标类型"直接答成关联清单
    r = qp_scoped_top(role, question, parsed)
    if r:
        return r

    # A0 实体 + 目标类型：沿语义层声明的单跳关系走
    # 「字节跳动的合同」必须返回那 12 份合同，而不是客户对象本身
    if named and tps:
        r = qp_follow_named(role, named, tps, question)
        if r:
            return r
        # 单跳走不通 → 交给多跳（部门→员工→task→项目这类）
        r = qp_multihop(role, named, tps, question)
        if r:
            return r

    # A0.4 部门薪资：named 是部门时不能当成"查这个部门对象"
    r = qp_dept_salary(role, question, parsed)
    if r:
        return r

    # A0.5 P0 专用排名/对比（先于通用 spec/ranking，避免掉进客户营收榜）
    for _qp in (qp_month_metric_rank, qp_customer_top, qp_order_count_top,
                qp_dept_top, qp_bug_project_top):
        if _qp is qp_month_metric_rank:
            r = _qp(role, question, parsed)
        else:
            r = _qp(role, question)
        if r:
            return r

    # A4 概览类（口语问法）：必须排在 spec 之前 ——
    # 否则"人员流动情况"会被当成"数一下 employee 有多少条"
    r = qp_overview(role, question)
    if r:
        return r

    # A3b 合同数排行（"哪家公司签的合同最多"）
    r = qp_contract_top(role, question)
    if r:
        return r

    # A1 QuerySpec：能压成受约束 spec 的（分组维度/阈值/合计）优先走统一编译
    if ENGINE_V2_SPEC or SPEC_TYPES:
        r = qp_spec(role, question, parsed)
        if r:
            return r

    # A2 对比 / 趋势（此前完全没策略，复杂题 C 类 0/6）
    if ENGINE_V2_CMP:
        r = qp_compare(role, question, parsed) or qp_trend(role, question, parsed)
        if r:
            return r

    # A3 GPU 成本排行（成本在 gpu_usage 上，不在实验对象里）
    r = qp_gpu_cost_top(role, question)
    if r:
        return r

    # A3b 度量 Top（"训练成本最高的实验"）：按对象汇总 METRICS 声明的度量字段
    r = qp_metric_top(role, question)
    if r:
        return r

    # A3c 佣金排名：commission 无销售员字段，按客户归集（旧逻辑会答成客户营收榜）
    r = qp_commission_top(role, question)
    if r:
        return r

    # A4 概览类（口语问法）：先取数、再汇总，不交给模型写 SQL
    r = qp_overview(role, question)
    if r:
        return r

    # A 具名人物 + 薪资/考勤
    person = next((e for e in named if e["type"] == "employee"), None)
    if person:
        tgt = next((e["type"] for e in tps
                    if e["type"] in ("salary_record", "attendance_monthly")), None)
        if tgt is None and any(w in q for w in ("薪资", "工资", "薪酬")):
            tgt = "salary_record"
        if tgt:
            # 先判权限：admin 看不到 salary_record 时，不能说"没有这个员工"
            # （那等于把"查不到"和"不许看"混为一谈，还泄露了员工是否存在）
            if tgt not in visible_types(role):
                _kind = "薪资" if tgt == "salary_record" else "考勤"
                return {"success": True, "evidence": [], "confidence_override": 0.0,
                        "answer_override": f"🚫 当前角色无权查看「{_kind}」数据。"
                                           f"请用有权限的账号（如老板）查看。"}
            r = qp_person_attr(role, person["name"], tgt)
            if r:
                return r
            # 具名人物在图谱里不存在 → 严格模式必须明说，不能兜底去列别人的薪资
            kind = "薪资" if tgt == "salary_record" else "考勤"
            return {"success": True, "evidence": [], "confidence_override": 0.0,
                    "answer_override": f"❌ 知识图谱里没有名为「{person['name']}」的员工，"
                                       f"无法给出其{kind}。严格模式下不做推测。"}

    # A2 点了人名但名字不在名字表里（如"张三"）→ 同样必须明说查不到
    if person is None and any(w in q for w in ("薪资", "工资", "薪酬", "考勤")):
        cand = _guess_person_name(question)
        tgt2 = next((e["type"] for e in tps
                     if e["type"] in ("salary_record", "attendance_monthly")), None)
        if tgt2 is None:
            tgt2 = ("attendance_monthly" if "考勤" in q else "salary_record")
        if cand and tgt2 in vis:
            r = qp_person_attr(role, cand, tgt2)
            if r:
                return r
            kind = "薪资" if tgt2 == "salary_record" else "考勤"
            return {"success": True, "evidence": [], "confidence_override": 0.0,
                    "answer_override": f"❌ 知识图谱里没有名为「{cand}」的员工，"
                                       f"无法给出其{kind}。严格模式下不做推测。"}

    # B 合同到期（lookup / list 都走这里：问"到期"就是要到期清单）
    if any(w in q for w in EXPIRY_WORDS) and "contract" in vis:
        r = qp_expiring_contracts(role)
        if r:
            return r

    # C 销售漏斗
    if any(w in q for w in FUNNEL_WORDS):
        r = qp_funnel(role)
        if r:
            return r

    # C2 分布/计数：先让规则引擎自己分组统计，避免"问数量却回清单"，
    #    也避免把这种问题甩给 LLM（同一问题两种口径的根源）
    # "研发中心有多少人" 这类问具体部门人数的，交给下面的部门分支/旧策略，
    # 别被"多少人→分布"抢走（否则会按 position 分组，答非所问）。
    # 同理"有多少个供应商"问的是总数，不该按 status 分布。
    _asks_headcount = bool(re.search(r"多少(人|名)|人数|几个人|几名", q))
    if asks_distribution(q) and not _asks_headcount and tps \
            and not re.search(r"(超过|大于|高于|低于|少于|不低于)\s*\d", q):
        r = qp_group_count(role, [e["type"] for e in tps], question)
        if r:
            return r

    # C3/C4 实验分支：默认关闭，A/B 验证净提升后由 KG_V2_* 开启
    if ENGINE_V2_GUARD:
        r = qp_unsupported(role, question)
        if r:
            return r
    if ENGINE_V2_DEPT:
        r = qp_dept_headcount(role, question)
        if r:
            return r
    if ENGINE_V2_FILTER and tps and FILTER_RE.search(q):
        r = qp_filtered(role, [e["type"] for e in tps], question)
        if r:
            return r
    if ENGINE_V2_GROUPFILTER and tps:
        r = qp_group_threshold(role, [e["type"] for e in tps], question)
        if r:
            return r
    if ENGINE_V2_REVERSE:
        r = qp_reverse_dataset_models(role, question, parsed)
        if r:
            return r
    if ENGINE_V2_TOP and tps:
        r = qp_top_dimension(role, [e["type"] for e in tps], question)
        if r:
            return r

    # D 客户风险
    if "customer_risk" in vis and "风险" in q:
        r = qp_risk_top(role)
        if r:
            return r

    # E 模型版本 → 数据集
    if "数据集" in q or "dataset" in q:
        mv = next((e for e in named if e["type"] == "model_version"), None)
        mh = next((e["name"] for e in named if e["type"] == "model"), None)
        r = qp_model_datasets(role, mv["name"] if mv else None, mh)
        if r:
            return r

    # F 具名客户 + 营收类问题 → 客户级营收（sales 看不到公司总营收）
    cust = next((e for e in named if e["type"] == "customer"), None)
    if cust and any(w in q for w in ("营收", "收入", "贡献", "买了多少", "花了多少", "订单额")):
        r = qp_customer_revenue(role, cust["name"], tf, question)
        if r:
            return r

    # F2 口径类型该角色不可见 → 直接说明。
    # 否则会掉进 LLM 兜底，用别的可见类型凑出一个数字冒充"公司总营收"（越权 + 误导）。
    # 限定条件：问题里没有可见的类型词。有的话说明还有别的查法
    # （如 sales 问"Top10 客户营收" → 走订单汇总，不该被 revenue_monthly 挡掉）。
    spec = metric_for(question)
    if spec and spec[1].get("object_type") not in vis and not tps \
            and any(w in q for w in MONEY_WORDS):
        t = spec[1]["object_type"]
        return {"success": True, "denied": True, "evidence": [],
                "confidence_override": 0.0,
                "answer_override": f"🚫 当前角色（{ROLE_CONFIG[role]['label']}）"
                                   f"无权查看「{type_cn(t)}」数据。"}

    # F3 有具名实体 → 交给旧的精确查找策略
    if named:
        return None

    # G 通用聚合
    if intent in ("aggregate", "aggregate_time", "aggregate_finance") and type_hint:
        r = qp_generic_aggregate(role, type_hint, question, tf)
        if r:
            return r

    # H 按类型列举
    if intent == "list" and type_hint:
        r = qp_list_type(role, type_hint, question, tf)
        if r:
            return r

    # I 越权明说：问的类型该角色不可见，不要拿别的类型的数据糊弄过去
    raw_tps = parsed.get("type_words") or []
    invisible = [e for e in raw_tps if e["type"] not in vis]
    if invisible and not tps:
        return {"success": True, "denied": True, "evidence": [],
                "confidence_override": 0.0,
                "answer_override": f"🚫 当前角色（{ROLE_CONFIG[role]['label']}）"
                                   f"无权查看「{invisible[0]['name']}」相关数据。"}
    return None

def _plan_worthy(question: str, parsed: dict) -> bool:
    """值不值得走多步规划：两个以上类型词（跨域），或明确的多跳措辞。"""
    tw = {e["type"] for e in (parsed.get("type_words") or [])}
    if len(tw) >= 2:
        return True
    return any(k in question for k in ("关联", "通过", "对比", "分别", "各自", "哪些", "怎么"))


def _answer_looks_wrong(result: dict, intent: str) -> bool:
    """规则答案形状可疑：返回单个对象、或只列了裸对象（没有任何汇总量）。

    典型症状：问「字节跳动的合同都买了哪些产品」返回一个 customer dict；
    问「和阿里云竞争输掉的商机」返回最近 20 条商机（条件没被应用）。
    这类答案置信度还很高，只能靠形状识别让位给规划器。
    """
    d = result.get("data")
    if isinstance(d, dict):
        return True
    if isinstance(d, list) and d and isinstance(d[0], dict):
        keys = set(d[0])
        if {"id", "name"} <= keys and not any(k in keys for k in ("value", "group")):
            return True
    return False


def qp_spec(role: str, question: str, parsed: dict) -> dict | None:
    """QuerySpec 路径：问题 → 受约束 spec → 统一编译成 SQL。

    只在能明确压成 spec 时才接管（选不出维度就返回 None 交给旧策略），
    所以不会和现有口径打架。
    """
    spec = _spec_from_question(question, parsed, role)
    if not spec:
        return None
    # 逐类型迁移：没列在白名单里的类型交回旧策略
    if SPEC_TYPES and spec["object_type"] not in SPEC_TYPES:
        return None
    try:
        rows = _spec_run(spec, role)
    except Exception:
        return None
    if not rows:
        return None
    return _render_spec(spec, rows)


def _measure_cn(otype: str, field: str) -> str:
    from .kg_spec import MEASURE_WORDS, SEMANTIC
    sem = SEMANTIC.get(otype) or {}
    if field in (sem.get("measures") or {}):
        # 语义层声明的别名优先（revenue_2026 这类新度量不必再改这里）
        words = MEASURE_WORDS.get(field) or ()
        if words:
            return words[0]
        return {"total_amount": "金额", "amount": "金额", "cost": "成本",
                "cost_total": "成本", "budget": "预算", "spent": "花费",
                "profit": "利润", "quantity": "数量", "duration_h": "时长",
                "accuracy": "准确率", "loss_final": "损失",
                "downtime_min": "停机时长", "params_billion": "参数量",
                "size_k": "数据量", "context_len": "上下文长度"}.get(field, field)
    if field in (sem.get("dimensions") or {}):
        return sem["dimensions"][field]
    return {"effective_from": "时间", "object_id": "编号"}.get(field, field)


def _render_spec(spec: dict, rows: list[dict], question: str = "") -> dict | None:
    """统一渲染 spec 执行结果（聚合 / 对象列表两种模式）。"""
    label = type_cn(spec["object_type"])
    if not spec.get("group_by") and spec.get("mode") not in ("objects", "compare") \
            and rows[0].get("value") is None:
        # 空集合上的 SUM/AVG/MAX 返回 NULL：交回后续策略按"查不到"处理
        return None

    if spec.get("mode") == "compare":
        from .kg_spec import SEMANTIC as _SEM
        sem = _SEM.get(spec["object_type"]) or {}

        def _side_label(side: str) -> tuple[str, str]:
            d = spec[side]
            rel = (sem.get("relations") or {}).get(d["relation"]) or {}
            hop = (rel.get("hops") or [(None, None, None)])[0]
            rev = (hop[3] == "rev") if len(hop) > 3 else bool(rel.get("reverse"))
            target = hop[1] if rev else hop[2]
            return rel.get("label", d["relation"]), _measure_cn(target, d["measure"])

        lrel, lmeasure = _side_label("left")
        rrel, rmeasure = _side_label("right")
        op_cn = {"gt": ">", "gte": "≥", "lt": "<", "lte": "≤",
                 "eq": "=", "ne": "≠"}.get(spec.get("op"), ">")
        shown = rows[:min(int(spec.get("limit") or 5), 5)]
        lines = [f"📊 共 {len(rows)} 个{label}满足「{lrel}{lmeasure}」{op_cn}"
                 f"「{rrel}{rmeasure}」" +
                 (f"（按差额排序，显示前 {len(shown)} 个）：" if len(rows) > len(shown) else "：")]
        for i, r in enumerate(shown, 1):
            props = json.loads(r.get("properties") or "{}")
            nm = display_name(spec["object_type"], r.get("object_id"), r.get("name"), props)
            lv, rv = r.get("v_left") or 0, r.get("v_right") or 0
            lines.append(f"  {i}. {nm} — {lrel} {fmt_money(lv)} vs "
                         f"{rrel} {fmt_money(rv)}（差 {fmt_money(abs(lv - rv))}）")
        return {"success": True, "data": rows, "evidence": rows[:10],
                "aggregate_basis": True, "spec": spec,
                "answer_override": "\n".join(lines)}

    if spec.get("mode") == "objects":
        from .kg_spec import SEMANTIC as _SEM
        sort = spec.get("sort") or {}
        sf = sort.get("field") or "effective_from"
        cn = _measure_cn(spec["object_type"], sf)
        direction = "倒序" if (sort.get("direction") or "desc").lower() == "desc" else "正序"
        lines = [f"📋 {label}按「{cn}」{direction}（共 {len(rows)} 条）："]
        for i, r in enumerate(rows, 1):
            props = json.loads(r.get("properties") or "{}")
            nm = display_name(spec["object_type"], r.get("object_id"),
                              r.get("name"), props)
            if sf == "object_id":
                vtxt = r.get("object_id", "")
            elif sf == ((_SEM.get(spec["object_type"]) or {}).get("time_field")):
                vtxt = r.get("effective_from") or ""
            else:
                raw = props.get(sf)
                try:
                    vtxt = fmt_money(float(raw))
                except (TypeError, ValueError):
                    vtxt = str(raw if raw is not None else "")
            lines.append(f"  {i}. {nm}（{r.get('object_id')}）— {vtxt}")
        return {"success": True, "data": rows, "evidence": rows[:10],
                "aggregate_basis": True, "spec": spec,
                "answer_override": "\n".join(lines)}

    if spec.get("top") and rows:
        cn = _sem_dim_cn(spec["object_type"], spec["group_by"])
        # 空维度值（team_code 为空的员工）不是合法分组，不能当成"最多的团队"
        rows = [r for r in rows if r.get("grp")]
        if not rows:
            return None
        v = rows[0]["value"] or 0
        if spec.get("agg") == "sum":
            # 分组求和极值（"项目预算合计最高的部门"）：值与规则层统一写成排名行，
            # 否则"研发中心（8.82 亿元）"这种单行格式不便于下游解析
            mcn = _measure_cn(spec["object_type"], spec.get("measure"))
            lines = [f"🏆 {label}「{mcn}」合计最高的{cn}：",
                     f"  1. {rows[0]['grp']} — {fmt_money(v)}"]
        elif spec.get("agg") in ("avg", "max", "min"):
            from .kg_spec import SEMANTIC as _SEM
            mcn = _measure_cn(spec["object_type"], spec.get("measure"))
            agg_cn = {"avg": "平均", "max": "最大", "min": "最小"}[spec["agg"]]
            _unit = (((_SEM.get(spec["object_type"]) or {}).get("measures") or {})
                     .get(spec.get("measure")) or {}).get("unit")
            vtxt = fmt_money(v) if _unit == "元" else f"{v:,.2f}"
            lines = [f"🏆 {label}{mcn}{agg_cn}最高的{cn}：{rows[0]['grp']}（{vtxt}）"]
        else:
            unit = "人" if spec["object_type"] == "employee" else "条"
            lines = [f"🏆 {label}最多的{cn}：{rows[0]['grp']}（{v:,} {unit}）"]
    elif spec.get("group_by"):
        cn = _sem_dim_cn(spec["object_type"], spec["group_by"])
        _limit = int(spec.get("limit") or 20)
        _n = sum(1 for r in rows if r.get("grp"))
        _full = len(rows) < _limit or _limit <= 1
        _tail = f"共 {_n} 组" if _full else f"显示前 {_n} 组（已截断）"
        if spec["agg"] == "sum":
            # 分组 + 金额：不能按"条"输出，否则"各产品线营收"会变成一串裸数字
            lines = [f"📊 {label}按「{cn}」合计（{_tail}）："]
            lines += [f"  {r['grp']}：{fmt_money(r['value'])}" for r in rows[:20]
                      if r.get("grp") and r.get("value") is not None]
        else:
            head = f"📊 {label}按「{cn}」分布：{_tail}"
            unit = "" if spec["agg"] in ("max", "min", "avg") else " 条"
            lines = [head] + [f"  {r['grp']}：{r['value']:,}{unit}" for r in rows[:20]
                              if r.get("grp") and r.get("value") is not None]
    elif spec["agg"] == "count":
        lines = [f"📊 {label}共 {rows[0]['value']:,} 条"]
    elif spec["agg"] == "sum":
        # 按度量单位呈现：金额走万/亿，数量/时长不能写成钱
        from .kg_spec import SEMANTIC as _SEM
        _mu = (((_SEM.get(spec["object_type"]) or {}).get("measures") or {})
               .get(spec.get("measure")) or {}).get("unit")
        _sv = rows[0]["value"]
        _stxt = fmt_money(_sv) if _mu in (None, "元") else f"{_sv:,.0f} {_mu}"
        lines = [f"📊 {label}合计 {_stxt}"]
    else:
        # AVG/MAX/MIN：金额类字段按"万/亿"呈现，否则裸数字很难读
        from .kg_spec import SEMANTIC as _SEM
        _m = spec.get("measure")
        _unit = (((_SEM.get(spec["object_type"]) or {}).get("measures") or {})
                 .get(_m) or {}).get("unit")
        _v = rows[0]["value"]
        _vtxt = fmt_money(_v) if _unit == "元" else f"{_v:,.2f}"
        _agg_cn = {"avg": "平均", "max": "最大", "min": "最小"}.get(spec["agg"], spec["agg"])
        lines = [f"📊 {label}{_agg_cn}：{_vtxt}"]
    return {"success": True, "data": rows, "evidence": rows[:10],
            "aggregate_basis": True,
            "spec": spec, "answer_override": "\n".join(lines)}


def qp_translated_spec(role: str, spec: dict, question: str = "") -> dict | None:
    """执行模型翻译出的 spec；结果渲染与规则 spec 完全共用。"""
    if spec.get("object_type") not in visible_types(role):
        return None
    try:
        rows = _spec_run(spec, role)
    except Exception:
        return None
    if not rows:
        return None
    out = _render_spec(spec, rows, question)
    if out:
        out["translator"] = "llm"
    return out


def qp_by_translator(role: str, question: str, parsed: dict) -> dict | None:
    """LLM 翻译 → 校验 → 执行。关闭时零开销；任何失败返回 None 交给规则层。

    前置路由：只有规则层容易翻车的"难形态"才调模型。实测在 58 条采样里，
    规则层已能答对的题仍会白花 3.3 秒调模型，而模型真正救回的只有 5 条
    （否定式阈值、活跃口径、关联对象聚合、双指标比较、时间+区域组合）。
    """
    if os.environ.get("KG_LLM_SPEC", "0") != "1":
        return None
    try:
        from .kg_translator import needs_llm, translate_spec
        if not needs_llm(question):
            return None
        tr = translate_spec(question, role, parsed)
    except Exception:  # noqa: BLE001
        return None
    spec = (tr or {}).get("spec")
    if not spec:
        return None
    out = qp_translated_spec(role, spec, question)
    if out:
        out["translate_ms"] = (tr or {}).get("ms", 0)
        out["translate_reason"] = (tr or {}).get("reason", "")
    return out


def _sem_dim_cn(otype: str, dim: str) -> str:
    from .kg_spec import SEMANTIC
    return (SEMANTIC.get(otype, {}).get("dimensions") or {}).get(dim, dim)


def qp_follow_named(role: str, named: list[dict], type_words: list[dict],
                    question: str) -> dict | None:
    """「字节跳动的合同」→ 返回该客户的合同，而不是客户自己。

    之前这类问题会掉进策略 1 的实体查找，把主体对象当答案返回，
    是复杂题基线里 A 类最主要的失败模式。
    """
    if not named or not type_words:
        return None
    ent = named[0]
    src_type = ent["type"]
    if src_type not in visible_types(role):
        return None
    # 问题里同时点名了"更深的类型"（产品/数据集/版本）时，不要停在浅层：
    # '字节跳动的合同买了哪些产品' 不能只返回 12 份合同
    if len(type_words) >= 2 and any(t["type"] in ("product", "dataset", "model_version")
                                   for t in type_words):
        return None

    # 逐个尝试问题里点名的目标类型，命中已声明的单跳关系就沿关系走
    for tw in type_words:
        target = tw["type"]
        if target == src_type or target not in visible_types(role):
            continue
        # 多类型词时（"研发中心的员工参与过哪些项目"）交给多跳分支挑最深的，
        # 否则会停在一跳的"员工"上答非所问
        if len(type_words) >= 2 and target == "employee":
            continue
        found = search_object_by_name(src_type, ent["name"])
        if not found:
            continue
        oid = found[0]["id"]
        rel = follow_relation(role, src_type, oid, target)
        if not rel:
            continue
        rows = rel["rows"]
        label = rel["label"]
        total = rel.get("count") or len(rows)
        lines = [f"🔗 {ent['name']} 的{label}：共 {total} 条" +
                 (f"（列表显示前 {len(rows)} 条）" if total > len(rows) else "")]
        for r in rows[:10]:
            try:
                props = json.loads(r.get("properties") or "{}")
            except (TypeError, ValueError):
                props = {}
            title = props.get("title") or props.get("name") or r.get("name") or r.get("object_id")
            extra = ""
            if props.get("total_amount") not in (None, ""):
                try:
                    extra = f" · {float(props['total_amount']) / 1e8:.2f} 亿元"
                except (TypeError, ValueError):
                    extra = ""
            lines.append(f"  · {r.get('object_id')} {title}{extra}")
        return {"success": True, "data": rows[:20], "evidence": rows[:10],
                "aggregate_basis": True,
                "agg_label": f"{ent['name']}·{label}", "agg_unit": "条",
                "answer_override": "\n".join(lines)}
    return None


def qp_multihop(role: str, named: list[dict], type_words: list[dict],
                question: str) -> dict | None:
    """单跳关系走不通时，用 kg_walk 走 1–3 跳（检索层补齐）。

    典型：'研发中心的员工参与过哪些项目' = 部门 → 员工 → task → 项目。
    """
    if not named or not type_words:
        return None
    # 薪资/考勤有专门分支（qp_person_attr），不能被多跳抢走
    if re.search(r"薪资|工资|薪酬|考勤", question):
        return None
    # "某模型用了什么数据集" 有专门分支（qp_model_datasets），同理
    if "数据集" in question and re.search(r"用了|使用|训练", question):
        return None
    ent = named[0]
    found = search_object_by_name(ent["type"], ent["name"])
    if not found:
        return None
    oid = found[0]["id"]

    # 多个候选类型时取"跳数最深"的那个：
    # '研发中心的员工参与过哪些项目' 员工是 1 跳、项目是 2 跳，用户要的是项目
    best = None
    for tw in type_words:
        target = tw["type"]
        if target == ent["type"] or target not in visible_types(role):
            continue
        if follow_relation(role, ent["type"], oid, target):
            continue                      # 单跳能到，交给 A0
        res = kg_walk(role, ent["type"], oid, target, 3, 500)   # 取全量再截断显示
        if not res.get("count"):
            continue
        depth = max(p["hop"] for p in res["paths"])
        if best is None or depth > best[0]:
            best = (depth, target, res)
    if not best:
        return None
    depth, target, res = best
    label = type_cn(target)
    total = res.get("total") or res["count"]
    shown = len(res["paths"])
    lines = [f"🔗 {ent['name']} 关联的{label}（{depth} 跳）：共 {total} 条" +
             (f"（下面显示前 {shown} 条）" if total > shown else "")]
    for p in res["paths"][:10]:
        lines.append(f"  · 第{p['hop']}跳 {p.get('name') or p['id']}"
                     f"（{p['id']}，经 {rel_cn(p['relation'])}）")
    return {"success": True, "data": res["paths"], "evidence": res["paths"][:10],
            "aggregate_basis": True, "agg_label": f"{ent['name']}·{label}",
            "agg_unit": "条", "answer_override": "\n".join(lines)}


CN_NUM = {"一": 1, "二": 2, "两": 2, "三": 3, "四": 4, "五": 5,
          "六": 6, "七": 7, "八": 8, "九": 9, "十": 10, "1": 1, "2": 2,
          "3": 3, "4": 4, "5": 5, "6": 6, "7": 7, "8": 8, "9": 9, "10": 10}


def qp_scoped_top(role: str, question: str, parsed: dict) -> dict | None:
    """「研发中心负责的项目里，预算最高的三个」这类"先按关系/属性限定范围，再排名"。

    旧链路上 A0 会先命中"具名实体 + 目标类型"，直接返回一坨关联清单，
    "最高/前N"被丢掉；这里把范围过滤 + 度量排序先做完，再交给渲染。
    只接管两类明确可算的口径，未命中返回 None 不猜。
    """
    q = question
    if not re.search(r"最高|最大|最多|最贵|最烧|top|排名|前\s*\d+", q, re.I):
        return None
    vis = visible_types(role)
    named = [e for e in (parsed.get("named") or []) if e["type"] in vis]
    if not named:
        return None
    n = 3
    m = re.search(r"(?:前|top\s*|最高的?)\s*([一二两三四五六七八九十]|\d+)\s*个?", q, re.I)
    if m:
        n = CN_NUM.get(m.group(1), 3)
    n = max(1, min(n, 20))
    tmap = {e["type"] for e in (parsed.get("type_words") or [])}

    for ent in named:
        # 口径 1：部门 → 项目预算 / 资产原值（属性 owner_dept 直接可筛）
        if ent["type"] == "department":
            target = next((t for t in ("project", "asset") if t in tmap), None)
            if target is None and "项目" in q and "project" in vis:
                target = "project"
            field = {"project": "budget", "asset": "cost"}.get(target or "")
            if not target or target not in vis or not field:
                continue
            if field not in q and not any(h in q for h in ("预算", "原值", "成本", "金额", "花费")):
                continue
            dept = search_object_by_name("department", ent["name"], limit=1)
            if not dept:
                continue
            did = dept[0]["id"]
            clause, params = perm_clause()
            con = get_db()
            try:
                rows = con.execute(
                    f"SELECT object_id, name, properties, "
                    f"CAST(json_extract(properties,'$.{field}') AS REAL) AS v "
                    f"FROM object_instance WHERE object_type=? AND "
                    f"json_extract(properties,'$.owner_dept')=? AND {clause} "
                    f"ORDER BY v DESC LIMIT ?", (target, did, *params, n)).fetchall()
                total = con.execute(
                    "SELECT COUNT(*) FROM object_instance WHERE object_type=? AND "
                    "json_extract(properties,'$.owner_dept')=? AND " + clause,
                    (target, did, *params)).fetchone()[0]
            finally:
                con.close()
            if not rows:
                continue
            metric_cn = "预算" if field == "budget" else "原值"
            lines = [f"🏆 {ent['name']}（{did}）负责的{type_cn(target)}中，"
                     f"{metric_cn}最高的 {len(rows)} 个（共 {total} 个）："]
            data = []
            for i, r in enumerate(rows, 1):
                v = float(r["v"] or 0)
                props = json.loads(r["properties"] or "{}")
                nm = display_name(target, r["object_id"], r["name"], props)
                lines.append(f"  {i}. {nm}（{r['object_id']}）— {fmt_money(v)}")
                data.append({"group": r["object_id"], "value": v, "name": nm})
            return {"success": True, "data": data, "evidence": [],
                    "aggregate_basis": True, "agg_unit": "元",
                    "answer_override": "\n".join(lines)}

        # 口径 2：模型 → 训练实验的 GPU 成本（成本在 gpu_usage，不在实验对象上）
        if ent["type"] == "model" and "experiment" in vis and "gpu_usage" in vis \
                and re.search(r"GPU|显卡|算力", q, re.I) and "成本" in q:
            model = search_object_by_name("model", ent["name"], limit=1)
            if not model:
                continue
            mid = model[0]["id"]
            con = get_db()
            try:
                rows = con.execute(
                    "SELECT json_extract(u.properties,'$.experiment_code') AS exp, "
                    "SUM(CAST(json_extract(u.properties,'$.cost_amount') AS REAL)) AS cost "
                    "FROM object_instance u "
                    "WHERE u.object_type='gpu_usage' "
                    "AND json_extract(u.properties,'$.experiment_code') IN ("
                    "  SELECT from_id FROM relation_instance WHERE relation_type='trains' "
                    "  AND from_type='experiment' AND to_type='model' AND to_id=?) "
                    "GROUP BY exp ORDER BY cost DESC LIMIT ?", (mid, n)).fetchall()
                names = {}
                if rows:
                    ids = [r["exp"] for r in rows]
                    marks = ",".join("?" * len(ids))
                    for r in con.execute(
                            f"SELECT object_id, name FROM object_instance "
                            f"WHERE object_type='experiment' AND object_id IN ({marks})",
                            (*ids,)).fetchall():
                        names[r["object_id"]] = r["name"]
            finally:
                con.close()
            if not rows:
                continue
            lines = [f"🏆 训练「{ent['name']}」的实验 GPU 成本排行"
                     f"（按 gpu_usage.cost_amount 汇总，Top{len(rows)}）："]
            data = []
            for i, r in enumerate(rows, 1):
                v = float(r["cost"] or 0)
                nm = names.get(r["exp"], r["exp"])
                label = r["exp"] if nm == r["exp"] else f"{r['exp']}（{nm}）"
                lines.append(f"  {i}. {label} — {fmt_money(v)}")
                data.append({"group": r["exp"], "value": v, "name": nm})
            return {"success": True, "data": data, "evidence": [],
                    "aggregate_basis": True, "agg_unit": "元",
                    "answer_override": "\n".join(lines)}
    return None


def qp_gpu_cost_top(role: str, question: str) -> dict | None:
    """「哪个实验的 GPU 成本最高」——成本在 gpu_usage.cost_amount 上，
    按 experiment_code 汇总后再取第一，而不是去实验对象里找金额字段。"""
    if not re.search(r"GPU|显卡|算力", question, re.I) or "成本" not in question:
        return None
    if "gpu_usage" not in visible_types(role):
        return None
    con = get_db()
    try:
        row = con.execute(
            "SELECT json_extract(properties,'$.experiment_code') AS exp, "
            "SUM(CAST(json_extract(properties,'$.cost_amount') AS REAL)) AS cost "
            "FROM object_instance WHERE object_type='gpu_usage' "
            "AND json_extract(properties,'$.experiment_code') IS NOT NULL "
            "GROUP BY exp ORDER BY cost DESC LIMIT 1").fetchone()
        if not row or not row["exp"]:
            return None
        exp = row["exp"]
        name = con.execute("SELECT name FROM object_instance WHERE object_type='experiment' "
                           "AND object_id=?", (exp,)).fetchone()
    finally:
        con.close()
    label = name["name"] if name else exp
    lines = ["🏆 GPU 成本排行（按 gpu_usage.cost_amount 汇总）：",
             f"  1. {exp}（{label}）— {row['cost'] / 1e4:,.2f} 万元"]
    return {"success": True, "data": [{"group": exp, "value": row["cost"]}],
            "evidence": [], "aggregate_basis": True,
            "answer_override": "\n".join(lines)}


def qp_metric_top(role: str, question: str, limit: int = 5) -> dict | None:
    """「训练成本最高的实验」——按对象汇总某个度量字段后取 Top。

    METRICS 里已经声明了这些口径（训练成本 → experiment.cost_total），
    但规则引擎此前只把它当"合计"，一问"最高"就掉进旧 ranking 分支，
    在 experiment 上找 total_amount 字段，结果只能是 "None — 0 元"。
    """
    if not re.search(r"最高|最大|最贵|最烧|排名|排行|top|前\s*\d+", question, re.I):
        return None
    otype = field = None
    spec = metric_for(question)
    if spec and spec[1].get("object_type") in ("experiment", "project", "model", "dataset"):
        otype, field = spec[1].get("object_type"), spec[1].get("field")
    # 口语没说指标名时，按"数据集最大 / 实验最贵"落到各自的天然度量字段
    if not otype:
        if "数据集" in question and re.search(r"最大|规模|数据量", question):
            otype, field = "dataset", "size_k"
        elif "实验" in question and re.search(r"最贵|成本最高|花费最高|最烧", question):
            otype, field = "experiment", "cost_total"
    # 只接管"按对象自身金额就能排名"的类型，避免把 revenue_monthly 这类
    # 月度明细表按行排名（"哪个客户贡献营收最多"仍应走客户维度）
    if otype not in ("experiment", "project", "model", "dataset"):
        return None
    if otype not in visible_types(role) or not field:
        return None

    clause, params = perm_clause()
    con = get_db()
    try:
        rows = con.execute(
            f"SELECT object_id, name, properties, "
            f"CAST(json_extract(properties,'$.{field}') AS REAL) AS v "
            f"FROM object_instance WHERE object_type=? AND {clause} "
            f"ORDER BY v DESC LIMIT ?", (otype, *params, limit)).fetchall()
        cnt = con.execute(
            f"SELECT COUNT(*) FROM object_instance WHERE object_type=? AND {clause}",
            (otype, *params)).fetchone()[0]
    finally:
        con.close()
    if not rows:
        return None
    label = type_cn(otype)
    lines = [f"🏆 {label}按「{field}」Top{len(rows)}（共 {cnt:,} 个）："]
    for i, r in enumerate(rows, 1):
        props = json.loads(r["properties"] or "{}")
        nm = display_name(otype, r["object_id"], r["name"], props)
        extra = f" · {props.get('method')}" if props.get("method") else ""
        v = float(r["v"] or 0)
        # dataset 的度量是 size_k，不能套金额格式（曾把 598635K 写成 59.86 万元）
        vtxt = f"{v:,.0f} K" if otype == "dataset" else fmt_money(v)
        lines.append(f"  {i}. {r['object_id']}（{nm}{extra}）— {vtxt}")
    return {"success": True,
            "data": [{"group": r["object_id"], "value": float(r["v"] or 0)} for r in rows],
            "evidence": [], "aggregate_basis": True,
            "agg_label": f"{label}·{field}",
            "agg_unit": "K" if otype == "dataset" else "元",
            "answer_override": "\n".join(lines)}


def qp_commission_top(role: str, question: str, limit: int = 10) -> dict | None:
    """「销售佣金排名」——佣金表只有 cont_code，没有销售员字段，
    因此按客户汇总（commission → contract --signed_with--> customer）。
    旧逻辑落到通用 ranking，返回的是客户营收榜，口径完全错。
    """
    if "佣金" not in question and "提成" not in question:
        return None
    if "commission" not in visible_types(role):
        return None
    if not re.search(r"排名|排行|最高|最多|top|前\s*\d+", question, re.I):
        return None

    clause, params = perm_clause(alias="cs")
    con = get_db()
    try:
        rows = con.execute(
            "SELECT json_extract(c.properties,'$.name') AS cust, "
            "       SUM(CAST(json_extract(cs.properties,'$.amount') AS REAL)) AS amt, "
            "       COUNT(*) AS n "
            "  FROM object_instance cs "
            "  JOIN object_instance ht ON ht.object_type='contract' "
            "       AND ht.object_id=json_extract(cs.properties,'$.cont_code') "
            "  JOIN relation_instance r ON r.relation_type='signed_with' "
            "       AND r.from_type='contract' AND r.from_id=ht.object_id "
            "       AND r.to_type='customer' "
            "  JOIN object_instance c ON c.object_type='customer' AND c.object_id=r.to_id "
            f" WHERE cs.object_type='commission' AND {clause} "
            " GROUP BY c.object_id ORDER BY amt DESC LIMIT ?", (*params, limit)).fetchall()
    finally:
        con.close()
    if not rows:
        return None
    top_sum = sum(r["amt"] or 0 for r in rows)
    lines = [f"🏆 销售佣金 Top{len(rows)}（按客户汇总：commission → contract → customer）：",
             f"  口径：佣金表无销售员字段，只能按客户/合同归集；Top{len(rows)} 合计 {fmt_money(top_sum)}"]
    for i, r in enumerate(rows, 1):
        lines.append(f"  {i}. {r['cust']} — {fmt_money(r['amt'])}（{r['n']} 笔）")
    return {"success": True,
            "data": [{"group": r["cust"], "value": r["amt"]} for r in rows],
            "evidence": [], "aggregate_basis": True,
            "answer_override": "\n".join(lines)}


def qp_overview(role: str, question: str) -> dict | None:
    """"先取数、再汇总"两步式：口语化的概览问题不再整包甩给模型写 SQL。

    实测对照：模型直接写 SQL 只会返回行级明细（year=2026 month=9 ...），
    用户要的是"经营得怎么样"。这里把几个确定性聚合成一段带数字的概览。
    """
    vis = visible_types(role)
    q = question
    con = get_db()
    try:
        # A. 经营概览
        if re.search(r"经营|生意|近况|业绩", q) and \
                re.search(r"公司|企业|业务|整体", q) and "revenue_monthly" in vis:
            rev = con.execute(
                "SELECT SUM(CAST(json_extract(properties,'$.total_amount') AS REAL)), "
                "SUM(CAST(json_extract(properties,'$.profit') AS REAL)) "
                "FROM object_instance WHERE object_type='revenue_monthly' "
                "AND json_extract(properties,'$.year')=?", (str(date.today().year),)).fetchone()
            cnt = {t: con.execute("SELECT COUNT(*) FROM object_instance WHERE object_type=?",
                                  (t,)).fetchone()[0]
                   for t in ("customer", "contract", "order") if t in vis}
            if rev and rev[0]:
                rev_v, prof_v = rev[0], rev[1] or 0
                margin = prof_v / rev_v * 100 if rev_v else 0
                lines = [f"📊 {date.today().year} 年经营概览（公司整体）：",
                         f"  · 营收 {rev_v / 1e8:.2f} 亿元，利润 {prof_v / 1e8:.2f} 亿元，"
                         f"毛利率 {margin:.1f}%"]
                if cnt:
                    lines.append("  · " + "、".join(f"{type_cn(t)} {n:,}" for t, n in cnt.items()))
                lines.append("  · 数据来源：revenue_monthly 聚合（口径见 metrics.json）")
                return {"success": True, "data": [], "evidence": [],
                        "aggregate_basis": True, "answer_override": "\n".join(lines)}

        # B. 人员概览
        if re.search(r"人员流动|人员情况|离职|团队情况|人员概览", q) and "employee" in vis:
            rows = con.execute(
                "SELECT json_extract(properties,'$.status') s, COUNT(*) n "
                "FROM object_instance WHERE object_type='employee' GROUP BY s").fetchall()
            if rows:
                total = sum(r["n"] for r in rows)
                parts = "、".join(f"{r['s'] or '未知'} {r['n']} 人" for r in rows)
                n_dept = con.execute("SELECT COUNT(*) FROM object_instance "
                                     "WHERE object_type='department'").fetchone()[0]
                lines = ["📊 人员概览：",
                         f"  · 在册 {total} 人（{parts}）",
                         f"  · 覆盖 {n_dept} 个部门"]
                return {"success": True, "data": [], "evidence": [],
                        "aggregate_basis": True, "answer_override": "\n".join(lines)}

        # C. 模型概览
        if re.search(r"模型", q) and re.search(r"水平|能力|情况|怎么样|如何", q) and "model" in vis:
            rows = con.execute(
                "SELECT json_extract(properties,'$.category') c, COUNT(*) n "
                "FROM object_instance WHERE object_type='model' GROUP BY c "
                "ORDER BY n DESC").fetchall()
            if rows:
                lines = ["📊 模型能力概览：",
                         "  · " + "、".join(f"{r['c'] or '未分类'} {r['n']} 个" for r in rows[:5])]
                return {"success": True, "data": [], "evidence": [],
                        "aggregate_basis": True, "answer_override": "\n".join(lines)}

        # D. 客户稳定性（"哪些客户最近不太稳定" → 风险）
        if re.search(r"稳定|异常|不太", q) and "客户" in q and "customer_risk" in vis \
                and not re.search(r"数量|几个|多少|分布|等级", q):
            rows = con.execute(
                "SELECT name, json_extract(properties,'$.severity') sv, "
                "json_extract(properties,'$.risk_type') rt FROM object_instance "
                "WHERE object_type='customer_risk' ORDER BY "
                "CASE json_extract(properties,'$.severity') WHEN '紧急' THEN 1 WHEN '高' THEN 2 "
                "WHEN '中' THEN 3 ELSE 4 END LIMIT 8").fetchall()
            if rows:
                lines = ["⚠️ 风险最高的客户（按严重度）："]
                lines += [f"  {i}. [{r['sv']}] {r['name']} {r['rt'] or ''}"
                          for i, r in enumerate(rows, 1)]
                return {"success": True, "data": [], "evidence": [],
                        "aggregate_basis": True, "answer_override": "\n".join(lines)}
    finally:
        con.close()
    return None


def _normalize_question(role: str, question: str) -> str:
    """输入规范化：剥口语前缀 + 近似部门名纠正。

    解决两类口语问题：
      · "那研发部有什么人" 里的承接词"那"被当成正文
      · "研发部" 不等于库里的"研发中心"，严格模式下会直接查不到
    只在**开头**剥前缀、只在**部门词**上做近似替换，避免影响别的问题。
    """
    q = re.sub(r"^(那么|那(?!个|家|些|位)|所以|另外|然后|顺便问下|顺便|请问|问一下|帮我看看|帮我查查|查一下)\s*",
               "", question).strip()
    if not q:
        return question

    con = get_db()
    try:
        names = [r[0] for r in con.execute(
            "SELECT name FROM object_instance WHERE object_type='department'").fetchall()]
    finally:
        con.close()
    if not names:
        return q

    import difflib
    def _fix(m):
        tok = m.group(0)
        if tok in names:
            return tok
        hit = difflib.get_close_matches(tok, names, n=1, cutoff=0.6)
        if hit:
            return hit[0]
        # "研发部" vs "研发中心"：编辑距离太远，改用"前缀相同"兜底
        stem = tok.rstrip("部中心事业群团队")
        if len(stem) >= 2:
            for n in names:
                if n.startswith(stem):
                    return n
        return tok

    return re.sub(r"[\u4e00-\u9fa5]{2,6}(?:部|中心|事业群|团队)", _fix, q)


def _dept_in_question(question: str, vis: set[str]) -> dict | None:
    """部门名不是词表里的实体，但"法务部有谁""研发中心有什么人"里直接出现了。
    在库里把部门名当成具名实体识别出来，才能走关系查人。"""
    cand = [n for n in re.findall(r"[\u4e00-\u9fa5]{2,8}(?:部|中心|事业群|团队)", question)]
    if not cand or "department" not in vis:
        return None
    con = get_db()
    try:
        rows = con.execute(
            "SELECT object_id, name FROM object_instance WHERE object_type='department'").fetchall()
    finally:
        con.close()
    names = {r["name"]: r["object_id"] for r in rows}
    for c in sorted(cand, key=len, reverse=True):
        if c in names:
            return {"type": "department", "name": c, "id": names[c], "kind": "named"}
    return None


def qp_contract_top(role: str, question: str) -> dict | None:
    """「哪家公司签的合同最多」——按客户聚合合同数取第一。

    之前走通用的 top_dimension，拿客户表去排营收，答成营收榜。
    """
    if not re.search(r"哪家|哪个客户|谁", question) or "合同" not in question \
            or not re.search(r"最多|最大", question):
        return None
    if "contract" not in visible_types(role) or "customer" not in visible_types(role):
        return None
    con = get_db()
    try:
        rows = con.execute(
            "SELECT json_extract(properties,'$.cust_code') c, COUNT(*) n "
            "FROM object_instance WHERE object_type='contract' "
            "AND json_extract(properties,'$.cust_code') IS NOT NULL "
            "GROUP BY c ORDER BY n DESC LIMIT 3").fetchall()
        if not rows:
            return None
        name_map = {r[0]: r[1] for r in con.execute(
            "SELECT object_id, json_extract(properties,'$.name') FROM object_instance "
            "WHERE object_type='customer'").fetchall()}
    finally:
        con.close()
    lines = ["🏆 合同数量最多的客户："]
    for i, r in enumerate(rows, 1):
        lines.append(f"  {i}. {name_map.get(r['c'], r['c'])} — {r['n']} 份合同")
    return {"success": True, "data": [{"group": name_map.get(r["c"], r["c"]), "value": r["n"]}
                                      for r in rows],
            "evidence": [], "aggregate_basis": True, "agg_unit": "份",
            "answer_override": "\n".join(lines)}


def graph_qa(question: str, role: str, chat_history: list[dict] = None) -> dict:
    """图谱问答主入口"""
    _ROLE_VAR.set(role)          # 供底层取数函数拼行级权限片段
    # 输入规范化：剥口语前缀、纠正近似部门名（"研发部" → "研发中心"）
    question = _normalize_question(role, question)
    parsed = parse_question(question, role, chat_history)
    intent = parsed["intent"]
    entities = parsed["entities"]
    time_filter = parsed["time_filter"]
    trace = {"parsed": parsed}
    role_visible = ROLE_CONFIG[role]["visible_types"]
    con = get_db()  # 统一 DB 连接，所有分支复用
    result: dict[str, Any] = {"success": False, "data": None, "evidence": [], "query_trace": trace}

    # ---- 权限隔离：SQL 注入片段 ----
    # 所有对 object_instance 的查询都必须带：类型过滤 + permission_level 过滤
    # permission_level 规则：
    #   public     → 所有人可见
    #   internal   → boss / admin / rd 可见，sales 不可见
    #   rd_only    → 仅 rd 可见
    #   admin_only → 仅 admin 可见
    #   sensitive  → 仅 boss 可见（薪资、GPU明细、合同内部条款等）
    role_perm_map = {
        "boss":   ("public","internal","rd_only","admin_only","sensitive"),
        "rd":     ("public","internal","rd_only"),
        "sales":  ("public","internal"),  # sales 看不到 sensitive / admin_only / rd_only
        "admin":  ("public","internal","admin_only"),
    }
    allowed_perms = role_perm_map.get(role, ("public",))
    # 这两个片段直接拼进所有 SQL
    OBJ_PERM_WHERE = (
        f"object_type IN ({','.join('?'*len(role_visible))}) "
        f"AND (permission_level IS NULL OR permission_level IN ({','.join('?'*len(allowed_perms))}))"
    )
    OBJ_PERM_PARAMS = list(role_visible) + list(allowed_perms)

    # 1. 如果问题里有实体名 → 优先精确查找
    target_entity = None
    for ent in entities:
        # 权限前置检查：这个实体类型是否对当前角色可见？
        if ent["type"] not in role_visible:
            continue  # 跳过不可见类型的实体
        target_entity = ent
        break

    # ---- 如果没有找到任何可见实体，所有后续策略自动受限 ----
    has_visible_entity = target_entity is not None or any(
        ent["type"] in role_visible for ent in entities
    )

    # ---- 策略 0（P0 规划器）：指标/类型驱动，优先于下面旧的硬编码策略 ----
    if not result.get("success") and parsed.get("pronoun_unresolved"):
        # 代词没有指代对象：宁可反问，也不要列出全部合同/客户冒充答案
        result.update({
            "success": True, "evidence": [], "confidence_override": 0.0,
            "answer_override": "🤔 不确定「它」指的是哪个对象。"
                               "请补充具体名称，例如「字节跳动的合同」。",
        })

    # 歧义速判：单轮里出现"那个/这个/该/那家"但没有具体对象 → 先反问，别硬猜。
    # 例："那个大模型咋样""这东西靠谱吗" —— 猜错比不答更糟。
    if not parsed.get("named") and \
            re.search(r"(那个|这个|该|那家|这家)(?!季度|月|年|周|天)", question):
        _txt = ("🤔 这个问题指代不明，我不确定您说的是哪一个。\n"
                "请补充具体对象，例如：某个模型名（如 StepFun-Vision）、"
                "某个客户名、某份合同编号。")
        return {"success": True, "data": [], "evidence": [],
                "parsed_intent": parsed["intent"], "answer_source": "clarify",
                "confidence": 0.55, "answer": _txt, "answer_override": _txt}

    if not result.get("success"):
        planned = plan_query(question, role, parsed)
        if planned:
            result.update(planned)

    # ---- 意图路由（多策略依次尝试，成功即停）----
    # 策略 1: target_entity + lookup（精确查找）
    if not result.get("success") and target_entity and intent == "lookup":
        data = search_object_by_name(target_entity["type"], target_entity["name"],
                                     allowed_types=role_visible)
        if data:
            obj = data[0]
            walks = walk_edges(obj["type"], obj["id"], max_hops=2, limit=20,
                               allowed_types=role_visible)
            result.update({
                "success": True, "data": {**obj, "connections": walks[:10]},
                "evidence": [obj, *walks[:10]],
            })

    # 策略 2: aggregate_finance / aggregate_time（营收成本聚合）
    # 指标选择优先走 METRICS 配置（有别名表和聚合方式），别再靠零散关键词：
    # 早先"赚了多少"不含"利润/盈利"就掉到营收，"毛利率"也答成金额。
    if not result.get("success") and intent in ("aggregate_finance", "aggregate_time"):
        spec = metric_for(question)
        if spec and spec[1].get("object_type") == "revenue_monthly":
            metric = "$." + spec[1]["field"]
            agg_func = spec[1].get("agg", "SUM")
            unit = spec[1].get("unit", "元")
        else:
            unit = "元"
            agg_func = "SUM"
            if any(w in question for w in ["利润", "盈利", "profit", "赚"]):
                metric = "$.profit"
            elif any(w in question for w in ["成本", "花费", "费用"]):
                metric = "$.cost"
            else:
                metric = "$.total_amount"
        gb = "$.product_line" if ("产品线" in question or "产品" in question) else None
        agg_result = aggregate_metric("revenue_monthly", metric, agg_func, time_filter, {}, gb,
                                       allowed_types=role_visible)
        if agg_result:
            result.update({"success": True, "data": agg_result, "aggregate_basis": True,
                           "agg_unit": unit})

    # 策略 3: aggregate_count_emp（按部门统计员工）—— 裸 SQL，必须显式过闸门
    if (not result.get("success") and intent == "aggregate_count_emp"
            and guard("employee", role) and guard("department", role)):
        rows = con.execute('''
            SELECT d.name AS grp, COUNT(e.object_id) AS val
              FROM object_instance e
              JOIN relation_instance r ON r.from_type='employee' AND r.from_id=e.object_id AND r.relation_type='belongs_to'
              JOIN object_instance d ON d.object_type='department' AND d.object_id=r.to_id
             WHERE json_extract(e.properties, '$.status')='在职'
             GROUP BY d.name ORDER BY val DESC
        ''').fetchall()
        if rows:
            result.update({"success": True, "data": [{"group": r["grp"], "value": r["val"]} for r in rows]})

    # 策略 4: aggregate_count_bug（Bug 分布）
    # "活跃/未关闭/未解决"都必须真的排除 Closed/Cancelled；
    # 早先只写 status='Open'，把 In Progress / Resolved 也漏掉了。
    if not result.get("success") and intent == "aggregate_count_bug":
        clause, cparams = perm_clause()
        sql = ("SELECT json_extract(properties,'$.severity') AS g, COUNT(*) AS n "
               "FROM object_instance WHERE object_type='bug' "
               f"AND {clause}")
        if re.search(r"活跃|未关闭|未解决|未修复|待处理|待修复", question):
            sql += (" AND COALESCE(json_extract(properties,'$.status'),'') "
                    "NOT IN ('Closed','Cancelled')")
        sql += " GROUP BY g ORDER BY n DESC"
        rows = con.execute(sql, cparams).fetchall()
        if rows:
            result.update({"success": True,
                           "data": [{"group": r["g"], "value": r["n"]} for r in rows]})

    # 策略 5: ranking（排名）—— 裸 SQL，两条分支各自过闸门
    if not result.get("success") and intent == "ranking":
        data = None
        if target_entity and target_entity["type"] == "product" and guard("order_line", role):
            data = rank_objects("order_line", "$.amount", "SUM", top_n=10,
                                 allowed_types=role_visible)
        elif guard("customer", role) and guard("order", role):
            rows = con.execute('''
                SELECT COALESCE(json_extract(c.properties,'$.name'), c.name) AS cust,
                       SUM(CAST(json_extract(o.properties,'$.total_amount') AS REAL)) AS total
                  FROM relation_instance r
                  JOIN object_instance c ON c.object_type='customer' AND c.object_id=r.to_id
                  JOIN object_instance o ON o.object_type='order' AND o.object_id=r.from_id
                 WHERE r.relation_type='for'
                 GROUP BY c.object_id ORDER BY total DESC LIMIT 10
            ''').fetchall()
            data = [{"name": r["cust"], "value": r["total"]} for r in rows]
        if data:
            result.update({"success": True, "data": data})

    # 策略 6: path（关系链遍历）
    if not result.get("success") and intent == "path":
        if target_entity:
            data = walk_edges(target_entity["type"], target_entity["name"], max_hops=3, limit=30,
                              allowed_types=role_visible)
            if data:
                result.update({"success": True, "data": data})

    # 策略 7: list（按类型词列出对象）
    if not result.get("success") and intent == "list":
        data: list = []          # 没有实体、也没有可见类型时 list_otype 为 None，这里必须给初值
        if target_entity:
            data = search_object_by_name(target_entity["type"], target_entity["name"], limit=20,
                                         allowed_types=role_visible)
        else:
            list_otype = next((ent["type"] for ent in entities if ent["type"] in role_visible), None)
            if not list_otype and entities:
                list_otype = max(role_visible,
                                 key=lambda t: con.execute(
                                     "SELECT COUNT(*) FROM object_instance WHERE object_type=?", (t,)
                                 ).fetchone()[0])
            if list_otype:
                rows = con.execute(
                    "SELECT object_id, name, properties FROM object_instance "
                    "WHERE object_type=? ORDER BY effective_from DESC LIMIT 20", (list_otype,)
                ).fetchall()
                data = [{"id": r["object_id"], "name": r["name"],
                         "properties": json.loads(r["properties"] or "{}")} for r in rows]
        if data:
            result.update({"success": True, "data": data})

    # 策略 8: aggregate 通用 COUNT
    if not result.get("success") and intent == "aggregate":
        agg_otype = next((ent["type"] for ent in entities if ent["type"] in role_visible), None)
        if agg_otype:
            ts = time_filter or {}
            cnt = aggregate_metric(agg_otype, None, "COUNT", time_filter=ts,
                                    allowed_types=role_visible)
            if cnt:
                result.update({"success": True, "data": cnt})

    # 策略 9: aggregate_time / aggregate_finance 泛化
    if not result.get("success") and intent in ("aggregate_time", "aggregate_finance"):
        agg_otype = next((ent["type"] for ent in entities
                          if ent["type"] in ("contract","order","invoice","receipt","commission",
                                             "salary_record","cost_record","gpu_usage",
                                             "opportunity","proposal","lead")), None)
        if agg_otype:
            ts = time_filter or {}
            for field in ("$.total_amount", "$.amount", None):
                amt = aggregate_metric(agg_otype, field, "SUM" if field else "COUNT", time_filter=ts,
                                        allowed_types=role_visible)
                if amt and (field or amt[0]["value"] > 0):
                    result.update({"success": True, "data": amt}); break

    # 策略 10: ranking 泛化
    if not result.get("success") and intent == "ranking":
        rank_otype = next((ent["type"] for ent in entities
                           if ent["type"] in role_visible and ent["type"] not in ("salary_record","attendance_monthly")), None)
        if rank_otype:
            try:
                data = rank_objects(rank_otype, "$.total_amount", "SUM", top_n=10,
                                    allowed_types=role_visible)
                if data:
                    result.update({"success": True, "data": data})
            except Exception:
                pass

    # 策略 11: lookup 通用（合同到期 / 最近事件 / walk 模型→数据集 / 通用 list）
    if not result.get("success") and intent == "lookup":
        q = question.lower()
        date_kw = ["到期","何时到期","什么时候到期","要到期","expire","expiry"]
        recent_kw = ["最近","最新","刚","最新的"]

        # 11a. 合同到期（裸 SQL → 必须显式过闸门；合同名用 $.title）
        if any(w in q for w in date_kw) and guard("contract", role):
            rows = con.execute("""
                SELECT object_id, name, properties FROM object_instance
                 WHERE object_type='contract'
                   AND json_extract(properties, '$.expiry_date') >= date('now')
                 ORDER BY json_extract(properties, '$.expiry_date') ASC LIMIT 15
            """).fetchall()
            if rows:
                data = []
                for r in rows:
                    props = json.loads(r["properties"] or "{}")
                    data.append({"type": "contract", "id": r["object_id"],
                                 "name": display_name("contract", r["object_id"], r["name"], props),
                                 "expiry": props.get("expiry_date", ""), "properties": props})
                result.update({"success": True, "data": data})

        # 11b. 最近的 Incident / 部署 / 变更
        if not result.get("success") and any(w in q for w in recent_kw):
            recent_otype = next((ent["type"] for ent in entities
                                 if ent["type"] in ("incident","deploy_record","change_order","experiment","meeting")), None)
            if recent_otype and recent_otype in role_visible:
                rows = con.execute(f"""
                    SELECT object_id, name, properties, effective_from FROM object_instance
                     WHERE object_type='{recent_otype}'
                     ORDER BY effective_from DESC LIMIT 10
                """).fetchall()
                if rows:
                    result.update({"success": True, "data": [
                        {"id": r["object_id"], "name": r["name"], "date": r["effective_from"],
                         "properties": json.loads(r["properties"] or "{}")} for r in rows
                    ]})

        # 11c. walk：模型 → 数据集（跨域关系链）
        if not result.get("success") and entities:
            for ent in entities:
                if ent["type"] in ("model", "model_version") and ent["type"] in role_visible:
                    matches = search_object_by_name(ent["type"], ent["name"], limit=3,
                                                     allowed_types=role_visible)
                    if matches:
                        obj = matches[0]
                        for rel in ("uses","based_on","improves_from","trains_on","contains"):
                            walks = walk_edges(obj["type"], obj["id"], relation_type=rel, max_hops=2, limit=20,
                                               allowed_types=role_visible)
                            if walks:
                                result.update({"success": True, "data": {"entity": obj, "related": walks},
                                              "evidence": [obj, *walks[:10]]}); break
                        if result.get("success"): break

        # 11d. 通用 list fallback（找 entities 里第一个可见类型 → 列出）
        if not result.get("success"):
            for ent in entities:
                if ent["type"] in role_visible:
                    rows = con.execute(f"""
                        SELECT object_id, name, properties FROM object_instance
                         WHERE object_type='{ent['type']}'
                         ORDER BY object_id DESC LIMIT 15
                    """).fetchall()
                    if rows:
                        result.update({"success": True, "fuzzy": True, "data": [
                            {"id": r["object_id"], "name": r["name"],
                             "properties": json.loads(r["properties"] or "{}")} for r in rows
                        ]}); break

    # 策略 12: 默认模糊搜（最后的 fallback）
    if not result.get("success"):
        rows = con.execute("""
            SELECT object_type, object_id, name, properties FROM object_instance
             WHERE object_type IN (SELECT value FROM json_each(?))
               AND (name LIKE ? OR properties LIKE ?)
             LIMIT 15
        """, (json.dumps(list(role_visible)), f"%{question[:15]}%", f"%{question[:15]}%")).fetchall()
        if rows:
            result.update({"success": True, "fuzzy": True, "data": [
                {"type": r["object_type"], "id": r["object_id"], "name": r["name"],
                 "properties": json.loads(r["properties"] or "{}")} for r in rows
            ]})

    # 注意：fuzzy 只在上面两个"最后兜底"分支里显式标记。
    # 早先用"没证据节点就算模糊"的启发式，把策略 3/5/8/9/10 的正常答案
    # （各部门人数、Top客户排名…）也降权成 0.65，属于误伤。

    # 策略 13（P1）：LLM 兜底 —— 规则引擎全军覆没、且问题有图谱锚点时才问模型
    if not result.get("success"):
        fb = llm_fallback(question, role, parsed)
        if fb:
            result.update(fb)

    # 策略 13b（P0 实验）：单条 SQL 兜不住时，让模型拆成 1–3 步再查一遍
    # 触发条件：规则全灭 **或** 规则答案形状明显不对（多跳问题被单跳策略抢答）。
    # 实测：'字节跳动的合同都买了哪些产品' 会返回一个 customer dict 并给 0.85 高分，
    # 把规划器完全挡在门外，所以这里加一层"可疑答案让位"。
    if ENGINE_V2_PLAN and _plan_worthy(question, parsed):
        suspicious = (not result.get("success")) or _answer_looks_wrong(result, intent)
        if suspicious:
            fb = llm_plan(question, role, parsed)
            if fb:
                _prev = result.get("data")
                result["query_trace"] = {**trace,
                                         "replaced_answer": (_prev[:2]
                                                             if isinstance(_prev, list) else _prev)}
                result.update(fb)

    # 策略 14（P1）：低置信复核
    # 模糊兜底（策略 11d/12）命中的答案，本质是 "LIKE 撞上了点什么"，
    # 置信度只有 0.65 左右。这种时候让 LLM 重新查一遍，查到就接管；
    # 原答案留在 query_trace 里，便于对比两边口径。
    if (result.get("success") and result.get("fuzzy")
            and not result.get("llm_used") and llm_config().get("enabled")):
        fb = llm_fallback(question, role, parsed)
        if fb:
            result["query_trace"] = {**trace,
                                     "fuzzy_answer": (result.get("data") or [])[:3]}
            result.update(fb)
            result["reviewed"] = True

    # 生成最终回答
    answer = generate_answer(parsed, result)
    conf, conf_basis = score_confidence(parsed, result, answer)
    answer["confidence"] = conf
    answer["confidence_basis"] = conf_basis

    # 口径提示（A1）：命中的是指标口径、且该口径有"别跟别家混着算"的说明 → 挂在答案后面
    cal = caliber_of(question)
    _spec = result.get("spec") or {}
    _spec_measure = _spec.get("measure") or (_spec.get("sort") or {}).get("field")
    if (_spec.get("object_type") == "product"
            and str(_spec_measure or "").startswith("revenue_")):
        # 产品级营收是另一套口径（合计 2.87 亿），不能套用"月度营收 37.31 亿"的提示
        cal = {"note": "产品级年度收入快照，与月度确认营收（revenue_monthly，"
                       "2026 约 37.31 亿）口径不同，两者不可互核"}
    if cal and answer.get("confidence", 0) > 0:
        answer["caliber"] = cal
        answer["answer"] = (answer.get("answer") or "").rstrip() + \
            f"\n\n{CALIBER_NOTE_PREFIX}{cal['note']}"

    return {
        **answer,
        "parsed_intent": intent,
        "parsed_entities": entities,
        "denied": bool(result.get("denied")),
        "llm_used": bool(result.get("llm_used")),
        # 翻译层可观测：谁翻的、翻了什么、失败原因（前端/评测都能看到口径）
        "translator": result.get("translator"),
        "translate_reason": result.get("translate_reason", ""),
        "spec": result.get("spec"),
        # 答案由谁给出：plan（规划器/规则精确分支）/ rule（旧策略）/ llm（兜底）
        # 同一个问题应该稳定落在同一档，落错档就是"口径打架"
        "answer_source": ("llm" if result.get("llm_used")
                          else "plan" if result.get("answer_override")
                          else "rule"),
        "reviewed": bool(result.get("reviewed")),
        "visualization": build_viz(question, role, parsed, result),
        "session_suggestions": [
            f"在这个基础上，您还可以问：{suggest_next(question, intent, role)}",
        ] if result.get("success") else [],
    }


def suggest_next(question: str, intent: str, role: str) -> str:
    suggest_map = {
        "boss": ["Top客户营收", "各产品线占比", "2026全年趋势"],
        "rd": ["v2.0 vs v1.0 性能对比", "Bug 积压最严重的模块", "训练成本最高的实验"],
        "sales": ["字节跳动历史合同", "销售漏斗转化率", "Q3 新签客户"],
        "admin": ["研发部平均薪资", "GPU 资源使用率", "哪些合同要到期了"],
    }
    import random
    return random.choice(suggest_map.get(role, suggest_map["boss"]))
