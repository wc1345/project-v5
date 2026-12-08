"""把 715 块切成小批，给 WorkBuddy 一批一批地处理。

每批 PER_BATCH 块，写成 data/batches/batch_01.txt 这样的纯文本，
块与块之间用 ===== 分隔，每块带编号和出处，方便它写结果时对上。
"""
from __future__ import annotations

import json
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
CHUNKS = ROOT / "data" / "processed" / "chunks.jsonl"
OUT = ROOT / "data" / "batches"
PER_BATCH = 25

rows = [json.loads(l) for l in CHUNKS.read_text(encoding="utf-8").splitlines() if l.strip()]
OUT.mkdir(parents=True, exist_ok=True)

n = 0
batch: list[str] = []
idx = 0
for i, c in enumerate(rows, 1):
    idx += 1
    batch.append(
        f"### 块 {idx}  [{c['slug']} :: {c['section']}]\n\n{c['text']}\n"
    )
    if len(batch) == PER_BATCH or i == len(rows):
        n += 1
        path = OUT / f"batch_{n:02d}.txt"
        header = (
            f"# 第 {n} 批，共 {len(batch)} 块（全局第 {i - len(batch) + 1} 到 {i} 块）\n"
            f"# 原始出处见每块标题的方括号\n\n"
        )
        path.write_text(header + "\n".join(batch), encoding="utf-8")
        batch = []
        idx = 0

print(f"{len(rows)} 块 → {n} 批，每批 {PER_BATCH} 块，输出在 {OUT}")
