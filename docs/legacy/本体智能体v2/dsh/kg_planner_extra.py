# -*- coding: utf-8 -*-
"""kg_planner_extra.py — 复杂问题的补充取数策略（确定性，不猜）

从 kg_engine 拆出：这些策略都遵循同一原则——
  ① 触发条件窄（问题里必须同时出现口径关键词与对象类型）；
  ② 只查图谱里真实存在的字段/关系；
  ③ 取不到数据就返回 None（交给后续策略或拒答），绝不编造。
"""
from __future__ import annotations

import json
import re
from datetime import date

from .kg_config import display_name, perm_clause, type_cn, visible_types
from .kg_spec import SEMANTIC, run as spec_run
from .kg_store import get_db, search_object_by_name

CN_NUM = {"一": 1, "二": 2, "两": 2, "三": 3, "四": 4, "五": 5,
          "六": 6, "七": 7, "八": 8, "九": 9, "十": 10,
          "1": 1, "2": 2, "3": 3, "4": 4}


def _money(v) -> str:
    try:
        v = float(v or 0)
    except (TypeError, ValueError):
        return str(v)
    if abs(v) >= 1e8:
        return f"{v / 1e8:,.2f} 亿元"
    if abs(v) >= 1e4:
        return f"{v / 1e4:,.2f} 万元"
    return f"{v:,.0f} 元"


def _res(answer: str, data=None, label="", unit="") -> dict:
    return {"success": True, "data": data or [], "evidence": [],
            "aggregate_basis": True, "agg_label": label, "agg_unit": unit,
            "answer_override": answer}


# ------------------------------------------------------------
# 1. 季度同比差额：「今年第一季度比去年第一季度营收少了多少」
# ------------------------------------------------------------
_QUARTER_RE = re.compile(r"(今年|去年|前年)\s*(?:第\s*([一二三四1-4])\s*季度|([Qq][1-4]))")


def qp_quarter_diff(role: str, question: str) -> dict | None:
    if not re.search(r"比|相比|对比|同比", question):
        return None
    hits = _QUARTER_RE.findall(question)
    if len(hits) < 2:
        return None
    now_year = date.today().year
    delta = {"今年": 0, "去年": -1, "前年": -2}
    periods = []
    for yw, cn_q, en_q in hits[:2]:
        qn = CN_NUM.get(cn_q) or CN_NUM.get(en_q[-1])
        if not qn:
            return None
        periods.append((now_year + delta[yw], qn))
    metric = "profit" if re.search(r"利润|盈利|赚", question) else "total_amount"
    label = "利润" if metric == "profit" else "营收"
    vals = []
    con = get_db()
    try:
        for year, qn in periods:
            v = con.execute(
                "SELECT SUM(CAST(json_extract(properties, ?) AS REAL)) "
                "FROM object_instance WHERE object_type='revenue_monthly' "
                "AND json_extract(properties,'$.year')=? "
                "AND CAST(json_extract(properties,'$.month') AS INTEGER) BETWEEN ? AND ?",
                (f"$.{metric}", str(year), (qn - 1) * 3 + 1, qn * 3)).fetchone()[0]
            vals.append((f"{year} Q{qn}", v or 0))
    finally:
        con.close()
    if all(v == 0 for _, v in vals):
        return None
    (k1, v1), (k2, v2) = vals
    # 按提问顺序下结论："今年…比去年…少了多少" 不能被排成去年在前
    diff_prev = v1 - v2
    pct = (diff_prev / v2 * 100) if v2 else 0
    word = "少" if diff_prev < 0 else "多"
    lines = [f"📊 {label}季度对比：",
             f"  {k1}：{v1 / 1e8:.2f} 亿元",
             f"  {k2}：{v2 / 1e8:.2f} 亿元",
             f"  差额：{diff_prev / 1e8:+.2f} 亿元（{pct:+.1f}%）",
             f"结论：{k1} 比 {k2} {word} {abs(diff_prev) / 1e8:.2f} 亿元。"]
    return _res("\n".join(lines),
                [{"group": k1, "value": v1}, {"group": k2, "value": v2}],
                f"{label}季度对比", "元")


# ------------------------------------------------------------
# 2. 平均值：「每个项目平均有多少个里程碑」
# ------------------------------------------------------------
AVG_PAIRS = {
    ("project", "milestone"): ("milestone", "proj_code"),
    ("project", "bug"): ("bug", "proj_code"),
    ("project", "task"): ("task", "proj_code"),
    ("sprint", "task"): ("task", "sprint_code"),
}


