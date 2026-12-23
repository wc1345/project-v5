# -*- coding: utf-8 -*-
"""eval_rerank.py — 精排 A/B 评测（60 题 retrieval gold）。

三组：
  RRF            关闭精排（基线）
  RRF+长问题      线上默认：仅问题 >40 字触发（KG_RERANK_MIN_LEN），保留 Top1
  RRF+按需精排    显式 KG_RERANK_GAP_TRIGGER=1：top1/top2 相对分差 < KG_RERANK_REL_GAP 也触发
  RRF+强制精排    每题都精排（用于看上限）

用法：
  ..\\ai企业\\.venv\\Scripts\\python.exe tools\\eval_rerank.py
  ..\\ai企业\\.venv\\Scripts\\python.exe tools\\eval_rerank.py --gate
"""
from __future__ import annotations

import argparse
import json
import os
import sys
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

# 先固定配置：评测使用可用的 bge reranker，不改 .env
os.environ.setdefault("RERANK_MODEL", "BAAI/bge-reranker-v2-m3")
os.environ.setdefault("RERANK_TIMEOUT", "8")

import yaml  # noqa: E402

from dsh.kg_rag import search_docs  # noqa: E402

GOLD = ROOT / "data" / "raw" / "docs" / "retrieval_gold.yaml"
REPORT = ROOT / "data" / "build" / "rerank_eval.json"


def run_channel(name: str, items: list[dict], enabled: bool, force: bool,
                rel_gap: float | None = None, keep_top: bool = False,
                gap_trigger: bool = False) -> dict:
    os.environ["RERANK_ENABLED"] = "1" if enabled else "0"
    os.environ["KG_RERANK_FORCE"] = "1" if force else "0"
    os.environ["KG_RERANK_KEEP_TOP"] = "1" if keep_top else "0"
    os.environ["KG_RERANK_GAP_TRIGGER"] = "1" if gap_trigger else "0"
    if rel_gap is not None:
        os.environ["KG_RERANK_REL_GAP"] = str(rel_gap)
    recall = hit1 = triggered = applied = vector_ok = 0
    lat = 0.0
    details = []
    for it in items:
        t0 = time.monotonic()
        res = search_docs(it["role"], it["question"], 5)
        ms = int((time.monotonic() - t0) * 1000)
        lat += ms
        docs = [x.get("doc_id") for x in (res.get("items") or [])]
        r = it["gold_doc"] in docs
        h = bool(docs) and docs[0] == it["gold_doc"]
        meta = res.get("rerank") or {}
        vector_ok += int((res.get("channels") or {}).get("vector", 0) > 0)
        recall += int(r)
        hit1 += int(h)
        triggered += int(meta.get("triggered"))
        applied += int(meta.get("applied"))
        details.append({"id": it["id"], "type": it["type"], "question": it["question"],
                        "gold": it["gold_doc"], "top5": docs,
                        "recall5": r, "hit1": h, "ms": ms,
                        "rerank": meta})
    n = len(items)
    return {
        "channel": name, "n": n,
        "recall5": recall / n, "hit1": hit1 / n,
        "avg_ms": int(lat / n),
        "trigger_rate": triggered / n, "applied_rate": applied / n,
        "vector_ok": vector_ok,
        "details": details,
    }


def main(argv):
    ap = argparse.ArgumentParser()
    ap.add_argument("--gate", action="store_true")
    ap.add_argument("--limit", type=int, default=0, help="只跑前 N 题（调试用）")
    args = ap.parse_args(argv)
    items = (yaml.safe_load(GOLD.read_text(encoding="utf-8")) or {}).get("items") or []
    if args.limit:
        items = items[: args.limit]
    print(f"rerank gold: {len(items)} 题，model={os.environ.get('RERANK_MODEL')}，"
          f"timeout={os.environ.get('RERANK_TIMEOUT')}s\n")

    base = run_channel("RRF", items, False, False)
    channels = [base]
    channels.append(run_channel("RRF+按需(rel=0.005)", items, True, False, 0.005,
                                gap_trigger=True))
    channels.append(run_channel("RRF+保留Top1(rel=0.005)", items, True, False,
                                0.005, keep_top=True, gap_trigger=True))
    channels.append(run_channel("RRF+长问题(默认)", items, True, False,
                                keep_top=True))
    channels.append(run_channel("RRF+保留Top1(强制)", items, True, True,
                                keep_top=True))
    force = run_channel("RRF+强制精排", items, True, True)
    channels.append(force)
    default = next(c for c in channels if c["channel"] == "RRF+长问题(默认)")

    if base["vector_ok"] == 0:
        print("⚠️ 向量库不可用：以下对比实际是 BM25（回退）基线 + 精排\n")
    print(f"{'通道':<22}{'Recall@5':>10}{'Hit@1':>9}{'触发率':>9}{'成功':>9}{'耗时':>9}")
    for c in channels:
        print(f"{c['channel']:<22}{c['recall5']:>10.0%}{c['hit1']:>9.0%}"
              f"{c['trigger_rate']:>9.0%}{c['applied_rate']:>9.0%}{c['avg_ms']:>7}ms")

    print(f"\n分类（{default['channel']}）：")
    by_type = {}
    for d in default["details"]:
        row = by_type.setdefault(d["type"], {"n": 0, "r5": 0, "h1": 0, "tr": 0})
        row["n"] += 1
        row["r5"] += int(d["recall5"])
        row["h1"] += int(d["hit1"])
        row["tr"] += int((d["rerank"] or {}).get("triggered"))
    for t, v in sorted(by_type.items()):
        print(f"  {t:<11} n={v['n']:<3} Recall@5={v['r5']/v['n']:.0%} "
              f"Hit@1={v['h1']/v['n']:.0%} 触发={v['tr']}/{v['n']}")

    report = {"count": len(items),
              "vector_available": base["vector_ok"] > 0,
              "channels": {
                  c["channel"]: {k: v for k, v in c.items() if k != "details"}
                  for c in channels},
              "details": {c["channel"]: c["details"] for c in channels}}
    REPORT.parent.mkdir(parents=True, exist_ok=True)
    REPORT.write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8")
    print(f"\nreport -> {REPORT}")

    if args.gate:
        ok = (default["recall5"] >= 0.85 and default["hit1"] >= 0.80
              and default["recall5"] >= base["recall5"] - 0.02
              and default["hit1"] >= base["hit1"] - 0.02)
        print(f"\n门禁：{default['channel']} Recall@5≥85%、Hit@1≥80%、"
              f"且较基线下降≤2pp -> {'PASS' if ok else 'FAIL'}")
        return 0 if ok else 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1:]))
