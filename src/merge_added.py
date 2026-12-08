"""把孤岛核查补出来的边并进最终边表，翻成中文，重新去重。

输入：
  data/processed/triples_final.jsonl    现有 939 条
  data/processed/triples_added.jsonl    补的 101 条
  data/name_zh_all.json                 译名
输出：
  data/processed/triples_final2.jsonl

用法：
  E:/项目/.venv/Scripts/python.exe src/merge_added.py [--dry]
"""
import json
import sys
from collections import Counter
from pathlib import Path

sys.stdout.reconfigure(encoding="utf-8", errors="replace")
ROOT = Path(__file__).resolve().parent.parent
BASE = ROOT / "data" / "processed" / "triples_final.jsonl"
ADD = ROOT / "data" / "processed" / "triples_added.jsonl"
ZH = ROOT / "data" / "name_zh_all.json"
OUT = ROOT / "data" / "processed" / "triples_final2.jsonl"


def main():
    dry = "--dry" in sys.argv
    zh = {k: v["zh"].strip() for k, v in json.load(open(ZH, encoding="utf-8")).items() if v.get("zh")}
    # 坑名同义表：base 已经在 build_graph 里并过，补边这边也得跟着并，
    # 不然同一个坑一半是旧名一半是新名，等于没并。
    pit = {}
    pm = ROOT / "data" / "processed" / "pitfall_merge.tsv"
    if pm.exists():
        for line in open(pm, encoding="utf-8"):
            parts = line.rstrip("\n").split("\t")
            if len(parts) >= 2 and parts[0].strip() and parts[1].strip():
                pit[parts[0].strip()] = parts[1].strip()
        print(f"坑名同义表 {len(pit)} 条")

    base_rows = [json.loads(l) for l in open(BASE, encoding="utf-8") if l.strip()]
    # triples_final 里的 head/tail 是英文原名，先按译名表折成中文，否则跟补边
    # （已经翻过）混着算，连通性会虚高——这个坑踩过一次。
    rows = []
    for r in base_rows:
        h = zh.get(r["head"], r["head"])
        t = zh.get(r["tail"], r["tail"])
        r2 = dict(r)
        r2["head"], r2["tail"] = h, t
        rows.append(r2)
    added = [json.loads(l) for l in open(ADD, encoding="utf-8") if l.strip()]

    seen = {(r["head"].lower(), r["rel"], r["tail"].lower()) for r in rows}
    kept, dup = 0, 0
    for e in added:
        h = zh.get(e["head"], e["head"])
        t = zh.get(e["tail"], e["tail"])
        h, t = pit.get(h, h), pit.get(t, t)
        k = (h.lower(), e["rel"], t.lower())
        if k in seen:
            dup += 1
            continue
        seen.add(k)
        rows.append({"head": h, "head_type": e["head_type"], "rel": e["rel"],
                     "tail": t, "tail_type": e["tail_type"],
                     "evidence": e.get("evidence", ""), "section": e.get("section", ""),
                     "head_raw": e["head"], "tail_raw": e["tail"]})
        kept += 1

    nodes = set()
    for r in rows:
        nodes.add(r["head"])
        nodes.add(r["tail"])
    print(f"补进 {kept} 条（重复 {dup}）→ 共 {len(rows)} 条 / {len(nodes)} 节点")

    # 连通性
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
    comps = Counter(find(n) for n in nodes)
    sizes = sorted(comps.values(), reverse=True)
    print(f"分量 {len(sizes)}，最大 {sizes[0]}（{sizes[0]/len(nodes):.1%}），两点块 {sum(1 for s in sizes if s == 2)}")

    if dry:
        return
    with open(OUT, "w", encoding="utf-8") as fh:
        for r in rows:
            fh.write(json.dumps(r, ensure_ascii=False) + "\n")
    print(f"写到 {OUT}")


if __name__ == "__main__":
    main()