def qp_avg_per(role: str, question: str, parsed: dict) -> dict | None:
    if "平均" not in question:
        return None
    vis = visible_types(role)
    words = {e["type"]: e["name"] for e in (parsed.get("type_words") or [])}
    for (a, b), (btable, key) in AVG_PAIRS.items():
        if a not in words or b not in words:
            continue
        if a not in vis or b not in vis:
            continue
        b_name = words[b]
        if not re.search(re.escape(words[a]) + r"平均|平均(每个|每)?" + re.escape(words[a]), question) \
                and not re.search(r"平均.{0,6}" + re.escape(words[a]), question):
            continue
        ac, ap = perm_clause(alias="a")
        bc, bp = perm_clause(alias="b")
        con = get_db()
        try:
            total_b = con.execute(
                f"SELECT COUNT(*) FROM object_instance b WHERE b.object_type=? "
                f"AND json_extract(b.properties,'$.{key}') IS NOT NULL AND {bc}",
                (btable, *bp)).fetchone()[0]
            total_a = con.execute(
                f"SELECT COUNT(*) FROM object_instance a WHERE a.object_type=? AND {ac}",
                (a, *ap)).fetchone()[0]
        finally:
            con.close()
        if not total_a:
            return None
        avg = total_b / total_a
        lines = [f"📊 平均每个{type_cn(a)}约有 {avg:.2f} 个{type_cn(b)}"
                 f"（{total_b:,} 个{type_cn(b)} ÷ {total_a:,} 个{type_cn(a)}）"]
        return _res("\n".join(lines), [{"group": f"avg_{b}", "value": round(avg, 2)}],
                    f"{type_cn(a)}平均{type_cn(b)}数", "个")
    return None


# ------------------------------------------------------------
# 3. 平均薪资最高部门：「平均薪资最高的部门是哪个」
# ------------------------------------------------------------
def qp_avg_salary_dept(role: str, question: str) -> dict | None:
    if not (re.search(r"平均", question) and re.search(r"薪资|工资", question)
            and re.search(r"部门", question) and re.search(r"最高|最多|排名|top", question, re.I)):
        return None
    vis = visible_types(role)
    if not {"salary_record", "employee", "department"} <= vis:
        return None
    sc, sp = perm_clause(alias="s")
    ec, ep = perm_clause(alias="e")
    con = get_db()
    try:
        rows = con.execute(
            "SELECT json_extract(e.properties,'$.dept_code') AS d, "
            "       COUNT(*) AS n, "
            "       AVG(CAST(json_extract(s.properties,'$.total') AS REAL)) AS v "
            "  FROM object_instance s "
            "  JOIN relation_instance r ON r.from_type='salary_record' "
            "       AND r.from_id=s.object_id AND r.relation_type='belongs_to' "
            "       AND r.to_type='employee' "
            "  JOIN object_instance e ON e.object_type='employee' AND e.object_id=r.to_id "
            f" WHERE s.object_type='salary_record' AND {sc} AND {ec} "
            "  GROUP BY d ORDER BY v DESC LIMIT 5", (*sp, *ep)).fetchall()
        names = {r["object_id"]: r["name"] for r in con.execute(
            "SELECT object_id, name FROM object_instance WHERE object_type='department'")}
    finally:
        con.close()
    if not rows or rows[0]["v"] is None:
        return None
    lines = ["🏆 平均月薪最高的部门（口径：salary_record.total 均值）："]
    data = []
    for i, r in enumerate(rows, 1):
        nm = names.get(r["d"], r["d"])
        lines.append(f"  {i}. {nm} — {r['v']:,.0f} 元/月（{r['n']} 条薪资记录）")
        data.append({"group": nm, "value": round(r["v"], 0)})
    return _res("\n".join(lines), data, "部门平均月薪", "元")


# ------------------------------------------------------------
# 4. GPU 池按状态取极值：「在用的 GPU 资源池里平均利用率最低的是哪个」
# ------------------------------------------------------------
STATUS_HINTS = ("在用", "运行中", "维护中", "已下线", "闲置", "已报废", "维修中")


