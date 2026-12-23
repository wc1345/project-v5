# -*- coding: utf-8 -*-
"""test_p5.py — 向量通道契约：embedding、pgvector、RRF、权限。"""
import os
import sqlite3
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
os.environ.setdefault("KG_DB", str(ROOT / "data" / "db" / "ai_company_v2.db"))
os.environ["KG_LLM_ENABLED"] = "0"

from dsh.kg_agent_v2 import ask          # noqa: E402
from dsh.kg_embed import available, config  # noqa: E402
from dsh.kg_rag import RAG_DB, search_docs  # noqa: E402
from dsh.kg_vector import search as vsearch, stats  # noqa: E402

PASS, FAIL = "✅", "❌"
results = []


def check(name, ok, detail=""):
    results.append((name, ok, detail))
    print(f"  {PASS if ok else FAIL} {name}" + ("" if ok else f"   ← {detail}"))


print("\n=== 1. 配置与索引 ===")
check("embedding 配置可用", available(), str(config().get("model")))
check("EMBED_DIM=1024", config().get("dim") == 1024, str(config().get("dim")))
st = stats()
check("pgvector 行数 = 子块数", st.get("rows") == 2404, str(st))
con = sqlite3.connect(RAG_DB)
n_child = con.execute("SELECT COUNT(*) FROM chunk WHERE level='child'").fetchone()[0]
con.close()
check("rag.db 子块数一致", st.get("rows") == n_child, f"{st} vs {n_child}")

print("\n=== 2. 向量检索 ===")
v = vsearch("sales", "合同暂停付款", 5)
check("向量检索有命中", bool(v.get("items")), v.get("note"))
check("向量命中带 doc_id + section",
      all(i.get("doc_id") and i.get("section") for i in v.get("items") or []),
      str(v.get("items"))[:100])
check("向量分数在 0–1", all(0 <= (i.get("score") or 0) <= 1 for i in v.get("items") or []),
      str([i.get("score") for i in v.get("items") or []]))

print("\n=== 3. RRF 混合 ===")
h = search_docs("sales", "合同 暂停", 5)
ch = h.get("channels") or {}
check("BM25 与向量都参与", (ch.get("bm25") or 0) > 0 and (ch.get("vector") or 0) > 0, str(ch))
check("RRF 返回 top5", len(h.get("items") or []) == 5, str(len(h.get("items") or [])))
check("结果带 rrf/排名",
      all("rrf" in i and "bm25_rank" in i and "vec_rank" in i
          for i in h.get("items") or []),
      str(h.get("items"))[:100])
a = search_docs("sales", "合同 暂停", 5)
b = search_docs("sales", "合同 暂停", 5)
check("混合检索确定性",
      [i["chunk_id"] for i in a.get("items") or []] ==
      [i["chunk_id"] for i in b.get("items") or []])

print("\n=== 4. 权限 ===")
sales_v = vsearch("sales", "薪酬 制度", 20, "hr")
boss_v = vsearch("boss", "薪酬 制度", 20, "hr")
check("向量通道不返回 sensitive（sales）",
      all(i.get("permission_level") != "sensitive" for i in sales_v.get("items") or []),
      str([(i.get("doc_id"), i.get("permission_level")) for i in sales_v.get("items") or []])[:120])
check("向量通道可见 sensitive（boss）",
      any(i.get("permission_level") == "sensitive" for i in boss_v.get("items") or []),
      str([(i.get("doc_id"), i.get("permission_level")) for i in boss_v.get("items") or []])[:120])

print("\n=== 5. agent 文档问答 ===")
out = ask("合同为什么会被暂停", "sales")
check("走 text_docs", (out.get("route") or {}).get("plan") == "text_docs",
      str(out.get("route")))
check("工具链 text_search→cite",
      [t.get("tool") for t in out.get("trace") or []][:2] == ["kg_text_search", "kg_cite"],
      str([t.get("tool") for t in out.get("trace") or []]))
check("答案带依据", "【依据】" in (out.get("answer") or ""),
      (out.get("answer") or "")[:100])

passed = sum(1 for _, ok, _ in results if ok)
print(f"\n结果：{passed}/{len(results)} 通过")
sys.exit(0 if passed == len(results) else 1)
