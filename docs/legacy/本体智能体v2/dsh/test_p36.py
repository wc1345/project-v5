# -*- coding: utf-8 -*-
"""test_p36.py — P3.6 工具调用契约收紧。

覆盖：
  1. provenance gate：kg_walk / kg_evidence / kg_cite 的 id 必须来自前序工具；
  2. 正常 agent 链路不被误拦；
  3. 五段式【数据】段的数字/单位规则校验。
"""
import os
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
os.environ.setdefault("KG_DB", str(ROOT / "data" / "db" / "ai_company_v2.db"))
os.environ["KG_LLM_ENABLED"] = "0"

from dsh.kg_agent_v2 import ask  # noqa: E402
from dsh.kg_synth import validate, validate_data_section  # noqa: E402
from dsh.kg_tools import call_tool, check_provenance  # noqa: E402

PASS, FAIL = "✅", "❌"
results = []


def check(name, ok, detail=""):
    results.append((name, ok))
    print(f"  {PASS if ok else FAIL} {name}" + ("" if ok else f"   ← {detail}"))


print("\n=== 1. provenance gate ===")
search = call_tool("kg_search", {"role": "sales", "object_type": "customer",
                                 "keyword": "字节跳动", "limit": 5})
obs_search = [{"tool": "kg_search", "args": {}, "result": search}]
cid = (search.get("items") or [{}])[0].get("id")
check("kg_search 返回客户 id", cid == "CUST-001", str(cid))
check("合法 kg_walk 通过",
      check_provenance("kg_walk", {"object_type": "customer", "object_id": cid},
                       obs_search) is None)
check("表外 id 的 kg_walk 被拒",
      "provenance" in (check_provenance(
          "kg_walk", {"object_type": "customer", "object_id": "CUST-999"},
          obs_search) or ""))
check("表外 id 的 kg_evidence 被拒",
      "provenance" in (check_provenance(
          "kg_evidence", {"ids": [cid, "CUST-999"]}, obs_search) or ""))
check("合法 kg_evidence 通过",
      check_provenance("kg_evidence", {"ids": [cid]}, obs_search) is None)
check("表外 id 的 kg_cite 被拒",
      "provenance" in (check_provenance(
          "kg_cite", {"ids": ["CUST-999"]}, obs_search) or ""))

doc = call_tool("kg_text_search", {"role": "boss", "query": "项目章程",
                                   "mode": "doc", "top_k": 3})
chunks = [i.get("chunk_id") for i in doc.get("items") or [] if i.get("chunk_id")]
obs_doc = [{"tool": "kg_text_search", "args": {}, "result": doc}]
check("文档检索返回 chunk_id", bool(chunks), str(doc.get("note")))
check("合法 kg_cite(chunk_ids) 通过",
      check_provenance("kg_cite", {"chunk_ids": chunks[:2]}, obs_doc) is None)
check("未检索到的 chunk 被拒",
      "provenance" in (check_provenance(
          "kg_cite", {"chunk_ids": [99999999]}, obs_doc) or ""))

print("\n=== 2. agent 正常链路 ===")
out = ask("字节跳动的合同", "sales")
tools = [t.get("tool") for t in out.get("trace") or []]
check("工具链仍是 search → walk", tools[:2] == ["kg_search", "kg_walk"], str(tools))
check("正常链路没有被 provenance 拦",
      not any(t.get("provenance") for t in out.get("trace") or []),
      str([t for t in out.get("trace") or [] if t.get("provenance")]))
check("答案仍命中客户", "字节跳动" in (out.get("answer") or ""),
      (out.get("answer") or "")[:60])

print("\n=== 3. 【数据】段数字/单位 ===")
ev = {"formatted_summary": "合同金额合计：97.00 亿元；共 12 条",
      "facts_summary": "合同金额合计：97.00 亿元；共 12 条",
      "tool_results": []}
check("带单位数据段通过",
      validate("【结论】合同金额如下。\n【数据】合同金额合计 97.00 亿元。", ev)[0])
check("计数单位同族通过",
      validate("【结论】数量如下。\n【数据】共 12 份。", ev)[0])
check("年份不算无单位数字",
      validate("【结论】年度金额。\n【数据】2026 年营收 37.31 亿元。",
               {"formatted_summary": "2026 年营收 37.31 亿元"})[0])
ok, why = validate("【结论】合同金额如下。\n【数据】合同金额合计 97.00。", ev)
check("数据段数字缺单位被拒", not ok and "单位" in why, why)
ok, why = validate("【结论】合同金额如下。\n【数据】合同金额合计 97.00 万元。", ev)
check("金额单位不一致被拒", not ok and "单位" in why, why)
ok, why = validate("【结论】合同金额如下。\n【数据】合同金额合计 98.00 亿元。", ev)
check("数据段数字不在证据被拒", not ok, why)
check("没有数据段时保持向后兼容",
      validate("合同金额合计 97.00 亿元。", ev)[0])
check("validate_data_section 可直接调用",
      validate_data_section("【数据】合同金额合计 97.00 亿元。", ev)[0])

passed = sum(1 for _, ok in results if ok)
print(f"\n结果：{passed}/{len(results)} 通过")
sys.exit(0 if passed == len(results) else 1)