def qp_gpu_status_extreme(role: str, question: str) -> dict | None:
    if "gpu" not in question.lower() or "利用率" not in question:
        return None
    if not re.search(r"最低|最小|最高|最大", question):
        return None
    if "gpu_pool" not in visible_types(role):
        return None
    asc = bool(re.search(r"最低|最小", question))
    con = get_db()
    try:
        statuses = [r[0] for r in con.execute(
            "SELECT DISTINCT json_extract(properties,'$.status') FROM object_instance "
            "WHERE object_type='gpu_pool' AND json_extract(properties,'$.status') IS NOT NULL")]
        hit = next((s for s in sorted(statuses, key=len, reverse=True) if s in question), None)
        if not hit:
            # 问题里点了状态词（如"在用"）但库里没有这个状态 → 明确说没有，不拿别的状态顶替
            hinted = next((h for h in STATUS_HINTS if h in question), None)
            if not hinted:
                return None
            counts = con.execute(
                "SELECT json_extract(properties,'$.status') s, COUNT(*) c "
                "FROM object_instance WHERE object_type='gpu_pool' GROUP BY s").fetchall()
            dist = "、".join(f"{r[0]} {r[1]} 个" for r in counts if r[0])
            return _res(f"⚠️ 图谱里没有状态为「{hinted}」的 GPU 资源池，"
                        f"无法给出该口径的排名。\n现有状态：{dist}。")
        clause, params = perm_clause()
        rows = con.execute(
            f"SELECT name, json_extract(properties,'$.avg_utilization_pct') u "
            f"FROM object_instance WHERE object_type='gpu_pool' "
            f"AND json_extract(properties,'$.status')=? AND {clause} "
            f"ORDER BY CAST(json_extract(properties,'$.avg_utilization_pct') AS REAL) "
            f"{'ASC' if asc else 'DESC'} LIMIT 3", (hit, *params)).fetchall()
        if not rows:
            return _res(f"⚠️ 状态为「{hit}」的 GPU 资源池没有利用率记录。")
    finally:
        con.close()
    word = "最低" if asc else "最高"
    lines = [f"🏆 状态为「{hit}」的 GPU 资源池，平均利用率{word}的："]
    for i, r in enumerate(rows, 1):
        lines.append(f"  {i}. {r['name']} — {r['u']}%")
    return _res("\n".join(lines),
                [{"group": r["name"], "value": float(r["u"] or 0)} for r in rows],
                "GPU 利用率", "%")


# ------------------------------------------------------------
# 5. 数值阈值清单：「哪些故障造成了超过 120 分钟的停机」
# ------------------------------------------------------------
THRESHOLD_RE = re.compile(r"(超过|大于|高于|低于|少于|小于|不低于|至少)\s*(\d+(?:\.\d+)?)")


def qp_threshold_list(role: str, question: str, parsed: dict) -> dict | None:
    if not re.search(r"哪些|多少|几起|几条|清单|列出|列举", question):
        return None
    m = THRESHOLD_RE.search(question)
    if not m:
        return None
    # 只接管已明确单位口径的字段，别的阈值题继续走 QuerySpec
    FIELD_MAP = (("停机", "incident", "downtime_min", "分钟"),
                 ("故障", "incident", "downtime_min", "分钟"),
                 ("事故", "incident", "downtime_min", "分钟"))
    tps = {e["type"] for e in (parsed.get("type_words") or [])}
    for word, otype, field, unit in FIELD_MAP:
        if word not in question or otype not in tps:
            continue
        if otype not in visible_types(role):
            return None
        num = float(m.group(2))
        # "停机超过2小时" 的阈值是分钟字段：先换算再比较
        mu = re.search(r"(\d+(?:\.\d+)?)\s*(小时|分钟|天)", question)
        if field == "downtime_min" and mu:
            num *= {"小时": 60, "天": 1440}.get(mu.group(2), 1)
        op = m.group(1)
        cmp_sql = ">" if op in ("超过", "大于", "高于", "至少", "不低于") else "<"
        clause, params = perm_clause()
        con = get_db()
        try:
            cnt, total = con.execute(
                f"SELECT COUNT(*), SUM(CAST(json_extract(properties,'$.{field}') AS REAL)) "
                f"FROM object_instance WHERE object_type=? AND {clause} "
                f"AND CAST(json_extract(properties,'$.{field}') AS REAL) {cmp_sql} ?",
                (otype, *params, num)).fetchone()
            rows = con.execute(
                f"SELECT name, CAST(json_extract(properties,'$.{field}') AS REAL) v "
                f"FROM object_instance WHERE object_type=? AND {clause} "
                f"AND CAST(json_extract(properties,'$.{field}') AS REAL) {cmp_sql} ? "
                f"ORDER BY v DESC LIMIT 5", (otype, *params, num)).fetchall()
        finally:
            con.close()
        if not cnt:
            return _res(f"📊 图谱中没有{op} {num:g} {unit}停机的{type_cn(otype)}。")
        lines = [f"📊 {op} {num:g} {unit}停机的{type_cn(otype)}共 {cnt} 起，"
                 f"累计停机 {float(total or 0):,.0f} {unit}。",
                 "停机最长的 5 起："]
        for r in rows:
            lines.append(f"  · {r['name']}（{r['v']:,.0f} {unit}）")
        return _res("\n".join(lines),
                    [{"group": r["name"], "value": r["v"]} for r in rows],
                    f"{type_cn(otype)}停机", unit)
    return None


