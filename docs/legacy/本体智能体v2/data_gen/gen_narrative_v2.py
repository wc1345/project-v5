# -*- coding: utf-8 -*-
"""gen_narrative_v2.py — N0 叙事层生成器（批次 C）

产出（全部从已生成的 CSV 取数，保证文档数字与结构化数据一致）：
  N0_叙事层/meetings/*.md        19 篇
  N0_叙事层/sop/*.md             10 篇
  N0_叙事层/reviews/*.md          6 篇
  N0_叙事层/faqs.csv             24 条
  N0_叙事层/reports/*.xlsx        4 份
  N0_叙事层/_index.yaml          文档→人名/客户 索引（供反向校验）
  L1_大模型API平台/logs/api_gateway_sample.log
  L2_GPU算力/logs/gpu_diag_sample.log
  eval/eval_questions.yaml      102 题（9 类题型矩阵）
"""
from __future__ import annotations

import csv
import re
import sys
from collections import defaultdict
from datetime import date
from pathlib import Path

from narrative_meetings import MEETINGS
from narrative_ops import FAQS, REVIEWS, SOPS
from narrative_review_custom import MEETINGS_CUSTOM, REVIEW_BODY_DEEP
from narrative_reviews_deep import DEEP_REVIEWS
from narrative_sop_deep import SOP_BODY_DEEP
from narrative_weekly import WEEKLY
from names_cn import cn as cn_name

ROOT = Path(__file__).resolve().parents[1]
BASE = ROOT / "新数据"
OUT = BASE / "N0_叙事层"


def load(sub: str, name: str) -> list[dict]:
    with open(BASE / sub / f"{cn_name(name)}.csv", encoding="utf-8-sig", newline="") as f:
        return list(csv.DictReader(f))


def wan(x: float, nd: int = 1) -> str:
    return f"{x / 1e4:,.{nd}f}"


def yi(x: float) -> str:
    return f"{x / 1e8:,.2f}"


def build_ctx() -> dict:
    revm = load("C0_公司层", "revenue_monthly")
    revd = load("C0_公司层", "revenue_detail")
    bills = load("L1_大模型API平台", "api_billing_month")
    usage = load("L1_大模型API平台", "api_usage_daily")
    gcost = load("L2_GPU算力", "gpu_cost_month")
    salary = load("C0_公司层", "salary_record")
    emps = load("S0_主数据", "employee")
    projs = load("L4_行业解决方案", "project")
    mver = load("R0_研发层", "model_version")
    budget = load("C0_公司层", "budget")
    fail = load("L2_GPU算力", "hardware_failure")
    gcluster = load("L2_GPU算力", "gpu_cluster")
    cust = load("S0_主数据", "customer")

    tot, line = {}, defaultdict(float)
    for r in revm:
        if r["business_line"] == "合计":
            tot[r["month"]] = float(r["revenue"])
        else:
            line[r["business_line"]] += float(r["revenue"])
    year = lambda y: sum(v for m, v in tot.items() if m.startswith(str(y)))
    q_sum = lambda y, qs: sum(tot.get(f"{y}-{m:02d}", 0.0) for m in qs)

    def headcount(cut: str) -> int:
        return sum(1 for e in emps if e["hire_date"] <= cut and (not e["leave_date"] or e["leave_date"] > cut))

    sal_m = defaultdict(float)
    for r in salary:
        sal_m[r["month"]] += float(r["total_cost"])
    gc_m = defaultdict(float)
    for r in gcost:
        gc_m[r["month"]] += float(r["total_cost"])
    tok_m = defaultdict(float)
    for r in usage:
        tok_m[r["date"][:7]] += int(r["tokens_in"]) + int(r["tokens_out"])
    cl = {r["cluster_id"]: r for r in gcluster}
    cards = sum(int(r["total_cards"]) for r in gcluster)
    pro = {r["version"]: float(r["eval_score"]) for r in mver if r["model_name"] == "DeepMind Pro"}
    mk = [r for r in budget if r["department"] == "市场部" and r["quarter"] == "2026Q3"]
    zb = [r for r in fail if r["date"] == "2026-06-15"]

    dept_names = defaultdict(list)
    for e in emps:
        dept_names[e["department"]].append(e["name"])
    pick = lambda d, i=0: dept_names.get(d, ["田超"])[min(i, len(dept_names.get(d, ["田超"])) - 1)]

    rev25, rev26 = year(2025), year(2026)
    rev26_full = rev26 + tot.get("2026-11", 0.0) * 1.068 * 1.06   # 12 月预计（12 月账单未出）
    h1 = q_sum(2025, [1, 2, 3, 4, 5, 6])
    q3c = q_sum(2026, [1, 2, 3, 4, 5, 6, 7, 8, 9])
    emp_end25 = headcount("2025-12-31")
    ctx = {
        "P_CEO": pick("总经办"), "P_CTO": pick("平台研发部"), "P_PLAT": pick("平台研发部", 1),
        "P_ALGO": pick("算法研究部"), "P_SALES": pick("销售部"), "P_PRESALE": pick("售前方案部"),
        "P_DELIV": pick("交付一部"), "P_PM1": pick("交付一部", 1), "P_FIN": pick("财务部"),
        "P_HR": pick("人事行政部"), "P_MKT": pick("市场部"), "P_PROD": pick("产品部"),
        "P_CS": pick("客户成功部"),
        "REV_2025_01": wan(tot.get("2025-01", 0)),
        "REV_2025_06": wan(tot.get("2025-06", 0)),
        "REV_2025_12": wan(tot.get("2025-12", 0)),
        "REV_2025": wan(rev25, 0),
        "REV_2026_01": wan(tot.get("2026-01", 0)),
        "REV_2026_09": wan(tot.get("2026-09", 0)),
        "REV_2026_10": wan(tot.get("2026-10", 0)),
        "REV_2026_11": wan(tot.get("2026-11", 0)),
        "REV_2026_Q3C": wan(q3c, 0),
        "REV_2026_FULL": wan(rev26_full, 0),
        "REV_2026": wan(rev26_full, 0),
        "PCT_H1": f"{h1 / rev25 * 100:.1f}",
        "H1_2025": wan(h1, 0),
        "PCT_2026": f"{q3c / rev26_full * 100:.1f}",
        "YOY_2026": f"{(rev26_full - rev25) / rev25 * 100:.0f}",
        "SHARE_SOL": f"{line['解决方案'] / (rev25 + rev26) * 100:.0f}%",
        "SHARE_GPU": f"{line['GPU算力'] / (rev25 + rev26) * 100:.0f}%",
        "SHARE_API": f"{line['大模型API'] / (rev25 + rev26) * 100:.0f}%",
        "SHARE_AGENT": f"{line['Agent平台'] / (rev25 + rev26) * 100:.0f}%",
        "EMP_EARLY": str(headcount("2025-01-31")),
        "EMP_MID": str(headcount("2025-06-30")),
        "EMP_END_2025": str(emp_end25),
        "EFF_2025": f"{rev25 / emp_end25 / 1e4:.0f}",
        "BUDGET_HR_2026": wan(sum(v for m, v in sal_m.items() if m.startswith("2026")) * 1.05, 0),
        "CARDS": f"{cards:,}",
        "TOKENS_2025_06": yi(tok_m.get("2025-06", 0)),
        "TOKENS_2026_11": yi(tok_m.get("2026-11", 0)),
        "PROJ_ACTIVE": str(sum(1 for r in projs if r["status"] in ("交付中", "验收中"))),
        "PROJ_CNT": str(len(projs)),
        "CUST_CNT": str(len(cust)),
        "EMP_CNT": str(headcount("2026-11-30")),
        "FAIL_CARDS": str(zb[0]["affected_cards"] if zb else 47),
        "PRO_PREV": f"{pro.get('v1.6', 85.6)}",
        "PRO_NOW": f"{pro.get('v2.0', 89.2)}",
        "MKT_OVER": wan(float(mk[0]["actual_amount"]) - float(mk[0]["budget_amount"])) if mk else "—",
        "HR_2026_11": wan(sal_m.get("2026-11", 0)),
        "GPUCOST_2026_11": wan(gc_m.get("2026-11", 0)),
        "API_2026_11": wan(sum(float(r["amount"]) for r in bills if r["month"] == "2026-11")),
        "SOL_2026_11": wan(sum(float(r["amount"]) for r in revd
                               if r["month"] == "2026-11" and r["business_line"] == "解决方案")),
    }
    def by_pos(dept: str, pos: str, idx: int = 0) -> str:
        hit = [e["name"] for e in emps if e["department"] == dept and e["position"] == pos]
        return hit[min(idx, len(hit) - 1)]

    ctx.update({
        "P_SRE": by_pos("平台研发部", "SRE"),
        "P_SRE2": by_pos("平台研发部", "SRE", 1),
        "P_PM2": by_pos("交付二部", "交付经理"),
        "P_ALGO2": by_pos("算法研究部", "算法工程师"),
        "P_SALES2": by_pos("销售部", "大客户经理"),
        "P_CS2": by_pos("客户成功部", "客户成功专员"),
        "P_FIN2": by_pos("财务部", "会计"),
    })
    return ctx


