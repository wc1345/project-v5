# -*- coding: utf-8 -*-
"""gen_office_docs.py — Word / PDF 交付文档（批次 C 补）

把已生成的叙事文档导出为 .docx 与 .pdf（业务方可直接打开、打印、走审批）：
  L4_行业解决方案/验收报告_国家电网巡检一期.docx + .pdf
  L4_行业解决方案/项目周报_2026-11.docx
  N0_叙事层/reviews/机房故障复盘（张北掉卡）.docx + .pdf
  N0_叙事层/sop/API接入规范_v1.2.docx + .pdf
  N0_叙事层/reports/经营月报_2026-10.docx + .pdf   ← 直接从 C0 数据生成
"""
from __future__ import annotations

import csv
import re
import sys
from collections import defaultdict
from pathlib import Path

from docx import Document
from docx.shared import Pt
from reportlab.lib.pagesizes import A4
from reportlab.lib.styles import ParagraphStyle
from reportlab.lib.units import mm
from reportlab.pdfbase import pdfmetrics
from reportlab.pdfbase.cidfonts import UnicodeCIDFont
from reportlab.platypus import Paragraph, SimpleDocTemplate, Spacer, Table, TableStyle
from reportlab.lib import colors

ROOT = Path(__file__).resolve().parents[1]
BASE = ROOT / "新数据"
from names_cn import cn as cn_name

pdfmetrics.registerFont(UnicodeCIDFont("STSong-Light"))


def load(sub: str, name: str) -> list[dict]:
    with open(BASE / sub / f"{cn_name(name)}.csv", encoding="utf-8-sig", newline="") as f:
        return list(csv.DictReader(f))


def parse_md(text: str) -> list[tuple]:
    """极简 Markdown → 块序列：(类型, 内容)"""
    blocks, table, i = [], [], 0
    lines = text.splitlines()
    while i < len(lines):
        ln = lines[i]
        s = ln.strip()
        if s.startswith("|"):
            table.append([c.strip() for c in s.strip("|").split("|")])
            i += 1
            continue
        if table:
            blocks.append(("table", table))
            table = []
        if not s:
            i += 1
            continue
        if s.startswith("### "):
            blocks.append(("h3", s[4:]))
        elif s.startswith("## "):
            blocks.append(("h2", s[3:]))
        elif s.startswith("# "):
            blocks.append(("h1", s[2:]))
        elif s.startswith("> "):
            blocks.append(("quote", s[2:]))
        elif re.match(r"^[-*] ", s):
            blocks.append(("li", s[2:]))
        else:
            blocks.append(("p", s))
        i += 1
    if table:
        blocks.append(("table", table))
    return blocks


def clean(t: str) -> str:
    t = re.sub(r"\*\*(.+?)\*\*", r"\1", t)
    t = re.sub(r"`(.+?)`", r"\1", t)
    return t


def to_docx(blocks: list[tuple], out: Path, title: str):
    doc = Document()
    st = doc.styles["Normal"]
    st.font.name = "微软雅黑"
    st.font.size = Pt(10.5)
    for kind, val in blocks:
        if kind == "h1":
            doc.add_heading(clean(val), level=0)
        elif kind == "h2":
            doc.add_heading(clean(val), level=1)
        elif kind == "h3":
            doc.add_heading(clean(val), level=2)
        elif kind == "li":
            doc.add_paragraph(clean(val), style="List Bullet")
        elif kind == "quote":
            p = doc.add_paragraph(clean(val))
            p.paragraph_format.left_indent = Pt(18)
        elif kind == "table":
            rows = [r for r in val if not all(set(c) <= {"-", " "} for c in r)]
            if not rows:
                continue
            t = doc.add_table(rows=len(rows), cols=len(rows[0]))
            t.style = "Table Grid"
            for ri, r in enumerate(rows):
                for ci, c in enumerate(r[: len(rows[0])]):
                    t.cell(ri, ci).text = clean(c)
        else:
            doc.add_paragraph(clean(val))
    out.parent.mkdir(parents=True, exist_ok=True)
    doc.save(out)


