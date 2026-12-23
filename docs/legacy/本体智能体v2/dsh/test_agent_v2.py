# -*- coding: utf-8 -*-
"""test_agent_v2.py — 生产 agent（kg_agent_v2）复杂题回归

为什么单独一套：
    原来的 test_agent.py 测的是 kg_agent.py（旧慢路径，生产已不用），
    "智能体层全绿"其实没守住线上链路。这里把同一批复杂问题打到 v2：
      · 严格项：当前已答对的复杂题（≤3 步、答案含图谱真值）；
      · 基线项：尚未答好的多跳排名题，只报告不计失败（避免假装全绿）。

用法：python dsh/test_agent_v2.py
"""
import os
import sqlite3
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
os.environ.setdefault("KG_DB", str(ROOT / "data" / "db" / "ai_company_v2.db"))
os.environ.setdefault("KG_AUDIT", "0")
os.environ["KG_LLM_ENABLED"] = "0"

from dsh.kg_agent_v2 import ask  # noqa: E402
from dsh.kg_engine import fmt_money  # noqa: E402

DB = os.environ["KG_DB"]
PASS, FAIL, WARN = "✅", "❌", "⚠️"
strict, baseline = [], []


def check(name, ok, detail=""):
    strict.append((name, ok))
    print(f"  {PASS if ok else FAIL} {name}" + ("" if ok else f"   ← {detail}"))


def note(name, ok, detail=""):
    baseline.append((name, ok))
    print(f"  {WARN if not ok else PASS} {name}（基线，不阻断）" + ("" if ok else f"   ← {detail}"))


def sql(q: str, *p):
    con = sqlite3.connect(DB)
    try:
        return con.execute(q, p).fetchall()
    finally:
        con.close()


def ask_v2(role: str, q: str) -> dict:
    return ask(q, role)


CONTRACT_SUM = sql("SELECT SUM(CAST(json_extract(properties,'$.total_amount') AS REAL)) "
                   "FROM object_instance WHERE object_type='contract'")[0][0]
ORDER_SUM = sql("SELECT SUM(CAST(json_extract(properties,'$.total_amount') AS REAL)) "
                "FROM object_instance WHERE object_type='order'")[0][0]

print("\n=== 1. 复合题（v2 生产链路）===")
CASES = [
    ("boss", "字节跳动合同金额最大的对应项目",
     lambda a: "项目" in a and "PRJ-" in a, "客户→合同金额→项目"),
    ("sales", "客户合同总额超过订单总额",
     lambda a: fmt_money(CONTRACT_SUM) in a and fmt_money(ORDER_SUM) in a
     and fmt_money(abs(CONTRACT_SUM - ORDER_SUM)) in a and "差额" in a, "跨表聚合比较"),
    ("rd", "研发中心的员工参与过哪些项目",
     lambda a: "项目" in a and "PRJ-" in a, "部门→员工→项目"),
    ("sales", "字节跳动的合同买了哪些产品",
     lambda a: "产品" in a and "PROD-" in a, "客户→订单→产品"),
]
for role, q, pred, note_txt in CASES:
    out = ask_v2(role, q)
    txt = out.get("answer") or ""
    ok = (not out.get("refused")) and pred(txt) and (out.get("steps") or 0) <= 3
    check(f"{note_txt}：{q}", ok, (txt or "")[:120].replace("\n", " | "))
    check(f"{note_txt}：trace 完整且 ≤3 步",
          bool(out.get("trace")) and (out.get("steps") or 0) <= 3,
          str(out.get("trace"))[:100])

print("\n=== 2. 边界（不编造 / 越权）===")
out = ask_v2("boss", "量子计算和曲率引擎的关系")
check("无法识别类型 → 拒答", bool(out.get("refused")), (out.get("answer") or "")[:50])
out = ask_v2("sales", "员工薪资")
check("越权 → 明确拒绝或提示无权",
      bool(out.get("refused")) or bool(out.get("denied"))
      or "无权" in (out.get("answer") or ""), (out.get("answer") or "")[:50])

a1 = (ask_v2("sales", "客户合同总额超过订单总额").get("answer") or "").strip()
a2 = (ask_v2("sales", "客户合同总额超过订单总额").get("answer") or "").strip()
check("离线确定性（同题两次一致）", bool(a1) and a1 == a2, f"{a1[:30]} vs {a2[:30]}")

print("\n=== 3. 已知缺口基线 ===")
out = ask_v2("boss", "研发中心人数最多团队里谁负责项目最多")
txt = out.get("answer") or ""
note("多跳排名（部门→人数最多团队→负责人项目数）",
     ("工程效能组" in txt and ("许华" in txt or "常芳" in txt)),
     (txt or "")[:120].replace("\n", " | "))

passed = sum(1 for _, ok in strict if ok)
print(f"\n结果：{passed}/{len(strict)} 通过")
if baseline:
    b_ok = sum(1 for _, ok in baseline if ok)
    print(f"基线项：{b_ok}/{len(baseline)} 通过（不阻断，用于量化改进）")
sys.exit(0 if passed == len(strict) else 1)
