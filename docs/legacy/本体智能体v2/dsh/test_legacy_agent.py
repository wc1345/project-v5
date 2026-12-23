# -*- coding: utf-8 -*-
"""test_legacy_agent.py — 旧 agent（kg_agent.py）回归，生产已不使用


验收标准：
  1. 复合题通过率 ≥80%（答案内容比对图谱真值）；
  2. 3 步内解决率 ≥90%；
  3. trace 完整（工具/参数/行数/耗时），状态序列 PLAN…DECIDE；
  4. 取不到就拒答，不编造；越权由工具层拦截后拒答；
  5. 同一问题两次运行答案一致（KG_LLM_ENABLED=0 离线）。

用法：.\\.venv\\Scripts\\python.exe dsh\\test_agent.py
"""
import json
import os
import sqlite3
import sys

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
os.environ.setdefault("KG_DB", os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "data", "db", "ai_company_v2.db"))
os.environ["KG_LLM_ENABLED"] = "0"

from dsh.kg_agent import ask                      # noqa: E402
from dsh.kg_engine import fmt_money               # noqa: E402

DB = os.environ["KG_DB"]
_passed = _failed = 0


def check(name, ok, detail=""):
    global _passed, _failed
    if ok:
        _passed += 1
        print(f"  ✅ {name}" + (f"  {detail}" if detail else ""))
    else:
        _failed += 1
        print(f"  ❌ {name}  {detail}")


def sql(q, *p):
    con = sqlite3.connect(DB)
    try:
        return con.execute(q, p).fetchall()
    finally:
        con.close()


def answer_of(role, q):
    return ask(q, role)


def trace_ok(out):
    trace = out.get("trace")
    if not isinstance(trace, list) or len(trace) > 3:
        return False
    states = out.get("states") or []
    if not states or states[0] != "PLAN" or states[-1] != "DECIDE":
        return False
    seen = set()
    for rec in trace:
        if not {"step", "tool", "args", "rows", "ms"} <= set(rec):
            return False
        if not isinstance(rec["args"], dict) or rec["rows"] < 0 or rec["ms"] < 0:
            return False
        key = json.dumps({"tool": rec["tool"], "args": rec["args"]},
                         sort_keys=True, ensure_ascii=False)
        if key in seen:
            return False
        seen.add(key)
    return out.get("steps") == len(trace)


# ------------------------------------------------------------
# 1. 复合题（答案必须能对上图谱真值）
# ------------------------------------------------------------
print("\n=== 1. 复合题（慢路径）===")
CONTRACT_SUM = sql("SELECT SUM(CAST(json_extract(properties,'$.total_amount') AS REAL)) "
                   "FROM object_instance WHERE object_type='contract'")[0][0]
ORDER_SUM = sql("SELECT SUM(CAST(json_extract(properties,'$.total_amount') AS REAL)) "
                "FROM object_instance WHERE object_type='order'")[0][0]
TOP_TEAM = sql(
    "SELECT t.object_id, t.name FROM object_instance t "
    "JOIN object_instance d ON d.object_type='department' "
    "  AND d.object_id=json_extract(t.properties,'$.parent_dept') "
    "WHERE t.object_type='team' AND d.name LIKE '%研发中心%' "
    "ORDER BY (SELECT COUNT(*) FROM object_instance e WHERE e.object_type='employee' "
    "          AND json_extract(e.properties,'$.team_code')=t.object_id) DESC, "
    "t.object_id ASC LIMIT 1")[0]
TOP_MANAGERS = [r[0] for r in sql(
    "SELECT json_extract(e.properties,'$.name') AS n, COUNT(p.object_id) AS c "
    "FROM object_instance e LEFT JOIN object_instance p "
    "  ON p.object_type='project' "
    " AND json_extract(p.properties,'$.manager_emp')=e.object_id "
    "WHERE e.object_type='employee' AND json_extract(e.properties,'$.team_code')=? "
    "GROUP BY e.object_id "
    "HAVING c = (SELECT MAX(c2) FROM ("
    "  SELECT COUNT(p2.object_id) AS c2 FROM object_instance e2 LEFT JOIN object_instance p2 "
    "    ON p2.object_type='project' "
    "   AND json_extract(p2.properties,'$.manager_emp')=e2.object_id "
    "  WHERE e2.object_type='employee' "
    "    AND json_extract(e2.properties,'$.team_code')=? GROUP BY e2.object_id))",
    TOP_TEAM[0], TOP_TEAM[0])]

