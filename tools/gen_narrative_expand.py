# -*- coding: utf-8 -*-
"""N0 叙事层扩写：补齐经营月报/季报/年报、职能多格式报告与专项复盘。

数据来源全部取 新数据 下的 CSV（C0/L1/L2/L3/L4/R0/S0），输出：
  N0_叙事层/reports/*.md        经营月报 22 篇、季度经营分析 4 篇、年度经营报告 1 篇
  N0_叙事层/reports/*.xlsx      培训记录 3 份、机房巡检 4 份
  N0_叙事层/reports/*.docx      2025 年度经营情况汇报 1 份
  N0_叙事层/reviews/*.md        15 篇专项复盘
并同步更新：
  叙事索引.yaml（documents/counts/total_words）
  数据字典.yaml（ingest 统计）
  数据生成报告.md（文件数/叙事字数/N0 说明）

用法：python tools/gen_narrative_expand.py
"""
from __future__ import annotations

import calendar
import csv
import os
import re
import shutil
import sys
from collections import defaultdict, Counter
from datetime import date
from pathlib import Path

import yaml

from common import ROOT, data_dir

DATA = data_dir()
N0 = DATA / "N0_叙事层"
REPORTS = N0 / "reports"
REVIEWS = N0 / "reviews"
INDEX = N0 / "叙事索引.yaml"
DICT = DATA / "数据字典.yaml"
GEN_REPORT = DATA / "数据生成报告.md"

LINE_ORDER = ["大模型API", "GPU算力", "Agent平台", "解决方案", "其他"]


def load(rel: str) -> list[dict]:
    with open(DATA / rel, encoding="utf-8-sig", newline="") as f:
        return list(csv.DictReader(f))


def wan(x: float, nd: int = 1) -> str:
    return f"{x / 1e4:,.{nd}f}"


def yi(x: float) -> str:
    return f"{x / 1e8:,.2f}"


def pct(x: float, nd: int = 1) -> str:
    return f"{x * 100:.{nd}f}%"


def m_end(m: str) -> str:
    y, mm = int(m[:4]), int(m[5:7])
    return f"{y}-{mm:02d}-{calendar.monthrange(y, mm)[1]:02d}"


def m_add(m: str, k: int) -> str:
    y, mm = int(m[:4]), int(m[5:7])
    idx = y * 12 + (mm - 1) + k
    return f"{idx // 12}-{idx % 12 + 1:02d}"


def month_cn(m: str) -> str:
    return f"{int(m[:4])} 年 {int(m[5:7])} 月"


def q_of(m: str) -> str:
    return f"{m[:4]}Q{(int(m[5:7]) - 1) // 3 + 1}"


def q_cn(q: str) -> str:
    return f"{q[:4]} 年第 {q[-1]} 季度"


def q_months(q: str) -> list[str]:
    y, qn = q[:4], int(q[-1])
    return [f"{y}-{mm:02d}" for mm in range((qn - 1) * 3 + 1, qn * 3 + 1)]


