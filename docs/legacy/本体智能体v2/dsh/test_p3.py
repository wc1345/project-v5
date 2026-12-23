# -*- coding: utf-8 -*-
"""test_p3.py — P3 契约：语义层 30+ 类、7 工具、agent 默认入口。

验收：
  1. SEMANTIC ≥30 类，新增类型可编译、可对真值 SQL；
  2. kg_enumerate / kg_text_search / kg_cite 可用且权限正确；
  3. /api/qa/ask 走 agent，不再是规则引擎直连；
  4. 新工具参数校验拒绝非法输入。
"""
import os
import sqlite3
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
os.environ.setdefault("KG_DB", str(ROOT / "data" / "db" / "ai_company_v2.db"))
os.environ["KG_LLM_ENABLED"] = "0"

from dsh.kg_config import perm_clause                      # noqa: E402
from dsh.kg_spec import SEMANTIC, run                      # noqa: E402
from dsh.kg_tools import TOOLS, call_tool, validate_args   # noqa: E402
from dsh import main as M                                  # noqa: E402

DB = os.environ["KG_DB"]
con = sqlite3.connect(DB)
con.row_factory = sqlite3.Row

PASS, FAIL = "✅", "❌"
results = []


def check(name, ok, detail=""):
    results.append((name, ok, detail))
    print(f"  {PASS if ok else FAIL} {name}" + ("" if ok else f"   ← {detail}"))


def truth_scalar(role, otype, expr):
    clause, cp = perm_clause(role, alias="t")
    sql = (f"SELECT {expr} AS value FROM object_instance t "
           f"WHERE t.object_type=? AND {clause}")
    row = con.execute(sql, (otype, *cp)).fetchone()
    return row["value"] if row else None


def truth_group(role, otype, expr):
    clause, cp = perm_clause(role, alias="t")
    sql = (f"SELECT {expr} AS grp, COUNT(*) AS value FROM object_instance t "
           f"WHERE t.object_type=? AND {clause} GROUP BY grp")
    return {r["grp"]: r["value"] for r in con.execute(sql, (otype, *cp)).fetchall()}


print("\n=== 1. 语义层扩展 ===")
check("SEMANTIC ≥ 30 类", len(SEMANTIC) >= 30, str(len(SEMANTIC)))
for t in ("customer_risk", "lead", "opportunity", "proposal", "invoice", "receipt",
          "salary_record", "attendance_monthly", "budget", "cost_record",
          "dataset", "model_version", "model_perf", "task", "deploy_record", "doc"):
    check(f"{t} 已声明", t in SEMANTIC)

rows = run({"object_type": "customer_risk", "agg": "count", "group_by": "severity"}, "sales")
truth = truth_group("sales", "customer_risk", "json_extract(t.properties,'$.severity')")
check("customer_risk 按严重度分组对真值",
      {r["grp"]: r["value"] for r in rows} == truth,
      f"{rows} vs {truth}")

for t, measure, role in (("lead", "estimated_value", "sales"),
                         ("invoice", "amount", "sales"),
                         ("task", "story_point", "rd")):
    got = run({"object_type": t, "agg": "sum", "measure": measure}, role)
    want = truth_scalar(role, t, f"SUM(CAST(json_extract(t.properties,'$.{measure}') AS REAL))")
    ok = got and want is not None and abs(float(got[0]["value"]) - float(want)) < 1
    check(f"{t}.{measure} 合计对真值", ok, f"{got} vs {want}")

print("\n=== 2. 新工具 ===")
check("工具总数 8", len(TOOLS) == 8, str([t["name"] for t in TOOLS]))

r = call_tool("kg_enumerate", {"role": "sales", "object_type": "customer_risk",
                               "dimension": "severity", "limit": 20})
check("kg_enumerate 可用", not r.get("error") and r.get("values"),
      str(r)[:120])
check("kg_enumerate 分组计数求和正确",
      sum(v["count"] for v in r.get("values") or []) ==
      con.execute("SELECT COUNT(*) FROM object_instance WHERE object_type='customer_risk'").fetchone()[0],
      str(r.get("values")))

r = call_tool("kg_enumerate", {"role": "admin", "object_type": "employee",
                               "dimension": "dept_code", "limit": 10})
check("kg_enumerate 编码维度给中文名",
      bool(r.get("values")) and all(not str(v.get("label", "")).startswith("DEP-")
                                    for v in r["values"]),
      str(r.get("values"))[:120])

r = call_tool("kg_enumerate", {"role": "sales", "object_type": "salary_record"})
check("kg_enumerate 越权拦截", bool(r.get("error")), str(r))

r = call_tool("kg_text_search", {"role": "sales", "query": "字节跳动", "top_k": 5})
check("kg_text_search 命中客户",
      not r.get("error") and any(i["object_type"] == "customer" for i in r.get("items") or []),
      str(r.get("items"))[:120])
check("kg_text_search 带自述", "命中" in (r.get("note") or ""), str(r.get("note")))

r = call_tool("kg_text_search", {"role": "sales", "query": "SAL-", "top_k": 10})
check("kg_text_search 不返回越权类型",
      not any(i.get("object_type") in ("salary_record", "model", "gpu_pool")
              for i in r.get("items") or []),
      str([i.get("object_type") for i in r.get("items") or []]))

r = call_tool("kg_cite", {"role": "sales", "ids": ["CUST-001"]})
check("kg_cite 返回对象引用",
      bool(r.get("citations")) and r["citations"][0]["object_type"] == "customer",
      str(r)[:120])
r = call_tool("kg_cite", {"role": "sales", "ids": ["SAL-0000001"]})
check("kg_cite 越权对象被挡", not r.get("citations") and r.get("blocked") == 1,
      str(r)[:120])

print("\n=== 3. 参数校验与 agent 入口 ===")
check("kg_enumerate 缺 object_type 被拒",
      bool(validate_args("kg_enumerate", {"role": "boss"})))
check("kg_text_search top_k 越界被拒",
      bool(validate_args("kg_text_search", {"role": "boss", "query": "x", "top_k": 99})))
check("kg_cite ids 非数组被拒",
      bool(validate_args("kg_cite", {"role": "boss", "ids": "CUST-001"})))

out = M.qa_ask(M.QARequest(question="字节跳动的合同"),
               {"role": "sales", "username": "t", "name": "t"})
check("/api/qa/ask 走 agent", out.get("entry") == "agent", str(out.get("entry")))
check("agent 回答正常", "字节跳动" in (out.get("answer") or ""),
      (out.get("answer") or "")[:80])
check("agent 路由为工具编排", (out.get("route") or {}).get("mode") == "agent",
      str(out.get("route")))
check("agent 走 named_walk 工具链",
      [t.get("tool") for t in out.get("trace") or []][:2] == ["kg_search", "kg_walk"],
      str([t.get("tool") for t in out.get("trace") or []]))

con.close()
passed = sum(1 for _, ok, _ in results if ok)
print(f"\n结果：{passed}/{len(results)} 通过")
sys.exit(0 if passed == len(results) else 1)