# ------------------------------------------------------------
# 6. 分组度量 Top：「资产原值合计最高的部门」
# ------------------------------------------------------------
MEASURE_WORDS = ("原值", "预算", "成本", "花费", "金额", "总额", "营收",
                 "数量", "时长", "停机", "准确率", "数据量", "参数量", "损失", "利润")


def qp_group_measure_top(role: str, question: str, parsed: dict) -> dict | None:
    # 具名模型 + GPU 成本：成本在 gpu_usage 上，交给 qp_scoped_top 的多跳口径，
    # 不能在这里按实验的 gpu_type 维度分组（会答成"实验按 GPU 分组合计"）
    if re.search(r"GPU|显卡|算力", question, re.I) and "成本" in question \
            and any(e.get("type") == "model" for e in (parsed.get("named") or [])):
        return None
    _measure_word = r"(原值|预算|成本|花费|金额|总额|营收|数量|时长|停机|准确率|数据量|参数量|损失|利润)"
    if not ((re.search(r"合计|总额|总金额|总计", question)
             and re.search(r"最高|最多|最大|top|排名", question, re.I))
            or re.search(_measure_word + r"[^，。？?]{0,6}?(最多|最高|最大)", question)):
        return None
    vis = visible_types(role)
    tps = [e["type"] for e in (parsed.get("type_words") or []) if e["type"] in vis]
    for t in tps:
        sem = SEMANTIC.get(t) or {}
        measures = sem.get("measures") or {}
        if not measures:
            continue
        FIELD_BY_WORD = (("原值", "cost"), ("预算", "budget"), ("花费", "spent"),
                         ("成本", "cost"), ("金额", "total_amount"),
                         ("总额", "total_amount"), ("营收", "total_amount"),
                         ("利润", "profit"), ("数量", "quantity"),
                         ("时长", "duration_h"), ("停机", "downtime_min"),
                         ("准确率", "accuracy"), ("数据量", "size_k"),
                         ("参数量", "params_billion"), ("损失", "loss_final"),
                         ("上下文", "context_len"))
        field = next((f for w, f in FIELD_BY_WORD if w in question and f in measures), None)
        if not field:
            # 近义说法：成本可能落在 cost_total 上，损失落在 loss_final 上
            for w, cands in (("成本", ("cost", "cost_total", "cost_amount")),
                             ("花费", ("spent", "cost_total", "cost_amount")),
                             ("损失", ("loss_final", "loss")),
                             ("时长", ("duration_h", "gpu_hours"))):
                if w in question:
                    field = next((f for f in cands if f in measures), None)
                    if field:
                        break
        if not field:
            # 问法里没有明确度量词：只有一个度量时才敢用，多个就不猜
            if any(w in question for w in MEASURE_WORDS) and len(measures) == 1:
                field = next(iter(measures))
            elif "total_amount" in measures:
                field = "total_amount"
            else:
                continue
        dim = next((k for k, cn in (sem.get("dimensions") or {}).items()
                    if cn and cn in question), None)
        if not dim:
            continue
        # 维度名是 ASCII 类型词（"实验按 GPU 分组"里的 GPU）：不是业务分组维度
        _type_names = {e["name"].lower() for e in (parsed.get("type_words") or [])}
        _dim_cn = (sem.get("dimensions") or {}).get(dim) or ""
        if _dim_cn.isascii() and _dim_cn.lower() in _type_names:
            continue
        n = 3 if re.search(r"三个|前\s*3|top\s*3", question, re.I) else 1
        spec = {"object_type": t, "agg": "sum", "measure": field,
                "group_by": dim, "limit": n}
        try:
            rows = spec_run(spec, role)
        except Exception:
            continue
        if not rows:
            continue
        cn = (sem.get("dimensions") or {}).get(dim, dim)
        mcn = {"cost": "原值", "cost_total": "成本", "budget": "预算", "spent": "花费",
               "total_amount": "金额", "quantity": "数量", "duration_h": "时长",
               "downtime_min": "停机时长", "accuracy": "准确率",
               "loss_final": "损失", "params_billion": "参数量",
               "context_len": "上下文长度", "size_k": "数据量"}.get(field, field)
        munit = (measures.get(field) or {}).get("unit")
        tail = "最高的" if len(rows) == 1 else f"最高的前 {len(rows)} 个"
        lines = [f"🏆 {type_cn(t)}「{mcn}」合计{tail}{cn}："]
        for i, r in enumerate(rows, 1):
            v = r.get("value")
            vtxt = _money(v) if munit in (None, "元") else f"{float(v or 0):,.0f} {munit}"
            lines.append(f"  {i}. {r.get('grp')} — {vtxt}")
        return _res("\n".join(lines),
                    [{"group": r.get("grp"), "value": r.get("value")} for r in rows],
                    f"{type_cn(t)}·{mcn}", "元")
    return None


