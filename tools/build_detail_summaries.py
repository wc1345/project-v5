# -*- coding: utf-8 -*-
"""阶段 7a：明细进向量——按「月 × 对象」生成摘要块（不是逐行）。

明细 6 张表共 63,126 行，一行一条进向量没必要也没法用。
折成 1,847 条摘要：月 × 租户 / 月 × 集群 / 月 × 客户 / 月 × 项目 / 月 × 部门。
摘要里带具体数字，所以「某个租户的量级」这类问题向量能答；
要精确到某天，还是回 PG 查。

写入 v5_chunks（chunk_type=detail_summary），另外给薪酬块打 permission='hr' 标记。
"""
import os
import sys

os.environ.setdefault("HF_HUB_OFFLINE", "1")
os.environ.setdefault("TRANSFORMERS_OFFLINE", "1")

from pathlib import Path
import psycopg2
from psycopg2.extras import execute_values

DB = "v5"
BATCH = 16
ROOT = Path(__file__).resolve().parent.parent
_LM = ROOT / "models" / "bge-m3"
MODEL = os.environ.get("V5_EMBED_MODEL_PATH") or (str(_LM) if (_LM / "config.json").exists() else "BAAI/bge-m3")


def _detail_permission(table: str) -> str:
    """明细摘要块的 permission 标签（和 apply_permissions_v5.doc_permission 一致）。"""
    return {
        "salary": "hr", "attendance": "hr",
        "api": "rd", "app": "rd", "gpu": "rd", "test_run": "rd",
    }.get(table, "internal")


def fmt_int(x):
    return f"{int(x or 0):,}"


def fmt_money(x):
    return f"{float(x or 0):,.2f}"


SQL = {
    "api": """
        SELECT to_char(u.date,'YYYY-MM') AS period, u.tenant_id,
               t.customer_name, count(DISTINCT u.date) AS days,
               sum(u.requests), sum(u.tokens_in), sum(u.tokens_out), sum(u.error_count),
               avg(u.p95_latency_ms), sum(u.billed_amount),
               (array_agg(u.billing_mode))[1]
        FROM api_usage_daily u LEFT JOIN api_tenant t ON u.tenant_id = t.tenant_id
        GROUP BY 1,2,3 ORDER BY 1,2
    """,
    "gpu": """
        SELECT to_char(date,'YYYY-MM') AS period, cluster_id,
               count(DISTINCT date) AS days, sum(cards), sum(card_hours), sum(utilized_hours),
               sum(amount), avg(utilization_rate)
        FROM gpu_usage_daily GROUP BY 1,2 ORDER BY 1,2
    """,
    "app": """
        SELECT to_char(date,'YYYY-MM') AS period, customer_name,
               sum(runs), sum(success_runs), sum(error_runs), sum(llm_tokens),
               avg(avg_latency_ms), count(DISTINCT date) AS days
        FROM app_usage_daily GROUP BY 1,2 ORDER BY 1,2
    """,
    "test_run": """
        SELECT to_char(run_date,'YYYY-MM') AS period, project_id, count(*),
               count(*) FILTER (WHERE result='通过'),
               count(*) FILTER (WHERE result='失败'),
               count(*) FILTER (WHERE result='阻塞'),
               avg(duration_sec)
        FROM test_run GROUP BY 1,2 ORDER BY 1,2
    """,
    "salary": """
        SELECT month AS period, department, count(*), sum(total_cost),
               avg(total_cost), sum(base_salary), sum(performance_bonus)
        FROM salary_record GROUP BY 1,2 ORDER BY 1,2
    """,
    "attendance": """
        SELECT a.month AS period, e.department, count(*),
               avg(a.work_days), sum(a.late_count), sum(a.leave_days),
               sum(a.overtime_hours), sum(a.absent_days)
        FROM attendance_monthly a JOIN employee e ON a.employee_id = e.employee_id
        GROUP BY 1,2 ORDER BY 1,2
    """,
}