class D:
    """把扩写要用的结构化表一次性读进来并建索引。"""

    def __init__(self):
        self.revm = load("C0_公司层/月营收.csv")
        self.revd = load("C0_公司层/营收明细.csv")
        self.cost = load("C0_公司层/成本记录.csv")
        self.salary = load("C0_公司层/薪酬记录.csv")
        self.budget = load("C0_公司层/预算.csv")
        self.sat = load("C0_公司层/客户满意度.csv")
        self.contracts = load("S0_主数据/合同.csv")
        self.orders = load("S0_主数据/订单.csv")
        self.invoices = load("S0_主数据/发票.csv")
        self.receipts = load("S0_主数据/回款.csv")
        self.refunds = load("S0_主数据/退款.csv")
        self.customers = load("S0_主数据/客户.csv")
        self.employees = load("S0_主数据/员工.csv")
        self.departments = load("S0_主数据/部门.csv")
        self.followups = load("S0_主数据/客户跟进.csv")
        self.competition = load("S0_主数据/竞品情报.csv")
        self.training = load("S0_主数据/培训记录.csv")
        self.assets = load("S0_主数据/资产.csv")
        self.purchases = load("S0_主数据/采购申请.csv")
        self.usage = load("L1_大模型API平台/API日用量.csv")
        self.api_bill = load("L1_大模型API平台/API月账单.csv")
        self.incidents = load("L1_大模型API平台/API事件.csv")
        self.keys = load("L1_大模型API平台/API密钥.csv")
        self.tenants = load("L1_大模型API平台/API租户.csv")
        self.perf = load("L1_大模型API平台/模型月性能.csv")
        self.health = load("L1_大模型API平台/客户健康度.csv")
        self.catalog = load("L1_大模型API平台/模型目录.csv")
        self.gpu_usage = load("L2_GPU算力/GPU日用量.csv")
        self.gpu_rev = load("L2_GPU算力/GPU月收入.csv")
        self.gpu_cost = load("L2_GPU算力/GPU月成本.csv")
        self.gpu_orders = load("L2_GPU算力/GPU订单.csv")
        self.clusters = load("L2_GPU算力/GPU集群.csv")
        self.failures = load("L2_GPU算力/硬件故障.csv")
        self.agent_bill = load("L3_Agent平台/Agent月账单.csv")
        self.subs = load("L3_Agent平台/订阅.csv")
        self.apps = load("L3_Agent平台/Agent应用.csv")
        self.projects = load("L4_行业解决方案/项目.csv")
        self.milestones = load("L4_行业解决方案/里程碑.csv")
        self.bugs = load("L4_行业解决方案/缺陷.csv")
        self.tasks = load("L4_行业解决方案/任务.csv")
        self.sprints = load("L4_行业解决方案/迭代.csv")
        self.acceptances = load("L4_行业解决方案/验收单.csv")
        self.sla = load("L4_行业解决方案/SLA月报.csv")
        self.changes = load("L4_行业解决方案/变更单.csv")
        self.models = load("R0_研发层/模型版本.csv")
        self.experiments = load("R0_研发层/实验.csv")
        self.datasets = load("R0_研发层/数据集.csv")
        self.accounts = load("C0_公司层/资金流水.csv")

        self.months = sorted({r["month"] for r in self.revm})
        self.rev = defaultdict(dict)
        for r in self.revm:
            self.rev[r["month"]][r["business_line"]] = r
        self.cust_month = defaultdict(lambda: defaultdict(float))
        for r in self.revd:
            self.cust_month[r["month"]][r["customer_name"]] += float(r["amount"])
        self.cost_month = defaultdict(lambda: defaultdict(float))
        for r in self.cost:
            self.cost_month[r["month"]][r["cost_center"]] += float(r["amount"])
        self.salary_month = defaultdict(float)
        for r in self.salary:
            self.salary_month[r["month"]] += float(r["total_cost"])
        self.contract_month = defaultdict(list)
        for r in self.contracts:
            self.contract_month[r["sign_date"][:7]].append(r)
        self.order_month = defaultdict(list)
        for r in self.orders:
            self.order_month[r["order_date"][:7]].append(r)
        self.receipt_month = defaultdict(list)
        for r in self.receipts:
            if r["received"]:
                self.receipt_month[r["received"][:7]].append(r)
        self.api_month = defaultdict(lambda: [0, 0, 0, 0.0])  # req, tokens, errors, billed
        for r in self.usage:
            a = self.api_month[r["date"][:7]]
            a[0] += int(r["requests"])
            a[1] += int(r["tokens_in"]) + int(r["tokens_out"])
            a[2] += int(r["error_count"])
            a[3] += float(r["billed_amount"])
        self.incident_month = defaultdict(list)
        for r in self.incidents:
            self.incident_month[r["date"][:7]].append(r)
        self.gpu_month = defaultdict(list)
        for r in self.gpu_rev:
            self.gpu_month[r["month"]].append(r)
        self.gpu_cost_month = defaultdict(list)
        for r in self.gpu_cost:
            self.gpu_cost_month[r["month"]].append(r)
        self.fail_month = defaultdict(list)
        for r in self.failures:
            self.fail_month[r["date"][:7]].append(r)
        self.agent_month = defaultdict(lambda: [set(), 0.0, 0.0, 0.0, 0.0])
        for r in self.agent_bill:
            a = self.agent_month[r["month"]]
            a[0].add(r["customer_name"])
            a[1] += float(r["amount"])
            a[2] += float(r["subscription_amount"])
            a[3] += float(r["seat_amount"])
            a[4] += float(r["overage_amount"])
        self.budget_q = defaultdict(list)
        for r in self.budget:
            self.budget_q[r["quarter"]].append(r)
        self.proj_by_id = {p["project_id"]: p for p in self.projects}

        self._month_stats: dict[str, dict] = {}

    # ---------- 基础口径 ----------
    def headcount(self, m: str) -> int:
        end = m_end(m)
        return sum(1 for e in self.employees
                   if e["hire_date"] <= end and (not e["leave_date"] or e["leave_date"] > end))

    def month_tot(self, m: str) -> dict:
        r = self.rev[m].get("合计", {})
        return {
            "rev": float(r.get("revenue", 0)),
            "dc": float(r.get("direct_cost", 0)),
            "gp": float(r.get("gross_profit", 0)),
            "gm": float(r.get("gross_margin", 0)),
        }

    def month_stats(self, m: str) -> dict:
        if m in self._month_stats:
            return self._month_stats[m]
        tot = self.month_tot(m)
        lines = []
        for bl in LINE_ORDER:
            if bl in self.rev[m]:
                r = self.rev[m][bl]
                lines.append({
                    "name": bl, "rev": float(r["revenue"]), "dc": float(r["direct_cost"]),
                    "gp": float(r["gross_profit"]), "gm": float(r["gross_margin"]),
                })
        top = sorted(self.cust_month[m].items(), key=lambda x: -x[1])[:5]
        cons = self.contract_month.get(m, [])
        orders = self.order_month.get(m, [])
        recs = self.receipt_month.get(m, [])
        ov = [r for r in recs if r["status"] == "逾期"]
        costs = sorted(self.cost_month[m].items(), key=lambda x: -x[1])
        api = self.api_month[m]
        gpu_rows = self.gpu_month.get(m, [])
        g_rev = sum(float(r["revenue"]) for r in gpu_rows)
        g_ch = sum(float(r["card_hours"]) for r in gpu_rows)
        g_uh = sum(float(r["utilized_hours"]) for r in gpu_rows)
        ag = self.agent_month[m]
        bq = self.budget_q.get(q_of(m), [])
        b_tot = sum(float(r["budget_amount"]) for r in bq)
        b_act = sum(float(r["actual_amount"]) for r in bq)
        over = [(r["department"], float(r["usage_rate"])) for r in bq if float(r["usage_rate"]) > 1]
        st = {
            "month": m, **tot, "lines": lines, "top": top,
            "contracts": cons, "contract_amt": sum(float(r["total_amount"]) for r in cons),
            "orders": orders, "order_amt": sum(float(r["amount"]) for r in orders),
            "receipts": recs, "receipt_amt": sum(float(r["amount"]) for r in recs),
            "overdue_cnt": len(ov), "overdue_amt": sum(float(r["amount"]) for r in ov),
            "costs": costs, "cost_total": sum(v for _, v in costs),
            "salary": self.salary_month[m], "hc": self.headcount(m),
            "api_req": api[0], "api_tok": api[1], "api_err": (api[2] / api[0] * 100) if api[0] else 0,
            "incidents": self.incident_month.get(m, []),
            "gpu_rev": g_rev, "gpu_ch": g_ch, "gpu_uh": g_uh,
            "gpu_util": (g_uh / g_ch) if g_ch else 0,
            "gpu_rows": gpu_rows,
            "failures": self.fail_month.get(m, []),
            "agent_cust": len(ag[0]), "agent_amt": ag[1], "agent_sub": ag[2],
            "agent_seat": ag[3], "agent_over": ag[4],
            "budget_total": b_tot, "budget_actual": b_act,
            "budget_rate": (b_act / b_tot) if b_tot else 0,
            "budget_over": over,
        }
        self._month_stats[m] = st
        return st

    def range_stats(self, ms: list[str]) -> dict:
        ms = [m for m in ms if m in self.rev]
        if not ms:
            return {}
        rev = sum(self.month_tot(m)["rev"] for m in ms)
        dc = sum(self.month_tot(m)["dc"] for m in ms)
        gp = sum(self.month_tot(m)["gp"] for m in ms)
        lines = {}
        for bl in LINE_ORDER:
            rv = sum(float(self.rev[m][bl]["revenue"]) for m in ms if bl in self.rev[m])
            dv = sum(float(self.rev[m][bl]["direct_cost"]) for m in ms if bl in self.rev[m])
            lines[bl] = {"rev": rv, "dc": dv, "gp": rv - dv, "gm": (rv - dv) / rv if rv else 0}
        top = defaultdict(float)
        for m in ms:
            for c, v in self.cust_month[m].items():
                top[c] += v
        cons = [r for m in ms for r in self.contract_month.get(m, [])]
        orders = [r for m in ms for r in self.order_month.get(m, [])]
        recs = [r for m in ms for r in self.receipt_month.get(m, [])]
        ov = [r for r in recs if r["status"] == "逾期"]
        costs = defaultdict(float)
        for m in ms:
            for k, v in self.cost_month[m].items():
                costs[k] += v
        api_req = sum(self.api_month[m][0] for m in ms)
        api_tok = sum(self.api_month[m][1] for m in ms)
        api_err = sum(self.api_month[m][2] for m in ms)
        g_rev = sum(self.month_stats(m)["gpu_rev"] for m in ms)
        g_ch = sum(self.month_stats(m)["gpu_ch"] for m in ms)
        g_uh = sum(self.month_stats(m)["gpu_uh"] for m in ms)
        incs = [r for m in ms for r in self.incident_month.get(m, [])]
        fails = [r for m in ms for r in self.fail_month.get(m, [])]
        agents = set()
        ag_amt = 0.0
        for m in ms:
            a = self.agent_month[m]
            agents |= a[0]
            ag_amt += a[1]
        qset = sorted({q_of(m) for m in ms})
        b_tot = sum(float(r["budget_amount"]) for q in qset for r in self.budget_q.get(q, []))
        b_act = sum(float(r["actual_amount"]) for q in qset for r in self.budget_q.get(q, []))
        comp = [r for r in self.competition if r["deal_date"][:7] in ms]
        trans = [t for t in self.training if t["date"][:7] in ms]
        return {
            "months": ms, "rev": rev, "dc": dc, "gp": gp, "gm": gp / rev if rev else 0,
            "lines": lines, "top": sorted(top.items(), key=lambda x: -x[1]),
            "contracts": cons, "contract_amt": sum(float(r["total_amount"]) for r in cons),
            "orders": orders, "order_amt": sum(float(r["amount"]) for r in orders),
            "receipts": recs, "receipt_amt": sum(float(r["amount"]) for r in recs),
            "overdue_cnt": len(ov), "overdue_amt": sum(float(r["amount"]) for r in ov),
            "costs": dict(costs), "cost_total": sum(costs.values()),
            "salary": sum(self.salary_month[m] for m in ms),
            "hc": self.headcount(ms[-1]),
            "api_req": api_req, "api_tok": api_tok,
            "api_err": api_err / api_req * 100 if api_req else 0,
            "gpu_rev": g_rev, "gpu_util": g_uh / g_ch if g_ch else 0,
            "incidents": incs, "failures": fails,
            "agent_customers": len(agents), "agent_amt": ag_amt,
            "budget_total": b_tot, "budget_actual": b_act,
            "budget_rate": b_act / b_tot if b_tot else 0,
            "competition": comp, "training": trans,
        }


