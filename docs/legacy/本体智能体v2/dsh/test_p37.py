# -*- coding: utf-8 -*-
"""test_p37.py — P3.7 空结果分型降级。

只验证确定性规则，不依赖网络：
  spec 空 → search→walk（有具名实体） / 引擎兜底（无具名实体）
  walk 空 → kg_evidence
  text/enumerate 空 → 不降级
"""
import os
import sys
import time
from pathlib import Path
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
os.environ.setdefault("KG_DB", str(ROOT / "data" / "db" / "ai_company_v2.db"))
os.environ["KG_LLM_ENABLED"] = "0"

from dsh.kg_agent_v2 import _degrade_after_empty, _run_actions  # noqa: E402

PASS, FAIL = "✅", "❌"
results = []


def check(name, ok, detail=""):
    results.append((name, ok))
    print(f"  {PASS if ok else FAIL} {name}" + ("" if ok else f"   ← {detail}"))


def run(plan, actions, parsed, fake):
    with patch("dsh.kg_agent_v2.call_tool", side_effect=fake):
        return _run_actions("sales", plan, actions, lambda obs: None,
                            "测试问题", [], time.monotonic(), parsed)


SPEC = {"tool": "kg_spec_query",
        "args": {"spec": {"object_type": "contract", "agg": "sum",
                          "measure": "total_amount", "limit": 1}}}

print("\n=== 1. spec 空 + 具名实体 → search → walk ===")
def fake_spec_walk(tool, args):
    if tool == "kg_spec_query":
        return {"rows": [], "count": 0, "note": "0 行"}
    if tool == "kg_search":
        return {"items": [{"id": "CUST-001", "name": "字节跳动"}], "count": 1}
    if tool == "kg_walk":
        return {"paths": [{"id": "HT-0027", "name": "字节跳动-试用合同"}],
                "count": 1, "note": "命中 1 个"}
    return {"answer": "不应走到引擎", "refused": False}


out = run("spec", [SPEC], {"named": [{"type": "customer", "name": "字节跳动"}]},
          fake_spec_walk)
tools = [t["tool"] for t in out["trace"]]
check("答案来自 walk 降级", "HT-0027" in (out.get("answer") or ""),
      out.get("answer"))
check("降级顺序 spec→search→walk",
      tools == ["kg_spec_query", "kg_search", "kg_walk"], str(tools))
check("trace 标注降级原因",
      [t.get("degrade") for t in out["trace"][1:]] ==
      ["spec_empty->search", "spec_empty->walk"],
      str([t.get("degrade") for t in out["trace"]]))

print("\n=== 2. spec 空 + 无具名实体 → 引擎兜底 ===")
def fake_engine(tool, args):
    if tool == "kg_spec_query":
        return {"rows": [], "count": 0}
    return {"answer": "确定性引擎答案", "visualization": {"type": "list", "items": []}}


out = run("spec", [SPEC], {}, fake_engine)
check("答案来自引擎", "确定性引擎答案" in (out.get("answer") or ""),
      out.get("answer"))
check("trace 标注 spec_empty->engine",
      out["trace"][-1].get("degrade") == "spec_empty->engine",
      str(out["trace"]))

print("\n=== 3. walk 空 → kg_evidence ===")
WALK_ACTIONS = [
    {"tool": "kg_search", "args": {"object_type": "customer",
                                   "keyword": "字节跳动", "limit": 5}},
    {"tool": "kg_walk", "args": {"object_type": "customer", "object_id": "CUST-001",
                                 "target_type": "contract", "max_hops": 3,
                                 "limit": 200}},
]

def fake_walk_empty(tool, args):
    if tool == "kg_search":
        return {"items": [{"id": "CUST-001", "name": "字节跳动"}], "count": 1}
    if tool == "kg_walk":
        return {"paths": [], "count": 0, "note": "0 个"}
    if tool == "kg_evidence":
        return {"nodes": [{"object_id": "CUST-001", "name": "字节跳动"}],
                "edges": [{"from_type": "customer", "from_id": "CUST-001",
                           "to_type": "contract", "to_id": "HT-0027",
                           "relation_type": "signed_with"}]}
    return {"answer": "不应走到引擎"}


out = run("named_walk", WALK_ACTIONS, {}, fake_walk_empty)
check("walk 空后调用 evidence",
      [t["tool"] for t in out["trace"]][-1] == "kg_evidence",
      str([t["tool"] for t in out["trace"]]))
check("evidence 答案含直接关联",
      "直接关联证据" in (out.get("answer") or ""), out.get("answer"))
check("trace 标注 walk_empty->evidence",
      out["trace"][-1].get("degrade") == "walk_empty->evidence",
      str(out["trace"][-1]))

print("\n=== 4. text 空不降级 ===")
text_obs = [{"tool": "kg_text_search", "args": {},
             "result": {"items": [], "total": 0, "note": "0 命中"}}]
text_trace = []
text_ans = _degrade_after_empty("sales", "text_docs", text_obs, "不存在的制度",
                                {}, text_trace, 20.0, time.monotonic())
check("text 空不产生降级答案", text_ans is None, str(text_ans))
check("text 空不追加工具", not text_trace, str(text_trace))

print("\n=== 5. 步数上限 ===")
def fake_many(tool, args):
    if tool == "kg_spec_query":
        return {"rows": [], "count": 0}
    if tool == "kg_search":
        return {"items": [{"id": "CUST-001", "name": "字节跳动"}], "count": 1}
    if tool == "kg_walk":
        return {"paths": [], "count": 0}
    if tool == "kg_evidence":
        return {"nodes": [{"object_id": "CUST-001", "name": "字节跳动"}],
                "edges": [{"from_type": "customer", "from_id": "CUST-001",
                           "to_type": "contract", "to_id": "HT-0027",
                           "relation_type": "signed_with"}]}
    return {"answer": "引擎"}

out = run("named_walk", WALK_ACTIONS, {}, fake_many)
check("降级后总步数 ≤3", len(out.get("trace") or []) <= 3,
      str(len(out.get("trace") or [])))
check("降级仍有答案", bool(out.get("answer")), str(out.get("answer")))

passed = sum(1 for _, ok in results if ok)
print(f"\n结果：{passed}/{len(results)} 通过")
sys.exit(0 if passed == len(results) else 1)
