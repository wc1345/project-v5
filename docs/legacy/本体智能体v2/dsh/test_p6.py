# -*- coding: utf-8 -*-
"""test_p6.py — LLM 综合回答层契约（离线，用 monkeypatch 不发网络）。"""
import os
import sys
from pathlib import Path
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
os.environ.setdefault("KG_DB", str(ROOT / "data" / "db" / "ai_company_v2.db"))

from dsh import kg_synth                             # noqa: E402
from dsh.kg_agent_v2 import ask                      # noqa: E402

PASS, FAIL = "✅", "❌"
results = []


def check(name, ok, detail=""):
    results.append((name, ok, detail))
    print(f"  {PASS if ok else FAIL} {name}" + ("" if ok else f"   ← {detail}"))


SPEC_OBS = [{
    "tool": "kg_spec_query",
    "args": {"spec": {"object_type": "contract", "agg": "count"}},
    "result": {"rows": [{"value": 12}], "count": 1, "note": "命中 1 行"},
}]
SPEC_FALLBACK = "合同共 12 条"

DOC_OBS = [{
    "tool": "kg_text_search",
    "args": {"query": "合同 暂停", "mode": "doc"},
    "result": {"items": [{"chunk_id": 1, "doc_id": "DOC-SALES-0001",
                          "section": "原因", "snippet": "预算审批延期"}],
               "note": "命中 1 块"},
}]
DOC_FALLBACK = "《合同解读》§原因（DOC-SALES-0001）：「预算审批延期」"

os.environ["KG_LLM_ENABLED"] = "1"
os.environ["KG_LLM_SYNTH"] = "1"

print("\n=== 1. 数字校验 ===")
with patch("dsh.kg_synth._llm_chat",
           return_value="【结论】合同共 12 条。\n【数据】12 条合同。"):
    r = kg_synth.synthesize("有多少合同", "sales", "spec", SPEC_OBS, SPEC_FALLBACK)
check("合法数字通过", r and r.get("ok"), str(r))

with patch("dsh.kg_synth._llm_chat",
           return_value="【结论】合同共 99 条。"):
    r = kg_synth.synthesize("有多少合同", "sales", "spec", SPEC_OBS, SPEC_FALLBACK)
check("编造数字被拒", r and not r.get("ok"), str(r))

print("\n=== 2. 文档引用 ===")
with patch("dsh.kg_synth._llm_chat",
           return_value="【结论】原因是预算审批延期。"):
    r = kg_synth.synthesize("合同为什么暂停", "sales", "text_docs", DOC_OBS, DOC_FALLBACK)
check("文档结论缺引用被拒", r and not r.get("ok"), str(r))

with patch("dsh.kg_synth._llm_chat",
           return_value="【依据】《合同解读》§原因（DOC-SALES-0001）：「预算审批延期」。"):
    r = kg_synth.synthesize("合同为什么暂停", "sales", "text_docs", DOC_OBS, DOC_FALLBACK)
check("带 doc_id+章节通过", r and r.get("ok"), str(r))

print("\n=== 3. 开关与回退 ===")
os.environ["KG_LLM_ENABLED"] = "0"
check("LLM 关闭时 synthesize 不执行", not kg_synth.enabled())
out = ask("Q3利润多少", "boss")
check("离线走确定性答案", out.get("answer_source") == "tools", str(out.get("answer_source")))
os.environ["KG_LLM_ENABLED"] = "1"

passed = sum(1 for _, ok, _ in results if ok)
print(f"\n结果：{passed}/{len(results)} 通过")
sys.exit(0 if passed == len(results) else 1)