# ---------- 月报/季报共用的小段落 ----------
EVENTS = {
    "2025-07": "行业降价潮应对与定价策略会召开，确定 2025 年 9 月 1 日的新目录价方案。",
    "2025-11": "拾光视频增速放缓专题会召开并启动客户挽留；API 错误率受事件影响升至约 0.49%。",
    "2025-12": "2025 年度复盘与 2026 年预算会召开，确定 2026 年营收目标 19,078 万元、毛利率 42% 以上。",
    "2026-01": "2026 年增长目标与分线策略会召开；Vision-Multimodal v1.2 发布，文档图表解析增强。",
    "2026-02": "交付二部成立（2026-02-02）；杭州/庆阳 GPU 集群扩容评审会召开。",
    "2026-03": "字节跳动 ContractReview 合同审查二期项目启动会召开；交付二部开始承接项目。",
    "2026-05": "DeepMind Pro v2.0 发布（eval_score 89.2，同价升级）；核心工程师离职交接专题会召开。",
    "2026-06": "6 月 15 日张北集群发生 47 卡批量掉卡事件，影响 6 个训练任务；半年度冲刺与故障善后会召开。",
    "2026-07": "回款专项与签约补量周会召开，8 月起推行合同审查标准包报价；签约动能走弱。",
    "2026-08": "庆阳 H100 集群 8 月 1 日上线（240 卡）；安泰财险二期竞标失单复盘会召开。",
    "2026-09": "9 月 18 日发生拾光视频 API 密钥泄漏事件；9 月 10 日降价一周年复盘，确定 API 不再跟进降价。",
    "2026-11": "双十一大促 API 用量创新高，触发 5 起限流事件；11 月 12 日限流应急与年度收官会召开。",
}


def auto_events(d: D, m: str) -> list[str]:
    out = []
    if m in EVENTS:
        out.append(EVENTS[m])
    for c in d.clusters:
        if c["online_date"][:7] == m:
            out.append(f"{c['display']}于 {m} 上线（{c['total_cards']} 卡，{c['gpu_model']}）。")
    rel = [f"{r['model_name']} {r['version']}（eval {float(r['eval_score']):.1f}）"
           for r in d.models if r["release_date"][:7] == m]
    if rel:
        out.append("模型版本发布：" + "、".join(rel) + "。")
    st = d.month_stats(m)
    if st["incidents"]:
        kinds = Counter(r["type"] for r in st["incidents"])
        comp = sum(float(r["compensation"] or 0) for r in st["incidents"])
        out.append(f"API 事件 {len(st['incidents'])} 起（"
                   + "、".join(f"{k}×{v}" for k, v in kinds.items())
                   + f"），补偿 {comp:,.0f} 元。")
    if st["failures"]:
        cards = sum(int(r["affected_cards"]) for r in st["failures"])
        down = sum(float(r["downtime_hours"]) for r in st["failures"])
        out.append(f"硬件故障 {len(st['failures'])} 起，涉及 {cards} 卡、累计停机 {down:.0f} 小时。")
    return out


def next_focus(d: D, m: str) -> list[str]:
    """按当月数据给出下月关注点，避免空话。"""
    st = d.month_stats(m)
    nxt = m_add(m, 1)
    out = []
    prev = m_add(m, -1)
    if prev in d.rev:
        p = d.month_tot(prev)["rev"]
        if p and st["rev"] / p - 1 < -0.02:
            out.append("收入环比回落，下月重点复盘大单验收节奏与续约窗口。")
    if st["contracts"]:
        c_amt = st["contract_amt"]
        if c_amt < 500e4 and m >= "2026-05" and m != "2026-12":
            out.append("当月新签不足 500 万元，下月继续推进标准包与存量客户增购。")
    else:
        out.append("当月无新签合同入账，下月需盯紧在手商机转化。")
    if st["overdue_amt"] > 300e4:
        out.append(f"逾期回款余额 {wan(st['overdue_amt'])} 万元偏高，下月回款专项继续跟进。")
    if st["gpu_rev"] and st["gpu_util"] < 0.65:
        out.append(f"GPU 综合利用率 {pct(st['gpu_util'])}，下月跟踪新集群客户迁移与排期。")
    if st["budget_over"]:
        dept, rate = sorted(st["budget_over"], key=lambda x: -x[1])[0]
        out.append(f"{dept}本季度预算执行率 {pct(rate)}，下月按费用管控方案压降。")
    if st["incidents"]:
        out.append("API 事件已有记录，下月关注大促容量、限流阈值与客户补偿闭环。")
    if nxt == "2026-12":
        out.append("12 月为年度封账与 2027 年预算月，需提前确认收入确认与验收单归档。")
    if not out:
        out.append("按既定节奏推进签约、交付验收与回款，关注毛利率波动。")
    return out[:3]