CASES = [
    ("boss", "字节跳动合同金额最大的对应项目",
     lambda a: "字节跳动" in a and "PRJ-" in a and "项目" in a, "客户→合同金额→项目"),
    ("boss", "研发中心人数最多团队里谁负责项目最多",
     lambda a: "研发中心" in a and TOP_TEAM[1] in a and "负责项目最多" in a
     and any(n and n in a for n in TOP_MANAGERS), f"3 步：部门→团队→成员项目数（{TOP_TEAM[1]}）"),
    ("sales", "客户合同总额超过订单总额",
     lambda a: fmt_money(CONTRACT_SUM) in a and fmt_money(ORDER_SUM) in a
     and fmt_money(abs(CONTRACT_SUM - ORDER_SUM)) in a and "差额" in a, "跨表聚合比较"),
    ("rd", "研发中心的员工参与过哪些项目",
     lambda a: "项目" in a and "PRJ-" in a, "部门→员工→任务→项目"),
    ("sales", "字节跳动的合同买了哪些产品",
     lambda a: "产品" in a and "PROD-" in a, "客户→订单→产品"),
]

compound_pass = 0
steps_ok = 0
for role, q, pred, note in CASES:
    out = answer_of(role, q)
    txt = out.get("answer") or ""
    ok = bool(out.get("success")) and pred(txt)
    compound_pass += ok
    steps_ok += bool(ok) and (out.get("steps") or 99) <= 3
    check(note, ok, f"steps={out.get('steps')} ms={out.get('elapsed_ms')}")
    check(f"  trace 完整/≤3 步：{note}", trace_ok(out),
          str([(t["tool"], t["rows"], t["ms"]) for t in out.get("trace") or []]))
    check(f"  路由为慢路径：{note}", (out.get("route") or {}).get("mode") == "slow")

rate = compound_pass / len(CASES)
print(f"  复合题通过率：{compound_pass}/{len(CASES)} = {rate:.0%}")
check("复合题通过率 ≥80%", rate >= 0.8)
print(f"  3 步内解决：{steps_ok}/{len(CASES)}")
check("3 步内解决率 ≥90%", steps_ok / len(CASES) >= 0.9)

# ------------------------------------------------------------
# 2. 快路径不被智能体抢走
# ------------------------------------------------------------
print("\n=== 2. 快/慢分流 ===")
out = answer_of("sales", "字节跳动的合同")
check("具名实体 + 单跳 → 快路径", (out.get("route") or {}).get("mode") == "fast"
      and out.get("steps") == 0, out.get("route", {}).get("reason", ""))
check("快路径答案正常", out.get("success") is True and "共 12 条" in (out.get("answer") or ""))

out = answer_of("boss", "员工最多的部门是哪个")
check("单表分组排名 → 快路径", (out.get("route") or {}).get("mode") == "fast"
      and "研发中心" in (out.get("answer") or ""))

out = answer_of("boss", "今年总营收多少")
check("无类型词但指标已声明 → 快路径", (out.get("route") or {}).get("mode") == "fast"
      and bool(out.get("success")) and "营收" in (out.get("answer") or "")
      and "亿" in (out.get("answer") or ""), (out.get("answer") or "")[:60])

# ------------------------------------------------------------
# 3. 拒答与越权（不编造）
# ------------------------------------------------------------
print("\n=== 3. 拒答 / 越权 ===")
out = answer_of("boss", "量子计算和曲率引擎的关系")
check("无法识别类型 → 拒答", out.get("refused") is True and out.get("success") is False
      and "不回答" in (out.get("answer") or ""), (out.get("answer") or "")[:40])

out = answer_of("sales", "研发中心人数最多团队里谁负责项目最多")
check("越权问题经工具层拦截后拒答", out.get("refused") is True and out.get("success") is False,
      str([(t["tool"], t.get("ok"), t.get("error")) for t in out.get("trace") or []])[:80])