def to_pdf(blocks: list[tuple], out: Path, title: str):
    out.parent.mkdir(parents=True, exist_ok=True)
    styles = {
        "h1": ParagraphStyle("h1", fontName="STSong-Light", fontSize=18, leading=26, spaceAfter=10),
        "h2": ParagraphStyle("h2", fontName="STSong-Light", fontSize=13, leading=20, spaceBefore=8, spaceAfter=6),
        "h3": ParagraphStyle("h3", fontName="STSong-Light", fontSize=11.5, leading=18, spaceBefore=6),
        "p": ParagraphStyle("p", fontName="STSong-Light", fontSize=10, leading=16, spaceAfter=4),
        "li": ParagraphStyle("li", fontName="STSong-Light", fontSize=10, leading=16, leftIndent=14),
        "quote": ParagraphStyle("quote", fontName="STSong-Light", fontSize=9.5, leading=15,
                                leftIndent=14, textColor=colors.HexColor("#333333")),
        "cell": ParagraphStyle("cell", fontName="STSong-Light", fontSize=8.5, leading=12),
    }
    story = []
    for kind, val in blocks:
        if kind == "table":
            rows = [r for r in val if not all(set(c) <= {"-", " "} for c in r)]
            if not rows:
                continue
            data = [[Paragraph(clean(c), styles["cell"]) for c in r] for r in rows]
            ncol = max(len(r) for r in rows)
            width = (170 * mm) / ncol
            tb = Table(data, colWidths=[width] * ncol, repeatRows=1)
            tb.setStyle(TableStyle([
                ("GRID", (0, 0), (-1, -1), 0.4, colors.HexColor("#999999")),
                ("BACKGROUND", (0, 0), (-1, 0), colors.HexColor("#EFEFEF")),
                ("VALIGN", (0, 0), (-1, -1), "TOP"),
            ]))
            story.append(tb)
            story.append(Spacer(1, 6))
        else:
            story.append(Paragraph(clean(val), styles[kind]))
    SimpleDocTemplate(str(out), pagesize=A4, leftMargin=20 * mm, rightMargin=20 * mm,
                      topMargin=18 * mm, bottomMargin=18 * mm).build(story)


def monthly_report_md() -> str:
    revm = load("C0_公司层", "revenue_monthly")
    cost = load("C0_公司层", "cost_record")
    revd = load("C0_公司层", "revenue_detail")
    m = "2026-10"
    lines = [r for r in revm if r["month"] == m and r["business_line"] != "合计"]
    tot = next(r for r in revm if r["month"] == m and r["business_line"] == "合计")
    top = defaultdict(float)
    for r in revd:
        if r["month"] == m:
            top[r["customer_name"]] += float(r["amount"])
    top5 = sorted(top.items(), key=lambda x: -x[1])[:5]
    body = [f"""# 智云科技 2026 年 10 月经营月报

## 一、总体经营

- 营业收入：{float(tot['revenue']) / 1e4:,.1f} 万元
- 直接成本：{float(tot['direct_cost']) / 1e4:,.1f} 万元
- 毛利：{float(tot['gross_profit']) / 1e4:,.1f} 万元（毛利率 {float(tot['gross_margin']) * 100:.1f}%）

## 二、分业务线

| 业务线 | 收入（万元） | 直接成本（万元） | 毛利率 |
|---|---|---|---|"""]
    for r in lines:
        body.append(f"| {r['business_line']} | {float(r['revenue']) / 1e4:,.1f} | "
                    f"{float(r['direct_cost']) / 1e4:,.1f} | {float(r['gross_margin']) * 100:.1f}% |")
    body.append("""
## 三、成本结构

| 成本中心 | 金额（万元） |
|---|---|""")
    for r in cost:
        if r["month"] == m:
            body.append(f"| {r['cost_center']} | {float(r['amount']) / 1e4:,.1f} |")
    body.append("""
## 四、客户 Top5（当月确认收入）

| 客户 | 金额（万元） |
|---|---|""")
    for c, v in top5:
        body.append(f"| {c} | {v / 1e4:,.1f} |")
    body.append("""
## 五、经营要点

1. 大促前容量评估已完成，11 月扩容 60 卡在途；
2. 解决方案线在建项目 15 个，其中验收中 4 个；
3. 市场费用 Q3 超支后 Q4 已压减 20%。

> 数据来源：月营收 / 营收明细 / 成本记录（C0 公司层），与 API、GPU、Agent、项目确认收入逐月勾稽。
""")
    return "\n".join(body)