# ---------- 生成月报 ----------
def build_monthly(d: D, m: str) -> tuple[str, str]:
    st = d.month_stats(m)
    y, mm = int(m[:4]), int(m[5:7])
    title = f"智云科技 {y} 年 {mm} 月经营月报"
    prev_m = m_add(m, -1)
    ly = f"{y - 1}-{mm:02d}"
    prev = d.month_stats(prev_m) if prev_m in d.rev else None
    last = d.month_stats(ly) if ly in d.rev else None
    ytd = [x for x in d.months if x.startswith(f"{y}-") and x <= m]
    ytd_rev = sum(d.month_tot(x)["rev"] for x in ytd)
    ytd_gp = sum(d.month_tot(x)["gp"] for x in ytd)

    def chg(cur, base):
        if base is None:
            return "—"
        if not base:
            return "—"
        return f"{(cur / base - 1) * 100:+.1f}%"

    mom = chg(st["rev"], prev["rev"] if prev else None)
    yoy = chg(st["rev"], last["rev"] if last else None)
    gm_mom = f"{(st['gm'] - prev['gm']) * 100:+.1f} 个百分点" if prev else "—"
    gm_yoy = f"{(st['gm'] - last['gm']) * 100:+.1f} 个百分点" if last else "—"

    span = f"{y} 年 1 月" if mm == 1 else f"{y} 年 1—{mm} 月"
    L = [
        f"# {title}", "",
        f"- 报告期间：{m}-01 至 {m_end(m)}",
        "- 编制部门：财务部（负责人：万辉）",
        "- 数据口径：C0 公司层月营收、成本记录、薪酬记录；API / GPU / Agent 与解决方案确认收入按月勾稽",
        "",
        "## 一、总体经营", "",
        f"- 营业收入：{wan(st['rev'])} 万元（环比 {mom}，同比 {yoy}）",
        f"- 直接成本：{wan(st['dc'])} 万元；毛利：{wan(st['gp'])} 万元（毛利率 {pct(st['gm'])}，环比 {gm_mom}，同比 {gm_yoy}）",
        f"- 成本费用合计：{wan(st['cost_total'])} 万元（含人力、GPU 机房、研发、市场、行政等 10 个成本中心）",
        f"- 年累计（{span}）：营业收入 {wan(ytd_rev, 0)} 万元，累计毛利率 {pct(ytd_gp / ytd_rev if ytd_rev else 0)}",
        "",
        "| 指标 | 本月 | 上月 | 同比 |",
        "|---|---|---|---|",
        f"| 营业收入（万元） | {wan(st['rev'])} | {wan(prev['rev']) if prev else '—'} | {yoy} |",
        f"| 毛利率 | {pct(st['gm'])} | {pct(prev['gm']) if prev else '—'} | {gm_yoy} |",
        "",
        "## 二、分业务线表现", "",
        "| 业务线 | 收入（万元） | 直接成本（万元） | 毛利（万元） | 毛利率 | 收入占比 |",
        "|---|---|---|---|---|---|",
    ]
    for ln in st["lines"]:
        L.append(f"| {ln['name']} | {wan(ln['rev'])} | {wan(ln['dc'])} | {wan(ln['gp'])} | "
                 f"{pct(ln['gm'])} | {pct(ln['rev'] / st['rev'] if st['rev'] else 0)} |")
    if st["lines"]:
        hi = max(st["lines"], key=lambda x: x["gm"])
        lo = min(st["lines"], key=lambda x: x["gm"])
        big = max(st["lines"], key=lambda x: x["rev"])
        L += ["", f"本月{big['name']}收入贡献最高（{wan(big['rev'])} 万元，占 {pct(big['rev'] / st['rev'] if st['rev'] else 0)}）；"
              f"毛利率最高为{hi['name']}（{pct(hi['gm'])}），最低为{lo['name']}（{pct(lo['gm'])}）。"]

    L += ["", "## 三、客户、签约与回款", "",
          "| 客户（当月确认收入 Top5） | 金额（万元） | 占当月收入 |", "|---|---|---|"]
    for c, v in st["top"]:
        L.append(f"| {c} | {wan(v)} | {pct(v / st['rev'] if st['rev'] else 0)} |")
    con_text = f"本月新签合同 {len(st['contracts'])} 单、金额 {wan(st['contract_amt'])} 万元"
    if st["contracts"]:
        topc = sorted(st["contracts"], key=lambda r: -float(r["total_amount"]))[:3]
        con_text += "，其中" + "；".join(
            f"{r['customer_name']}（{r['type']}，{wan(float(r['total_amount']))} 万元）" for r in topc)
    con_text += "。"
    L += ["", con_text,
          f"本月订单 {len(st['orders'])} 笔、金额 {wan(st['order_amt'])} 万元；回款 {len(st['receipts'])} 笔、"
          f"金额 {wan(st['receipt_amt'])} 万元，其中逾期 {st['overdue_cnt']} 笔、{wan(st['overdue_amt'])} 万元。"]

    L += ["", "## 四、成本与人力", "",
          "| 成本中心 | 金额（万元） | 占比 |", "|---|---|---|"]
    for k, v in st["costs"]:
        L.append(f"| {k} | {wan(v)} | {pct(v / st['cost_total'] if st['cost_total'] else 0)} |")
    L += ["", f"月末在职 {st['hc']} 人；当月人力成本（薪酬记录合计）{wan(st['salary'])} 万元，"
              f"人均 {wan(st['salary'] / st['hc'] if st['hc'] else 0, 1)} 万元/人。"]

    L += ["", "## 五、业务线运营指标", "",
          f"- API：请求 {st['api_req'] / 1e4:,.1f} 万次，tokens {yi(st['api_tok'])} 亿，错误率 {st['api_err']:.2f}%；"
          f"API 事件 {len(st['incidents'])} 起",
          f"- GPU：收入 {wan(st['gpu_rev'])} 万元，卡时综合利用率 {pct(st['gpu_util'])}，"
          f"硬件故障 {len(st['failures'])} 起"]
    if st["gpu_rows"]:
        L.append("  - 分集群利用率：" + "；".join(
            f"{r['cluster_id']} {pct(float(r['utilization_rate']))}" for r in st["gpu_rows"]))
    L += [f"- Agent 平台：出账客户 {st['agent_cust']} 家，收入 {wan(st['agent_amt'])} 万元"
          f"（订阅 {wan(st['agent_sub'])} / 席位 {wan(st['agent_seat'])} / 超额 {wan(st['agent_over'])} 万元）",
          f"- 预算执行（{q_of(m)}）：预算 {wan(st['budget_total'])} 万元，实际 {wan(st['budget_actual'])} 万元，"
          f"执行率 {pct(st['budget_rate'])}"
          + ("；超预算部门：" + "、".join(f"{x}({pct(r)})" for x, r in st["budget_over"]) if st["budget_over"] else "")]
    ev = auto_events(d, m)
    L += ["", "## 六、本月大事与下月关注", ""]
    if ev:
        L += [f"- {x}" for x in ev]
    else:
        L.append("- 本月未记录重大专项事件。")
    L += ["下月关注：", ""]
    L += [f"{i}. {x}" for i, x in enumerate(next_focus(d, m), 1)]
    L += ["", "> 数据来源：C0 公司层月营收 / 营收明细 / 成本记录 / 薪酬记录 / 预算，L1 API 日用量与事件，"
              "L2 GPU 月收入与硬件故障，L3 Agent 月账单；金额与比率均为表内汇总口径。"]
    return title, "\n".join(L) + "\n"


