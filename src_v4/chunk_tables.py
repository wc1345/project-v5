# -*- coding: utf-8 -*-
"""V4 表格切块：一行 → 一块，进向量库。

为什么要这个
------------
V4 的表格走映射通道，出的是三元组（`src_v4/mappers.py`），**不进向量库**。
结果是：图里答得出「恒远制造文档量 8600」，但 search_docs 检索不到那一行原文——
评测里 agent 就说过「出处『客户清单_2026H2』不在我可读的文档里，这个数我只在图事实里见到」。
图事实有出处，可那份出处没有正文，agent 没法核，也没法把两个数摆一起比。

补法不是把表格塞成 markdown 表（检索命不中），而是**一行一块**，正文就用映射阶段
已经记下来的那一行原文（`raw` 字段，形如 `客户名称=恒远制造; 行业=制造; 文档量=8600`）。
不重写、不润色、不编词——加一句自然的总结就有编进去的风险。

三个对齐点，动之前先看
----------------------
1. **chunk_id 跟图上的 evidence 同形**：`客户清单_2026H2.xlsx#row=2`。
   两边同形，才知道「图里那条事实」和「向量里这块正文」说的是同一行，
   也才查得到「这条边出自哪一行、这一行还写了什么」。
2. **doc_id 用带扩展名的文件名**：`visibility_tables.json` 的键就是这个名字，
   不带扩展名就对不上表，整份表会静默落回默认可见性（那就是越权洞）。
3. **可见性照表来**：合同清单是 exec + dept:销售，从表格这条路绕不过去。

用法：
    python src_v4/chunk_tables.py                     # 写出 data/v4/chunks_tables.jsonl
    python src_v4/chunk_tables.py --dry               # 只看统计
    python src_v4/chunk_tables.py --from triples_struct.jsonl
"""
from __future__ import annotations

import argparse
import json
import os
import sys
from collections import defaultdict

sys.stdout.reconfigure(encoding="utf-8", errors="replace")

ROOT = r"E:\项目\1"
V4 = os.path.join(ROOT, "data", "v4")
DEFAULT_FROM = os.path.join(V4, "triples_struct.jsonl")
DEFAULT_OUT = os.path.join(V4, "chunks_tables.jsonl")
VIS_TABLES = os.path.join(V4, "visibility_tables.json")


def load_vis() -> dict[str, list[str]]:
    try:
        return json.load(open(VIS_TABLES, encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as e:
        print(f"⚠ 读不到 {VIS_TABLES}：{e}")
        return {}


def collect(src: str) -> tuple[list[dict], list[str]]:
    """按 (文件名, 行号) 聚成一行一块。"""
    by_row: dict[tuple[str, str], str] = {}
    for line in open(src, encoding="utf-8"):
        line = line.strip()
        if not line:
            continue
        d = json.loads(line)
        ev = d.get("evidence") or ""
        if d.get("evidence_kind") != "row" or "#row=" not in ev:
            continue
        doc, _, rowno = ev.partition("#row=")
        key = (doc, rowno)
        # 同一行会产出好几条三元组，raw 是整行原文，取一份就够
        if key not in by_row and d.get("raw"):
            by_row[key] = d["raw"]

    vis = load_vis()
    chunks, notes = [], []

    def rownum(s: str) -> int:
        return int(s) if s.isdigit() else 0

    for (doc, rowno), raw in sorted(by_row.items(), key=lambda kv: (kv[0][0], rownum(kv[0][1]))):
        tags = vis.get(doc)
        if tags is None:
            # 没标就是没标：不许默认全开。落 all 的话，合同清单就从这条路过来了。
            tags = ["closed"]
            notes.append(f"{doc}：visibility_tables.json 里没有这份表，先按 closed 挡上")
        name = os.path.splitext(doc)[0]
        chunks.append({
            "docId": doc,                       # 带扩展名，跟 visibility_tables 的键一致
            "owner": "",
            "updated": "",
            "status": "",
            "url": "",
            "section": f"第 {rowno} 行",
            "text": f"{name} 第 {rowno} 行：{raw}",
            "tables": 1,
            "chunk_id": f"{doc}#row={rowno}",   # 跟图上 evidence 同形
            "_visibility": tags,
        })
    return chunks, notes


def main() -> int:
    ap = argparse.ArgumentParser(description="V4 表格一行一块")
    ap.add_argument("--from", dest="src", default=DEFAULT_FROM)
    ap.add_argument("--out", default=DEFAULT_OUT)
    ap.add_argument("--dry", action="store_true")
    a = ap.parse_args()

    if not os.path.exists(a.src):
        print(f"没有 {a.src}，先跑映射（src_v4/mappers.py）")
        return 2
    chunks, notes = collect(a.src)

    by_doc: dict[str, int] = defaultdict(int)
    for c in chunks:
        by_doc[c["docId"]] += 1
    chars = sum(len(c["text"]) for c in chunks)
    print(f"{'（dry run）' if a.dry else ''}表格切出 {len(chunks)} 块，总 {chars} 字\n")
    for d, n in sorted(by_doc.items(), key=lambda x: -x[1]):
        vis = next((c["_visibility"] for c in chunks if c["docId"] == d), [])
        print(f"  {d:30s} {n:4d} 块　可见性 {vis}")
    if notes:
        print("\n要留意的：")
        for n in notes:
            print(f"  · {n}")

    if not a.dry:
        with open(a.out, "w", encoding="utf-8") as f:
            for c in chunks:
                f.write(json.dumps(c, ensure_ascii=False) + "\n")
        # 合并可见性：文档通道那份 + 表格这份，一个 docId 一份标签。
        # vec_build 只认一个 --visibility-file，所以在这儿并。
        vis_all: dict[str, list[str]] = {}
        for p in (os.path.join(V4, "visibility_v4.json"), VIS_TABLES):
            try:
                vis_all.update(json.load(open(p, encoding="utf-8")))
            except (OSError, json.JSONDecodeError):
                pass
        vpath = os.path.join(V4, "visibility_chunks.json")
        json.dump(vis_all, open(vpath, "w", encoding="utf-8"), ensure_ascii=False, indent=2)
        print(f"\n写了 {len(chunks)} 块 → {a.out}")
        print(f"合并可见性 {len(vis_all)} 个 docId → {vpath}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