check("越权 trace 记录工具错误", any(t.get("ok") is False for t in out.get("trace") or []))

# ------------------------------------------------------------
# 4. 慢路径演示样例（逐项校验：路由 / 步数 / 工具序列 / 关键数值）
# ------------------------------------------------------------
print("\n=== 4. 慢路径演示样例 ===")
TOP_TEAM_COUNT = sql(
    "SELECT COUNT(*) FROM object_instance e WHERE e.object_type='employee' "
    "AND json_extract(e.properties,'$.team_code')=?", TOP_TEAM[0])[0][0]
CUST_ID = "CUST-001"
CUST_CONTRACT_SUM = sql(
    "SELECT SUM(CAST(json_extract(o.properties,'$.total_amount') AS REAL)) "
    "FROM relation_instance ri JOIN object_instance o "
    "  ON o.object_type='contract' AND o.object_id=ri.from_id "
    "WHERE ri.relation_type='signed_with' AND ri.to_type='customer' AND ri.to_id=?",
    CUST_ID)[0][0]
CUST_PROJECTS = [r[0] for r in sql(
    "SELECT ri.from_id FROM relation_instance ri "
    "WHERE ri.relation_type='for' AND ri.from_type='project' "
    "  AND ri.to_type='customer' AND ri.to_id=?", CUST_ID)]


def tools_of(out):
    return [t["tool"] for t in out.get("trace") or []]


# 样例 1：部门 → 人数最多团队 → 成员项目数
out = answer_of("boss", "研发中心人数最多团队里谁负责项目最多")
txt = out.get("answer") or ""
check("样例1 路由=slow 且恰好 3 步",
      (out.get("route") or {}).get("mode") == "slow" and out.get("steps") == 3,
      f"steps={out.get('steps')}")
check("样例1 工具序列 = spec_query → search → spec_query",
      tools_of(out) == ["kg_spec_query", "kg_search", "kg_spec_query"], str(tools_of(out)))
check("样例1 团队与人数正确",
      TOP_TEAM[1] in txt and f"{TOP_TEAM_COUNT} 人" in txt, f"期望 {TOP_TEAM[1]} {TOP_TEAM_COUNT} 人")
check("样例1 负责人并列正确",
      "负责项目最多" in txt and all(n and n in txt for n in TOP_MANAGERS),
      f"期望 {TOP_MANAGERS}")

# 样例 2：跨表聚合比较（合同总额 vs 订单总额）
out = answer_of("sales", "客户合同总额超过订单总额")
txt = out.get("answer") or ""
check("样例2 路由=slow 且恰好 2 步",
      (out.get("route") or {}).get("mode") == "slow" and out.get("steps") == 2,
      f"steps={out.get('steps')}")
check("样例2 工具序列 = 两次 spec_query",
      tools_of(out) == ["kg_spec_query", "kg_spec_query"], str(tools_of(out)))
check("样例2 金额、差额与大小结论正确",
      fmt_money(CONTRACT_SUM) in txt and fmt_money(ORDER_SUM) in txt
      and fmt_money(abs(CONTRACT_SUM - ORDER_SUM)) in txt
      and "合同总额更高" in txt,
      txt.replace("\n", " | ")[:120])
check("样例2 按提问语序（合同在前、订单在后）",
      0 <= txt.find("合同总额") < txt.find("订单总额"))

# 样例 3：客户 → 合同金额汇总 + 对应项目
out = answer_of("boss", "字节跳动合同金额最大的对应项目")
txt = out.get("answer") or ""
check("样例3 路由=slow 且恰好 3 步",
      (out.get("route") or {}).get("mode") == "slow" and out.get("steps") == 3,
      f"steps={out.get('steps')}")
check("样例3 工具序列 = search → spec_query → walk",
      tools_of(out) == ["kg_search", "kg_spec_query", "kg_walk"], str(tools_of(out)))
check("样例3 合同金额合计正确",
      "字节跳动" in txt and fmt_money(CUST_CONTRACT_SUM) in txt,
      f"期望 {fmt_money(CUST_CONTRACT_SUM)}")