def gen_acceptance_reports():
    """按验收日期倒序取 5 个项目，生成验收报告 docx（与合同表 scan_file 同思路的附件挂接）。"""
    acc = sorted(load("L4_行业解决方案", "acceptance"), key=lambda r: (r["date"], r["acceptance_id"]), reverse=True)[:5]
    pmap = {r["project_id"]: r for r in load("L4_行业解决方案", "project")}
    for a in acc:
        p = pmap[a["project_id"]]
        blocks = [
            ("h1", f"验收报告 · {p['customer_name']} · {p['product_name']}"),
            ("p", f"项目编号：{p['project_id']}　合同编号：{p['contract_id']}"),
            ("p", f"项目经理：{p['pm_name']}　计划完成：{p['planned_end']}　实际完成：{p['actual_end']}"),
            ("h2", "一、验收结论"),
            ("p", f"验收日期：{a['date']}　验收结论：{a['result']}"),
            ("p", f"遗留问题：{a['issues']}"),
            ("h2", "二、合同与确认收入"),
            ("table", [["项目", "金额（万元）"],
                       ["合同预算", f"{float(p['budget']) / 1e4:,.1f}"],
                       ["确认收入", f"{float(p['recognized_amount']) / 1e4:,.1f}"]]),
            ("h2", "三、验收范围"),
            ("li", "功能范围：合同约定的全部功能模块完成上线并通过冒烟测试；"),
            ("li", "性能范围：核心接口 P95 时延与并发满足 SLA 约定；"),
            ("li", "资料范围：部署文档、运维手册、培训记录已交付。"),
            ("quote", "本报告数据取自 验收单 / 项目 / 合同 三张表，可按 project_id 回溯。"),
        ]
        to_docx(blocks, BASE / "L4_行业解决方案" / f"验收报告_{p['customer_name']}_{p['project_id']}.docx",
                f"验收报告_{p['project_id']}")
    return len(acc)


