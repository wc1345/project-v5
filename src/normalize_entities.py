"""把三元组里的实体名规范化，再重算连通性。

只做两类合并，不乱合：
  1. 模型尺寸后缀：YOLO26n / YOLO26s / YOLO26m / YOLO26l / YOLO26x → YOLO26
  2. 大小写：Object Detection 和 object detection 算同一个，用先出现的写法

**任务/导出后缀不折**（12-06 改）：YOLO26n-seg、YOLO26 Pose models、
YOLO26 detection export 各自是另一个东西。折进 YOLO26 会让「YOLO26 导出要
外部 NMS 吗」答成「要」。规则统一走 build_graph.norm_model，这里不留第二份。

合并后如果 head == tail，丢掉（自己连自己没意义）。
"""
from __future__ import annotations

import json
import re
import sys
from collections import Counter, defaultdict
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from build_graph import norm_model  # noqa: E402  变体规则只有一份

ROOT = Path(__file__).resolve().parent.parent
SRC = ROOT / "data" / "processed" / "triples_merged.jsonl"
DST = ROOT / "data" / "processed" / "triples_norm.jsonl"
MAP_LOG = ROOT / "data" / "processed" / "alias_map.tsv"


def _paths():
    """允许换输入输出：校验后的边表叫 triples_checked.jsonl，跑完归并写成 triples_norm2.jsonl。"""
    import argparse
    ap = argparse.ArgumentParser()
    ap.add_argument("--src", default=str(SRC))
    ap.add_argument("--dst", default=str(DST))
    ap.add_argument("--map", default=str(MAP_LOG))
    a = ap.parse_args()
    return Path(a.src), Path(a.dst), Path(a.map)


def main() -> None:
    SRC, DST, MAP_LOG = _paths()
    rows = [json.loads(l) for l in SRC.read_text(encoding="utf-8").splitlines() if l.strip()]

    alias: dict[str, str] = {}
    # 大小写归一：先扫一遍，同一个 lower 取出现最多的写法
    cnt = Counter()
    for r in rows:
        for k in ("head", "tail"):
            cnt[r[k]] += 1
    by_lower: dict[str, list[tuple[str, int]]] = defaultdict(list)
    for name, c in cnt.items():
        by_lower[name.lower()].append((name, c))

    for low, forms in by_lower.items():
        if len(forms) == 1:
            continue
        forms.sort(key=lambda x: (-x[1], x[0]))
        keep = forms[0][0]
        for name, _ in forms[1:]:
            alias[name] = keep

    # 模型变体
    for name in cnt:
        if "yolo" in name.lower():
            n = norm_model(name)
            if n != name:
                alias[name] = n

    print(f"别名表 {len(alias)} 条")
    if alias:
        MAP_LOG.write_text(
            "\n".join(f"{k}\t{v}" for k, v in sorted(alias.items())), encoding="utf-8"
        )
        for k, v in sorted(alias.items())[:15]:
            print(f"  {k}  →  {v}")
        if len(alias) > 15:
            print(f"  …… 共 {len(alias)} 条，全表在 {MAP_LOG}")

    def fix(x: str) -> str:
        return alias.get(x, x)

    out: list[dict] = []
    dropped = 0
    seen: set[tuple] = set()
    for r in rows:
        h, t = fix(r["head"]), fix(r["tail"])
        if h == t:
            dropped += 1
            continue
        k = (h.lower(), r["rel"], t.lower())
        if k in seen:
            dropped += 1
            continue
        seen.add(k)
        r2 = dict(r)
        r2["head"], r2["tail"] = h, t
        r2["head_raw"], r2["tail_raw"] = r["head"], r["tail"]
        out.append(r2)

    with DST.open("w", encoding="utf-8") as fh:
        for r in out:
            fh.write(json.dumps(r, ensure_ascii=False) + "\n")

    print(f"\n合并前 {len(rows)} 条 → 合并后 {len(out)} 条（丢掉 {dropped} 条：自连或重复）")

    # 重算连通性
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
    for r in out:
        nodes.add(r["head"])
        nodes.add(r["tail"])
        deg[r["head"]] += 1
        deg[r["tail"]] += 1
        union(r["head"], r["tail"])

    comps: dict[str, list[str]] = defaultdict(list)
    for n in nodes:
        comps[find(n)].append(n)
    sizes = sorted((len(v) for v in comps.values()), reverse=True)

    print(f"节点 {len(nodes)}，边 {len(out)}，连通分量 {len(sizes)}")
    print(f"最大分量 {sizes[0]} 节点（占 {sizes[0] / len(nodes):.1%}）")
    print(f"分量前 10: {sizes[:10]}")
    print(f"只出现一次: {sum(1 for n in nodes if deg[n] == 1)}")
    print(f"\n输出 → {DST}")


if __name__ == "__main__":
    sys.exit(main())
