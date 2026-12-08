"""三轮合并后收口：英文名译成中文、模型变体归一、去重，出一份可直接入库的图。

输入：
  data/processed/triples_merged_all.jsonl   三轮合并后的原始边（默认）
  data/processed/triples_norm2.jsonl        校验 + 同义归并后的边（--src 指过去）
  data/name_zh_all.json                     英文名 → 中文译名
输出：
  data/processed/triples_final.jsonl        head/tail 是中文，head_raw/tail_raw 留英文原名

用法：
  E:/项目/.venv/Scripts/python.exe src/build_graph.py
  ... --dry   只统计
  ... --src data/processed/triples_norm2.jsonl   用第四轮校验后的边
"""
import argparse
import json
import re
import sys
from collections import Counter
from pathlib import Path

sys.stdout.reconfigure(encoding="utf-8", errors="replace")
ROOT = Path(__file__).resolve().parent.parent
SRC = ROOT / "data" / "processed" / "triples_merged_all.jsonl"
ZH = ROOT / "data" / "name_zh_all.json"
DST = ROOT / "data" / "processed" / "triples_final.jsonl"

BASE_RE = re.compile(r"^(YOLO\d+)", re.I)
# 只有这几类后缀才算「另一种东西」，其余（tasks、P2/P6 variants 这类概念）不折也不拆
TASK_WORDS = {
    "seg": "segment", "segment": "segment", "segmentation": "segment",
    "pose": "pose",
    "cls": "classification", "classification": "classification",
    "obb": "obb",
    "depth": "depth",
}
ZH_TASK = {
    "分割": "segment", "细分": "segment",
    "姿态": "pose",
    "分类": "classification",
    "深度": "depth",
    "旋转框": "obb",
}


def norm_model(name):
    """只折尺寸后缀（n/s/m/l/x），任务/导出后缀另立节点。

    2026-12-05 晚改：原来 DESC_RE / EXPORT_RE 把「YOLO26 detection export」
    「YOLO26 Segment models」全折进 YOLO26，于是「YOLO26 导出要外部 NMS 吗」
    会答「要」——其实只有 detection 导出这样。折的是不同东西，不是同一个。
    """
    s = name.strip()
    m = BASE_RE.match(s)
    if not m:
        return s
    base = m.group(1).upper()
    rest = s[m.end():]

    # 剥尺寸后缀：YOLO26n → YOLO26；YOLO26n-seg → -seg
    if rest and rest[0].lower() in "nsmlx" and (len(rest) == 1 or rest[1] in "-_"):
        rest = rest[1:]
    if not rest:
        return base

    low = rest.lower().replace("_", "-").lstrip("- ")
    if "export" in low or "导出" in rest:
        return f"{base}-detection-export" if ("detection" in low or "检测" in rest) else f"{base}-export"
    for w in re.findall(r"[a-z]+", low):
        if w in TASK_WORDS:
            return f"{base}-{TASK_WORDS[w]}"
    for zh, k in ZH_TASK.items():
        if zh in rest:
            return f"{base}-{k}"
    return f"{base}{rest}"


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--dry", action="store_true")
    ap.add_argument("--attach", action="store_true",
                    help="只并入能挂到旧图上的新边（两端都全新的丢掉），图不会散")
    ap.add_argument("--src", default=str(SRC), help="换输入文件，默认 triples_merged_all.jsonl")
    args = ap.parse_args()

    zh = {k: v["zh"].strip() for k, v in
          json.load(open(ZH, encoding="utf-8")).items() if v.get("zh")}
    rows = [json.loads(l) for l in open(args.src, encoding="utf-8") if l.strip()]

    pit = {}
    pm = ROOT / "data" / "processed" / "pitfall_merge.tsv"
    if pm.exists():
        for line in open(pm, encoding="utf-8"):
            parts = line.rstrip("\n").split("\t")
            if len(parts) >= 2 and parts[0].strip() and parts[1].strip():
                pit[parts[0].strip()] = parts[1].strip()
        print(f"坑名同义表 {len(pit)} 条")

    old_nodes = set()
    if args.attach:
        for line in open(ROOT / "data" / "processed" / "triples_norm.jsonl", encoding="utf-8"):
            r = json.loads(line)
            old_nodes.add(norm_model(zh.get(r["head"], r["head"])))
            old_nodes.add(norm_model(zh.get(r["tail"], r["tail"])))
        print(f"旧图节点 {len(old_nodes)}")

    def conv(raw):
        s = (raw or "").strip()
        s = zh.get(s, s)
        s = norm_model(s)
        # 坑名同义归并（WorkBuddy 判的，经 apply_pitfall_merge.py 转成表）。
        # 表不在就跳过——不拦着整条链跑。
        return pit.get(s, s)

    kept, dropped = {}, Counter()
    for r in rows:
        h, t = conv(r["head"]), conv(r["tail"])
        if not h or not t:
            dropped["空名"] += 1
            continue
        if args.attach and h not in old_nodes and t not in old_nodes:
            dropped["两端都是新节点"] += 1
            continue
        if h == t:
            dropped["自连"] += 1
            continue
        k = (h.lower(), r["rel"], t.lower())
        if k in kept:
            dropped["重复"] += 1
            if not kept[k]["evidence"] and r.get("evidence"):
                kept[k]["evidence"] = r["evidence"]
            continue
        kept[k] = {
            "head": h, "head_type": r["head_type"], "rel": r["rel"],
            "tail": t, "tail_type": r["tail_type"],
            "evidence": r.get("evidence") or "", "section": r.get("section") or "",
            "head_raw": r["head"], "tail_raw": r["tail"],
        }

    print(f"{len(rows)} 条 → {len(kept)} 条（丢掉 {dict(dropped)}）")
    print("关系分布：", Counter(v["rel"] for v in kept.values()).most_common())

    nodes = set()
    for v in kept.values():
        nodes.add(v["head"])
        nodes.add(v["tail"])
    print(f"节点 {len(nodes)}")
    kinds = Counter()
    for v in kept.values():
        kinds[v["head_type"]] += 1
        kinds[v["tail_type"]] += 1
    print("类型（按出现次数）：", kinds.most_common())

    if args.dry:
        return
    with open(DST, "w", encoding="utf-8") as fh:
        for v in kept.values():
            fh.write(json.dumps(v, ensure_ascii=False) + "\n")
    print(f"写到 {DST}")


if __name__ == "__main__":
    main()