def make_text(table, r):
    if table == "api":
        period, tenant, cust, days, req, tin, tout, err, p95, amt, mode = r
        rate = (err / req) if req else 0
        return (f"{period} · 租户 {tenant}（{cust}）API 用量：{days} 天，请求 {fmt_int(req)} 次，"
                f"输入 {fmt_int(tin)} tokens、输出 {fmt_int(tout)} tokens，错误 {fmt_int(err)} 次"
                f"（{rate:.2%}），P95 时延 {fmt_int(p95)} ms，计费 {fmt_money(amt)} 元（{mode}）")
    if table == "gpu":
        period, cluster, days, cards, ch, uh, amt, util = r
        return (f"{period} · 集群 {cluster} 的 GPU 卡时：{days} 天，{fmt_int(cards)} 卡，卡时 {fmt_int(ch)} 小时，"
                f"已用 {fmt_int(uh)} 小时，平均利用率 {(util or 0):.1%}，金额 {fmt_money(amt)} 元")
    if table == "app":
        period, cust, runs, ok, bad, tok, lat, days = r
        rate = (ok / runs) if runs else 0
        return (f"{period} · 客户 {cust} 的 Agent 应用用量：{days} 天，运行 {fmt_int(runs)} 次，"
                f"成功 {fmt_int(ok)}、失败 {fmt_int(bad)}（成功率 {rate:.1%}），"
                f"LLM tokens {fmt_int(tok)}，平均时延 {fmt_int(lat)} ms")
    if table == "test_run":
        period, proj, n, ok, bad, blk, dur = r
        return (f"{period} · 项目 {proj} 的测试执行：{fmt_int(n)} 次，通过 {fmt_int(ok)}、失败 {fmt_int(bad)}、"
                f"阻塞 {fmt_int(blk)}，平均耗时 {(dur or 0):.1f} 秒")
    if table == "salary":
        period, dept, n, total, avg, base, bonus = r
        return (f"{period} · {dept} 的薪酬：{n} 人，成本合计 {fmt_money(total)} 元，人均 {fmt_money(avg)} 元"
                f"（基本工资合计 {fmt_money(base)}、绩效合计 {fmt_money(bonus)}）")
    if table == "attendance":
        period, dept, n, wd, late, leave, ot, absent = r
        return (f"{period} · {dept} 的出勤：{n} 人，人均出勤 {(wd or 0):.1f} 天，迟到 {fmt_int(late)} 次，"
                f"请假 {fmt_int(leave)} 天，加班 {fmt_int(ot)} 小时，缺勤 {fmt_int(absent)} 天")
    return str(r)


def main():
    conn = psycopg2.connect(dbname=DB, user="postgres", host="127.0.0.1")
    cur = conn.cursor()
    cur.execute("ALTER TABLE v5_chunks ADD COLUMN IF NOT EXISTS permission text")
    conn.commit()

    chunks = []
    for table, sql in SQL.items():
        cur.execute(sql)
        rows = cur.fetchall()
        for r in rows:
            text = make_text(table, r)
            obj = str(r[1]) if table != "salary" else str(r[1])
            chunks.append({
                "chunk_id": f"detail:{table}:{r[0]}:{obj}",
                "doc_id": f"detail/{table}",
                "chunk_type": "detail_summary",
                "heading": f"{table} · {r[0]} · {obj}",
                "text": text,
                "source_file": f"PG:v5.{table}",
                "doc_date": str(r[0]),
                "doc_type": "detail",
                "permission": _detail_permission(table),
            })
        print(f"  {table}: {len(rows)} 条")

    print(f"共 {len(chunks)} 条摘要，开始编码…")
    import torch
    from transformers import AutoModel, AutoTokenizer
    tok = AutoTokenizer.from_pretrained(MODEL, local_files_only=True)
    dev = "cuda" if torch.cuda.is_available() else "cpu"
    model = AutoModel.from_pretrained(MODEL, local_files_only=True).to(dev).eval()
    vecs = []
    with torch.no_grad():
        for i in range(0, len(chunks), BATCH):
            batch = [c["text"] for c in chunks[i:i + BATCH]]
            enc = tok(batch, padding=True, truncation=True, max_length=512, return_tensors="pt").to(dev)
            v = model(**enc).last_hidden_state[:, 0]
            v = torch.nn.functional.normalize(v, p=2, dim=1)
            vecs.extend(v.tolist())
            if (i // BATCH) % 20 == 0:
                print(f"  {min(i+BATCH,len(chunks))}/{len(chunks)}", flush=True)

    rows = []
    for c, v in zip(chunks, vecs):
        rows.append((c["chunk_id"], c["doc_id"], c["chunk_type"], c["heading"], c["text"],
                     c["source_file"], None, None, [], c["doc_date"], c["doc_type"],
                     "[" + ",".join(f"{x:.6f}" for x in v) + "]", c["permission"]))
    cur.execute("DELETE FROM v5_chunks WHERE chunk_type = 'detail_summary'")
    execute_values(cur, """INSERT INTO v5_chunks
        (chunk_id, doc_id, chunk_type, heading, text, source_file, line_start, line_end,
         entities, doc_date, doc_type, vec, permission) VALUES %s""", rows, page_size=200)
    conn.commit()
    cur.execute("SELECT chunk_type, count(*) FROM v5_chunks GROUP BY 1 ORDER BY 2 DESC")
    print("入库后：", cur.fetchall())
    conn.close()


if __name__ == "__main__":
    sys.exit(main())