check("样例3 对应项目齐全",
      bool(CUST_PROJECTS) and all(pid in txt for pid in CUST_PROJECTS),
      f"期望 {CUST_PROJECTS}")

# 样例 4：sales 越权问研发团队项目 → 工具层拦截后拒答
out = answer_of("sales", "研发中心人数最多团队里谁负责项目最多")
trace = out.get("trace") or []
check("样例4 越权拒答且只尝试 1 步",
      out.get("refused") is True and out.get("success") is False and out.get("steps") == 1,
      f"steps={out.get('steps')}")
check("样例4 首个工具即被拦下（无权访问 employee）",
      tools_of(out) == ["kg_spec_query"] and trace
      and trace[0].get("ok") is False and "无权访问 employee" in (trace[0].get("error") or ""),
      str(trace[:1])[:120])

# ------------------------------------------------------------
# 5. 限定范围 + 排名（部门→项目预算 / 模型→实验 GPU 成本）
# ------------------------------------------------------------
print("\n=== 5. 限定范围排名 ===")
DEPT_ID = sql("SELECT object_id FROM object_instance WHERE object_type='department' "
              "AND name='研发中心'")[0][0]
DEPT_TOP3 = sql(
    "SELECT object_id, name, CAST(json_extract(properties,'$.budget') AS REAL) v "
    "FROM object_instance WHERE object_type='project' "
    "AND json_extract(properties,'$.owner_dept')=? "
    "ORDER BY v DESC LIMIT 3", DEPT_ID)
EXP_TOP = sql(
    "SELECT json_extract(u.properties,'$.experiment_code') e, "
    "SUM(CAST(json_extract(u.properties,'$.cost_amount') AS REAL)) c "
    "FROM object_instance u WHERE u.object_type='gpu_usage' "
    "AND json_extract(u.properties,'$.experiment_code') IN ("
    "  SELECT from_id FROM relation_instance WHERE relation_type='trains' "
    "  AND from_type='experiment' AND to_type='model' AND to_id IN ("
    "    SELECT object_id FROM object_instance WHERE object_type='model' "
    "    AND name LIKE '%DeepMind Pro%')) "
    "GROUP BY e ORDER BY c DESC LIMIT 1")[0]

out = answer_of("boss", "研发中心负责的项目里，预算最高的三个是哪些？")
txt = out.get("answer") or ""
check("部门→项目预算 Top3 路由=快路径且 0 步",
      (out.get("route") or {}).get("mode") == "fast" and out.get("steps") == 0,
      str(out.get("route")))
check("部门→项目预算 Top3 排名与金额正确",
      bool(DEPT_TOP3) and all(r[0] in txt and fmt_money(r[2]) in txt for r in DEPT_TOP3)
      and txt.find(DEPT_TOP3[0][0]) < txt.find(DEPT_TOP3[1][0]),
      txt.replace("\n", " | ")[:160])
check("部门→项目预算 Top3 不返回关联清单",
      "关联的项目" not in txt and "跳" not in txt)

out = answer_of("rd", "训练 DeepMind Pro 的实验里，GPU 成本最高的是哪个？")
txt = out.get("answer") or ""
check("模型→实验 GPU 成本 路由=快路径且 0 步",
      (out.get("route") or {}).get("mode") == "fast" and out.get("steps") == 0,
      str(out.get("route")))
check("模型→实验 GPU 成本 第一名与金额正确",
      bool(EXP_TOP) and EXP_TOP[0] in txt and fmt_money(EXP_TOP[1]) in txt,
      f"期望 {EXP_TOP[0]} {fmt_money(EXP_TOP[1])}")

# ------------------------------------------------------------
# 6. 确定性
# ------------------------------------------------------------
print("\n=== 6. 离线确定性 ===")
q = "客户合同总额超过订单总额"
a1 = (answer_of("sales", q).get("answer") or "").strip()
a2 = (answer_of("sales", q).get("answer") or "").strip()
check("同一问题两次运行答案一致", a1 == a2 and bool(a1))

print(f"\n结果：{_passed}/{_passed + _failed} 通过")
sys.exit(0 if _failed == 0 else 1)
