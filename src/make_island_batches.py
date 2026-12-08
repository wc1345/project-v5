"""把「自己成块」的边切出来，配回原文，交给模型判断是漏抽还是本来就无关。

挑的是连通分量只有 1 条边的那些（两个点、一条边），全图 139 条。

输入：
  data/processed/triples_final.jsonl
  data/processed/chunks.jsonl
输出：
  data/island/isl_NN.txt   每批一个

用法：
  E:/项目/.venv/Scripts/python.exe src/make_island_batches.py --per 20
"""
import argparse
import json
import re
import sys
from collections import defaultdict
from pathlib import Path

sys.stdout.reconfigure(encoding="utf-8", errors="replace")
ROOT = Path(__file__).resolve().parent.parent
SRC = ROOT / "data" / "processed" / "triples_final.jsonl"
CHUNKS = ROOT / "data" / "processed" / "chunks.jsonl"
OUT = ROOT / "data" / "island"


def norm(s):
    return re.sub(r"[^a-z0-9\u4e00-\u9fff]", "", (s or "").lower())


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--per", type=int, default=20)
    ap.add_argument("--max-src", type=int, default=1600)
    args = ap.parse_args()

    chunks = [json.loads(l) for l in open(CHUNKS, encoding="utf-8") if l.strip()]
    texts = [(c.get("file", ""), c.get("section", ""), c.get("text", ""), norm(c.get("text", "")))
             for c in chunks]

    rows = [json.loads(l) for l in open(SRC, encoding="utf-8") if l.strip()]

    # 连通分量
    parent = {}

    def find(x):
        parent.setdefault(x, x)
        while parent[x] != x:
            parent[x] = parent[parent[x]]
            x = parent[x]
        return x

    for r in rows:
        a, b = find(r["head"]), find(r["tail"])
        if a != b:
            parent[a] = b

    members = defaultdict(set)
    for r in rows:
        members[find(r["head"])].add(r["head"])
        members[find(r["tail"])].add(r["tail"])

    # 只留「两个点 + 一条边」的块
    lonely = []
    for r in rows:
        comp = members[find(r["head"])]
        if len(comp) == 2:
            lonely.append(r)
    lonely = [r for r in lonely if len({(r["head"], r["tail"])} & set()) == 0]

    # 一条边一个块可能重复（同一对），去重
    seen, uniq = set(), []
    for r in lonely:
        k = (r["head"], r["rel"], r["tail"])
        if k in seen:
            continue
        seen.add(k)
        uniq.append(r)

    OUT.mkdir(parents=True, exist_ok=True)
    for f in OUT.glob("isl_*.txt"):
        f.unlink()

    miss = 0
    for i in range(0, len(uniq), args.per):
        part = uniq[i:i + args.per]
        lines = []
        for j, r in enumerate(part, 1):
            ev = norm(r.get("evidence", ""))
            src = ""
            if ev:
                probes = [ev[:60]]
                if len(ev) > 50:
                    mid = len(ev) // 2
                    probes += [ev[mid:mid + 25], ev[-25:]]
                for probe in probes:
                    if len(probe) < 12:
                        continue
                    for _f, _s, text, nt in texts:
                        if probe in nt:
                            src = text[: args.max_src]
                            break
                    if src:
                        break
            if not src:
                miss += 1
                src = "（没找到原文块，evidence：" + (r.get("evidence") or "")[:200] + "）"
            lines.append(f"### 条 {j}")
            lines.append("原文：")
            lines.append(src.replace("\n", " ").strip())
            lines.append("现在图里从这段抽出来的边只有这一条：")
            lines.append(json.dumps({"head": r["head"], "head_type": r["head_type"], "rel": r["rel"],
                                     "tail": r["tail"], "tail_type": r["tail_type"]},
                                    ensure_ascii=False))
            lines.append("")
        num = i // args.per + 1
        (OUT / f"isl_{num:02d}.txt").write_text("\n".join(lines), encoding="utf-8")

    print(f"独立边 {len(uniq)} 条，切成 {(len(uniq) + args.per - 1) // args.per} 批 → {OUT}")
    print(f"没配上原文的 {miss} 条")


if __name__ == "__main__":
    main()
