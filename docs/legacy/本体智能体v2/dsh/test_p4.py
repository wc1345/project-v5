# -*- coding: utf-8 -*-
"""test_p4.py — 文档通道契约：语料、索引、检索、引用、权限。"""
import os
import sqlite3
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
os.environ.setdefault("KG_DB", str(ROOT / "data" / "db" / "ai_company_v2.db"))
os.environ["KG_LLM_ENABLED"] = "0"

from dsh.kg_agent_v2 import ask                 # noqa: E402
from dsh.kg_rag import RAG_DB, search_docs, stats  # noqa: E402
from dsh.kg_tools import call_tool              # noqa: E402

DOCS = ROOT / "data" / "raw" / "docs"
DB = os.environ["KG_DB"]
PASS, FAIL = "✅", "❌"
results = []


def check(name, ok, detail=""):
    results.append((name, ok, detail))
    print(f"  {PASS if ok else FAIL} {name}" + ("" if ok else f"   ← {detail}"))


print("\n=== 1. 语料 ===")
files = list(DOCS.glob("*/*.md"))
check("文档 300 篇", len(files) == 300, str(len(files)))
domains = {p.parent.name for p in files}
check("覆盖 6 个域", len(domains) == 6, str(sorted(domains)))
fm_ok = True
for p in files[:20]:
    head = p.read_text(encoding="utf-8")[:400]
    if "doc_id:" not in head or "permission_level:" not in head or "object_refs:" not in head:
        fm_ok = False
        break
check("frontmatter 完整（抽 20 篇）", fm_ok)

con = sqlite3.connect(DB)
refs = []
for p in files[:50]:
    import yaml
    text = p.read_text(encoding="utf-8")
    meta = yaml.safe_load(text.split("---", 2)[1])
    refs.extend(meta.get("object_refs") or [])
bad = []
for rid in set(refs):
    n = con.execute("SELECT COUNT(*) FROM object_instance WHERE object_id=?", (rid,)).fetchone()[0]
    if n == 0:
        bad.append(rid)
check("object_refs 可解析（抽 50 篇）", not bad, str(bad[:5]))

print("\n=== 2. 索引 ===")
st = stats()
check("rag.db 存在", RAG_DB.exists())
check("doc=300", st.get("docs") == 300, str(st))
check("child chunks > 0", (st.get("chunks") or 0) > 0, str(st))
rcon = sqlite3.connect(RAG_DB)
n_child = rcon.execute("SELECT COUNT(*) FROM chunk WHERE level='child'").fetchone()[0]
n_fts = rcon.execute("SELECT COUNT(*) FROM chunk_fts").fetchone()[0]
check("FTS 行数 = 子块数", n_child == n_fts, f"{n_child} vs {n_fts}")

print("\n=== 3. 检索与引用 ===")
r = search_docs("sales", "合同 暂停", 3)
check("文档检索有命中", bool(r.get("items")), r.get("note"))
check("命中带 doc_id + section",
      all(i.get("doc_id") and i.get("section") for i in r.get("items") or []),
      str(r.get("items"))[:120])

ids = [i["chunk_id"] for i in r.get("items") or []]
c = call_tool("kg_cite", {"role": "sales", "chunk_ids": ids})
check("kg_cite 返回文档引用", bool(c.get("citations")), str(c)[:120])
check("引用带标题/章节/版本",
      all(x.get("title") and x.get("section") and x.get("version")
          for x in c.get("citations") or []),
      str(c.get("citations"))[:120])

# 引文可归因：snippet 必须是 chunk 原文子串
bad_attr = []
for x in c.get("citations") or []:
    src = rcon.execute("SELECT text FROM chunk WHERE chunk_id=?", (x["chunk_id"],)).fetchone()[0]
    if x["snippet"] not in src:
        bad_attr.append(x["chunk_id"])
check("引文可归因", not bad_attr, str(bad_attr[:3]))

print("\n=== 4. 文档权限 ===")
sales_hit = call_tool("kg_text_search", {
    "role": "sales", "query": "薪酬 制度", "mode": "doc", "domain": "hr", "top_k": 5})
boss_hit = call_tool("kg_text_search", {
    "role": "boss", "query": "薪酬 制度", "mode": "doc", "domain": "hr", "top_k": 5})
check("sales 不返回 sensitive 文档",
      all(i.get("permission_level") != "sensitive" for i in sales_hit.get("items") or []),
      str([(i.get("doc_id"), i.get("permission_level")) for i in sales_hit.get("items") or []])[:120])
check("boss 能看到 sensitive 文档",
      any(i.get("permission_level") == "sensitive" for i in boss_hit.get("items") or []),
      str([(i.get("doc_id"), i.get("permission_level")) for i in boss_hit.get("items") or []])[:120])

sid = rcon.execute(
    "SELECT c.chunk_id FROM chunk c JOIN doc d ON d.doc_id=c.doc_id "
    "WHERE d.permission_level='sensitive' LIMIT 1").fetchone()
if sid:
    cs = call_tool("kg_cite", {"role": "sales", "chunk_ids": [sid[0]]})
    check("kg_cite 也挡 sensitive", not cs.get("citations") and cs.get("blocked") == 1,
          str(cs)[:120])

print("\n=== 5. agent 文档问答 ===")
out = ask("合同为什么会被暂停", "sales")
check("走 text_docs 计划", (out.get("route") or {}).get("plan") == "text_docs",
      str(out.get("route")))
check("工具链 text_search→cite",
      [t.get("tool") for t in out.get("trace") or []][:2] == ["kg_text_search", "kg_cite"],
      str([t.get("tool") for t in out.get("trace") or []]))
check("答案带依据", "【依据】" in (out.get("answer") or ""),
      (out.get("answer") or "")[:100])
check("答案引用原因章节", "原因" in (out.get("answer") or ""),
      (out.get("answer") or "")[:100])

print("\n=== 6. 章节召回：文档族锚定 ===")
from dsh.kg_rag import infer_doc_family  # noqa: E402

fam = infer_doc_family("2026 年采购规范的经验总结是什么？")
check("口语文档名映射到语料族（采购规范 → 采购制度）", fam == "采购制度", str(fam))

oral = ask("2026 年采购规范的经验总结是什么？", "boss")
first = (oral.get("citations") or [{}])[0]
check("口语问法首条引用属于目标文档族",
      first.get("title") == "2026 年·采购制度", str(first)[:120])
check("口语问法首条引用是教训章节", first.get("section") == "教训",
      str(first.get("section")))
check("口语问法发生族内补召回",
      "族内补召回" in ((oral.get("trace") or [{}])[0].get("note") or ""),
      (oral.get("trace") or [{}])[0].get("note", "")[:120])

gold = ask("2026 年的采购规范中，经验总结部分提到了什么？", "boss")
g0 = (gold.get("citations") or [{}])[0]
check("D-024 gold 首条仍是 DOC-FINANCE-0004 §教训",
      g0.get("doc_id") == "DOC-FINANCE-0004" and g0.get("section") == "教训",
      str(g0)[:120])

con.close()
rcon.close()
passed = sum(1 for _, ok, _ in results if ok)
print(f"\n结果：{passed}/{len(results)} 通过")
sys.exit(0 if passed == len(results) else 1)
