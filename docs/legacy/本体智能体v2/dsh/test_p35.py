# -*- coding: utf-8 -*-
"""test_p35.py — P3.5 agent 主选工具契约。"""
import os
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
os.environ.setdefault("KG_DB", str(ROOT / "data" / "db" / "ai_company_v2.db"))
os.environ["KG_LLM_ENABLED"] = "0"

from dsh.kg_agent_v2 import ask                     # noqa: E402
from dsh.kg_session import session_history, session_push  # noqa: E402

PASS, FAIL = "✅", "❌"
results = []


def check(name, ok, detail=""):
    results.append((name, ok, detail))
    print(f"  {PASS if ok else FAIL} {name}" + ("" if ok else f"   ← {detail}"))


def tools_of(out):
    return [t.get("tool") for t in out.get("trace") or []]


print("\n=== 1. 工具优先 ===")
out = ask("Q3利润多少", "boss")
check("数值题走 spec", (out.get("route") or {}).get("plan") == "spec", str(out.get("route")))
check("数值题工具是 kg_spec_query", tools_of(out)[:1] == ["kg_spec_query"], str(tools_of(out)))
check("数值题答案含利润", "利润" in (out.get("answer") or ""), (out.get("answer") or "")[:60])

out = ask("Bug 状态分布", "rd")
check("分组题走 spec", (out.get("route") or {}).get("plan") == "spec", str(out.get("route")))
check("分组题答案含状态", "状态" in (out.get("answer") or ""), (out.get("answer") or "")[:60])

out = ask("字节跳动的合同", "sales")
check("具名实体走 named_walk", (out.get("route") or {}).get("plan") == "named_walk",
      str(out.get("route")))
check("具名实体工具链 search→walk", tools_of(out)[:2] == ["kg_search", "kg_walk"],
      str(tools_of(out)))
check("具名实体答案含名称", "字节跳动" in (out.get("answer") or ""),
      (out.get("answer") or "")[:60])
check("parsed_entities 有具名实体",
      any(e.get("kind") == "named" for e in out.get("parsed_entities") or []),
      str(out.get("parsed_entities")))

out = ask("有哪些部门", "boss")
check("枚举题走 enumerate", (out.get("route") or {}).get("plan") == "enumerate",
      str(out.get("route")))
check("枚举题工具是 kg_enumerate", tools_of(out)[:1] == ["kg_enumerate"], str(tools_of(out)))
check("枚举题答案含部门", "部门" in (out.get("answer") or ""), (out.get("answer") or "")[:60])

out = ask("合同金额超过1000万的有哪些", "sales")
check("复杂阈值题走兜底工具", (out.get("route") or {}).get("plan") == "engine_fallback",
      str(out.get("route")))
check("兜底也走 kg_answer", tools_of(out)[:1] == ["kg_answer"], str(tools_of(out)))

print("\n=== 2. 边界 ===")
out = ask("你好", "boss")
check("无类型闲聊拒答", (out.get("route") or {}).get("mode") == "reject",
      str(out.get("route")))
out = ask("员工薪资", "sales")
check("越权被拒或明确提示", out.get("refused") or "无权" in (out.get("answer") or ""),
      (out.get("answer") or "")[:60])

for q, role in (("Q3利润多少", "boss"), ("字节跳动的合同", "sales"),
                ("Bug 状态分布", "rd"), ("合同金额超过1000万的有哪些", "sales")):
    out = ask(q, role)
    check(f"{q} ≤3 步", (out.get("steps") or 0) <= 3, str(out.get("steps")))
    check(f"{q} trace 有 note", all("note" in t for t in out.get("trace") or []),
          str(out.get("trace")))

print("\n=== 3. 多轮与确定性 ===")
o1 = ask("字节跳动", "sales")
session_push("p35", "字节跳动", o1.get("answer", ""), o1.get("parsed_entities"))
o2 = ask("它的合同呢", "sales", session_history("p35"))
check("多轮代词解析", "字节跳动" in (o2.get("answer") or ""), (o2.get("answer") or "")[:60])
check("多轮走 named_walk", (o2.get("route") or {}).get("plan") == "named_walk",
      str(o2.get("route")))

