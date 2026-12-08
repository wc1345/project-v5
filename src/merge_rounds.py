"""把三轮抽取结果合并去重：r1（已有）+ r2（坑）+ r3（前置）。

输入：
  data/out/out_*.jsonl       第一轮（昨天跑的 675 条）
  data/out_r2/out_r2_*.jsonl 第二轮（坑）
  data/out_r3/out_r3_*.jsonl 第三轮（前置）

输出：data/processed/triples_merged_all.jsonl（跟 merge_triples.py 同格式）
同一 (head, rel, tail) 只留第一条，evidence 取第一条非空的。

用法：
  E:/项目/.venv/Scripts/python.exe src/merge_rounds.py
  ... --dry   只统计不写
"""
import argparse
import json
import sys
from collections import Counter
from pathlib import Path

sys.stdout.reconfigure(encoding="utf-8", errors="replace")
ROOT = Path(__file__).resolve().parent.parent
SRCS = [ROOT / "data" / "out", ROOT / "data" / "out_r2", ROOT / "data" / "out_r3"]
OUT = ROOT / "data" / "processed" / "triples_merged_all.jsonl"

ALLOWED_REL = {"SUPPORTS", "REQUIRES", "USES", "HAS_PARAM", "SOLVES", "CAUSES", "PART_OF", "COMPARES_WITH"}
ALLOWED_TYPE = {"Model", "Task", "Mode", "Parameter", "Concept", "Pitfall"}
FIELDS = ["head", "head_type", "rel", "tail", "tail_type", "evidence", "section"]


def parse(line):
    s = line.strip()
    if not s:
        return None, "空行"
    try:
        t = json.loads(s)
    except json.JSONDecodeError:
        return None, "不是 JSON"
    if not isinstance(t, dict):
        return None, "不是对象"
    miss = [k for k in FIELDS if not str(t.get(k) or "").strip()]
    if miss:
        return None, "缺字段 " + ",".join(miss)
    if t["rel"] not in ALLOWED_REL:
        return None, "关系不在白名单 " + t["rel"]
    if t["head_type"] not in ALLOWED_TYPE or t["tail_type"] not in ALLOWED_TYPE:
        return None, "实体类型不在白名单"
    return {k: str(t[k]).strip() for k in FIELDS}, None


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--dry", action="store_true")
    args = ap.parse_args()

    kept, bad = {}, Counter()
    per_round = Counter()
    for d in SRCS:
        files = sorted(d.glob("*.jsonl")) if d.exists() else []
        print(f"{d.name:8s} {len(files):3d} 个文件")
        for f in files:
            for line in f.read_text(encoding="utf-8").splitlines():
                row, err = parse(line)
                if err:
                    if line.strip():
                        bad[err] += 1
                    continue
                k = (row["head"], row["rel"], row["tail"])
                if k in kept:
                    if not kept[k]["evidence"]:
                        kept[k]["evidence"] = row["evidence"]
                    continue
                kept[k] = row
                per_round[d.name] += 1

    print(f"\n去重后 {len(kept)} 条")
    print("关系分布：", Counter(r["rel"] for r in kept.values()).most_common())
    if bad:
        print("丢弃：", bad.most_common())

    if args.dry:
        return
    OUT.parent.mkdir(parents=True, exist_ok=True)
    with OUT.open("w", encoding="utf-8") as fh:
        for r in kept.values():
            fh.write(json.dumps(r, ensure_ascii=False) + "\n")
    print(f"写到 {OUT}")


if __name__ == "__main__":
    main()