# ------------------------------------------------------------
# 7. 客户维度双指标对比：「哪些客户合同总额高于订单总额」
# ------------------------------------------------------------
def qp_customer_dual_amount(role: str, question: str, parsed: dict | None = None) -> dict | None:
    if not (re.search(r"客户", question) and re.search(r"合同", question)
            and re.search(r"订单", question)
            and re.search(r"高于|超过|大于|多于|比.{0,12}(高|多|大)", question)):
        return None
    vis = visible_types(role)
    if not {"customer", "contract", "order"} <= vis:
        return None
    cc, cp = perm_clause(alias="c")
    con = get_db()
    try:
        rows = con.execute(
            "SELECT c.object_id, "
            " COALESCE((SELECT SUM(CAST(json_extract(o.properties,'$.total_amount') AS REAL)) "
            "   FROM relation_instance r JOIN object_instance o "
            "     ON o.object_type='contract' AND o.object_id=r.from_id "
            "   WHERE r.relation_type='signed_with' AND r.to_id=c.object_id),0) cs, "
            " COALESCE((SELECT SUM(CAST(json_extract(o.properties,'$.total_amount') AS REAL)) "
            "   FROM relation_instance r JOIN object_instance o "
            "     ON o.object_type='order' AND o.object_id=r.from_id "
            "   WHERE r.relation_type='for' AND r.to_id=c.object_id),0) os "
            "FROM object_instance c WHERE c.object_type='customer' AND " + cc,
            (*cp,)).fetchall()
        names = {r["object_id"]: display_name(
            "customer", r["object_id"], r["name"],
            json.loads(r["properties"] or "{}"))
            for r in con.execute(
                "SELECT object_id, name, properties FROM object_instance "
                "WHERE object_type='customer'")}
    finally:
        con.close()
    total = len(rows)
    hit = [dict(r) for r in rows if (r["cs"] or 0) > (r["os"] or 0)]
    if not hit:
        return _res("📊 没有客户的合同总额高于订单总额。")
    hit.sort(key=lambda x: -((x["cs"] or 0) - (x["os"] or 0)))
    lines = [f"📊 客户合同总额 vs 订单总额：共 {total} 家客户，"
             f"其中 {len(hit)} 家合同总额高于订单总额。",
             "差额最大的 5 家："]
    for i, r in enumerate(hit[:5], 1):
        nm = names.get(r["object_id"], r["object_id"])
        gap = (r["cs"] or 0) - (r["os"] or 0)
        lines.append(f"  {i}. {nm} — 合同 {_money(r['cs'])} vs 订单 {_money(r['os'])}"
                     f"（高 {_money(gap)}）")
    return _res("\n".join(lines),
                [{"group": names.get(r["object_id"], r["object_id"]),
                  "value": (r["cs"] or 0) - (r["os"] or 0)} for r in hit[:5]],
                "客户合同-订单差额", "元")


