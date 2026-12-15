"""边体检：每条关系的两端该是什么类，不符合的列出来。

这不是抽检，是规则筛。抽检靠不住——V2 那次「入库前抽检 20 条」就在这儿吃过亏。
P10 做增量那天更要用它：新抽出来的边不可能靠人一条条看。

规则（came from ontology.json 的定义，2026-12-08 定的）：
  OCCURRED_AT  尾必须是 参数值（时间）
  RECORDED_IN  尾必须是 文档
  MEASURES     尾必须是 参数值 / 指标
  RESPONSIBLE  尾 ∈ {人员, 技术, 流程, 产品}   ← 允许「岗位/产品负责某块」这种职责写法
  SERVES / CONTAINS / REQUIRES / 其他：不卡，只统计

跑：
  E:/项目/.venv/Scripts/python.exe src_v3/check_edges.py
  ... --file data/v3/triples_fixed.jsonl
退出码：0 全过 / 1 有违反
"""
from __future__ import annotations

import argparse
import json
import sys
from collections import Counter
from pathlib import Path

sys.stdout.reconfigure(encoding="utf-8", errors="replace")
ROOT = Path(__file__).resolve().parent.parent
DEFAULT = ROOT / "data" / "v3" / "triples_fixed.jsonl"

RULES = {
    "OCCURRED_AT": {"tail": {"参数值"}},
    "RECORDED_IN": {"tail": {"文档"}},
    "MEASURES": {"tail": {"参数值", "指标"}},
    "RESPONSIBLE": {"tail": {"人员", "技术", "流程", "产品"}},
}


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--file", default=str(DEFAULT))
    args = ap.parse_args()

    path = Path(args.file)
    rows = [json.loads(l) for l in path.read_text(encoding="utf-8").splitlines() if l.strip()]

    bad = []
    for r in rows:
        rule = RULES.get(r["rel_en"])
        if not rule:
            continue
        for side, allowed in rule.items():
            v = r[f"{side}_cls"]
            if v not in allowed:
                bad.append((r, side, v, allowed))

    print(f"边 {len(rows)}｜卡规则的关系 {sum(1 for r in rows if r['rel_en'] in RULES)} 种")
    print(f"违反 {len(bad)} 条")
    for r, side, v, allowed in bad:
        print(f"  ✗ {r['rel_en']:12s} {r['head']}({r['head_cls']}) -> {r['tail']}({r['tail_cls']})"
              f"   尾/头不该是 {v}")
    print("\n各关系类型条数：", dict(Counter(r["rel_en"] for r in rows).most_common()))
    return 1 if bad else 0


if __name__ == "__main__":
    sys.exit(main())