def gen_extra_books():
    """生成 3 份业务台账 xlsx（客户营收明细 / 发票台账 / 预算执行），补齐 Excel 取数场景。"""
    from openpyxl import Workbook
    from openpyxl.styles import Font

    def save(wb, rel, title):
        wb.active.title = title
        wb.save(BASE / rel)

    # 1 客户营收明细（2026-11）
    revd = [r for r in load("C0_公司层", "revenue_detail") if r["month"] == "2026-11"]
    revd.sort(key=lambda r: -float(r["amount"]))
    wb = Workbook()
    ws = wb.active
    ws.append(["客户", "业务线", "确认收入（万元）"])
    for r in revd:
        ws.append([r["customer_name"], r["business_line"], round(float(r["amount"]) / 1e4, 2)])
    ws.append(["合计", "", round(sum(float(r["amount"]) for r in revd) / 1e4, 2)])
    for c in ws[1]:
        c.font = Font(bold=True)
    save(wb, "C0_公司层/客户营收明细_2026-11.xlsx", "客户营收明细")

    # 2 发票台账（2026 年，含已回款/未收余额）
    rec = load("S0_主数据", "receipt")
    paid = {}
    for r in rec:
        paid[r["invoice_id"]] = paid.get(r["invoice_id"], 0.0) + float(r["amount"])
    inv = [r for r in load("S0_主数据", "invoice") if r["issued"].startswith("2026") or
           (r["status"] == "未开票" and r["order_id"] == "")]
    wb = Workbook()
    ws = wb.active
    ws.append(["发票号", "客户", "来源", "开票阶段", "金额（元）", "开票日", "状态", "已回款（元）", "未收（元）"])
    for r in inv:
        got = paid.get(r["invoice_id"], 0.0)
        ws.append([r["invoice_id"], r["customer_name"], r["source"], r["billing_stage"],
                   float(r["amount"]), r["issued"] or "未开票", r["status"],
                   round(got, 2), round(float(r["amount"]) - got, 2)])
    for c in ws[1]:
        c.font = Font(bold=True)
    save(wb, "S0_主数据/发票台账_2026.xlsx", "发票台账")

    # 3 预算执行（2026Q3）
    bud = [r for r in load("C0_公司层", "budget") if r["quarter"] == "2026Q3"]
    bud.sort(key=lambda r: r["department"])
    wb = Workbook()
    ws = wb.active
    ws.append(["部门", "预算（万元）", "实际（万元）", "使用率", "状态"])
    for r in bud:
        ws.append([r["department"], round(float(r["budget_amount"]) / 1e4, 2),
                   round(float(r["actual_amount"]) / 1e4, 2), float(r["usage_rate"]), r["status"]])
    for c in ws[1]:
        c.font = Font(bold=True)
    save(wb, "C0_公司层/预算执行_2026Q3.xlsx", "预算执行")
    return 3


def main():
    sys.stdout.reconfigure(encoding="utf-8")
    jobs = [
        ("L4_行业解决方案/验收报告_国家电网巡检一期.md",
         "L4_行业解决方案/验收报告_国家电网巡检一期", True),
        ("L4_行业解决方案/项目周报_2026-11.md", "L4_行业解决方案/项目周报_2026-11", False),
        ("N0_叙事层/reviews/2026-06-20_机房故障复盘_张北掉卡.md",
         "N0_叙事层/reviews/机房故障复盘_张北掉卡", True),
        ("N0_叙事层/reviews/2026-06-25_机房故障深度复盘_张北掉卡47卡.md",
         "N0_叙事层/reviews/机房故障深度复盘_张北掉卡", True),
        ("N0_叙事层/sop/SOP-API-001_API接入规范_v1.2.md",
         "N0_叙事层/sop/API接入规范_v1.2", True),
    ]
    n = 0
    for src, stem, want_pdf in jobs:
        md_p = BASE / src
        if not md_p.exists():
            print(f"跳过（源文件缺失）：{src}")
            continue
        blocks = parse_md(md_p.read_text(encoding="utf-8"))
        to_docx(blocks, BASE / f"{stem}.docx", stem.split("/")[-1])
        n += 1
        if want_pdf:
            to_pdf(blocks, BASE / f"{stem}.pdf", stem.split("/")[-1])
            n += 1
    # 经营月报（直接由 C0 数据生成）
    blocks = parse_md(monthly_report_md())
    to_docx(blocks, BASE / "N0_叙事层/reports/经营月报_2026-10.docx", "经营月报")
    to_pdf(blocks, BASE / "N0_叙事层/reports/经营月报_2026-10.pdf", "经营月报")
    n += 2
    n_acc = gen_acceptance_reports()
    n_book = gen_extra_books()
    n += n_acc + n_book
    n_docx = len(list(BASE.rglob("*.docx")))
    n_pdf = len(list((BASE / "N0_叙事层").rglob("*.pdf"))) + len(list((BASE / "L4_行业解决方案").rglob("*.pdf")))
    print(f"Word / PDF / xlsx 生成完成：{n} 个文件（docx {n_docx} · pdf {n_pdf} · 新增台账 {n_book}）")


if __name__ == "__main__":
    main()