a1 = (ask("Q3利润多少", "boss").get("answer") or "").strip()
a2 = (ask("Q3利润多少", "boss").get("answer") or "").strip()
check("离线确定性", a1 == a2, f"{a1[:30]} vs {a2[:30]}")

print("\n=== 4. 维度取值过滤 / 对象 ID 直查 ===")
import sqlite3  # noqa: E402

DB = os.environ["KG_DB"]


def _count(sql: str) -> int:
    con = sqlite3.connect(DB)
    try:
        return con.execute(sql).fetchone()[0]
    finally:
        con.close()


trial = _count("SELECT COUNT(*) FROM object_instance WHERE object_type='contract' "
               "AND json_extract(properties,'$.cont_type')='试用合同'")
allc = _count("SELECT COUNT(*) FROM object_instance WHERE object_type='contract'")

out = ask("试用合同有几个", "sales")
check("试用合同计数按 cont_type 过滤", f"共 {trial} 条" in (out.get("answer") or ""),
      (out.get("answer") or "")[:80])
check("试用合同计数不等于全量", f"共 {allc} 条" not in (out.get("answer") or ""),
      (out.get("answer") or "")[:80])

out = ask("试用合同有哪些", "sales")
txt = out.get("answer") or ""
check("试用合同枚举走 kg_enumerate", tools_of(out)[:1] == ["kg_enumerate"], str(tools_of(out)))
en_args = ((out.get("trace") or [{}])[0].get("args") or {})
check("枚举参数带 cont_type 过滤",
      en_args.get("filters") == [{"field": "cont_type", "op": "eq", "value": "试用合同"}],
      str(en_args))
check("枚举总数=过滤后总数（不是 LIMIT 50）", f"共 {trial} 个" in txt, txt[:90])
check("枚举展示的是试用合同标题", "试用合同" in txt, txt[:90])

out = ask("HT-0001", "sales")
txt = out.get("answer") or ""
check("对象 ID 直查走 lookup", (out.get("route") or {}).get("plan") == "lookup",
      str(out.get("route")))
check("ID 直查返回对象字段",
      "HT-0001" in txt and "试用合同" in txt and "金额" in txt, txt[:110])

out = ask("DEP-004", "boss")
check("主数据 ID 也能直查（name 是中文）", "研发中心" in (out.get("answer") or ""),
      (out.get("answer") or "")[:80])

out = ask("HT-9999", "sales")
check("不存在的 ID 拒答不编造", bool(out.get("refused")), (out.get("answer") or "")[:60])

out = ask("合同有几个", "sales")
check("全量合同计数不受过滤影响", f"共 {allc} 条" in (out.get("answer") or ""),
      (out.get("answer") or "")[:80])

print("\n=== 5. 取数问法不被文档劫持 ===")
out = ask("王超的薪资怎么样", "boss")
check("不存在的员工薪资不走文档",
      (out.get("route") or {}).get("plan") != "text_docs" and not (out.get("citations") or []),
      str(out.get("route")))
check("明确说明没有该员工 / 无法给出",
      any(w in (out.get("answer") or "") for w in ("没有名为", "无法", "没有找到")),
      (out.get("answer") or "")[:60])

out = ask("于杰的薪资怎么样", "boss")
check("现有员工薪资走关系链", (out.get("route") or {}).get("plan") == "named_walk",
      str(out.get("route")))
check("薪资题工具链 search→walk",
      tools_of(out)[:2] == ["kg_search", "kg_walk"], str(tools_of(out)))

out = ask("采购流程怎么走", "boss")
check("真正的流程问题仍走文档", (out.get("route") or {}).get("plan") == "text_docs",
      str(out.get("route")))

passed = sum(1 for _, ok, _ in results if ok)
print(f"\n结果：{passed}/{len(results)} 通过")
sys.exit(0 if passed == len(results) else 1)
