"""向量检索的定量指标：hit@1 / hit@3 / hit@5 / MRR。

量的是**纯检索层**排得好不好：不调 DeepSeek，不判答案对错，只看对的块排第几。

金标怎么来（口径收紧版，12-06 定）：
  1. 块所属文档要对上——`chunks.jsonl` 的 `url` 里含 `eval_set.jsonl` 的 `source`（去掉 .md）
  2. 块的正文要真的包含 `evidence` 那句原文
  两条都满足才算「该被检回的块」。只按正文包含来算，会把别的文档里引用的同一句话也算对，偏乐观。
  20 道题在这个口径下都能对上，不用人工标。

指标：
  hit@k  前 k 块里有没有金标块
  MRR    金标块里最好的那个排名 r，取 1/r，全题平均

用法：
  E:/项目/.venv/Scripts/python.exe src/eval_vec.py
  E:/项目/.venv/Scripts/python.exe src/eval_vec.py 10     # 换 k
"""
import json
import os
import re
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(HERE)
sys.stdout.reconfigure(encoding="utf-8", errors="replace")
sys.path.insert(0, HERE)

import vec_search  # noqa: E402

CHUNKS = os.path.join(ROOT, "data", "processed", "chunks.jsonl")
EVAL = os.path.join(ROOT, "data", "eval", "eval_set.jsonl")
OUT = os.path.join(ROOT, "docs", "评测-向量检索指标.md")


def norm(s: str) -> str:
    s = re.sub(r"[*_`#]", "", s or "")
    return re.sub(r"\s+", " ", s).strip().lower()


def ckey(slug, section, text):
    return (slug, section, norm(text)[:80])


def main():
    k = int(sys.argv[1]) if len(sys.argv) > 1 else 5
    chunks = [json.loads(l) for l in open(CHUNKS, encoding="utf-8") if l.strip()]
    rows = [json.loads(l) for l in open(EVAL, encoding="utf-8") if l.strip()]

    detail, gold_miss = [], []
    hits = {i: 0 for i in range(1, k + 1)}
    rr = 0.0
    for r in rows:
        src = r["source"].replace(".md", "")
        ev = norm(r["evidence"])[:80]
        gold = {ckey(c["slug"], c["section"], c["text"]) for c in chunks
                if ev in norm(c["text"]) and src in c["url"]}
        if not gold:
            gold_miss.append(r["id"])
            continue
        got = vec_search.search(r["q"], k=k)
        ranks = [rank for rank, h in enumerate(got, 1)
                 if ckey(h["slug"], h["section"], h["text"]) in gold]
        for i in range(1, k + 1):
            if min(ranks) <= i if ranks else False:
                hits[i] += 1
        best = min(ranks) if ranks else None
        rr += 1.0 / best if best else 0.0
        detail.append((r["id"], r["q"], got[0]["section"] if got else "-",
                       ("@%d" % best) if best else "✗",
                       round(1.0 / best, 3) if best else 0.0))

    n = len(detail)
    lines = [f"# 向量检索指标（bge-m3 + pgvector，{len(chunks)} 块，k={k}）", "",
             f"题集 `data/eval/eval_set.jsonl`，{len(rows)} 道；金标对上的 {n} 道。", "",
             "金标口径：块所属文档 = 题目的 source，**且** 块正文包含 evidence 原文（两条都要）。", "",
             "```"]
    for i in range(1, k + 1):
        lines.append(f"hit@{i}  {hits[i]}/{n}  {hits[i] / n:.1%}")
    lines += [f"MRR    {rr / n:.3f}", "```", "",
              "| 题 | 问题 | 第1块落在 | 金标最好排名 | 1/rank |", "|---|---|---|---|---|"]
    for d in detail:
        lines.append("| {} | {} | {} | {} | {} |".format(*d))
    os.makedirs(os.path.dirname(OUT), exist_ok=True)
    open(OUT, "w", encoding="utf-8").write("\n".join(lines) + "\n")
    print("\n".join(lines[:7 + k]))
    if gold_miss:
        print("金标没对上：", gold_miss)
    print("\n写到", OUT)


if __name__ == "__main__":
    main()
