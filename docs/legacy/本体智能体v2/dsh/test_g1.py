# -*- coding: utf-8 -*-
"""test_g1.py — 语料增量门禁。

20 题只有文档能答（原因类）：
  1. 图谱单独作答命中 must 关键词的比例 ≤10%；
  2. 混合检索 Recall@5 ≥80%；
  3. agent 回答命中 must 关键词的比例（参考，≥70%）。
"""
import json
import os
import sys
from pathlib import Path

import yaml

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
os.environ.setdefault("KG_DB", str(ROOT / "data" / "db" / "ai_company_v2.db"))
os.environ["KG_LLM_ENABLED"] = "0"

from dsh.kg_agent_v2 import ask          # noqa: E402
from dsh.kg_rag import search_docs      # noqa: E402
from dsh.kg_tools import call_tool      # noqa: E402

GOLD = ROOT / "data" / "raw" / "docs" / "g1_gold.yaml"
REPORT = ROOT / "data" / "build" / "g1_report.json"

PASS, FAIL = "✅", "❌"
results = []
details = []


def check(name, ok, detail=""):
    results.append((name, ok, detail))
    print(f"  {PASS if ok else FAIL} {name}" + ("" if ok else f"   ← {detail}"))


def hit(answer: str, must: list[str]) -> bool:
    need = min(2, len(must)) if must else 1
    return sum(1 for k in must if k in answer) >= need


items = (yaml.safe_load(GOLD.read_text(encoding="utf-8")) or {}).get("items") or []
print(f"G1 gold: {len(items)} 题\n")

graph_hits = retrieval_hits = agent_hits = 0
for it in items:
    q, role, gold, must = it["question"], it.get("role", "boss"), it["gold_doc"], it["must"]
    g = call_tool("kg_answer", {"role": role, "question": q})
    g_ans = (g or {}).get("answer") or ""
    g_hit = hit(g_ans, must)

    r = search_docs(role, q, 5)
    docs = [x.get("doc_id") for x in r.get("items") or []]
    r_hit = gold in docs

    a = ask(q, role)
    a_ans = (a.get("answer") or "")
    a_hit = hit(a_ans, must)

    graph_hits += int(g_hit)
    retrieval_hits += int(r_hit)
    agent_hits += int(a_hit)
    details.append({
        "id": it["id"], "question": q, "gold_doc": gold, "must": must,
        "graph_hit": g_hit, "graph_answer": g_ans[:160],
        "retrieval_hit": r_hit, "retrieved_docs": docs,
        "agent_hit": a_hit, "agent_answer": a_ans[:200],
        "plan": (a.get("route") or {}).get("plan"),
    })

n = len(items)
graph_rate = graph_hits / n
recall5 = retrieval_hits / n
agent_rate = agent_hits / n

print("=== 1. 图谱单独作答 ===")
check(f"图谱命中率 ≤10%（实际 {graph_hits}/{n}）", graph_rate <= 0.10, f"{graph_rate:.0%}")
print("\n=== 2. 混合检索 ===")
check(f"Recall@5 ≥80%（实际 {retrieval_hits}/{n}）", recall5 >= 0.80, f"{recall5:.0%}")
print("\n=== 3. agent 回答（参考）===")
check(f"agent 命中率 ≥70%（实际 {agent_hits}/{n}）", agent_rate >= 0.70, f"{agent_rate:.0%}")

print("\n=== 失败样例 ===")
for d in details:
    if not d["retrieval_hit"]:
        print(f"  ❌ {d['id']} {d['question']}")
        print(f"     gold={d['gold_doc']} got={d['retrieved_docs']} must={d['must']}")
    elif not d["agent_hit"]:
        print(f"  ⚠️ {d['id']} 检索命中但 agent 未含关键词：{d['agent_answer'][:100]}")

REPORT.parent.mkdir(parents=True, exist_ok=True)
REPORT.write_text(json.dumps({
    "count": n,
    "graph_hit_rate": graph_rate,
    "recall5": recall5,
    "agent_hit_rate": agent_rate,
    "details": details,
}, ensure_ascii=False, indent=2), encoding="utf-8")
print(f"\nreport -> {REPORT}")

passed = sum(1 for _, ok, _ in results if ok)
print(f"\n结果：{passed}/{len(results)} 通过")
sys.exit(0 if passed == len(results) else 1)