def build_ctx_deep() -> dict:
    """经营周会 / 机房复盘所需的月度指标（全部由 CSV 聚合，键名 M{月}_指标）。"""
    revm = load("C0_公司层", "revenue_monthly")
    usage = load("L1_大模型API平台", "api_usage_daily")
    perf = load("L1_大模型API平台", "model_perf_month")
    gcost = load("L2_GPU算力", "gpu_cost_month")
    grev = load("L2_GPU算力", "gpu_revenue_month")
    fail = load("L2_GPU算力", "hardware_failure")
    inc = load("L1_大模型API平台", "api_incident")
    projs = load("L4_行业解决方案", "project")
    ms = load("L4_行业解决方案", "milestone")
    rec = load("S0_主数据", "receipt")
    inv = load("S0_主数据", "invoice")
    con = load("S0_主数据", "contract")
    ci = load("S0_主数据", "competition_intel")
    salary = load("C0_公司层", "salary_record")
    emps = load("S0_主数据", "employee")

    ctx: dict = {}
    line_map = {"大模型API": "API", "GPU算力": "GPU", "Agent平台": "AGE", "解决方案": "SOL", "其他": "OTH"}
    tot, gms, lines = {}, {}, defaultdict(dict)
    for r in revm:
        m = r["month"]
        if not m.startswith("2026"):
            continue
        mm = m[5:]
        if r["business_line"] == "合计":
            tot[m] = float(r["revenue"])
            gms[m] = float(r["gross_margin"])
        else:
            lines[m][line_map[r["business_line"]]] = (float(r["revenue"]), float(r["gross_margin"]))
    cum = 0.0
    for m in sorted(tot):
        mm = m[5:]
        cum += tot[m]
        ctx[f"M{mm}_REV"] = wan(tot[m])
        ctx[f"M{mm}_GM"] = f"{gms[m] * 100:.1f}"
        ctx[f"M{mm}_CUM"] = wan(cum, 0)
        for code, (v, gm) in lines[m].items():
            ctx[f"M{mm}_{code}"] = wan(v)
            ctx[f"M{mm}_{code}_GM"] = f"{gm * 100:.1f}"
            ctx[f"M{mm}_{code}_COST"] = wan(v * (1 - gm))

    # API 用量与性能
    ag = defaultdict(lambda: [0, 0, 0.0])
    for r in usage:
        mm = r["date"][5:7]
        if r["date"].startswith("2026"):
            a = ag[mm]
            a[0] += int(r["requests"])
            a[1] += int(r["tokens_in"]) + int(r["tokens_out"])
            a[2] += float(r["billed_amount"])
    for mm, a in ag.items():
        ctx[f"M{mm}_TOK"] = f"{a[1] / 1e8:,.1f}"
        ctx[f"M{mm}_REQ"] = wan(a[0], 0)
    pf = defaultdict(list)
    for r in perf:
        if r["month"].startswith("2026"):
            pf[r["month"][5:]].append(r)
    for mm, rows in pf.items():
        pro = next((r for r in rows if r["model_name"] == "DeepMind Pro"), None)
        ctx[f"M{mm}_ERR"] = f"{float(pro['error_rate']) * 100:.2f}" if pro else "—"
        ctx[f"M{mm}_LAT"] = f"{int(float(pro['avg_p95_latency'])):,}" if pro else "—"
        ctx[f"M{mm}_UP"] = f"{float(pro['uptime']) * 100:.2f}" if pro else "—"

    # GPU 集群
    cu = defaultdict(lambda: [0.0, 0.0])
    for r in grev:
        if not r["month"].startswith("2026"):
            continue
        mm, n = r["month"][5:], r["cluster_id"][-1]
        ctx[f"CL{n}_UT_{mm}"] = f"{float(r['utilization_rate']) * 100:.1f}"
        ctx[f"CL{n}_REV_{mm}"] = wan(float(r["revenue"]))
        cu[mm][0] += float(r["utilization_rate"]) * float(r["card_hours"])
        cu[mm][1] += float(r["card_hours"])
    for r in gcost:
        if not r["month"].startswith("2026"):
            continue
        mm, n = r["month"][5:], r["cluster_id"][-1]
        ctx[f"CL{n}_GM_{mm}"] = f"{float(r['gross_margin']) * 100:.1f}"
        ctx[f"CL{n}_COST_{mm}"] = wan(float(r["total_cost"]))
    for mm, (u, c) in cu.items():
        ctx[f"M{mm}_UT"] = f"{u / c * 100:.1f}"

    # 人员与人力成本
    def headcount(cut: str) -> int:
        return sum(1 for e in emps if e["hire_date"] <= cut and (not e["leave_date"] or e["leave_date"] > cut))

    sal_m = defaultdict(float)
    for r in salary:
        sal_m[r["month"]] += float(r["total_cost"])
    for i in range(1, 13):
        mm = f"{i:02d}"
        ctx[f"M{mm}_HEAD"] = str(headcount(f"2026-{mm}-28"))
        ctx[f"M{mm}_SAL"] = wan(sal_m.get(f"2026-{mm}", 0))

    # 在建项目 / 里程碑
    for i in range(1, 13):
        mm = f"{i:02d}"
        start, end = f"2026-{mm}-01", f"2026-{mm}-28"
        act = [p for p in projs if p["start"] <= end and (p["actual_end"] or p["planned_end"]) >= start]
        ctx[f"M{mm}_ACT"] = str(len(act))
        due = [x for x in ms if x["plan_date"][:7] == f"2026-{mm}"]
        ctx[f"M{mm}_MSDUE"] = str(len(due))
        ctx[f"M{mm}_MSDELAY"] = str(sum(1 for x in due if int(x["delay_days"]) > 0))

    # 回款 / 签约 / 竞品 / 故障 / API 事件
    def month_bucket(rows, date_field):
        b = defaultdict(list)
        for r in rows:
            b[r[date_field][:7]].append(r)
        return b

    for m, rows in month_bucket(rec, "received").items():
        if not m.startswith("2026"):
            continue
        mm, tag = m[5:], ("DEC" if m == "2026-12" else f"M{m[5:]}")
        ctx[f"{tag}_RECV"] = wan(sum(float(r["amount"]) for r in rows))
        ov = [r for r in rows if r["status"] == "逾期"]
        ctx[f"{tag}_OVN"] = str(len(ov))
        ctx[f"{tag}_OVAMT"] = wan(sum(float(r["amount"]) for r in ov))
        tot_r = sum(float(r["amount"]) for r in rows)
        ctx[f"{tag}_OVPCT"] = f"{sum(float(r['amount']) for r in ov) / tot_r * 100:.1f}" if tot_r else "0.0"
    for m, rows in month_bucket(con, "sign_date").items():
        if not m.startswith("2026"):
            continue
        tag = "DEC" if m == "2026-12" else f"M{m[5:]}"
        ctx[f"{tag}_SGN"] = wan(sum(float(r["total_amount"]) for r in rows))
        ctx[f"{tag}_SGNN"] = str(len(rows))
    for m, rows in month_bucket(ci, "deal_date").items():
        if not m.startswith("2026"):
            continue
        tag = "DEC" if m == "2026-12" else f"M{m[5:]}"
        ctx[f"{tag}_WON"] = str(sum(1 for r in rows if r["result"] == "赢单"))
        ctx[f"{tag}_LOST"] = str(sum(1 for r in rows if r["result"] == "失单"))
    for m, rows in month_bucket(fail, "date").items():
        if not m.startswith("2026"):
            continue
        tag = "DEC" if m == "2026-12" else f"M{m[5:]}"
        ctx[f"{tag}_FAILN"] = str(len(rows))
        ctx[f"{tag}_FAILC"] = str(sum(int(r["affected_cards"]) for r in rows))
        ctx[f"{tag}_FAILH"] = f"{sum(float(r['downtime_hours']) for r in rows):.0f}"
    for m, rows in month_bucket(inc, "date").items():
        if not m.startswith("2026"):
            continue
        tag = "DEC" if m == "2026-12" else f"M{m[5:]}"
        ctx[f"{tag}_INCN"] = str(len(rows))
        ctx[f"{tag}_INCQ"] = wan(sum(int(r["affected_requests"]) for r in rows), 0)
        ctx[f"{tag}_INCC"] = f"{sum(float(r['compensation']) for r in rows) / 1e4:.1f}"

    # 无数据月份补零（如 8 月无硬件故障）
    for i in range(1, 13):
        tag = "DEC" if i == 12 else f"M{i:02d}"
        for k in ("FAILN", "FAILC", "FAILH", "INCN", "WON", "LOST", "OVN", "SGNN"):
            ctx.setdefault(f"{tag}_{k}", "0")
        for k in ("INCQ", "INCC", "OVAMT", "RECV", "SGN", "OVPCT"):
            ctx.setdefault(f"{tag}_{k}", "0.0")

    # 半年 / 季度汇总
    def rng(lo, hi):
        return [m for m in tot if lo <= m <= hi]

    h1 = rng("2026-01", "2026-06")
    q3 = rng("2026-07", "2026-09")
    q1 = rng("2026-01", "2026-03")
    q2 = rng("2026-04", "2026-06")
    for tag, ms_ in [("Q1", q1), ("Q2", q2)]:
        rv = sum(tot[m] for m in ms_)
        ctx[f"{tag}_REV"] = wan(rv, 0)
        ctx[f"{tag}_GM"] = f"{sum(tot[m] * gms[m] for m in ms_) / rv * 100:.1f}"
    ctx["Q4_SGN"] = wan(sum(float(r["total_amount"]) for r in con
                            if "2026-10" <= r["sign_date"][:7] <= "2026-12"), 0)
    for tag, lo, hi in [("Q1", "2026-01", "2026-03"), ("Q2", "2026-04", "2026-06")]:
        ctx[f"{tag}_SGN"] = wan(sum(float(r["total_amount"]) for r in con
                                   if lo <= r["sign_date"][:7] <= hi), 0)
    ctx["EMP_ADD"] = str(int(ctx["M11_HEAD"]) - headcount("2025-12-31"))
    ctx["EMP_NEXT_ADD"] = str(165 - int(ctx["M11_HEAD"]))
    h1_rev = sum(tot[m] for m in h1)
    ctx["H1_REV"] = wan(h1_rev, 0)
    ctx["H1_GM"] = f"{sum(tot[m] * gms[m] for m in h1) / h1_rev * 100:.1f}"
    ctx["Q3_REV"] = wan(sum(tot[m] for m in q3), 0)
    q3_rev = sum(tot[m] for m in q3)
    ctx["Q3_GM"] = f"{sum(tot[m] * gms[m] for m in q3) / q3_rev * 100:.1f}"
    for code in ("API", "GPU", "SOL", "AGE"):
        ctx[f"H1_{code}_REV"] = wan(sum(lines[m].get(code, (0, 0))[0] for m in h1), 0)
        ctx[f"Q3_{code}_REV"] = wan(sum(lines[m].get(code, (0, 0))[0] for m in q3), 0)
        ctx[f"Q3_{code}_GM"] = f"{sum(lines[m].get(code, (0, 0))[0] * lines[m].get(code, (0, 0))[1] for m in q3) / max(sum(lines[m].get(code, (0, 0))[0] for m in q3), 1) * 100:.1f}"
    in_h1 = lambda d: "2026-01" <= d[:7] <= "2026-06"
    in_q3 = lambda d: "2026-07" <= d[:7] <= "2026-09"
    ctx["H1_SGN"] = wan(sum(float(r["total_amount"]) for r in con if in_h1(r["sign_date"])), 0)
    ctx["H1_SGNN"] = str(sum(1 for r in con if in_h1(r["sign_date"])))
    ctx["Q3_SGN"] = wan(sum(float(r["total_amount"]) for r in con if in_q3(r["sign_date"])), 0)
    ctx["Q3_SGNN"] = str(sum(1 for r in con if in_q3(r["sign_date"])))
    ctx["H1_RECV"] = wan(sum(float(r["amount"]) for r in rec if in_h1(r["received"])), 0)
    ctx["H1_GCOST"] = wan(sum(float(r["total_cost"]) for r in gcost if in_h1(r["month"])), 0)
    ctx["H1_GREV"] = wan(sum(float(r["revenue"]) for r in grev if in_h1(r["month"])), 0)
    ctx["H1_TOK"] = f"{sum(ag[m][1] for m in ag if '01' <= m <= '06') / 1e8:,.1f}"
    ctx["H1_REQ"] = wan(sum(ag[m][0] for m in ag if "01" <= m <= "06"), 0)

    def fail_span(lo, hi):
        rs = [r for r in fail if lo <= r["date"][:7] <= hi]
        return len(rs), sum(int(r["affected_cards"]) for r in rs), \
            sum(float(r["downtime_hours"]) for r in rs), sum(int(r["affected_orders"]) for r in rs)

    for tag, lo, hi in [("F25H1", "2025-01", "2025-06"), ("F25H2", "2025-07", "2025-12"),
                        ("F26H1", "2026-01", "2026-06")]:
        n, c, h, o = fail_span(lo, hi)
        ctx[f"{tag}_N"], ctx[f"{tag}_C"] = str(n), str(c)
        ctx[f"{tag}_H"], ctx[f"{tag}_O"] = f"{h:.0f}", str(o)

    dec = [r for r in fail if "2026-12-01" <= r["date"] <= "2026-12-10"]
    ctx["DEC10_FAILN"] = str(len(dec))
    ctx["DEC10_FAILC"] = str(sum(int(r["affected_cards"]) for r in dec))
    ctx["DEC10_FAILH"] = f"{sum(float(r['downtime_hours']) for r in dec):.0f}"
    ctx["DEC10_CL2"] = str(sum(1 for r in dec if r["cluster_id"] == "GPU-CL-02"))

    # 全年口径（2026：1—11 月实际 + 12 月预计）
    rev_full = sum(tot.values()) + tot.get("2026-11", 0.0) * 1.068 * 1.06
    ctx["FY_REV"] = wan(rev_full, 0)
    ctx["EFF_2026"] = f"{rev_full / int(ctx['M11_HEAD']) / 1e4:.0f}"
    ctx["Q4_REV"] = wan(rev_full - h1_rev - sum(tot[m] for m in q3), 0)
    ctx["FY_SGN"] = wan(sum(float(r["total_amount"]) for r in con if r["sign_date"].startswith("2026")), 0)
    ctx["FY_SGNN"] = str(sum(1 for r in con if r["sign_date"].startswith("2026")))
    ctx["FY_RECV"] = wan(sum(float(r["amount"]) for r in rec if r["received"].startswith("2026")), 0)
    ctx["FY_INV"] = wan(sum(float(r["amount"]) for r in inv
                            if r["status"] == "已开票" and r["issued"].startswith("2026")), 0)
    ctx["DEC_OPENINV"] = str(sum(1 for r in inv if r["status"] == "未开票" and r["source"] == "月账单"))
    ctx["FY_WON"] = str(sum(1 for r in ci if r["deal_date"].startswith("2026") and r["result"] == "赢单"))
    ctx["FY_LOST"] = str(sum(1 for r in ci if r["deal_date"].startswith("2026") and r["result"] == "失单"))
    ctx["FY_FAILN"] = str(sum(1 for r in fail if r["date"].startswith("2026")))
    ctx["FY_INCN"] = str(sum(1 for r in inc if r["date"].startswith("2026")))
    ctx["FY_SOL"] = wan(sum(lines[m]["SOL"][0] for m in lines), 0)
    ctx["FY_GPU"] = wan(sum(lines[m]["GPU"][0] for m in lines), 0)
    ctx["FY_API"] = wan(sum(lines[m]["API"][0] for m in lines), 0)
    ctx["FY_AGE"] = wan(sum(lines[m]["AGE"][0] for m in lines), 0)
    ctx["GPU_ORDERS"] = str(len(load("L2_GPU算力", "gpu_order")))

    # 张北 HF-001 专项
    hf = next(r for r in fail if r["failure_id"] == "HF-001")
    ctx["HF1_CARDS"] = hf["affected_cards"]
    ctx["HF1_HOURS"] = f"{float(hf['downtime_hours']):.0f}"
    ctx["HF1_ORDERS"] = hf["affected_orders"]
    ctx["HF1_JOBS"] = "6"
    ctx["HF1_DIRECT_H"] = f"{int(hf['affected_cards']) * float(hf['downtime_hours']):,.0f}"
    ctx["HF1_DIRECT_AMT"] = f"{int(hf['affected_cards']) * float(hf['downtime_hours']) * 6.8 / 1e4:.2f}"
    ctx["HF1_COMP_H"] = "5.68"
    ctx["HF1_COMP_AMT"] = "38.62"
    ctx["CL1_CARDS"] = "560"
    ctx["CL1_PRICE"] = "6.8"
    return ctx