# ---------- 生成季报 ----------
def build_quarter(d: D, q: str) -> tuple[str, str]:
    ms = q_months(q)
    s = d.range_stats(ms)
    qn = int(q[-1])
    prev_q = f"{q[:4]}Q{qn - 1}" if qn > 1 else f"{int(q[:4]) - 1}Q4"
    ps = d.range_stats(q_months(prev_q)) if q_months(prev_q)[0] in d.rev else None
    yoy_q = f"{int(q[:4]) - 1}Q{qn}"
    ys = d.range_stats(q_months(yoy_q)) if q_months(yoy_q)[0] in d.rev else None
    title = f"智云科技 {q[:4]} 年第 {qn} 季度经营分析报告"
    qq = (f"环比 {((s['rev'] / ps['rev'] - 1) * 100):+.1f}%" if ps and ps['rev'] else "—")
    yy = (f"同比 {((s['rev'] / ys['rev'] - 1) * 100):+.1f}%" if ys and ys['rev'] else "无上年同期")
    gm_chg = f"{(s['gm'] - ps['gm']) * 100:+.1f} 个百分点" if ps else "—"

    L = [
        f"# {title}", "",
        f"- 报告期间：{ms[0]}-01 至 {m_end(ms[-1])}",
        "- 编制部门：财务部（负责人：万辉）；经营分析：总经办（孟霖）",
        "- 口径说明：季度数由 C0 月营收、成本记录、预算按季汇总，和月度经营月报逐月可核对",
        "",
        "## 一、季度总览", "",
        "| 月份 | 营业收入（万元） | 毛利率 | 直接成本（万元） |",
        "|---|---|---|---|",
    ]
    for m in ms:
        t = d.month_tot(m)
        L.append(f"| {m} | {wan(t['rev'])} | {pct(t['gm'])} | {wan(t['dc'])} |")
    L += [f"| **季度合计** | **{wan(s['rev'])}** | **{pct(s['gm'])}** | **{wan(s['dc'])}** |", "",
          f"本季度营业收入 {wan(s['rev'])} 万元（{qq}，{yy}），直接成本 {wan(s['dc'])} 万元，"
          f"毛利 {wan(s['gp'])} 万元、毛利率 {pct(s['gm'])}（较上季度 {gm_chg}）。",
          f"本季度新签合同 {len(s['contracts'])} 单、{wan(s['contract_amt'])} 万元；订单 {len(s['orders'])} 笔、"
          f"{wan(s['order_amt'])} 万元；回款 {len(s['receipts'])} 笔、{wan(s['receipt_amt'])} 万元"
          f"（逾期 {s['overdue_cnt']} 笔、{wan(s['overdue_amt'])} 万元）。",
          "",
          "## 二、分业务线拆解", "",
          "| 业务线 | 收入（万元） | 直接成本（万元） | 毛利（万元） | 毛利率 | 收入占比 |",
          "|---|---|---|---|---|---|"]
    for bl in LINE_ORDER:
        ln = s["lines"][bl]
        L.append(f"| {bl} | {wan(ln['rev'])} | {wan(ln['dc'])} | {wan(ln['gp'])} | {pct(ln['gm'])} | "
                 f"{pct(ln['rev'] / s['rev'] if s['rev'] else 0)} |")
    big = max(s["lines"].items(), key=lambda x: x[1]["rev"])
    hi = max(s["lines"].items(), key=lambda x: x[1]["gm"])
    lo = min(s["lines"].items(), key=lambda x: x[1]["gm"])
    L += ["", f"{big[0]}仍是第一大收入来源（{wan(big[1]['rev'])} 万元，占 {pct(big[1]['rev'] / s['rev'])}）；"
              f"{hi[0]}毛利率最高（{pct(hi[1]['gm'])}），{lo[0]}最低（{pct(lo[1]['gm'])}）。"]
    if ps:
        diffs = []
        for bl in LINE_ORDER:
            a, b = s["lines"][bl]["gm"], ps["lines"][bl]["gm"]
            if abs(a - b) >= 0.02:
                diffs.append(f"{bl} {pct(b)}→{pct(a)}")
        if diffs:
            L.append("毛利率较上季度波动超过 2 个百分点的业务线：" + "；".join(diffs) + "。")

    L += ["", "## 三、客户、签约与回款", "",
          "| 客户（季度确认收入 Top10） | 金额（万元） | 占季度收入 |", "|---|---|---|"]
    for c, v in s["top"][:10]:
        L.append(f"| {c} | {wan(v)} | {pct(v / s['rev'] if s['rev'] else 0)} |")
    if s["contracts"]:
        topc = sorted(s["contracts"], key=lambda r: -float(r["total_amount"]))[:5]
        L += ["", "本季度重点新签合同：" + "；".join(
            f"{r['display'].split('（')[0]}（{wan(float(r['total_amount']))} 万元，{r['sign_date']}）" for r in topc) + "。"]
    else:
        L += ["", "本季度无新签合同入账，存量商机以续约与增购为主。"]
    comp = s["competition"]
    if comp:
        w = sum(1 for r in comp if r["result"] == "赢单")
        l = sum(1 for r in comp if r["result"] == "失单")
        L += ["", f"竞品情报 {len(comp)} 条：赢单 {w} 条、失单 {l} 条；失单对手集中为"
                  + "、".join(f"{k} {v} 条" for k, v in Counter(r["competitor"] for r in comp if r["result"] == "失单").most_common(3)) + "。"]

    L += ["", "## 四、成本、预算与人力", "",
          "| 成本中心 | 季度金额（万元） | 占比 |", "|---|---|---|"]
    for k, v in sorted(s["costs"].items(), key=lambda x: -x[1]):
        L.append(f"| {k} | {wan(v)} | {pct(v / s['cost_total'] if s['cost_total'] else 0)} |")
    L += ["", f"季度末在职 {s['hc']} 人；本季度人力成本 {wan(s['salary'])} 万元。", "",
          f"部门预算（{q}）：预算合计 {wan(s['budget_total'])} 万元，实际 {wan(s['budget_actual'])} 万元，"
          f"执行率 {pct(s['budget_rate'])}。" ]
    bq = d.budget_q.get(q, [])
    over = sorted([r for r in bq if float(r["usage_rate"]) > 1], key=lambda r: -float(r["usage_rate"]))
    if over:
        L.append("超预算部门：" + "；".join(
            f"{r['department']} 执行率 {pct(float(r['usage_rate']))}（预算 {wan(float(r['budget_amount']))} 万元 / "
            f"实际 {wan(float(r['actual_amount']))} 万元）" for r in over) + "。")
    else:
        L.append("本季度无部门超预算。")

    L += ["", "## 五、业务线运营与交付", "",
          f"- API：季度请求 {s['api_req'] / 1e4:,.1f} 万次，tokens {yi(s['api_tok'])} 亿，错误率 {s['api_err']:.2f}%；"
          f"事件 {len(s['incidents'])} 起（"
          + "、".join(f"{k}×{v}" for k, v in Counter(r["type"] for r in s["incidents"]).items()) + "）",
          f"- GPU：季度收入 {wan(s['gpu_rev'])} 万元，卡时综合利用率 {pct(s['gpu_util'])}；"
          f"硬件故障 {len(s['failures'])} 起、影响 {sum(int(r['affected_cards']) for r in s['failures'])} 卡、"
          f"停机 {sum(float(r['downtime_hours']) for r in s['failures']):.0f} 小时",
          f"- Agent 平台：季度出账客户 {s['agent_customers']} 家，收入 {wan(s['agent_amt'])} 万元"]
    # 验收与交付
    acc = [a for a in d.acceptances if a["date"][:7] in ms]
    if acc:
        L.append(f"- 本季度验收单 {len(acc)} 份：" + "；".join(
            f"{d.proj_by_id.get(a['project_id'], {}).get('customer_name', a['project_id'])} {a['result']}（{a['date']}）"
            for a in acc[:8]))
    starts = [p for p in d.projects if p["start"][:7] in ms]
    if starts:
        L.append(f"- 本季度新启动项目 {len(starts)} 个，预算合计 {wan(sum(float(p['budget']) for p in starts))} 万元。")

    L += ["", "## 六、风险与下季度重点", ""]
    risks = []
    if s["overdue_amt"] > 300e4:
        risks.append(f"回款逾期 {s['overdue_cnt']} 笔、{wan(s['overdue_amt'])} 万元，占季度回款 {pct(s['overdue_amt'] / s['receipt_amt'] if s['receipt_amt'] else 0)}。")
    if s["budget_rate"] < 0.88:
        risks.append(f"预算执行率 {pct(s['budget_rate'])}，年末存在集中支出与突击花钱风险。")
    if lo[1]["gm"] < 0.3:
        risks.append(f"{lo[0]}毛利率 {pct(lo[1]['gm'])}，在四条线中最低，交付成本压力需要逐项目复盘。")
    if s["contract_amt"] and ps and s["contract_amt"] < ps["contract_amt"] * 0.7:
        risks.append(f"新签合同金额较上季度下降 {pct(1 - s['contract_amt'] / ps['contract_amt'] if ps['contract_amt'] else 0)}，需补充管线。")
    if not risks:
        risks.append("收入和毛利保持稳定，主要风险来自交付验收节奏与回款账期。")
    L += [f"{i}. {x}" for i, x in enumerate(risks[:4], 1)]
    L += ["", "> 数据来源：C0 公司层月营收 / 营收明细 / 成本记录 / 预算，L1 API 日用量与事件，"
              "L2 GPU 月收入 / 硬件故障，L3 Agent 月账单，S0 合同 / 订单 / 回款，L4 项目 / 验收单 / 竞品情报。"]
    return title, "\n".join(L) + "\n"


