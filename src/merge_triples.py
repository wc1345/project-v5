"""把 29 批结果合并、校验、去重，然后量连通性。

要看的几个数：
  - 有多少行不合规（字段缺、关系不在白名单）
  - 去重后剩多少
  - 节点数、边数、连通分量、最大分量占比、孤立点
"""
from __future__ import annotations

import json
import re
import sys
from collections import Counter, defaultdict
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
OUT = ROOT / "data" / "out"
MERGED = ROOT / "data" / "processed" / "triples_merged.jsonl"

ALLOWED_REL = {"SUPPORTS", "REQUIRES", "USES", "HAS_PARAM", "SOLVES", "CAUSES", "PART_OF", "COMPARES_WITH"}
ALLOWED_TYPE = {"Model", "Task", "Mode", "Parameter", "Concept", "Pitfall"}


def load() -> tuple[list[dict], list[str]]:
    rows: list[dict] = []
    bad: list[str] = []
    for f in sorted(OUT.glob("out_*.jsonl")):
        for i, line in enumerate(f.read_text(encoding="utf-8").splitlines(), 1):
            s = line.strip()
            if not s:
                continue
            s2 = re.sub(r"^```(?:json)?", "", s)
            s2 = re.sub(r"```$", "", s2).strip()
            try:
                r = json.loads(s2)
            except json.JSONDecodeError:
                bad.append(f"{f.name}:{i} 不是合法 JSON")
                continue
            if not isinstance(r, dict) or not (r.get("head") and r.get("rel") and r.get("tail")):
                bad.append(f"{f.name}:{i} 缺字段")
                continue
            r["rel"] = str(r["rel"]).strip().upper()
            if r["rel"] not in ALLOWED_REL:
                bad.append(f"{f.name}:{i} 关系不在白名单 {r['rel']}")
                continue
            if r.get("head_type") not in ALLOWED_TYPE or r.get("tail_type") not in ALLOWED_TYPE:
                bad.append(f"{f.name}:{i} 类型不在白名单")
                continue
            r["head"] = str(r["head"]).strip()
            r["tail"] = str(r["tail"]).strip()
            r["file"] = f.stem.replace("out_", "batch_")
            rows.append(r)
    return rows, bad


def main() -> None:
    rows, bad = load()
    print(f"读到 {len(rows)} 条，不合规 {len(bad)} 条")
    for b in bad[:8]:
        print("  !", b)

    # 去重
    seen: set[tuple] = set()
    uniq: list[dict] = []
    for r in rows:
        k = (r["head"].lower(), r["rel"], r["tail"].lower())
        if k in seen:
            continue
        seen.add(k)
        uniq.append(r)
    print(f"去重后 {len(uniq)} 条（重复 {len(rows) - len(uniq)}）")

    MERGED.parent.mkdir(parents=True, exist_ok=True)
    with MERGED.open("w", encoding="utf-8") as fh:
        for r in uniq:
            fh.write(json.dumps(r, ensure_ascii=False) + "\n")

    # 分布
    print("\n实体类型:", dict(Counter(r["head_type"] for r in uniq).most_common()))
    print("关系类型:", dict(Counter(r["rel"] for r in uniq).most_common()))

    # 连通性
    parent: dict[str, str] = {}

    def find(x: str) -> str:
        parent.setdefault(x, x)
        while parent[x] != x:
            parent[x] = parent[parent[x]]
            x = parent[x]
        return x

    def union(a: str, b: str) -> None:
        ra, rb = find(a), find(b)
        if ra != rb:
            parent[ra] = rb

    nodes: set[str] = set()
    deg: Counter = Counter()
    for r in uniq:
        nodes.add(r["head"])
        nodes.add(r["tail"])
        deg[r["head"]] += 1
        deg[r["tail"]] += 1
        union(r["head"], r["tail"])

    comps: dict[str, list[str]] = defaultdict(list)
    for n in nodes:
        comps[find(n)].append(n)
    sizes = sorted((len(v) for v in comps.values()), reverse=True)

    print(f"\n节点 {len(nodes)}，边 {len(uniq)}，连通分量 {len(sizes)}")
    print(f"最大分量 {sizes[0]} 节点（占 {sizes[0] / len(nodes):.1%}）")
    print(f"分量大小前 10: {sizes[:10]}")
    print(f"孤立点（度为 1）: {sum(1 for n in nodes if deg[n] == 1)}")

    big = comps[max(comps, key=lambda k: len(comps[k]))]
    print(f"\n最大分量里的节点（前 20）: {sorted(big)[:20]}")
    print(f"\n最大分量里出现最多的: {Counter(x for n in big for r in uniq if r['head']==n or r['tail']==n for x in [n]).most_common(10)}")
    print(f"\n合并输出 → {MERGED}")


if __name__ == "__main__":
    sys.exit(main())