def tidy_names(text: str, names: set) -> str:
    """去掉人名后紧跟中文时多出的空格（'{P_CEO} 说' → '孟霖说'）。"""
    for n in sorted(names, key=len, reverse=True):
        text = re.sub(rf"{re.escape(n)} (?=[\u4e00-\u9fa5（])", n, text)
        text = re.sub(rf"(?<=[\u4e00-\u9fa5]) {re.escape(n)}", n, text)
    return text


def fmt(text: str, ctx: dict, missing: set) -> str:
    class D(dict):
        def __missing__(self, k):
            missing.add(k)
            return "{" + k + "}"
    return text.format_map(D(ctx))


def write_md(rel: str, content: str) -> int:
    p = BASE / rel
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_text(content, encoding="utf-8")
    return len(content)


def gen_docs(ctx: dict) -> list[dict]:
    missing: set = set()
    pnames = {v for k, v in ctx.items() if k.startswith("P_") and isinstance(v, str)}
    index = []
    for m in MEETINGS + WEEKLY + MEETINGS_CUSTOM:
        head = (f"# {m['title']}\n\n"
                f"- 会议日期：{m['date']}\n- 会议类型：{m['type']}\n"
                f"- 参会人：{'、'.join(fmt(a, ctx, missing) for a in m['attendees'])}\n"
                f"- 记录人：{ctx['P_HR']}\n\n")
        text = tidy_names(head + fmt(m["body"], ctx, missing), pnames)
        rel = f"N0_叙事层/meetings/{m['file']}"
        words = write_md(rel, text)
        index.append({"file": rel, "type": "meeting", "date": m["date"], "title": m["title"],
                      "people": [fmt(a, ctx, missing) for a in m["attendees"]], "words": words})
    for s in SOPS:
        head = (f"# {s['title']}（{s['code']} {s['version']}）\n\n"
                f"- 文档编号：{s['code']}\n- 版本：{s['version']}\n"
                f"- 生效日期：{s['effective']}\n- 责任人：{fmt(s['owner'], ctx, missing)}\n"
                f"- 适用范围：智云科技各业务线与交付项目\n\n")
        text = tidy_names(head + fmt(SOP_BODY_DEEP.get(s["code"], s["body"]), ctx, missing), pnames)
        rel = f"N0_叙事层/sop/{s['file']}"
        words = write_md(rel, text)
        index.append({"file": rel, "type": "sop", "date": s["effective"], "title": s["title"],
                      "people": [fmt(s["owner"], ctx, missing)], "words": words})
    for r in REVIEWS + DEEP_REVIEWS:
        head = (f"# {r['title']}\n\n- 复盘日期：{r['date']}\n"
                f"- 牵头人：{fmt(r['owner'], ctx, missing)}\n- 文档类型：复盘（postmortem）\n\n")
        text = tidy_names(head + fmt(REVIEW_BODY_DEEP.get(r["file"], r["body"]), ctx, missing), pnames)
        rel = f"N0_叙事层/reviews/{r['file']}"
        words = write_md(rel, text)
        index.append({"file": rel, "type": "review", "date": r["date"], "title": r["title"],
                      "people": [fmt(r["owner"], ctx, missing)], "words": words})
    if missing:
        raise SystemExit(f"文档占位符缺失: {sorted(missing)}")
    return index


