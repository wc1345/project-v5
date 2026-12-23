# -*- coding: utf-8 -*-
"""eval_retrieval.py — 60 题检索评测：BM25 vs 向量 vs RRF。

用法：
  ..\\ai企业\\.venv\\Scripts\\python.exe tools\\eval_retrieval.py
  ..\\ai企业\\.venv\\Scripts\\python.exe tools\\eval_retrieval.py --gate
"""
from __future__ import annotations

import argparse
import json
import sys
import time
from pathlib import Path

import yaml

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from dsh.kg_rag import search_bm25, search_docs  # noqa: E402
from dsh.kg_vector import search as vsearch       # noqa: E402

GOLD = ROOT / "data" / "raw" / "docs" / "retrieval_gold.yaml"
REPORT = ROOT / "data" / "build" / "retrieval_eval.json"


def eval_channel(name, fn, items):
    recall = hit1 = 0
    lat = 0.0
    details = []
    for it in items:
        t0 = time.monotonic()
        res = fn(it["role"], it["question"], 5)
        lat += time.monotonic() - t0
        docs = [x.get("doc_id") for x in (res.get("items") or [])]
        r = it["gold_doc"] in docs
        h = bool(docs) and docs[0] == it["gold_doc"]
        recall += int(r)
        hit1 += int(h)
        details.append({
            "id": it["id"], "type": it["type"], "question": it["question"],
            "gold": it["gold_doc"], "top5": docs, "recall5": r, "hit1": h,
        })
    n = len(items)
    return {
        "channel": name,
        "recall5": recall / n,
        "hit1": hit1 / n,
        "avg_ms": int(lat / n * 1000),
        "details": details,
    }


def main(argv):
    ap = argparse.ArgumentParser()
    ap.add_argument("--gate", action="store_true", help="RRF Recall@5≥0.85 且 Hit@1≥0.80")
    args = ap.parse_args(argv)

    items = (yaml.safe_load(GOLD.read_text(encoding="utf-8")) or {}).get("items") or []
    print(f"retrieval gold: {len(items)} 题\n")

    channels = [
        eval_channel("BM25", lambda r, q, k: search_bm25(r, q, k), items),
        eval_channel("Vector", lambda r, q, k: vsearch(r, q, k), items),
        eval_channel("RRF", lambda r, q, k: search_docs(r, q, k), items),
    ]

    print(f"{'通道':<8}{'Recall@5':>10}{'Hit@1':>9}{'平均耗时':>10}")
    for c in channels:
        print(f"{c['channel']:<8}{c['recall5']:>10.0%}{c['hit1']:>9.0%}{c['avg_ms']:>8}ms")

    by_type = {}
    rrf = channels[2]
    for d in rrf["details"]:
        row = by_type.setdefault(d["type"], {"n": 0, "recall5": 0, "hit1": 0})
        row["n"] += 1
        row["recall5"] += int(d["recall5"])
        row["hit1"] += int(d["hit1"])
    print("\nRRF 分类：")
    for t, v in sorted(by_type.items()):
        print(f"  {t:<11} n={v['n']:<3} Recall@5={v['recall5'] / v['n']:.0%} "
              f"Hit@1={v['hit1'] / v['n']:.0%}")

    print("\nRRF 未命中样例：")
    miss = [d for d in rrf["details"] if not d["recall5"]]
    for d in miss[:10]:
        print(f"  ❌ {d['id']} [{d['type']}] {d['question']}")
        print(f"     gold={d['gold']} top5={d['top5']}")

    report = {
        "count": len(items),
        "channels": {c["channel"]: {k: v for k, v in c.items() if k != "details"}
                     for c in channels},
        "by_type": by_type,
        "details": {c["channel"]: c["details"] for c in channels},
    }
    REPORT.parent.mkdir(parents=True, exist_ok=True)
    REPORT.write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8")
    print(f"\nreport -> {REPORT}")

    if args.gate:
        ok = rrf["recall5"] >= 0.85 and rrf["hit1"] >= 0.80
        print(f"\n门禁：RRF Recall@5≥85% 且 Hit@1≥80% -> {'PASS' if ok else 'FAIL'}")
        return 0 if ok else 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1:]))
