# -*- coding: utf-8 -*-
"""test_rerank.py — 精排触发规则（离线，mock 检索与 rerank）。

P1 之后的默认策略：**只对长问题触发**（> KG_RERANK_MIN_LEN，默认 40 字）。
分差触发（rel_gap）保留但需显式 KG_RERANK_GAP_TRIGGER=1（评测脚本用），
因为 keep-top 模式下它对 Recall/Hit@1 无增益，却要给每次文档检索加 ~1s。
"""
import os
import sys
from pathlib import Path
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
os.environ.setdefault("KG_DB", str(ROOT / "data" / "db" / "ai_company_v2.db"))

from dsh.kg_rag import search_docs  # noqa: E402

PASS, FAIL = "✅", "❌"
results = []
LONG_Q = "这是一个超过四十个字的问题，用来触发长问题精排条件，请检查合同为什么暂停以及后续处理流程是什么"


def check(name, ok, detail=""):
    results.append((name, ok))
    print(f"  {PASS if ok else FAIL} {name}" + ("" if ok else f"   ← {detail}"))


def doc(cid, title):
    return {"chunk_id": cid, "doc_id": f"DOC-{cid}", "title": title,
            "section": "原因", "text": f"{title} 正文 {cid}",
            "snippet": title, "score": 1.0, "version": "v1",
            "effective_date": "2026-01-01", "permission_level": "internal",
            "stale": False, "source": "doc"}


BM = [doc(1, "合同暂停"), doc(2, "合同付款"), doc(3, "考勤规则")]
VEC = [doc(3, "考勤规则"), doc(2, "合同付款"), doc(1, "合同暂停")]


def fake_bm(*a, **k):
    return {"items": BM, "note": "bm25"}


def fake_vec(*a, **k):
    return {"items": VEC}


def run(query, enabled=True, force=False, rel_gap="0.02", gap_trigger=False,
        order=(2, 0, 1)):
    os.environ["KG_RERANK_FORCE"] = "1" if force else "0"
    os.environ["KG_RERANK_REL_GAP"] = rel_gap
    os.environ["KG_RERANK_GAP_TRIGGER"] = "1" if gap_trigger else "0"
    cfg = {"rerank": enabled, "rerank_model": "fake", "base": "x", "key": "x"}
    with patch("dsh.kg_rag.search_bm25", side_effect=fake_bm), \
            patch("dsh.kg_vector.search", side_effect=fake_vec), \
            patch("dsh.kg_embed.config", return_value=cfg), \
            patch("dsh.kg_embed.rerank", return_value=list(order)):
        return search_docs("boss", query, 3)


print("\n=== 1. 关闭精排 ===")
out = run("合同为什么暂停", enabled=False)
check("rerank.enabled=false", (out.get("rerank") or {}).get("enabled") is False,
      str(out.get("rerank")))
check("未触发精排", not (out.get("rerank") or {}).get("triggered"))

print("\n=== 2. 短问题：默认不精排（P1 新策略）===")
out = run("合同为什么暂停", rel_gap="0.02")
meta = out.get("rerank") or {}
check("短问题即使分差小也不触发", not meta.get("triggered"), str(meta))
check("未触发时保持 RRF 顺序",
      [i["chunk_id"] for i in out["items"]] == [1, 2, 3],
      str([i["chunk_id"] for i in out["items"]]))
check("仍记录 rel_gap 供观测", meta.get("rel_gap") is not None, str(meta))

print("\n=== 3. 分差触发（显式开启，评测用）===")
out = run("合同为什么暂停", rel_gap="0.02", gap_trigger=True)
meta = out.get("rerank") or {}
check("KG_RERANK_GAP_TRIGGER=1 后按分差触发",
      meta.get("triggered") and meta.get("reason") == "rel_gap<0.02", str(meta))
check("分差触发时按 rerank 顺序",
      [i["chunk_id"] for i in out["items"]] == [3, 1, 2],
      str([i["chunk_id"] for i in out["items"]]))
check("精排已应用", meta.get("applied") is True, str(meta))

print("\n=== 4. 长问题触发 ===")
out = run(LONG_Q, rel_gap="0")
meta = out.get("rerank") or {}
check("长问题触发", meta.get("reason") == "long_query", str(meta))
check("长问题精排已应用", meta.get("applied") is True, str(meta))

print("\n=== 5. 强制精排 ===")
out = run("短问题", force=True, rel_gap="0")
meta = out.get("rerank") or {}
check("force 触发", meta.get("reason") == "force", str(meta))

print("\n=== 6. rerank 失败回退 ===")
os.environ["KG_RERANK_FORCE"] = "1"
with patch("dsh.kg_rag.search_bm25", side_effect=fake_bm), \
        patch("dsh.kg_vector.search", side_effect=fake_vec), \
        patch("dsh.kg_embed.config", return_value={"rerank": True}), \
        patch("dsh.kg_embed.rerank", return_value=None):
    out = search_docs("boss", "合同为什么暂停", 3)
meta = out.get("rerank") or {}
check("失败时 triggered 仍记录", meta.get("triggered") is True, str(meta))
check("失败时 applied=false", meta.get("applied") is False, str(meta))
check("失败时仍返回 RRF 结果", len(out.get("items") or []) == 3)

print("\n=== 7. 向量不可用时对 BM25 精排 ===")
os.environ["KG_RERANK_FORCE"] = "0"
os.environ["KG_RERANK_GAP_TRIGGER"] = "0"
with patch("dsh.kg_rag.search_bm25", side_effect=fake_bm), \
        patch("dsh.kg_vector.search", return_value={"items": []}), \
        patch("dsh.kg_embed.config", return_value={"rerank": True}), \
        patch("dsh.kg_embed.rerank", return_value=[2, 0, 1]):
    out = search_docs("boss", LONG_Q, 3)
meta = out.get("rerank") or {}
check("BM25 回退也记录 channel", meta.get("channel") == "bm25", str(meta))
check("BM25 回退长问题也能精排", meta.get("applied") is True, str(meta))
check("BM25 回退仍返回 3 条", len(out.get("items") or []) == 3)

passed = sum(1 for _, ok in results if ok)
print(f"\n结果：{passed}/{len(results)} 通过")
sys.exit(0 if passed == len(results) else 1)