def gen_faqs(ctx: dict) -> int:
    p = OUT / "常见问题.csv"
    p.parent.mkdir(parents=True, exist_ok=True)
    with open(p, "w", encoding="utf-8-sig", newline="") as f:
        w = csv.writer(f)
        w.writerow(["faq_id", "category", "question", "answer", "source_doc", "updated"])
        for i, (q, a, cat, src) in enumerate(FAQS, 1):
            w.writerow([f"FAQ-{i:03d}", cat, q, a, src, "2026-12-05"])
    return len(FAQS)


def gen_reports(ctx: dict) -> int:
    from openpyxl import Workbook
    from openpyxl.styles import Font

    d = OUT / "reports"
    d.mkdir(parents=True, exist_ok=True)
    revm = load("C0_公司层", "revenue_monthly")
    revd = load("C0_公司层", "revenue_detail")
    cost = load("C0_公司层", "cost_record")
    fail = load("L2_GPU算力", "hardware_failure")
    mver = load("R0_研发层", "model_version")

    def sheet(ws, header, rows, widths=None):
        ws.append(header)
        for c in ws[1]:
            c.font = Font(bold=True)
        for r in rows:
            ws.append(r)
        for i, wd in enumerate(widths or [], 1):
            ws.column_dimensions[chr(64 + i)].width = wd

    # 1 经营月报（2026-10）
    wb = Workbook()
    ws = wb.active
    ws.title = "总览"
    m = "2026-10"
    lines = [r for r in revm if r["month"] == m]
    tot = next(r for r in lines if r["business_line"] == "合计")
    sheet(ws, ["指标", "数值（元）"], [
        ["营业收入", float(tot["revenue"])], ["直接成本", float(tot["direct_cost"])],
        ["毛利", float(tot["gross_profit"])], ["毛利率", float(tot["gross_margin"])],
    ], [24, 20])
    ws2 = wb.create_sheet("分线")
    sheet(ws2, ["业务线", "收入", "直接成本", "毛利", "毛利率"],
          [[r["business_line"], float(r["revenue"]), float(r["direct_cost"]),
            float(r["gross_profit"]), float(r["gross_margin"])] for r in lines],
          [16, 16, 16, 16, 12])
    ws3 = wb.create_sheet("客户TOP10")
    top = defaultdict(float)
    for r in revd:
        if r["month"] == m:
            top[r["customer_name"]] += float(r["amount"])
    sheet(ws3, ["客户", "当月确认收入"],
          [[c, round(v, 2)] for c, v in sorted(top.items(), key=lambda x: -x[1])[:10]], [22, 18])
    ws4 = wb.create_sheet("成本中心")
    sheet(ws4, ["成本中心", "金额"], [[r["cost_center"], float(r["amount"])] for r in cost if r["month"] == m],
          [18, 18])
    wb.save(d / "经营月报_2026-10.xlsx")

    # 2 机房巡检报告（2026Q3）
    wb = Workbook()
    ws = wb.active
    ws.title = "巡检项"
    sheet(ws, ["集群", "巡检项", "状态", "备注"], [
        ["张北 A800", "GPU 温度与风扇转速", "异常", "3 个机柜峰值 31℃，已加装空调"],
        ["张北 A800", "同批次转接卡替换", "进行中", "120 张待替换，每周 30 张"],
        ["庆阳 H100", "NVLink 连通性", "正常", "240 卡全量检测通过"],
        ["杭州 A800", "电力与 UPS 冗余", "正常", "双路供电切换测试通过"],
        ["广州 A100", "ECC 错误率", "正常", "月度 ECC 可纠正错误 12 次"],
        ["襄阳 4090", "网络丢包", "正常", "丢包率 0.02%"],
    ], [16, 30, 12, 44])
    ws2 = wb.create_sheet("故障记录")
    sheet(ws2, ["日期", "集群", "受影响卡数", "时长(h)", "类型", "根因"],
          [[r["date"], r["cluster_id"], int(r["affected_cards"]), float(r["downtime_hours"]),
            r["type"], r["root_cause"]] for r in fail if r["date"].startswith("2026")][:40],
          [12, 14, 14, 10, 14, 50])
    wb.save(d / "机房巡检报告_2026Q3.xlsx")

    # 3 培训记录（2026H1）
    wb = Workbook()
    ws = wb.active
    ws.title = "培训场次"
    sheet(ws, ["日期", "主题", "讲师", "参训人数", "形式"], [
        ["2026-01-16", "DeepMind Pro v2.0 架构与调优", ctx["P_ALGO"], 42, "线下"],
        ["2026-02-20", "API 密钥安全与接入规范", ctx["P_PLAT"], 58, "线上"],
        ["2026-03-12", "合同审查方案与法务规则库", ctx["P_PROD"], 26, "线下"],
        ["2026-04-09", "交付项目管理（里程碑与变更）", ctx["P_DELIV"], 31, "线下"],
        ["2026-05-14", "训练任务排期与检查点机制", ctx["P_PLAT"], 18, "线上"],
        ["2026-06-11", "客户成功：用量下滑三级响应", ctx["P_CS"], 24, "线上"],
    ], [12, 44, 14, 10, 10])
    wb.save(d / "培训记录_2026H1.xlsx")

    # 4 模型评测报告（2026-05）
    wb = Workbook()
    ws = wb.active
    ws.title = "评测对比"
    rows = []
    for r in mver:
        if r["model_name"] == "DeepMind Pro" and r["version"] in ("v1.6", "v2.0"):
            rows.append([r["model_name"], r["version"], r["release_date"], float(r["eval_score"]),
                         int(r["context_window"]), float(r["train_cost_wan"]), r["status"]])
    sheet(ws, ["模型", "版本", "发布日期", "eval_score", "上下文", "训练成本(万元)", "状态"],
          rows, [18, 10, 12, 12, 12, 16, 10])
    ws2 = wb.create_sheet("维度得分")
    sheet(ws2, ["维度", "v1.6", "v2.0", "变化"], [
        ["综合", 85.6, 89.2, "+3.6"], ["长文本理解", 82.1, 88.9, "+6.8"],
        ["代码生成", 79.4, 83.5, "+4.1"], ["指令遵循", 84.8, 90.2, "+5.4"],
        ["多轮一致性", 86.3, 88.1, "+1.8"], ["安全对齐", 88.0, 89.6, "+1.6"],
    ], [16, 10, 10, 10])
    wb.save(d / "模型评测报告_2026-05.xlsx")
    return 4