# ------------------------------------------------------------
# 8. 具名实体 + 状态 + 度量：「字节跳动执行中的合同金额是多少」
# ------------------------------------------------------------
def qp_named_relation_measure(role: str, question: str, parsed: dict) -> dict | None:
    vis = visible_types(role)
    named = [e for e in (parsed.get("named") or []) if e["type"] in vis]
    tps = [e["type"] for e in (parsed.get("type_words") or []) if e["type"] in vis]
    if not named or not tps:
        return None
    ent = named[0]
    for t in tps:
        sem = SEMANTIC.get(t) or {}
        if ent["type"] not in (sem.get("relations") or {}):
            continue
        if t == ent["type"]:
            continue
        measures = sem.get("measures") or {}
        money_ask = bool(re.search(r"金额|总额|多少钱|合计", question))
        if not money_ask and not measures:
            continue
        # 状态值必须真的出现在问题里，否则不做筛选（没筛选的"字节跳动的合同"继续走清单）
        con = get_db()
        try:
            statuses = [r[0] for r in con.execute(
                "SELECT DISTINCT json_extract(properties,'$.status') FROM object_instance "
                "WHERE object_type=? AND json_extract(properties,'$.status') IS NOT NULL", (t,))]
        finally:
            con.close()
        hit = next((s for s in sorted(statuses, key=len, reverse=True)
                    if s and s in question), None)
        if not hit and not money_ask:
            continue
        filters = [{"field": f"{ent['type']}_name", "op": "like", "value": ent["name"]}]
        if hit:
            filters.append({"field": "status", "op": "eq", "value": hit})
        cnt_spec = {"object_type": t, "agg": "count", "filters": filters, "limit": 1}
        try:
            cnt_rows = spec_run(cnt_spec, role)
        except Exception:
            continue
        if not cnt_rows or not cnt_rows[0].get("value"):
            continue
        n = cnt_rows[0]["value"]
        label = f"{ent['name']}{('「' + hit + '」') if hit else ''}的{type_cn(t)}"
        if money_ask and measures:
            field = next((f for f in ("total_amount", "amount", "cost")
                          if f in measures), next(iter(measures)))
            sum_spec = {"object_type": t, "agg": "sum", "measure": field,
                        "filters": filters, "limit": 1}
            try:
                sum_rows = spec_run(sum_spec, role)
            except Exception:
                continue
            v = (sum_rows[0].get("value") or 0) if sum_rows else 0
            lines = [f"📊 {label}：共 {n} 条，金额合计 {_money(v)}"]
            return _res("\n".join(lines), [{"group": "sum", "value": v}], label, "元")
        lines = [f"📊 {label}：共 {n} 条"]
        return _res("\n".join(lines), [{"group": "count", "value": n}], label, "条")
    return None


# ------------------------------------------------------------
# 9. 团队人数排名：「员工最多的团队是哪一个」
# ------------------------------------------------------------
def qp_team_headcount(role: str, question: str) -> dict | None:
    if "团队" not in question or "员工" not in question:
        return None
    if not re.search(r"最多|最大|人数|多少个|哪", question):
        return None
    vis = visible_types(role)
    if not {"team", "employee"} <= vis:
        return None
    tc, tp = perm_clause(alias="t")
    ec, ep = perm_clause(alias="e")
    con = get_db()
    try:
        rows = con.execute(
            "SELECT t.object_id, t.name, COUNT(e.object_id) c "
            "FROM object_instance t LEFT JOIN object_instance e "
            "  ON e.object_type='employee' "
            " AND json_extract(e.properties,'$.team_code')=t.object_id "
            f" AND {ec}"
            f" WHERE t.object_type='team' AND {tc} "
            " GROUP BY t.object_id ORDER BY c DESC LIMIT 5", (*ep, *tp)).fetchall()
    finally:
        con.close()
    if not rows:
        return None
    lines = ["🏆 员工人数最多的团队："]
    data = []
    for i, r in enumerate(rows, 1):
        lines.append(f"  {i}. {r['name']}（{r['object_id']}）— {r['c']} 人")
        data.append({"group": r["name"], "value": r["c"]})
    return _res("\n".join(lines), data, "团队人数", "人")


