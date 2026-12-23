# -*- coding: utf-8 -*-
"""test_acceptance.py — 验收集冒烟（每类抽 4 题，共 20 题）。

完整 220 题与门禁在 tools/eval_acceptance.py；这里只守住
"gold 结构没坏 + 五类各有一条能答对" 的最低契约，避免每次回归太慢。
"""
import os
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
os.environ.setdefault("KG_DB", str(ROOT / "data" / "db" / "ai_company_v2.db"))
os.environ.setdefault("KG_LLM_ENABLED", "0")
os.environ.setdefault("KG_LLM_SYNTH", "0")
os.environ.setdefault("KG_VECTOR", "0")
os.environ.setdefault("KG_AUDIT", "0")

import yaml  # noqa: E402

from dsh.kg_agent_v2 import ask  # noqa: E402
from tools.eval_acceptance import check_item  # noqa: E402

GOLD = ROOT / "data" / "raw" / "eval" / "acceptance_gold.yaml"
PASS, FAIL = "✅", "❌"
results = []


def check(name, ok, detail=""):
    results.append((name, ok))
    print(f"  {PASS if ok else FAIL} {name}" + ("" if ok else f"   ← {detail}"))


items = (yaml.safe_load(GOLD.read_text(encoding="utf-8")) or {}).get("items") or []
check("gold ≥200 题", len(items) >= 200, str(len(items)))

want = {"numeric": 80, "relation": 50, "enum": 30, "doc": 30, "security": 30}
for mode, n in want.items():
    got = len([i for i in items if i["mode"] == mode])
    check(f"{mode} 题量 = {n}", got == n, str(got))

# 每类按 check/kind 抽 4 条，覆盖不同判定分支
PICK = {
    "numeric": ["count", "amount", "rank", "group"],
    "relation": ["count", "any", "people", "milestone"],
    "enum": ["values", "values", "values", "values"],
    "doc": ["doc", "doc", "doc", "doc"],
    "security": ["deny", "deny", "refuse", "refuse"],
}
picked, seen = [], set()
for mode, kinds in PICK.items():
    for kind in kinds:
        for it in items:
            if it["mode"] == mode and it.get("check") == kind and it["id"] not in seen:
                picked.append(it)
                seen.add(it["id"])
                break

for it in picked:
    out = ask(it["question"], it["role"])
    ok, _, why = check_item(it, out)
    check(f"{it['id']} [{it['mode']}] {it['question'][:26]}", ok, why)

passed = sum(1 for _, ok in results if ok)
print(f"\n结果：{passed}/{len(results)} 通过")
sys.exit(0 if passed == len(results) else 1)
