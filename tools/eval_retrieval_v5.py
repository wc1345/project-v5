# -*- coding: utf-8 -*-
"""检索层评测（文档块）：向量 / 关键词 / 字面 / 混合 → hit@1 / hit@3 / hit@5 / MRR。

用的是 114 题里 11 道「来源明确写了文档」的题（跨源取证 9 + 权限 1 + 疑难怪？）。
题量小，只够看方向，别把它当成绩单；它也是我自己按来源对出来的金标，
不是人盲判的。

金标：每题的 gold 是若干 doc_id 前缀（同一份文档的块都算对）。

    python tools/eval_retrieval_v5.py                 # 四种 mode 各跑一遍
    python tools/eval_retrieval_v5.py --mode hybrid --rerank auto
"""
import argparse
import json
import sys
import time
import yaml
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(Path(__file__).resolve().parent))
import retrieve_v5 as R  # noqa: E402
from common import data_dir  # noqa: E402

QB = data_dir() / "评测题库" / "评测题库_114题.yaml"

# 题号 → gold doc_id 前缀（按 sources 反查出来的）
GOLD = {
    "Q103": ["L2_GPU算力/logs/GPU诊断日志样例", "reviews/2026-06-25_机房故障深度复盘_张北掉卡47卡"],
    "Q104": ["L1_大模型API平台/logs/网关限流日志样例"],
    "Q105": ["reports/经营月报_2026-10"],
    "Q106": ["L4_行业解决方案/项目周报_2026-11"],
    "Q107": ["contracts/HT-0003"],
    "Q108": ["C0_公司层/客户营收明细_2026-11/客户营收明细"],
    "Q109": ["S0_主数据/发票台账_2026/发票台账"],
    "Q110": ["C0_公司层/预算执行_2026Q3/预算执行"],
    "Q111": ["L3_Agent平台/logs/应用错误日志样例"],
    "Q112": ["reviews/"],
    "Q114": ["L2_GPU算力/logs/GPU诊断日志样例"],
}


def hit_at(hits, gold, k):
    for h in hits[:k]:
        if any(h["doc_id"].startswith(p) for p in gold):
            return 1
    return 0


def eval_mode(qs, mode, rerank=False, topk=10):
    rows = []
    for q in qs:
        t0 = time.time()
        hits = R.search(q["question"], k=topk, role=q.get("role"), mode=mode, rerank=rerank)
        dt = time.time() - t0
        gold = GOLD[q["id"]]
        rank = next((i + 1 for i, h in enumerate(hits)
                     if any(h["doc_id"].startswith(p) for p in gold)), None)
        rows.append({"id": q["id"], "rank": rank, "dt": round(dt, 2), "gold": gold,
                     "top": [(h["chunk_id"], h["how"], h["cos"], h["kw"]) for h in hits[:3]]})
    n = len(rows)
    h1 = sum(1 for r in rows if r["rank"] and r["rank"] <= 1) / n
    h3 = sum(1 for r in rows if r["rank"] and r["rank"] <= 3) / n
    h5 = sum(1 for r in rows if r["rank"] and r["rank"] <= 5) / n
    mrr = sum((1.0 / r["rank"]) if r["rank"] else 0.0 for r in rows) / n
    return {"mode": mode, "rerank": rerank, "n": n,
            "hit@1": round(h1 * 100, 1), "hit@3": round(h3 * 100, 1),
            "hit@5": round(h5 * 100, 1), "mrr": round(mrr, 3),
            "avg_s": round(sum(r["dt"] for r in rows) / n, 2), "rows": rows}


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--mode", default="all")
    ap.add_argument("--rerank", default="")
    a = ap.parse_args()
    d = yaml.safe_load(QB.read_text(encoding="utf-8"))
    qmap = {q["id"]: q for q in d["questions"]}
    qs = [qmap[i] for i in GOLD]
    modes = ["vec", "kw", "lit", "hybrid"] if a.mode == "all" else [a.mode]
    rr = a.rerank if a.rerank in ("auto", "true") else False
    if rr == "true":
        rr = True
    out = []
    for m in modes:
        r = eval_mode(qs, m, rerank=rr)
        out.append(r)
        print(f"[{m:6s}{'' if not rr else ' +rerank=' + str(rr)}] hit@1 {r['hit@1']:5.1f}%  "
              f"hit@3 {r['hit@3']:5.1f}%  hit@5 {r['hit@5']:5.1f}%  MRR {r['mrr']:.3f}  "
              f"平均 {r['avg_s']}s")
        for row in r["rows"]:
            if row["rank"] is None or row["rank"] > 3:
                print(f"    {row['id']} rank={row['rank']} top3={row['top']}")
    (ROOT / "data" / "v5" / "eval_retrieval_report.json").parent.mkdir(parents=True, exist_ok=True)
    (ROOT / "data" / "v5" / "eval_retrieval_report.json").write_text(
        json.dumps(out, ensure_ascii=False, indent=1), encoding="utf-8")


if __name__ == "__main__":
    main()