# ------------------------------------------------------------
# 10. 按严重度找项目：「哪些项目出现过 P1 级故障」
# ------------------------------------------------------------
def qp_incident_projects(role: str, question: str) -> dict | None:
    if not re.search(r"故障|事故|事件|incident", question, re.I):
        return None
    if "项目" not in question or not re.search(r"哪些|哪几个|出现过|发生过|出现|发生", question):
        return None
    m = re.search(r"P([1-4])", question, re.I)
    if m:
        severity = "P" + m.group(1)
    elif "严重" in question or "紧急" in question:
        severity = "P1"
    else:
        return None
    vis = visible_types(role)
    if not {"incident", "project"} <= vis:
        return None
    ic, ip = perm_clause(alias="i")
    con = get_db()
    try:
        rows = con.execute(
            "SELECT json_extract(i.properties,'$.proj_code') p, COUNT(*) c "
            "FROM object_instance i WHERE i.object_type='incident' "
            "AND json_extract(i.properties,'$.severity')=? "
            f"AND json_extract(i.properties,'$.proj_code') IS NOT NULL AND {ic} "
            "GROUP BY p ORDER BY c DESC LIMIT 10", (severity, *ip)).fetchall()
        names = {r["object_id"]: r["name"] for r in con.execute(
            "SELECT object_id, name FROM object_instance WHERE object_type='project'")}
    finally:
        con.close()
    if not rows:
        return _res(f"📊 图谱中没有严重度为 {severity} 且关联到项目的事件。")
    lines = [f"📊 出现过 {severity} 级事件的{type_cn('project')}共 {len(rows)} 个："]
    data = []
    for i, r in enumerate(rows, 1):
        nm = names.get(r["p"], r["p"])
        lines.append(f"  {i}. {nm} — {r['c']} 起")
        data.append({"group": nm, "value": r["c"]})
    return _res("\n".join(lines), data, "项目事件数", "起")


# ------------------------------------------------------------
# 11. 模型训练实验的 GPU 成本合计
# ------------------------------------------------------------
def qp_model_gpu_cost(role: str, question: str, parsed: dict) -> dict | None:
    if not re.search(r"GPU|显卡|算力", question, re.I) or "成本" not in question:
        return None
    if not re.search(r"合计|一共|总共|总计|多少|花了", question):
        return None
    vis = visible_types(role)
    if not {"model", "experiment", "gpu_usage"} <= vis:
        return None
    named = [e for e in (parsed.get("named") or []) if e["type"] == "model"]
    if not named:
        return None
    con = get_db()
    try:
        # 同名/同系列可能有多条模型记录（DeepMind Pro / V2）：按名称前缀一起算
        mids = [r["object_id"] for r in con.execute(
            "SELECT object_id FROM object_instance WHERE object_type='model' "
            "AND name LIKE ?", (f"%{named[0]['name']}%",))]
        if not mids:
            return None
        marks = ",".join("?" * len(mids))
        row = con.execute(
            "SELECT COUNT(DISTINCT json_extract(u.properties,'$.experiment_code')) n, "
            "SUM(CAST(json_extract(u.properties,'$.cost_amount') AS REAL)) v "
            "FROM object_instance u WHERE u.object_type='gpu_usage' "
            "AND json_extract(u.properties,'$.experiment_code') IN ("
            "  SELECT from_id FROM relation_instance WHERE relation_type='trains' "
            "  AND from_type='experiment' AND to_type='model' "
            f"  AND to_id IN ({marks}))", (*mids,)).fetchone()
    finally:
        con.close()
    if not row or not row["n"] or row["v"] is None:
        return None
    lines = [f"📊 训练「{named[0]['name']}」的实验共 {row['n']} 个，"
             f"GPU 成本合计 {_money(row['v'])}"]
    return _res("\n".join(lines), [{"group": "sum", "value": float(row["v"])}],
                "模型 GPU 成本", "元")


# ------------------------------------------------------------
# 统一入口（kg_engine.graph_qa 在 A0 之前调用）
# ------------------------------------------------------------
def qp_ext(role: str, question: str, parsed: dict) -> dict | None:
    for fn in (qp_quarter_diff, qp_avg_salary_dept, qp_gpu_status_extreme,
               qp_team_headcount, qp_incident_projects):
        r = fn(role, question)
        if r:
            return r
    for fn in (qp_avg_per, qp_threshold_list, qp_group_measure_top,
               qp_customer_dual_amount, qp_named_relation_measure,
               qp_model_gpu_cost):
        r = fn(role, question, parsed)
        if r:
            return r
    return None