# ---------- 生成年度报告（2025） ----------
def build_annual_2025(d: D) -> tuple[str, str]:
    ms = [m for m in d.months if m.startswith("2025-")]
    s = d.range_stats(ms)
    title = "智云科技 2025 年度经营报告"
    qs = ["2025Q1", "2025Q2", "2025Q3", "2025Q4"]
    L = [
        f"# {title}", "",
        "- 报告期间：2025-01-01 至 2025-12-31",
        "- 编制部门：财务部（负责人：万辉）；经营分析：总经办（孟霖）",
        "- 口径说明：全年数据由 C0 月营收 / 成本记录 / 预算与各业务线台账汇总，未做跨年调整",
        "",
        "## 一、年度总体经营", "",
    ]
    L += ["| 季度 | 营业收入（万元） | 直接成本（万元） | 毛利（万元） | 毛利率 |", "|---|---|---|---|---|"]
    for q in qs:
        ss = d.range_stats(q_months(q))
        L.append(f"| {q} | {wan(ss['rev'])} | {wan(ss['dc'])} | {wan(ss['gp'])} | {pct(ss['gm'])} |")
    L += [f"| **全年** | **{wan(s['rev'])}** | **{wan(s['dc'])}** | **{wan(s['gp'])}** | **{pct(s['gm'])}** |", "",
          f"2025 年公司营业收入 {wan(s['rev'])} 万元，直接成本 {wan(s['dc'])} 万元，毛利 {wan(s['gp'])} 万元，"
          f"全年毛利率 {pct(s['gm'])}。12 月单月收入 {wan(d.month_tot('2025-12')['rev'])} 万元，"
          f"较 1 月增长 {((d.month_tot('2025-12')['rev'] / d.month_tot('2025-01')['rev']) - 1) * 100:.0f}%，"
          "全年呈逐季抬升走势。",
          "",
          "## 二、四条业务线", "",
          "| 业务线 | 收入（万元） | 直接成本（万元） | 毛利（万元） | 毛利率 | 收入占比 |",
          "|---|---|---|---|---|---|"]
    for bl in LINE_ORDER:
        ln = s["lines"][bl]
        L.append(f"| {bl} | {wan(ln['rev'])} | {wan(ln['dc'])} | {wan(ln['gp'])} | {pct(ln['gm'])} | "
                 f"{pct(ln['rev'] / s['rev'] if s['rev'] else 0)} |")
    api_tok = sum(d.api_month[m][1] for m in ms)
    api_req = sum(d.api_month[m][0] for m in ms)
    gpu_h1 = sum(d.month_stats(m)["gpu_rev"] for m in ms if m < "2025-04")
    L += ["",
          f"- **大模型 API**：全年收入 {wan(s['lines']['大模型API']['rev'])} 万元，毛利率 {pct(s['lines']['大模型API']['gm'])}；"
          f"全年请求 {api_req / 1e4:,.0f} 万次、tokens {yi(api_tok)} 亿。9 月 1 日 Pro 从 18/72 元降至 15/60 元、Lite 从 2/8 元降至 1.5/6 元（每百万 token），以价换量带动调用量连续增长；9 月 Pro v1.6 同步发布。",
          f"- **GPU 算力**：全年收入 {wan(s['lines']['GPU算力']['rev'])} 万元，毛利率 {pct(s['lines']['GPU算力']['gm'])}；"
          f"3 月杭州 A800（320 卡）、10 月广州 A100（280 卡）先后上线，年末在运 3 个集群 1,160 卡；硬件故障 {len([r for r in s['failures']])} 起。",
          f"- **Agent 平台**：全年收入 {wan(s['lines']['Agent平台']['rev'])} 万元，毛利率 {pct(s['lines']['Agent平台']['gm'])}；"
          f"出账客户 {s['agent_customers']} 家，订阅/席位/超额三条收入结构逐步成形。",
          f"- **解决方案**：全年收入 {wan(s['lines']['解决方案']['rev'])} 万元，毛利率 {pct(s['lines']['解决方案']['gm'])}；"
          f"全年验收项目 {len([p for p in d.projects if p['actual_end'].startswith('2025')])} 个，ContractReview 合同审查成为可复用产品。",
          "",
          "## 三、客户、市场与竞争", "",
          "| 客户（2025 年确认收入 Top10） | 金额（万元） |", "|---|---|"]
    for c, v in s["top"][:10]:
        L.append(f"| {c} | {wan(v)} |")
    comp = [r for r in d.competition if r["deal_date"].startswith("2025")]
    cw = sum(1 for r in comp if r["result"] == "赢单")
    cl = sum(1 for r in comp if r["result"] == "失单")
    sat_2025 = [r for r in d.sat if r["quarter"].startswith("2025")]
    avg_nps = sum(float(r["nps"]) for r in sat_2025) / len(sat_2025) if sat_2025 else 0
    L += ["",
          f"全年新签合同 {len(s['contracts'])} 单、金额 {wan(s['contract_amt'], 0)} 万元；"
          f"订单 {len(s['orders'])} 笔、{wan(s['order_amt'], 0)} 万元；回款 {len(s['receipts'])} 笔、"
          f"{wan(s['receipt_amt'], 0)} 万元（其中逾期 {s['overdue_cnt']} 笔）。",
          f"竞品情报 {len(comp)} 条：赢单 {cw} 条、失单 {cl} 条。客户满意度（10 家重点客户 NPS 四次调研均值）{avg_nps:.1f} 分；"
          "2025 年流失长尾客户永辉超市，年末在营客户 59 家。",
          "",
          "## 四、成本、人效与组织", "",
          "| 成本中心 | 全年金额（万元） | 占比 |", "|---|---|---|"]
    for k, v in sorted(s["costs"].items(), key=lambda x: -x[1]):
        L.append(f"| {k} | {wan(v, 0)} | {pct(v / s['cost_total'] if s['cost_total'] else 0)} |")
    hc0 = d.headcount("2025-01")
    hc1 = d.headcount("2025-12")
    hires = [e for e in d.employees if e["hire_date"].startswith("2025")]
    L += ["",
          f"全年成本费用合计 {wan(s['cost_total'], 0)} 万元；人力成本 {wan(s['salary'], 0)} 万元。",
          f"员工从年初 {hc0} 人增至年末 {hc1} 人，全年入职记录 {len(hires)} 人，人效约 "
          f"{wan(s['rev'] / hc1 if hc1 else 0, 0)} 万元/人。",
          f"全年培训 {len(s['training'])} 人次、{sum(float(r['hours']) for r in s['training']):.0f} 学时。",
          "",
          "## 五、交付、研发与质量", "",
          f"- 项目：全年验收 {len([p for p in d.projects if p['actual_end'].startswith('2025')])} 个，"
          f"本年度新启动 {len([p for p in d.projects if p['start'].startswith('2025')])} 个；"
          f"全年验收单通过 {len([a for a in d.acceptances if a['date'].startswith('2025')])} 份。",
          f"- 研发：全年发布模型版本 {len([m for m in d.models if m['release_date'].startswith('2025')])} 个，"
          f"其中 DeepMind Pro v1.6（85.6）、DeepMind-Lite v1.5（79.4）支撑 9 月降价；实验 {len([e for e in d.experiments if e['started'].startswith('2025')])} 组。",
          f"- 稳定性：API 事件 {len(s['incidents'])} 起；GPU 硬件故障 {len(s['failures'])} 起，"
          f"影响 {sum(int(r['affected_cards']) for r in s['failures'])} 卡。",
          "",
          "## 六、2026 年目标与重点", "",
          "2025 年 12 月 18 日年度复盘与 2026 年预算会确定：",
          "- 2026 年营业收入目标 19,078 万元（同比 +126%），毛利率目标 42% 以上；",
          "- 新增政务行业线，完成 3 家 POC 并向正式合同转化；Agent 平台席位翻倍；",
          "- 成立交付二部承接标准包与轻交付，全年编制增加 12 人，人力成本预算 5,948 万元；",
          "- 继续推进 GPU 扩容（庆阳 H100）与 API 容量治理，控制限流与超时事件。",
          "",
          "> 数据来源：C0 公司层月营收 / 营收明细 / 成本记录 / 薪酬记录 / 客户满意度 / 预算，"
          "S0 合同 / 订单 / 回款 / 员工 / 培训 / 竞品情报，L1 API 日用量与事件，L2 GPU 月收入与硬件故障，"
          "L3 Agent 月账单，L4 项目 / 验收单，R0 模型版本与实验。"]
    return title, "\n".join(L) + "\n"


# ---------- xlsx：培训与机房巡检 ----------
def half_of(dt: str) -> str:
    return f"{dt[:4]}H{1 if int(dt[5:7]) <= 6 else 2}"


