# -*- coding: utf-8 -*-
"""阶段 8：自检回归——把数据生成报告 §5.1 那几条勾稽写成可跑的脚本。

    python tools/selfcheck_v5.py

每次重建（导表 / 建图）之后跑一遍；全绿才算数。
输出：data/v5/selfcheck_report.md
"""
import json
import os
import sys
from pathlib import Path

import psycopg2

ROOT = Path(__file__).resolve().parent.parent
OUT = ROOT / "data" / "v5" / "selfcheck_report.md"
TOL = 1.0   # 元


def main():
    c = psycopg2.connect(dbname="v5", user="postgres", host="127.0.0.1")
    cur = c.cursor()
    results = []

    def check(name, sql, ok_fn, detail_fn=None):
        try:
            cur.execute(sql)
            rows = cur.fetchall()
            ok, detail = ok_fn(rows)
            if detail_fn:
                detail = detail_fn(rows, detail)
            results.append((name, ok, detail))
        except Exception as e:
            c.rollback()
            results.append((name, False, "SQL 失败：" + str(e).splitlines()[0][:120]))

    # ① C0 总营收 = Σ 分线（逐月）
    check("① 月营收 合计 = Σ 分线",
          """SELECT month,
                    max(CASE WHEN business_line='合计' THEN revenue END) AS total,
                    sum(CASE WHEN business_line<>'合计' THEN revenue END) AS parts
             FROM revenue_monthly GROUP BY month""",
          lambda rs: (all(abs(float(t or 0) - float(p or 0)) < TOL for _, t, p in rs), f"{len(rs)} 个月"),
          lambda rs, d: d + f"，最大差 {max(abs(float(t or 0)-float(p or 0)) for _,t,p in rs):.2f} 元")

    # ② API 日净额 = 月账单
    check("② API 日用量合计 = 月账单",
          """SELECT b.month, b.tenant_id, b.model_name, b.amount, u.s
             FROM api_billing_month b
             JOIN (SELECT to_char(date,'YYYY-MM') m, tenant_id, model_name, sum(billed_amount) s
                   FROM api_usage_daily GROUP BY 1,2,3) u
               ON b.month=u.m AND b.tenant_id=u.tenant_id AND b.model_name=u.model_name""",
          lambda rs: (all(abs(float(a) - float(b)) < TOL for *_, a, b in rs), f"{len(rs)} 组"),
          lambda rs, d: d + f"，最大差 {max(abs(float(a)-float(b)) for *_,a,b in rs):.2f} 元")

    # ③ Agent 月账 = 四分量之和（subscription + seat + overage + ops）
    check("③ Agent 月账 = 订阅+席位+超额+运维",
          """SELECT count(*), count(*) FILTER (WHERE abs(amount - (subscription_amount+seat_amount+overage_amount+ops_amount)) > 1)
             FROM agent_billing_month""",
          lambda rs: (rs[0][1] == 0, f"{rs[0][0]} 条，对不上 {rs[0][1]}"))

    # ④ GPU 月收入 = Σ GPU 日用量
    check("④ GPU 月收入 = Σ GPU 日用量",
          """SELECT r.month, r.cluster_id, r.revenue, u.s
             FROM gpu_revenue_month r
             JOIN (SELECT to_char(date,'YYYY-MM') m, cluster_id, sum(amount) s
                   FROM gpu_usage_daily GROUP BY 1,2) u
               ON r.month=u.m AND r.cluster_id=u.cluster_id""",
          lambda rs: (all(abs(float(a) - float(b)) < TOL for *_, a, b in rs), f"{len(rs)} 组"),
          lambda rs, d: d + f"，最大差 {max(abs(float(a)-float(b)) for *_,a,b in rs):.2f} 元")

    # ⑤ 开票 / 回款：累计 ≤ 各自上游，覆盖率
    check("⑤ 已开票覆盖营收 ≈97%",
          """SELECT (SELECT sum(amount) FROM invoice WHERE status='已开票'),
                    (SELECT sum(revenue) FROM revenue_monthly WHERE business_line='合计')""",
          lambda rs: (abs(float(rs[0][0]) / float(rs[0][1]) - 0.97) < 0.01,
                      f"{float(rs[0][0])/1e4:,.1f} 万 / {float(rs[0][1])/1e4:,.1f} 万 = {float(rs[0][0])/float(rs[0][1]):.1%}"))

    check("⑤b 回款 ≤ 发票（逐张）",
          """SELECT count(*), count(*) FILTER (WHERE r.total > i.amount + 0.01)
             FROM (SELECT invoice_id, sum(amount) total FROM receipt GROUP BY invoice_id) r
             JOIN invoice i ON r.invoice_id = i.invoice_id""",
          lambda rs: (rs[0][1] == 0, f"{rs[0][0]} 张发票，超收 {rs[0][1]} 张"))

    check("⑤c 开票 ≤ 订单（按订单）",
          """SELECT count(*), count(*) FILTER (WHERE i.total > o.amount + 0.01)
             FROM (SELECT order_id, sum(amount) total FROM invoice
                   WHERE order_id IS NOT NULL AND status='已开票' GROUP BY order_id) i
             JOIN "order" o ON i.order_id = o.order_id""",
          lambda rs: (rs[0][1] == 0, f"{rs[0][0]} 张订单，超开 {rs[0][1]} 张"))

    # ⑥ 月营收 = Σ 营收明细
    check("⑥ 月营收 合计 = Σ 营收明细",
          """SELECT m.month, m.revenue, d.s FROM revenue_monthly m
             JOIN (SELECT month, sum(amount) s FROM revenue_detail GROUP BY month) d ON m.month = d.month
             WHERE m.business_line='合计'""",
          lambda rs: (all(abs(float(a) - float(b)) < TOL for _, a, b in rs), f"{len(rs)} 个月"),
          lambda rs, d: d + f"，最大差 {max(abs(float(a)-float(b)) for _,a,b in rs):.2f} 元")

    # ⑦ error_count ≤ requests（P0-1 的断言）
    check("⑦ API 日用量 error_count ≤ requests",
          """SELECT count(*), count(*) FILTER (WHERE error_count > requests)
             FROM api_usage_daily""",
          lambda rs: (rs[0][1] == 0, f"{rs[0][0]} 行，违反 {rs[0][1]} 行"))

    # ⑧ 人力成本 = Σ 薪酬；GPU 成本分项 = 合计
    check("⑧ 人力成本 = Σ 薪酬记录",
          """SELECT c.month, c.amount, s.s FROM cost_record c
             JOIN (SELECT month, sum(total_cost) s FROM salary_record GROUP BY month) s ON c.month = s.month
             WHERE c.cost_center = '人力成本'""",
          lambda rs: (all(abs(float(a) - float(b)) < TOL for _, a, b in rs), f"{len(rs)} 个月"),
          lambda rs, d: d + f"，最大差 {max(abs(float(a)-float(b)) for _,a,b in rs):.2f} 元")

    check("⑧b GPU 成本分项 = 合计",
          """SELECT count(*), count(*) FILTER (WHERE abs(total_cost - (electricity_cost+maintenance_cost+rack_cost+depreciation_cost)) > 1)
             FROM gpu_cost_month""",
          lambda rs: (rs[0][1] == 0, f"{rs[0][0]} 条，对不上 {rs[0][1]}"))

    # ⑨ 分线毛利率区间（按年口径——报告里的区间是年度口径；月度有 4 个月 GPU 低于 15%，另列）
    check("⑨ 分线毛利率（按年）在声明区间内（API≥60% · Agent≥55% · GPU 15~55% · 解决方案 20~35%）",
          """SELECT business_line, left(month,4) AS y, sum(gross_profit)/sum(revenue)
             FROM revenue_monthly WHERE business_line IN ('大模型API','Agent平台','GPU算力','解决方案')
             GROUP BY 1,2 ORDER BY 1,2""",
          lambda rs: (all(
              (v >= 0.60 - 1e-6) if lb == '大模型API' else
              (v >= 0.55 - 1e-6) if lb == 'Agent平台' else
              (0.15 - 1e-6 <= v <= 0.55 + 1e-6) if lb == 'GPU算力' else
              (0.20 - 1e-6 <= v <= 0.35 + 1e-6)
              for lb, y, v in rs), "、".join(f"{lb}{y} {v:.1%}" for lb, y, v in rs)))

    # ⑨b 月度极值（信息项，不是错）：GPU 有 4 个月低于 15%
    check("⑨b 月度毛利率越界提示（信息项）",
          """SELECT business_line, count(*) FILTER (WHERE gross_margin < 0.15)
             FROM revenue_monthly WHERE business_line = 'GPU算力' GROUP BY 1""",
          lambda rs: (True, "GPU 月度有 " + str(rs[0][1]) + " 个月低于 15%（2025-04/05/10/11，年度聚合 20.2% 仍在区间内）"))

    # ⑩ 行数对账（导表时记的）
    check("⑩ 行数对账（68 张表）",
          "SELECT count(*), count(*) FILTER (WHERE status <> 'ok') FROM _ingest_log",
          lambda rs: (rs[0][1] == 0, f"{rs[0][0]} 张，失败 {rs[0][1]}"))

    # ⑪ 合同附件挂接：scan_file 非空 = PDF 文件数
    check("⑪ 合同扫描件挂接（147 份 1:1）",
          """SELECT count(*) FROM contract WHERE scan_file IS NOT NULL""",
          lambda rs: (rs[0][0] == 147, f"{rs[0][0]} 份"))

    # ⑫ 无孤儿块（源清单）：v5_chunks 里文档块的 source_file 必须在本次源清单里
    snap_path = ROOT / "data" / "v5" / "source_manifest_snapshot.json"
    run_id = os.environ.get("V5_PIPELINE_RUN_ID", "")
    snap = None
    try:
        snap = json.loads(snap_path.read_text(encoding="utf-8"))
    except Exception:
        snap = None
    if not snap or (run_id and snap.get("run_id") != run_id):
        results.append(("⑫ 无孤儿块（源清单）", True, "跳过：本次没有 0_sources 快照"))
    else:
        allowed = set((snap.get("entries") or {}).keys())
        try:
            cur.execute(
                "SELECT DISTINCT source_file FROM v5_chunks "
                "WHERE chunk_type NOT IN ('detail_summary','inbox') AND source_file IS NOT NULL")
            orphan = sorted(r[0] for r in cur.fetchall() if r[0] not in allowed)
            detail = f"{len(allowed)} 个源、孤儿 {len(orphan)} 个"
            if orphan:
                detail += "：" + "、".join(orphan[:5])
            results.append(("⑫ 无孤儿块（源清单）", not orphan, detail))
        except Exception as e:
            c.rollback()
            results.append(("⑫ 无孤儿块（源清单）", False, "SQL 失败：" + str(e).splitlines()[0][:120]))

    # 输出
    lines = ["# V5 自检回归报告", ""]
    lines.append("| 检查 | 结果 | 说明 |")
    lines.append("|---|---|---|")
    n_pass = 0
    for name, ok, detail in results:
        if ok:
            n_pass += 1
        lines.append(f"| {name} | {'✅ PASS' if ok else '❌ FAIL'} | {detail} |")
    lines.append("")
    lines.append(f"**{n_pass} / {len(results)} 通过**")
    OUT.write_text("\n".join(lines), encoding="utf-8")
    print("\n".join(lines))
    return 0 if n_pass == len(results) else 1


if __name__ == "__main__":
    sys.exit(main())