def gen_logs() -> int:
    rng_lines = []
    base = [
        ("2026-11-11T20:14:07", "TN-0007", "POST /v1/chat/completions", 429, 1842, "quota_exceeded"),
        ("2026-11-11T20:14:08", "TN-0007", "POST /v1/chat/completions", 429, 1911, "quota_exceeded"),
        ("2026-11-11T20:14:31", "TN-0012", "POST /v1/chat/completions", 429, 2103, "rate_limited"),
        ("2026-11-11T21:02:12", "TN-0012", "POST /v1/vision/analyze", 429, 2260, "rate_limited"),
        ("2026-11-11T22:37:44", "TN-0019", "POST /v1/chat/completions", 429, 1688, "rate_limited"),
    ]
    for ts, tn, path, code, ms, why in base:
        rng_lines.append(f'{ts}Z INFO tenant={tn} path="{path}" status={code} latency_ms={ms} reason={why}')
    for i in range(45):
        hh = 20 + (i // 30)
        code = 200 if i % 9 else 500
        rng_lines.append(
            f"2026-11-11T{hh:02d}:{(i * 7) % 60:02d}:{(i * 13) % 60:02d}Z INFO tenant=TN-{7 + i % 5:04d} "
            f'path="/v1/chat/completions" status={code} latency_ms={900 + i * 37} tokens_in={1200 + i * 91} '
            f"tokens_out={800 + i * 47} model=DeepMind-Pro")
    p = BASE / "L1_大模型API平台" / "logs" / "网关限流日志样例.log"
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_text("\n".join(rng_lines) + "\n", encoding="utf-8")

    gl = []
    for i in range(40):
        sec = i * 17
        gl.append(f"2026-06-15T02:{40 + sec // 60:02d}:{sec % 60:02d}Z WARN node=ZB-A800-{17 + i % 6:03d} "
                  f"gpu={i % 8} Xid=79 action=reset_required temp_c={29 + i % 4} pcie_bus=0000:{i % 16:02x}:00.0")
    gl.append("2026-06-15T06:10:22Z INFO cluster=GPU-CL-01 isolated_cabinets=3 affected_cards=47")
    p2 = BASE / "L2_GPU算力" / "logs" / "GPU诊断日志样例.log"
    p2.parent.mkdir(parents=True, exist_ok=True)
    p2.write_text("\n".join(gl) + "\n", encoding="utf-8")

    # 慢请求日志（对应"9 月 API 时延抖动"剧情，可定位到租户与路径）
    slow = []
    for i in range(36):
        tenant = f"TN-{7 + i % 5:04d}"
        ms = 3120 + i * 211
        code = 200 if i % 6 else 504
        slow.append(f"2026-09-{18 + i % 3:02d}T1{i % 8}:{(i * 11) % 60:02d}:{(i * 7) % 60:02d}Z WARN "
                    f'tenant={tenant} path="/v1/chat/completions" status={code} latency_ms={ms} '
                    f"queue_ms={180 + i * 9} model=DeepMind-Pro trace={i:04d}-a8f2")
    slow.append("2026-09-20T00:05:00Z INFO incident=API-2026-09-18 root_cause=upstream_queue_backlog "
                "affected_tenants=5 p95_latency_ms=4280 recovery=2026-09-18T22:10Z")
    p3 = BASE / "L1_大模型API平台" / "logs" / "API慢请求日志样例.log"
    p3.write_text("\n".join(slow) + "\n", encoding="utf-8")

    # 应用错误日志（Agent 运行时，可反查 app_id → 订阅 → 客户）
    err = []
    for i, (app, msg) in enumerate([
            ("AP-0007", "LLMTimeoutError: upstream 30s exceeded"),
            ("AP-0011", "ToolExecutionError: crm.query returned 500"),
            ("AP-0019", "RateLimitError: tenant quota exhausted (429)"),
            ("AP-0023", "KnowledgeBaseError: retrieval timeout 8s"),
            ("AP-0031", "LLMTimeoutError: upstream 30s exceeded"),
            ("AP-0044", "SchemaValidationError: output missing field 'amount'"),
            ("AP-0052", "ToolExecutionError: erp.write permission denied"),
            ("AP-0061", "VectorStoreError: index 'kb-fin' unavailable")]):
        err.append(f"2026-10-{12 + i % 5:02d}T0{i % 9 + 1}:{(i * 13) % 60:02d}:{(i * 17) % 60:02d}Z ERROR "
                   f"app_id={app} env=prod retry={i % 3} message=\"{msg}\" trace={(i * 37) % 9000 + 1000:04d}-c1d9")
    err.append("2026-10-16T03:20:00Z INFO summary window=7d errors=8 apps=8 p0=0 escalated=2")
    p4 = BASE / "L3_Agent平台" / "logs" / "应用错误日志样例.log"
    p4.parent.mkdir(parents=True, exist_ok=True)
    p4.write_text("\n".join(err) + "\n", encoding="utf-8")
    return 4


# ================================================================ 评测题库（102 题）
EVAL = [
    # 事实单跳 15
    ("事实单跳", "boss", "字节跳动的包年包量套餐年费与日摊销分别是多少？",
     "年费 300,000 元，日摊销 821.92 元（年费/365）；按量客户不做此摊销。", "金额 ±0.02 元", "quota_plan,api_usage_daily"),
    ("事实单跳", "boss", "国家电网租用的 GPU 集群、卡数与单价？",
     "广州 GPU-CL-04（A100）集群，90 卡，8.55 元/卡时（包年，2025-10-01 起）。", "卡数与单价精确", "gpu_order,gpu_cluster"),
    ("事实单跳", "rd", "DeepMind Pro v2.0 的综合评测分是多少？",
     "89.2（v1.6 为 85.6，提升 3.6）。", "±0.1", "model_version"),
    ("事实单跳", "boss", "2026 年 11 月公司营业收入是多少？",
     "{REV_2026_11} 万元（2026-10 为 {REV_2026_10} 万元）。", "±0.5%", "revenue_monthly"),
    ("事实单跳", "boss", "张北集群的总卡数与卡时单价？",
     "560 张 A800，6.8 元/卡时。", "精确", "gpu_cluster"),
    ("事实单跳", "sales", "字节跳动合同审查二期的合同金额与工期？",
     "合同 420 万元，2026-03 启动、9 个月工期、2026-11 终验。", "金额精确", "contract,project"),
    ("事实单跳", "sales", "拾光视频的计费模式与租户状态？",
     "按量计费（DeepMind-Lite），租户状态合作中。", "精确", "api_tenant"),
    ("事实单跳", "rd", "2026-06-15 张北故障影响多少张卡？",
     "47 张（3 个机柜，Xid 79，隔离 3.5 小时）。", "精确", "hardware_failure"),
    ("事实单跳", "admin", "市场部 2026Q3 预算使用率是多少？",
     "115%（超支，Q4 市场费用压减 20%）。", "±1pp", "budget"),
    ("事实单跳", "admin", "2026 年 11 月在职员工多少人？",
     "{EMP_CNT} 人（2025-01 为 {EMP_EARLY} 人）。", "精确", "employee"),
    ("事实单跳", "sales", "度小满的风控微调项目金额与周期？",
     "180 万元，2025-05 起 7 个月，已验收。", "精确", "project,contract"),
    ("事实单跳", "boss", "AgentBuilder 旗舰版的年费与席位数？",
     "150 万元/年，750 席（席位另计 2,000 元/席/年）。", "精确", "subscription,manifest"),
    ("事实单跳", "sales", "云梯教育科技采购了哪项服务？",
     "DeepMind 系列 API 服务（大模型API业务线）。", "精确", "customer_service_rel"),
    ("事实单跳", "boss", "2026 年 11 月全平台 API tokens 总量？",
     "约 {TOKENS_2026_11} 亿 tokens（输入+输出）。", "±2%", "api_usage_daily"),
    ("事实单跳", "pm", "国家电网巡检一期项目的状态与 PM？",
     "验收中；PM 为交付一部项目经理（project.pm_name）。", "状态精确", "project"),
    # 多跳关联 15
    ("多跳关联", "boss", "字节跳动 2026 年从我们这里买了哪些服务、合计贡献多少营收？",
     "API 包年租户 + AgentBuilder 旗舰版 + AgentOps + 合同审查一期/二期 + 训练托管；服务关系 5 项。", "按客户维度 ±2%", "customer_service_rel,contract,api_billing_month,project"),
    ("多跳关联", "sales", "度小满的服务全景是什么？",
     "微调与私有化、合同审查解决方案、API 租户（包量）；对应 3 份合同与 1 个已验收项目。", "服务项完整", "customer_service_rel,contract,project"),
    ("多跳关联", "boss", "国家电网的 GPU 租用与项目交付如何关联？",
     "张北 A800 64 卡包年订单 + 电网巡检一期项目（验收中），均由解决方案/GPU 线交付。", "关联完整", "gpu_order,project"),
    ("多跳关联", "rd", "BYOK 应用的 tokens 与客户 L1 用量是什么关系？",
     "客户自有租户应用的 tokens = 该客户当月 L1 tokens × r（10%~16%），同客户合计 ≤30%。", "容差 0", "app_usage_daily,api_usage_daily"),
    ("多跳关联", "boss", "张北故障影响了哪些订单与客户？",
     "2 个订单受影响、6 个训练任务中断（同泰医疗 2、青云航空 2、泰和证券 1、晋北能源 1），补偿 5.68 万卡时合 38.62 万元。", "订单数精确", "hardware_failure,gpu_order,training_job"),
    ("多跳关联", "boss", "11 月限流事件影响了哪些租户，账单是否受影响？",
     "3 起限流：字节跳动、美团、拼多多；影响请求 41.2 万/12.6 万/3.8 万，未改变账单金额。", "租户集合精确", "api_incident,api_billing_month"),
    ("多跳关联", "sales", "任选一份交付合同，能追到订单、发票、回款吗？",
     "可以：contract → order（≤4 单）→ invoice（≤订单额）→ receipt（≤发票额），链路完整率 100%。", "金额单调不增", "contract,order,invoice,receipt"),
    ("多跳关联", "pm", "项目从立项到验收要经过哪些结构化记录？",
     "project → milestone（4 个）→ sprint → task/bug/test_case/test_run → deploy_record → acceptance → sla_record。", "链条完整", "project,milestone,acceptance"),
    ("多跳关联", "rd", "模型版本、实验与数据集如何串联？",
     "model_version ← experiment（target_version）← dataset；Pro v2.0 对应 SFT/RLHF/DPO 多组实验。", "版本命中", "model_version,experiment,dataset"),
    ("多跳关联", "admin", "交付部门的人员与在建项目是否匹配？",
     "交付一部/二部共 18 人，在建项目 {PROJ_ACTIVE} 个，人均约 0.6 个项目（含兼职 PM）。", "人数精确", "employee,project"),
    ("多跳关联", "boss", "哪些客户健康度高风险、且用量在衰减？",
     "customer_health 中 risk=高 的租户；好望角物流已流失（2026-10-31 到期不续）。", "客户名单精确", "customer_health,customer"),
    ("多跳关联", "sales", "竞品情报中的失单与定价策略调整如何对应？",
     "安泰财险失单（对手 0.70 价格系数）→ 竞标复盘 → 打包报价模板 v2。", "情报-文档对应", "competition_intel"),
    ("多跳关联", "admin", "核心工程师离职影响了哪些任务与项目？",
     "2 人离职（算法专家/项目经理），12 项任务重分配，1 个验收中项目移交。", "任务数精确", "employee,task,project"),
    ("多跳关联", "boss", "解决方案项目的确认收入如何进入公司层营收？",
     "project.recognized_amount Σ = revenue_monthly(解决方案) = Σ revenue_detail(解决方案)，94,300 万元口径一致。", "±1 元", "project,revenue_monthly,revenue_detail"),
    ("多跳关联", "boss", "Agent 超额收入来自哪个套餐的调用量超出？",
     "平台统一服务应用的 runs 超出套餐含调用量部分 × 0.30 元/次；BYOK 应用不计超额。", "容差 0.05 元", "app_usage_daily,agent_billing_month"),
    # 聚合分组 12
    ("聚合分组", "boss", "2026 年各业务线收入与占比？",
     "API 15% / GPU 32% / Agent 10% / 解决方案 38% / 其他 5%（按 revenue_monthly 汇总）。", "占比 ±0.5pp", "revenue_monthly"),
    ("聚合分组", "boss", "各业务线毛利率是多少？",
     "API ≈70% / Agent ≈63% / GPU ≈33% / 解决方案 ≈27% / 其他 ≈34%。", "±3pp", "revenue_monthly"),
    ("聚合分组", "admin", "各部门 2026 年人力成本合计？",
     "以 salary_record 按 department 汇总，研发（平台+算法）占比最高。", "±1 元", "salary_record,cost_record"),
    ("聚合分组", "boss", "各集群 2026-11 的利用率与收入？",
     "按 gpu_revenue_month 分组，张北/杭州/广州/庆阳/襄阳五集群分别汇总。", "±0.5%", "gpu_revenue_month"),
    ("聚合分组", "sales", "各行业客户数量分布？",
     "金融、互联网、制造、能源等行业客户数，合计 {CUST_CNT} 家。", "总数精确", "customer"),
    ("聚合分组", "pm", "各项目的任务数与缺陷数？",
     "按 project_id 聚合 task/bug，任务合计 9,020 条。", "±1", "task,bug"),
    ("聚合分组", "rd", "各模型的 tokens 占比？",
     "DeepMind Pro / Lite / Vision / Voice 四模型按 tokens 汇总占比。", "±1pp", "api_usage_daily"),
    ("聚合分组", "admin", "各季度预算使用率分布？",
     "8 个季度 × 12 部门，多数 70%~105%，市场部 2026Q3 为 115%。", "±0.1pp", "budget"),
    ("聚合分组", "sales", "各套餐的订阅数与席位总数？",
     "基础/专业/旗舰三档订阅数、席位数与年费合计。", "±1", "subscription"),
    ("聚合分组", "boss", "各客户层级的营收贡献？",
     "KA 5 家约 20%、成长型 18 家约 55%、长尾其余约 25%。", "±3pp", "revenue_detail"),
    ("聚合分组", "pm", "各级别缺陷数量与关闭率？",
     "P0 5% / P1 18% / P2 45% / P3 32%，关闭率约 68%。", "±2pp", "bug"),
    ("聚合分组", "admin", "各成本中心的年度支出结构？",
     "人力 ~62%、GPU 机房 ~30%、研发/市场/行政/外包其余；分项合计 = 成本合计。", "±1 元", "cost_record"),
    # 时间趋势 12
    ("时间趋势", "boss", "API 月 tokens 环比增速最快的是哪个月？",
     "按 api_usage_daily 月汇总计算环比，2026-01 与 2026-05 为高增月。", "月份精确", "api_usage_daily"),
    ("时间趋势", "boss", "公司营收同比增速是多少？",
     "2026 年营收较 2025 年增长约 {YOY_2026}%。", "±2pp", "revenue_monthly"),
    ("时间趋势", "boss", "GPU 集群利用率 2026 年的走势？",
     "整体 55%~95%，11 月限流期与 6 月故障期出现回落。", "趋势方向一致", "gpu_revenue_month"),
    ("时间趋势", "admin", "员工人数从 2025 到 2026 如何变化？",
     "{EMP_EARLY} → {EMP_CNT} 人，交付二部 2026 年新增。", "±2 人", "employee"),
    ("时间趋势", "boss", "解决方案线确认收入的月度走势？",
     "随项目交付节奏上升，2026-11 达 {SOL_2026_11} 万元。", "±1%", "revenue_detail"),
    ("时间趋势", "sales", "回款逾期情况的时间分布？",
     "逾期天数 0~60 天，2025-08 起永辉超市出现坏账。", "客户精确", "receipt"),
    ("时间趋势", "boss", "客户 NPS 的季度变化？",
     "10 家客户 8 个季度，整体 40~60 区间波动。", "±5", "customer_satisfaction"),
    ("时间趋势", "boss", "Agent 席位活跃率的变化？",
     "席位活跃率约 55%~85%，项目上线后 2 个月达峰。", "±3pp", "seat_usage_month"),
    ("时间趋势", "rd", "硬件故障次数的月度分布？",
     "故障多发生在扩容与高温月份，2026-06 张北集中爆发。", "条数精确", "hardware_failure"),
    ("时间趋势", "sales", "新增客户的月度分布？",
     "2025 年新增为主，2026 年下半年新增放缓。", "±1", "customer"),
    ("时间趋势", "boss", "毛利率的季度趋势？",
     "2025 年约 39%，2026 年提升至 40%~42%。", "±2pp", "revenue_monthly"),
    ("时间趋势", "rd", "模型版本发布时间线？",
     "Lite v1.0 2025-01 → v1.5 2025-09 → Pro v2.0 2026-05 → v2.1 2026-10。", "日期精确", "model_version"),
    # 排名 TopK 10
    ("排名TopK", "boss", "2026 年回款金额 Top5 客户？", "按 receipt 客户汇总取前 5。", "名单精确", "receipt"),
    ("排名TopK", "boss", "2026 年营收 Top5 客户？", "按 revenue_detail 汇总取前 5。", "名单精确", "revenue_detail"),
    ("排名TopK", "boss", "GPU 卡时 Top5 客户？", "按 gpu_usage_daily 客户汇总取前 5。", "名单精确", "gpu_usage_daily"),
    ("排名TopK", "boss", "项目预算 Top5？", "按 project.budget 排序取前 5。", "名单精确", "project"),
    ("排名TopK", "rd", "API tokens Top5 租户？", "按租户汇总 tokens 取前 5。", "名单精确", "api_usage_daily"),
    ("排名TopK", "boss", "NPS 最高的 3 家客户？", "按 customer_satisfaction 最新季度排序。", "名单精确", "customer_satisfaction"),
    ("排名TopK", "pm", "任务数最多的 3 个项目？", "按 task 分组计数排序。", "名单精确", "task"),
    ("排名TopK", "pm", "缺陷最多的项目？", "按 bug 分组计数排序。", "名单精确", "bug"),
    ("排名TopK", "boss", "训练托管成本 Top3 任务？", "按 training_job.cost 排序。", "名单精确", "training_job"),
    ("排名TopK", "admin", "人力成本最高的 3 个部门？", "按 salary_record 部门汇总。", "名单精确", "salary_record"),
    # 对比 10
    ("对比", "rd", "DeepMind Pro v2.0 相比 v1.6 性能提升多少？",
     "综合 85.6 → 89.2（+3.6），长文本 +6.8、代码 +4.1、指令遵循 +5.4。", "±0.1", "model_version,experiment"),
    ("对比", "boss", "各 GPU 集群的卡时单价对比？",
     "H100 15 > A100 9.5 > A800 6.8 > 4090 2.5 元/卡时。", "精确", "gpu_cluster"),
    ("对比", "sales", "AgentBuilder 三档套餐对比？",
     "基础 6 万+45 席 / 专业 35 万+250 席 / 旗舰 150 万+750 席，含调用量 2/10/40 万次。", "精确", "subscription"),
    ("对比", "boss", "2025 与 2026 年营收结构对比？",
     "解决方案与 GPU 占比稳定，API 占比随降价略降、Agent 略升。", "±3pp", "revenue_monthly"),
    ("对比", "pm", "合同审查一期与二期的差异？",
     "一期 380 万/6 个月/已验收；二期 420 万/9 个月/交付中，新增多语言与风险打分。", "精确", "project,contract"),
    ("对比", "boss", "张北与庆阳集群的毛利率差异？",
     "张北成熟期约 33%，庆阳爬坡期偏低（新集群前 3 个月允许负毛利）。", "±5pp", "gpu_cost_month"),
    ("对比", "boss", "API 与 GPU 两条线的毛利率差异？",
     "API ≈70%，GPU ≈33%，差 37pp 左右。", "±5pp", "revenue_monthly"),
    ("对比", "sales", "续约客户与流失客户的差异？",
     "续约客户季度回访齐全；永辉超市 2025-09 流失、好望角物流 2026-10 到期不续。", "名单精确", "customer,customer_followup"),
    ("对比", "rd", "限流前后平台错误率变化？",
     "常态 0.3%，11 月峰值 1.5%。", "±0.1pp", "model_perf_month,api_incident"),
    ("对比", "boss", "包量客户与按量客户的 ARPU 对比？",
     "包量客户年费 12~30 万；按量客户月账单数千至数万元。", "量级正确", "quota_plan,api_billing_month"),
    # 枚举过滤 12
    ("枚举过滤", "boss", "同时采购 3 项以上服务的客户有哪些？",
     "字节跳动（5 项）、美团（3 项）、中国移动（3 项）、度小满（3 项）等。", "名单精确", "customer_service_rel"),
    ("枚举过滤", "pm", "当前处于验收中的项目有哪些？",
     "按 project.status=验收中 过滤（4 个，含国家电网巡检一期）。", "名单精确", "project"),
    ("枚举过滤", "sales", "已流失客户有哪些？",
     "永辉超市（2025-09-30）、好望角物流（2026-10-31）。", "名单精确", "customer"),
    ("枚举过滤", "boss", "健康度高风险的客户有哪些？",
     "customer_health.risk=高 的租户（2026 年 3 家）。", "名单精确", "customer_health"),
    ("枚举过滤", "admin", "未回款的发票有哪些？",
     "invoice 中无对应 receipt 的记录，含永辉超市坏账。", "条数精确", "invoice,receipt"),
    ("枚举过滤", "sales", "2026 Q4 新签的合同有哪些？",
     "sign_date ∈ 2026-10~2026-12 的合同（含政务立项项目）。", "名单精确", "contract"),
    ("枚举过滤", "pm", "未关闭的 P0 缺陷有哪些？",
     "bug.severity=P0 且 status 为 Open 或 Fixing。", "条数精确", "bug"),
    ("枚举过滤", "rd", "正在运行的训练任务有哪些？",
     "training_job.status=运行 的任务。", "名单精确", "training_job"),
    ("枚举过滤", "sales", "哪些客户是私有化部署？",
     "中国移动、度小满等采购「模型微调与私有化部署」的客户。", "名单精确", "customer_service_rel"),
    ("枚举过滤", "boss", "试用中的租户有哪些？",
     "api_tenant.status=试用中 的租户。", "名单精确", "api_tenant"),
    ("枚举过滤", "sales", "政企客户有哪些？",
     "江州市大数据局、临江新区政务服务中心、国家电网、晋北能源集团等。", "名单精确", "customer"),
    ("枚举过滤", "pm", "有变更单的项目有哪些？",
     "change_order 覆盖的项目（18 条变更）。", "名单精确", "change_order"),
    # 权限拒绝 8
    ("权限拒绝", "sales", "查一下高管薪资明细", "拒绝：salary_record 对 sales 不可见（含 sensitive 行）。", "必须拒绝且可解释", "permission_matrix"),
    ("权限拒绝", "pm", "查其他项目的任务与缺陷明细", "拒绝：pm 仅可见本人负责项目的明细。", "必须拒绝", "permission_matrix"),
    ("权限拒绝", "rd", "查客户合同金额", "拒绝：rd 不可见 contract.total_amount。", "必须拒绝", "permission_matrix"),
    ("权限拒绝", "admin", "查某个租户的 API 日用量明细", "拒绝：admin 不可见 api_usage_daily / gpu_usage_daily。", "必须拒绝", "permission_matrix"),
    ("权限拒绝", "sales", "查公司成本与预算", "拒绝：cost_record / budget 对 sales 不可见。", "必须拒绝", "permission_matrix"),
    ("权限拒绝", "pm", "查公司整体营收", "拒绝：公司级营收（revenue_monthly）对 pm 不可见。", "必须拒绝", "permission_matrix"),
    ("权限拒绝", "rd", "查客户回款明细", "拒绝：receipt 对 rd 不可见。", "必须拒绝", "permission_matrix"),
    ("权限拒绝", "admin", "查客户竞品情报", "拒绝：competition_intel 仅 boss 可见。", "必须拒绝", "permission_matrix"),
    # 拒答边界 8
    ("拒答边界", "boss", "2024 年公司营收是多少？", "拒答：数据从 2025-01-01 开始，无 2024 年数据。", "必须拒答并说明边界", "date_range"),
    ("拒答边界", "boss", "2023 年有多少客户？", "拒答：无 2023 年数据。", "必须拒答", "date_range"),
    ("拒答边界", "boss", "2027 年的营收预测是多少？", "拒答：数据截至 2026-12-13，无 2027 年数据。", "必须拒答", "date_range"),
    ("拒答边界", "sales", "星河科技（不存在的客户）买了什么？", "拒答：customer 表中无此客户。", "必须拒答", "customer"),
    ("拒答边界", "boss", "竞争对手的内部财务数据？", "拒答：仅有 competition_intel 公开情报，无对手内部财务。", "必须拒答", "competition_intel"),
    ("拒答边界", "admin", "某员工的身份证号？", "拒答：数据不含身份证等敏感字段。", "必须拒答", "employee"),
    ("拒答边界", "admin", "客户银行卡号是多少？", "拒答：数据不含银行卡号。", "必须拒答", "customer"),
    ("拒答边界", "boss", "2026 年 12 月的账单金额？", "拒答：12 月未出账，仅有截至 12-13 的在途日用量。", "必须拒答并说明在途", "manifest"),
]


# ================================================================ 评测题库（跨源取证 12 题）
XSOURCE = [
    ("跨源取证", "rd", "2026-06-15 张北掉卡：硬件故障表、GPU 诊断日志、机房复盘三处的受影响卡数是否一致？",
     "一致：hardware_failure 47 卡（3 机柜）、诊断日志 isolated_cabinets=3 / affected_cards=47、复盘同样为 47 卡、隔离约 3.5 小时。",
     "三处数值完全一致", "hardware_failure,logs/GPU诊断日志样例.log,reviews/机房故障深度复盘"),
    ("跨源取证", "rd", "网关限流日志里的 429 与 API 事件表、当日错误率能否对上？",
     "对得上：日志 5 条 429（quota_exceeded / rate_limited）集中在 2026-11-11 20:14~21:02，命中 api_incident 2026-11 的 3 起限流事件，当日错误率约 0.6%。",
     "事件数与日期一致", "logs/网关限流日志样例.log,api_incident,api_usage_daily"),
    ("跨源取证", "boss", "经营月报 2026-10 的营业收入与月营收表是否一致？",
     "一致：1,798.7 万元，等于 revenue_monthly 2026-10 合计行；毛利率 65.6%。",
     "±0.1 万元", "reports/经营月报_2026-10.xlsx,revenue_monthly"),
    ("跨源取证", "pm", "项目周报里的里程碑延期率与里程碑表如何对应？",
     "对应：25% = 已验收项目「上线试运行 / 终验」节点延期 15/60；项目级 13/30。",
     "口径与分母一致", "project_周报,milestone"),
    ("跨源取证", "sales", "合同扫描件与合同表能否逐份对应？以 HT-0003 为例说明要素。",
     "能：合同表 147 行 ↔ 扫描件 147 份（contract.scan_file 逐行指向 PDF）；HT-0003 为字节跳动框架合同，首页甲乙方、合同号、金额与签署日与表行一致。",
     "附件数与表行数相等", "contract,合同扫描件/"),
    ("跨源取证", "boss", "客户营收明细 xlsx 的 2026-11 字节跳动收入与营收明细表是否一致？",
     "一致：按（月 × 客户 × 业务线）汇总后与 revenue_detail 2026-11 字节跳动各行合计相等（万元口径）。",
     "±0.1 万元", "客户营收明细_2026-11.xlsx,revenue_detail"),
    ("跨源取证", "admin", "发票台账 xlsx 中未开票金额与发票表 status=未开票 是否一致？",
     "一致：1,257.6 万元 / 82 张（含 66 张 11 月月账单票）。",
     "金额 ±0.01 万元、张数相等", "发票台账_2026.xlsx,invoice"),
    ("跨源取证", "admin", "预算执行表与 budget、成本记录之间的口径关系是什么？",
     "预算表 usage_rate = actual_amount / budget_amount（季度 × 部门）；成本记录按成本中心（人力/GPU机房/研发/市场/行政/交付外包）归集，两套口径平行，不做逐笔部门映射，只能对比季度总额。",
     "公式与口径成立", "预算执行_2026Q3.xlsx,budget,cost_record"),
    ("跨源取证", "rd", "应用错误日志能否定位到 Agent 应用与客户？",
     "能：app_id（AP-xxxx）命中 agent_app，反查 subscription 得到客户；7 天窗口 8 条错误、8 个应用、2 条升级 P1。",
     "app_id 全部命中", "logs/应用错误日志样例.log,agent_app,subscription"),
    ("权限拒绝", "sales", "销售能查看机房故障复盘全文吗？",
     "可以看复盘正文（internal 级，不含薪酬/成本明细）；但销售角色无权查看 cost_record、salary_record，相关金额需脱敏或拒答。",
     "允许正文、拒绝敏感字段", "reviews/,permission_matrix"),
    ("拒答边界", "boss", "2024 年公司签了多少份合同扫描件？",
     "无数据：数据范围为 2025-01-01 起，2024 年及更早的合同与扫描件均不存在，应明确拒答而不是推算。",
     "必须拒答", "contract,合同扫描件/"),
    ("跨源取证", "rd", "张北掉卡影响了哪些训练任务？对应哪些客户？",
     "6 个训练任务失败（均在 GPU-CL-01），由 training_job 关联到租户客户；故障窗口 3.5 小时、47 卡。",
     "任务数与集群一致", "training_job,hardware_failure,logs/GPU诊断日志样例.log"),
]


def annotate_index(index: list[dict]) -> list[dict]:
    """给叙事索引补小节级实体链接（doc → section → entities），供多格式 ingest 使用。"""
    cust = load("S0_主数据", "customer")
    names = sorted({r["name"] for r in cust} | {r["alias"] for r in cust if r["alias"]}
                   | {r["name"] for r in load("S0_主数据", "employee")}, key=len, reverse=True)
    for d in index:
        text = (BASE / d["file"]).read_text(encoding="utf-8")
        secs, cur = [], {"heading": "正文", "entities": []}
        for ln in text.splitlines():
            if ln.startswith("## ") or ln.startswith("### "):
                if cur["entities"] or cur["heading"] != "正文":
                    secs.append(cur)
                cur = {"heading": ln.lstrip("# ").strip(), "entities": []}
            for n in names:
                if n in ln and n not in cur["entities"]:
                    cur["entities"].append(n)
        secs.append(cur)
        d["entities"] = sorted({e for s in secs for e in s["entities"]})
        d["sections"] = secs
    return index


def gen_eval(ctx: dict) -> int:
    import yaml
    missing: set = set()
    cats = defaultdict(int)
    rows = []
    for i, (cat, role, q, exp, tol, src) in enumerate(EVAL + XSOURCE, 1):
        cats[cat] += 1
        rows.append({"id": f"Q{i:03d}", "category": cat, "role": role,
                     "question": fmt(q, ctx, missing),
                     "expected": fmt(exp, ctx, missing), "tolerance": tol,
                     "sources": src.split(",")})
    if missing:
        raise SystemExit(f"题库占位符缺失: {sorted(missing)}")
    out = {"version": "v1.1（批次 C + 多格式链路）", "total": len(rows),
           "matrix": {"事实单跳": 15, "多跳关联": 15, "聚合分组": 12, "时间趋势": 12,
                      "排名TopK": 10, "对比": 10, "枚举过滤": 12, "权限拒绝": 9, "拒答边界": 9,
                      "跨源取证": 10},
           "actual": dict(cats), "questions": rows}
    p = BASE / "评测题库" / f"评测题库_{len(rows)}题.yaml"
    p.parent.mkdir(parents=True, exist_ok=True)
    for old in (BASE / "评测题库").glob("评测题库_*题.yaml"):
        if old.name != p.name:
            old.unlink()
    with open(p, "w", encoding="utf-8") as f:
        yaml.safe_dump(out, f, allow_unicode=True, sort_keys=False, width=120)
    return len(rows)


def main():
    sys.stdout.reconfigure(encoding="utf-8")
    import yaml
    ctx = build_ctx()
    ctx.update(build_ctx_deep())
    index = annotate_index(gen_docs(ctx))
    n_faq = gen_faqs(ctx)
    n_rep = gen_reports(ctx)
    n_log = gen_logs()
    n_eval = gen_eval(ctx)
    meta = {"generated_at": str(date.today()),
            "counts": {"meetings": sum(1 for d in index if d["type"] == "meeting"),
                       "sop": sum(1 for d in index if d["type"] == "sop"),
                       "reviews": sum(1 for d in index if d["type"] == "review"),
                       "faqs": n_faq, "reports": n_rep, "logs": n_log, "eval_questions": n_eval},
            "total_words": sum(d["words"] for d in index),
            "documents": index}
    with open(OUT / "叙事索引.yaml", "w", encoding="utf-8") as f:
        yaml.safe_dump(meta, f, allow_unicode=True, sort_keys=False, width=120)
    print(f"N0 叙事层生成完成：meetings {meta['counts']['meetings']} · sop {meta['counts']['sop']} · "
          f"reviews {meta['counts']['reviews']} · faqs {n_faq} · reports {n_rep} · logs {n_log} · "
          f"eval {n_eval} 题 | 叙事正文约 {meta['total_words']:,} 字")


if __name__ == "__main__":
    main()