def build_training_xlsx(d: D) -> list[Path]:
    from openpyxl import Workbook
    from openpyxl.styles import Font

    def sheet(ws, header, rows, widths=None):
        ws.append(header)
        for c in ws[1]:
            c.font = Font(bold=True)
        for r in rows:
            ws.append(r)
        for i, wd in enumerate(widths or [], 1):
            ws.column_dimensions[chr(64 + i)].width = wd

    emp_dept = {e["employee_id"]: e["department"] for e in d.employees}
    out = []
    for h in ["2025H1", "2025H2", "2026H2"]:
        rows = [r for r in d.training if half_of(r["date"]) == h]
        wb = Workbook()
        ws = wb.active
        ws.title = "培训汇总"
        agg = defaultdict(lambda: [set(), 0, 0.0, 0.0, 0, 0])
        for r in rows:
            a = agg[(r["category"], r["course"])]
            a[0].add(r["date"]); a[1] += 1; a[2] += float(r["hours"])
            if r["score"]:
                a[3] += float(r["score"])
            if r["status"] == "已完成":
                a[4] += 1
            else:
                a[5] += 1
        summ = []
        for (cat, course), a in sorted(agg.items(), key=lambda x: (-x[1][1], x[0])):
            summ.append([cat, course, len(a[0]), a[1], round(a[2], 1),
                         round(a[3] / max(a[1], 1), 1), a[4], a[5]])
        sheet(ws, ["类别", "课程", "场次(按日期)", "参训人次", "总学时", "平均分", "已完成", "进行中"],
              summ, [10, 28, 12, 10, 10, 10, 10, 10])
        ws2 = wb.create_sheet("培训明细")
        detail = [[r["date"], r["employee_id"], r["employee_name"], emp_dept.get(r["employee_id"], ""),
                   r["category"], r["course"], float(r["hours"]),
                   float(r["score"]) if r["score"] else "", r["status"]]
                  for r in sorted(rows, key=lambda r: (r["date"], r["record_id"]))]
        sheet(ws2, ["日期", "工号", "姓名", "部门", "类别", "课程", "学时", "成绩", "状态"],
              detail, [12, 12, 10, 16, 10, 28, 8, 8, 10])
        p = REPORTS / f"培训记录_{h}.xlsx"
        wb.save(p)
        out.append(p)
    return out


def build_inspection_xlsx(d: D) -> list[Path]:
    from openpyxl import Workbook
    from openpyxl.styles import Font

    def sheet(ws, header, rows, widths=None):
        ws.append(header)
        for c in ws[1]:
            c.font = Font(bold=True)
        for r in rows:
            ws.append(r)
        for i, wd in enumerate(widths or [], 1):
            ws.column_dimensions[chr(64 + i)].width = wd

    out = []
    for q in ["2025Q4", "2026Q1", "2026Q2", "2026Q4"]:
        ms = q_months(q)
        q_end = m_end(ms[-1])
        active = [c for c in d.clusters if c["online_date"] <= q_end]
        cl_map = {c["cluster_id"]: c for c in d.clusters}
        fails = [r for r in d.failures if r["date"][:7] in ms]
        wb = Workbook()
        ws = wb.active
        ws.title = "巡检项"
        items = []
        for c in active:
            fs = [r for r in fails if r["cluster_id"] == c["cluster_id"]]
            by_type = Counter(r["type"] for r in fs)
            if fs:
                main = "、".join(f"{k}×{v}" for k, v in by_type.most_common(2))
                items.append([c["display"], "GPU 温度与风扇转速", "关注",
                              f"季度内故障 {len(fs)} 起（{main}），按工单逐起闭环"])
                items.append([c["display"], "GPU 掉卡与 ECC", "异常" if by_type.get("GPU掉卡") or by_type.get("显存ECC错误") else "正常",
                              f"受影响 {sum(int(r['affected_cards']) for r in fs)} 卡，停机 {sum(float(r['downtime_hours']) for r in fs):.0f} 小时；备件与厂商更换跟进"])
                items.append([c["display"], "网络链路与 NVLink", "关注" if by_type.get("网卡链路抖动") or by_type.get("NVLink降速") else "正常",
                              "链路误码/降速记录已归档" if by_type.get("网卡链路抖动") or by_type.get("NVLink降速") else "季度内无链路降速与抖动故障"])
                items.append([c["display"], "电力与 UPS 冗余", "关注" if by_type.get("电源模块故障") else "正常",
                              "电源模块告警已更换备件" if by_type.get("电源模块故障") else "双路供电与热备切换巡检通过"])
            else:
                items.append([c["display"], "GPU 温度与风扇转速", "正常", "季度内无故障记录，进风温度与风扇转速在阈值内"])
                items.append([c["display"], "GPU 掉卡与 ECC", "正常", "季度内无掉卡与 ECC 故障"])
                items.append([c["display"], "网络链路与 NVLink", "正常", "季度内无链路抖动/降速"])
                items.append([c["display"], "电力与 UPS 冗余", "正常", "季度内无电源模块故障"])
        sheet(ws, ["集群", "巡检项", "状态", "备注"], items, [28, 22, 10, 70])
        ws2 = wb.create_sheet("故障记录")
        sheet(ws2, ["日期", "集群", "受影响卡数", "时长(h)", "类型", "根因"],
              [[r["date"], r["cluster_id"], int(r["affected_cards"]), float(r["downtime_hours"]),
                r["type"], r["root_cause"]] for r in sorted(fails, key=lambda r: (r["date"], r["failure_id"]))],
              [12, 14, 12, 10, 16, 54])
        ws3 = wb.create_sheet("季度汇总")
        summ = []
        for c in active:
            fs = [r for r in fails if r["cluster_id"] == c["cluster_id"]]
            summ.append([c["display"], c["gpu_model"], int(c["total_cards"]), len(fs),
                         sum(int(r["affected_cards"]) for r in fs),
                         round(sum(float(r["downtime_hours"]) for r in fs), 1),
                         "、".join(f"{k}×{v}" for k, v in Counter(r["type"] for r in fs).most_common(3)) or "—"])
        sheet(ws3, ["集群", "卡型", "总卡数", "故障起数", "受影响卡数", "停机时长(h)", "主要故障类型"],
              summ, [28, 10, 10, 10, 12, 12, 40])
        p = REPORTS / f"机房巡检报告_{q}.xlsx"
        wb.save(p)
        out.append(p)
    return out


# ---------- docx：2025 年度经营情况汇报 ----------
def md_to_docx(md_text: str, out: Path, doc_title: str):
    from docx import Document
    from docx.shared import Pt

    def clean(t: str) -> str:
        t = re.sub(r"\*\*(.+?)\*\*", r"\1", t)
        t = re.sub(r"`(.+?)`", r"\1", t)
        return t

    doc = Document()
    st = doc.styles["Normal"]
    st.font.name = "微软雅黑"
    st.font.size = Pt(10.5)
    lines = md_text.splitlines()
    i = 0
    while i < len(lines):
        s = lines[i].strip()
        if s.startswith("|"):
            tbl = []
            while i < len(lines) and lines[i].strip().startswith("|"):
                tbl.append([c.strip() for c in lines[i].strip().strip("|").split("|")])
                i += 1
            rows = [r for r in tbl if not all(set(c) <= {"-", " "} for c in r)]
            if rows:
                t = doc.add_table(rows=len(rows), cols=len(rows[0]))
                t.style = "Table Grid"
                for ri, r in enumerate(rows):
                    for ci, c in enumerate(r[: len(rows[0])]):
                        t.cell(ri, ci).text = clean(c)
            continue
        i += 1
        if not s:
            continue
        if s.startswith("# "):
            doc.add_heading(clean(doc_title), level=0)
        elif s.startswith("## "):
            doc.add_heading(clean(s[3:]), level=1)
        elif s.startswith("### "):
            doc.add_heading(clean(s[4:]), level=2)
        elif re.match(r"^\d+\. ", s):
            doc.add_paragraph(clean(s), style="List Number")
        elif s.startswith("- "):
            doc.add_paragraph(clean(s[2:]), style="List Bullet")
        elif s.startswith("> "):
            p = doc.add_paragraph(clean(s[2:]))
            p.paragraph_format.left_indent = Pt(18)
        else:
            doc.add_paragraph(clean(s))
    out.parent.mkdir(parents=True, exist_ok=True)
    doc.save(out)


def annotate_sections(text: str, doc: dict, names: list[str]) -> dict:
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
    doc["entities"] = sorted({e for s in secs for e in s["entities"]})
    doc["sections"] = secs
    return doc


