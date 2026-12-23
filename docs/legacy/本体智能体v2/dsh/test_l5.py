# -*- coding: utf-8 -*-
"""test_l5.py — L5 体验层契约：引用卡片/轨迹/五段式渲染。"""
import os
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
os.environ.setdefault("KG_DB", str(ROOT / "data" / "db" / "ai_company_v2.db"))
os.environ["KG_LLM_ENABLED"] = "0"

from dsh.kg_agent_v2 import ask  # noqa: E402

PASS, FAIL = "✅", "❌"
results = []


def check(name, ok, detail=""):
    results.append((name, ok))
    print(f"  {PASS if ok else FAIL} {name}" + ("" if ok else f"   ← {detail}"))


out = ask("合同为什么暂停", "sales")
check("agent 返回 citations", bool(out.get("citations")), str(out.get("citations"))[:120])
check("citations 带 doc_id",
      any(c.get("doc_id") for c in out.get("citations") or []),
      str(out.get("citations"))[:120])
check("agent 返回 trace", bool(out.get("trace")), str(out.get("trace"))[:120])
check("trace 有工具与耗时",
      all("tool" in t and "ms" in t for t in out.get("trace") or []),
      str(out.get("trace"))[:120])

doc = ask("2026 年的采购规范中，经验总结部分提到了什么？", "boss")
first = (doc.get("citations") or [{}])[0]
check("D-024 首条引用是 gold 教训章节",
      first.get("doc_id") == "DOC-FINANCE-0004" and first.get("section") == "教训",
      str(first)[:120])
check("D-024 答案命中教训内容",
      "供应商评估" in (doc.get("answer") or ""), (doc.get("answer") or "")[:80])

html = (ROOT / "dsh" / "static" / "ui.html").read_text(encoding="utf-8")
for marker in ("renderAnswer", "renderCitations", "renderTrace", "模式 ${"):
    check(f"ui 包含 {marker}", marker in html)

passed = sum(1 for _, ok in results if ok)
print(f"\n结果：{passed}/{len(results)} 通过")
sys.exit(0 if passed == len(results) else 1)
