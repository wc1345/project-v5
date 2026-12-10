"""V4 向量检索的定量指标：hit@1 / hit@3 / hit@5 / MRR。

跟 V3 的 eval_vec.py 差别：V4 没有 eval_set.jsonl 那种「问题 + 原文出处」的金标，
这里用**文档级**金标——查到的块属于目标文档就算对。口径松一点，但能看出
「问合同的事，检索有没有把那 1 块合同捞出来」这种最基本的是非。

刻意混三种问法（原词/换词/间接）：原词是送分题，验证基本盘；换词和间接才是
真实用户会问的样子，两者的差距就是「词汇不匹配」值多少钱。

用法：
  python src_v4/eval_vec_v4.py          # top 5
  python src_v4/eval_vec_v4.py 10       # 换 k
"""
import json
import os
import re
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(HERE)
sys.stdout.reconfigure(encoding="utf-8", errors="replace")
sys.path.insert(0, os.path.join(ROOT, "src_v3"))

import search_v4  # noqa: E402
vec_search = search_v4

EVAL = os.path.join(ROOT, "data", "v4", "eval_set_v4.jsonl")
TABLE = os.environ.get("VEC_TABLE", "v4_chunks")


def main() -> int:
    argv = [a for a in sys.argv[1:] if not a.startswith("--")]
    rr_mode = "auto" if "--auto" in sys.argv else ("on" if "--rerank" in sys.argv else "off")
    k = int(argv[0]) if argv and argv[0].isdigit() else 5
    qs = [json.loads(l) for l in open(EVAL, encoding="utf-8") if l.strip()]
    print(f"{len(qs)} 道题，表 {TABLE}，取前 {k}\n")

    by_mode: dict[str, list] = {}
    mrr_all = 0.0
    cost = 0.0
    rr_n = 0
    hit = {1: 0, 3: 0, 5: 0}
    rows = []

    for i, q in enumerate(qs, 1):
        import time as _t; _t0=_t.time()
        hits = vec_search.search(q["q"], k=max(k, 5), table=TABLE,
                                 rerank={"off": False, "on": True}.get(rr_mode, rr_mode))
        cost += _t.time()-_t0
        if hits and hits[0].get("rr"): rr_n += 1
        docs = [h["doc_id"] for h in hits]
        rank = next((j for j, d in enumerate(docs, 1) if d == q["doc"]), None)
        r = 1.0 / rank if rank else 0.0
        mrr_all += r
        for kk in hit:
            if rank and rank <= kk:
                hit[kk] += 1
        by_mode.setdefault(q["mode"], []).append(r)
        rows.append((i, q, docs, rank, r))

        flag = "✓" if rank and rank <= 3 else ("~" if rank else "✗")
        print(f"{flag} {i:2d} [{q['mode']}] {q['q']}")
        print(f"      想找：{q['doc']}　排第 {rank if rank else '—'}　（答案：{q['note']}）")
        if not rank or rank > 3:
            print(f"      实际返回：{', '.join(docs[:3])}")

    n = len(qs)
    print("\n" + "=" * 62)
    print(f"hit@1 {hit[1]}/{n} = {hit[1]/n:.1%}　"
          f"hit@3 {hit[3]}/{n} = {hit[3]/n:.1%}　"
          f"hit@5 {hit[5]}/{n} = {hit[5]/n:.1%}　"
          f"MRR {mrr_all/n:.3f}")
    print(f"\n总耗时 {cost:.1f}s（平均 {cost/n:.2f}s/题）｜精排触发 {rr_n}/{n} 题")
    print("\n按问法拆：")
    for mode, rs in by_mode.items():
        print(f"  {mode}　{len(rs)} 题　MRR {sum(rs)/len(rs):.3f}　"
              f"全中 {sum(1 for r in rs if r == 1.0)}/{len(rs)}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
