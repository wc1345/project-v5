"""把孤岛核查的结果收回来：校验、抽出补的边、算它们能接上多少。

输入：
  data/island_result/res_NN.jsonl
  data/processed/triples_final.jsonl
  data/processed/chunks.jsonl
输出：
  data/processed/triples_added.jsonl   补的边（未翻译，未入库）
  data/processed/island_report.txt     统计

用法：
  E:/项目/.venv/Scripts/python.exe src/collect_island.py
"""
import json
import re
import sys
from collections import Counter
from pathlib import Path

sys.stdout.reconfigure(encoding="utf-8", errors="replace")
ROOT = Path(__file__).resolve().parent.parent
RES = ROOT / "data" / "island_result"
FINAL = ROOT / "data" / "processed" / "triples_final.jsonl"
CHUNKS = ROOT / "data" / "processed" / "chunks.jsonl"
OUT = ROOT / "data" / "processed" / "triples_added.jsonl"
REPORT = ROOT / "data" / "processed" / "island_report.txt"

ALLOWED_REL = {"SUPPORTS", "REQUIRES", "USES", "HAS_PARAM", "SOLVES", "CAUSES", "PART_OF", "COMPARES_WITH"}
ALLOWED_TYPE = {"Model", "Task", "Mode", "Parameter", "Concept", "Pitfall"}
FIELDS = ["head", "head_type", "rel", "tail", "tail_type", "evidence"]


def norm(s):
    return re.sub(r"[^a-z0-9\u4e00-\u9fff]", "", (s or "").lower())


def main():
    blob = norm(" ".join(json.loads(l).get("text", "") for l in open(CHUNKS, encoding="utf-8") if l.strip()))
    final = [json.loads(l) for l in open(FINAL, encoding="utf-8") if l.strip()]
    old_nodes = {r["head"] for r in final} | {r["tail"] for r in final}
    old_pairs = {(r["head"], r["rel"], r["tail"]) for r in final}

    stats = Counter()
    added, bad = [], []
    for f in sorted(RES.glob("res_*.jsonl")):
        for line in f.read_text(encoding="utf-8").splitlines():
            s = line.strip()
            if not s:
                continue
            try:
                v = json.loads(s)
            except json.JSONDecodeError:
                stats["坏行"] += 1
                continue
            if v.get("linked") is not True:
                stats["判无关联"] += 1
                continue
            stats["判漏抽"] += 1
            for e in v.get("extra") or []:
                if not all(str(e.get(k) or "").strip() for k in FIELDS):
                    stats["补边缺字段"] += 1
                    continue
                if e["rel"] not in ALLOWED_REL:
                    stats["关系不在白名单"] += 1
                    continue
                if e["head_type"] not in ALLOWED_TYPE or e["tail_type"] not in ALLOWED_TYPE:
                    stats["类型不在白名单"] += 1
                    continue
                if norm(e["evidence"]) not in blob:
                    stats["evidence 原文里找不到"] += 1
                    bad.append((e, "证据不在原文"))
                    continue
                k = (e["head"], e["rel"], e["tail"])
                if k in old_pairs:
                    stats["与已有边重复"] += 1
                    continue
                old_pairs.add(k)
                added.append({**{x: e[x] for x in FIELDS}, "section": e.get("section", "")})
                stats["收下"] += 1

    # 这些边能不能接上旧图
    attach = sum(1 for e in added if e["head"] in old_nodes or e["tail"] in old_nodes)
    new_nodes = {e["head"] for e in added} | {e["tail"] for e in added}
    new_only = new_nodes - old_nodes

    lines = [
        f"判漏抽 {stats['判漏抽']} 条，判无关联 {stats['判无关联']} 条",
        f"补边收下 {stats['收下']} 条",
        "丢掉：" + "，".join(f"{k} {v}" for k, v in stats.items()
                            if k in ("补边缺字段", "关系不在白名单", "类型不在白名单",
                                     "evidence 原文里找不到", "与已有边重复", "坏行")),
        f"其中一端能接上旧图：{attach} / {len(added)}",
        f"会引入的新节点：{len(new_only)}",
    ]
    print("\n".join(lines))
    with open(REPORT, "w", encoding="utf-8") as fh:
        fh.write("\n".join(lines) + "\n")
    with open(OUT, "w", encoding="utf-8") as fh:
        for e in added:
            fh.write(json.dumps(e, ensure_ascii=False) + "\n")
    print(f"\n写到 {OUT}")


if __name__ == "__main__":
    main()