# ---------- 生成文件并维护索引/字典/报告 ----------
def main():
    sys.stdout.reconfigure(encoding="utf-8")
    d = D()
    REPORTS.mkdir(parents=True, exist_ok=True)
    REVIEWS.mkdir(parents=True, exist_ok=True)

    # 1) 报告 md
    new_md_docs: list[dict] = []
    report_specs = []
    for m in d.months:
        if m == "2026-10":
            continue  # 2026-10 已有 xlsx/docx/pdf 经营月报
        report_specs.append(("month", m))
    for q in ["2025Q4", "2026Q1", "2026Q2", "2026Q3"]:
        report_specs.append(("quarter", q))
    report_specs.append(("annual", "2025"))

    for kind, key in report_specs:
        if kind == "month":
            title, text = build_monthly(d, key)
            fname = f"{key}_经营月报.md"
            date_ = f"{m_add(key, 1)}-05"
        elif kind == "quarter":
            title, text = build_quarter(d, key)
            fname = f"{key}_季度经营分析报告.md"
            m0 = q_months(key)[0]
            date_ = f"{m_add(m0, 3)}-10"
        else:
            title, text = build_annual_2025(d)
            fname = "2025_年度经营报告.md"
            date_ = "2026-01-20"
        p = REPORTS / fname
        p.write_text(text, encoding="utf-8")
        new_md_docs.append({"file": f"N0_叙事层/reports/{fname}", "type": "report", "date": date_,
                            "title": title, "people": ["万辉", "孟霖"], "words": len(text)})

    # 2) 多格式报告
    build_training_xlsx(d)
    build_inspection_xlsx(d)
    _, annual_text = build_annual_2025(d)
    md_to_docx(annual_text, REPORTS / "年度经营报告_2025.docx", "智云科技 2025 年度经营情况汇报")

    # 3) 复盘 md（实现见 narrative_expand_reviews.py）
    sys.path.insert(0, str(Path(__file__).resolve().parent))
    from narrative_expand_reviews import build_reviews
    new_reviews = build_reviews(d, {})

    # 4) 索引
    idx = yaml.safe_load(open(INDEX, encoding="utf-8-sig"))
    old_docs = idx.get("documents", [])
    new_files = {x["file"] for x in new_md_docs} | {x["file"] for x in new_reviews}
    old_docs = [x for x in old_docs if x["file"] not in new_files]
    cust_names = [r["name"] for r in d.customers] + [r["alias"] for r in d.customers if r.get("alias")]
    names = sorted(set(cust_names) | {e["name"] for e in d.employees}, key=len, reverse=True)
    for doc in new_md_docs + new_reviews:
        text = (DATA / doc["file"]).read_text(encoding="utf-8")
        annotate_sections(text, doc, names)
    documents = old_docs + new_md_docs + new_reviews
    report_files = list(REPORTS.glob("*"))
    idx["generated_at"] = str(date.today())
    idx["counts"] = {
        "meetings": sum(1 for x in documents if x.get("type") == "meeting"),
        "sop": sum(1 for x in documents if x.get("type") == "sop"),
        "reviews": sum(1 for x in documents if x.get("type") == "review"),
        "faqs": 24,
        "reports": len(report_files),
        "logs": 4,
        "eval_questions": 114,
    }
    idx["total_words"] = sum(int(x.get("words", 0)) for x in documents)
    idx["documents"] = documents
    with open(INDEX, "w", encoding="utf-8") as f:
        yaml.safe_dump(idx, f, allow_unicode=True, sort_keys=False, width=120)

    # 5) 数据字典 ingest 统计与生成报告里的计数
    dd = yaml.safe_load(open(DICT, encoding="utf-8-sig"))
    all_files = [p for p in DATA.rglob("*") if p.is_file()]
    cnt_ext = Counter(p.suffix.lower() for p in all_files)
    md_parts = [p for p in DATA.rglob("*.md")]
    n0_md = [p for p in (N0.rglob("*.md"))]
    ing = dd.get("ingest", [])
    for it in ing:
        fmt = it.get("format")
        if fmt == "xlsx":
            n_rep_xlsx = len(list(REPORTS.glob("*.xlsx")))
            it["path"] = it["path"].split("/ reports/")[0] + f"/ reports/*.xlsx（共 {n_rep_xlsx} 份）"
            it["samples"] = f"{cnt_ext['.xlsx']} 份"
        elif fmt == "docx":
            it["path"] = it["path"].split("+ N0")[0] + f"+ N0 reviews/sop/reports（{len(list(N0.rglob('*.docx')))} 份）"
            it["samples"] = f"{cnt_ext['.docx']} 份"
        elif fmt == "md":
            it["path"] = f"N0_叙事层/**/*.md（{len(n0_md)} 篇）+ L4 文档（3 篇）"
            it["samples"] = f"{len(md_parts) - 1} 篇 / {idx['total_words']:,} 字"
    with open(DICT, "w", encoding="utf-8") as f:
        yaml.safe_dump(dd, f, allow_unicode=True, sort_keys=False, width=120)

    # 6) 数据生成报告更新（只在首次扩写时替换，重复运行幂等）
    rep = GEN_REPORT.read_text(encoding="utf-8")
    total_files = len(all_files)
    n_md = len(md_parts)
    n_docx = cnt_ext[".docx"]
    n_xlsx = cnt_ext[".xlsx"]
    n_pdf = cnt_ext[".pdf"]
    rep = re.sub(r"\| 文件总数 \| \*\*\d+ 个\*\*（csv \d+ · md \d+ · docx \d+ · pdf \d+ · xlsx \d+ · jsonl \d+ · log \d+ · yaml \d+ · sql \d+） \|",
                 f"| 文件总数 | **{total_files} 个**（csv {cnt_ext['.csv']} · md {n_md} · docx {n_docx} · pdf {n_pdf} · xlsx {n_xlsx} · jsonl {cnt_ext['.jsonl']} · log {cnt_ext['.log']} · yaml {cnt_ext['.yaml']} · sql {cnt_ext['.sql']}） |",
                 rep)
    rep = re.sub(r"\| 叙事与题库 \| \d+ 篇 [\d,]+ 字 \+ 业务线文档 3 篇；",
                 f"| 叙事与题库 | {len(n0_md)} 篇 {idx['total_words']:,} 字 + 业务线文档 3 篇；", rep)
    rep = re.sub(r"\| 多格式样例 \| Word \d+ / PDF \d+（含合同扫描件 147 份 294 页）/ xlsx \d+ / jsonl 6 / log 4 \|",
                 f"| 多格式样例 | Word {n_docx} / PDF {n_pdf}（含合同扫描件 147 份 294 页）/ xlsx {n_xlsx} / jsonl {cnt_ext['.jsonl']} / log {cnt_ext['.log']} |", rep)
    rep = re.sub(r"├── N0_叙事层/                 # meetings 52 · sop 10 · reviews \d+ · reports \d+\(xlsx/docx/pdf\) · 常见问题\.csv · 叙事索引\.yaml",
                 f"├── N0_叙事层/                 # meetings 52 · sop 10 · reviews {idx['counts']['reviews']} · reports {idx['counts']['reports']}(md/xlsx/docx/pdf) · 常见问题.csv · 叙事索引.yaml", rep)
    rep = rep.replace("| md | 74 篇 / 97,769 字 |", f"| md | {n_md - 1} 篇 / {idx['total_words']:,} 字 |")
    rep = rep.replace("| md | 75 | 本报告 + N0 叙事 71 篇 + 业务线文档 3 篇", f"| md | {n_md} | 本报告 + N0 叙事 {len(n0_md)} 篇 + 业务线文档 3 篇")
    GEN_REPORT.write_text(rep, encoding="utf-8")

    print(f"报告 md {len(new_md_docs)} 篇，复盘 md {len(new_reviews)} 篇；reports 目录文件 {len(report_files)} 个")
    print(f"index total_words {idx['total_words']:,}；file total {total_files}（md {n_md} / docx {n_docx} / xlsx {n_xlsx}）")


if __name__ == "__main__":
    main()
