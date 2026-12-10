# -*- coding: utf-8 -*-
"""三路合成一路。形状不同，字段先拉齐，再去重。

    表格  2830 条   evidence = 文件名#row=N     evidence_kind=row
    图      36 条   evidence = 文件名#node/edge  evidence_kind=graph_node
    文本   316 条   evidence = 原文那一句         evidence_kind=span（默认）

三路的 evidence 长得完全不一样，这不是缺陷，是来源不同：
表格没有「句子」，它只有行号；图没有句子，它只有节点和箭头。
所以合并不是把它们搓成一样，而是**都留着原样，加一个 kind 说清这是哪种**。

去重的口径：head + rel + tail 相同就算同一条事实，
但 evidence 各自保留（同一件事有两处出处是好事，评测要用）。

    python src_v4/merge.py
    python src_v4/merge.py --out data/v4/triples_all.jsonl
"""
from __future__ import annotations

import argparse
import json
import os
import sys
from collections import Counter, defaultdict

sys.stdout.reconfigure(errors="replace")

ROOT = r"E:\项目\1"
V4 = os.path.join(ROOT, "data", "v4")

SOURCES = [
    ("table", os.path.join(V4, "triples_struct.jsonl")),
    ("graph", os.path.join(V4, "triples_graph.jsonl")),
    ("text", os.path.join(V4, "triples_text.jsonl")),
]
DEFAULT_OUT = os.path.join(V4, "triples_all.jsonl")

# 表格那一路的文件名换过一次（triples_struct_1210.jsonl → triples_struct.jsonl）。
# 新名字不在就用旧名字，老数据也还能合。
_LEGACY = {"triples_struct.jsonl": "triples_struct_1210.jsonl"}


def load(path: str, source: str) -> list[dict]:
    if not os.path.isfile(path):
        old = _LEGACY.get(os.path.basename(path))
        if old:
            alt = os.path.join(os.path.dirname(path), old)
            if os.path.isfile(alt):
                path = alt
    if not os.path.isfile(path):
        return []
    out = []
    for line in open(path, encoding="utf-8"):
        line = line.strip()
        if not line:
            continue
        try:
            r = json.loads(line)
        except json.JSONDecodeError:
            continue
        if not (r.get("head") and r.get("rel") and r.get("tail")):
            continue
        r["source"] = source
        r.setdefault("evidence_kind",
                     "row" if source == "table"
                     else "graph_node" if source == "graph" else "span")
        out.append(r)
    return out


def load_roster() -> dict[str, str]:
    """花名册：姓名 → 工号。

    表格里引用一个人有两种写法：花名册自己发的是 `人员:EMP-0002`，
    别的表写的是 `人员:陈屿`。不接起来，同一个人在图上就是两个节点
    （12-10 数过：515 条按工号、302 条按名字，59 个人是两份）。
    读不到就返回空，空就是不做替换，不编。
    """
    import openpyxl
    p = os.path.join(V4, "raw", "05_人员组织", "员工花名册_2026-12.xlsx")
    if not os.path.isfile(p):
        return {}
    wb = openpyxl.load_workbook(p, read_only=True, data_only=True)
    it = wb.worksheets[0].iter_rows(values_only=True)
    hdr = [str(h).strip() if h else "" for h in next(it)]
    if "工号" not in hdr or "姓名" not in hdr:
        return {}
    ei, ni = hdr.index("工号"), hdr.index("姓名")
    out = {}
    for r in it:
        if r and len(r) > max(ei, ni) and r[ei] and r[ni]:
            out[str(r[ni]).strip()] = str(r[ei]).strip()
    return out


def main() -> int:
    ap = argparse.ArgumentParser(description="三路三元组合并")
    ap.add_argument("--out", default=DEFAULT_OUT)
    a = ap.parse_args()

    groups: dict[tuple, dict] = {}
    order: list[tuple] = []
    per_source = Counter()
    for source, path in SOURCES:
        rows = load(path, source)
        per_source[source] = len(rows)
        for r in rows:
            key = (r["head"], r["rel"], r["tail"])
            if key not in groups:
                groups[key] = {**r, "sources": {source}, "evidence_all": [
                    {"kind": r["evidence_kind"], "from": source, "text": r.get("evidence", "")}]}
                order.append(key)
            else:
                g = groups[key]
                g["sources"].add(source)
                g["evidence_all"].append({"kind": r["evidence_kind"], "from": source,
                                          "text": r.get("evidence", "")})

    # 名字桥：`人员:陈屿` → `人员:EMP-0002`。head/tail 这两个显示名不动，
    # 只把 id 归到一个工号上，同一个人就不再是图上两个节点。
    roster = load_roster()
    bridged = 0
    bridged_names: set[str] = set()
    if roster:
        for g in groups.values():
            for f in ("head_id", "tail_id"):
                v = g.get(f) or ""
                if v.startswith("人员:"):
                    nm = v[3:]
                    if not nm.startswith("EMP-") and nm in roster:
                        g[f] = f"人员:{roster[nm]}"
                        g["id_bridged"] = True
                        bridged += 1
                        bridged_names.add(nm)

    with open(a.out, "w", encoding="utf-8") as f:
        for k in order:
            g = groups[k]
            g["sources"] = sorted(g["sources"])
            f.write(json.dumps(g, ensure_ascii=False) + "\n")

    print(f"合并：{sum(per_source.values())} 条 → 去重后 {len(groups)} 条")
    for s, n in per_source.items():
        print(f"  {s:6s} {n:5d} 条")
    dup = sum(per_source.values()) - len(groups)
    print(f"  重复   {dup:5d} 条（同 head+rel+tail，出处各留各的）")
    if roster:
        print(f"\n名字桥：花名册 {len(roster)} 人，"
              f"把 {len(bridged_names)} 个人的 {bridged} 处按名字的引用接到工号上")
        miss = sorted({(g.get(f) or "")[3:] for g in groups.values()
                       for f in ("head_id", "tail_id")
                       if (g.get(f) or "").startswith("人员:")
                       and not (g.get(f) or "")[3:].startswith("EMP-")})
        if miss:
            print(f"  还接不上的 {len(miss)} 个名字：{miss[:10]}")

    cross = [k for k in order if len(groups[k]["sources"]) > 1]
    print(f"\n两条以上通道都提到的事：{len(cross)} 条")
    for k in cross[:10]:
        g = groups[k]
        print(f"  {g['head']} -{g['rel']}-> {g['tail']}   [{'+'.join(g['sources'])}]")

    rels = Counter(g["rel"] for g in groups.values())
    print(f"\n谓词 {len(rels)} 个，出现最多的 12 个：")
    for rel, n in rels.most_common(12):
        print(f"  {rel:10s} {n}")
    print(f"\n写到 {a.out}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
