"""把第四轮校验的结果套回边表，筛掉不站得住的。

输入：
  data/processed/triples_merged_all.jsonl    参与校验的边（顺序必须跟切批时一致）
  data/verdicts/vd_NN.jsonl                  每批的判定
输出：
  data/processed/triples_checked.jsonl       留下来的边
  data/processed/rejected.tsv                被筛掉的，连同原因（可人工复核）

用法：
  E:/项目/.venv/Scripts/python.exe src/apply_verdicts.py
  ... --keep-dir   方向反的先留着，只标不删

判定口径：
  supported=false           丢
  direction_ok=false        丢（默认），--keep-dir 时留着
  rel_ok=false              留着但记一笔（关系类型换了也还有用）
"""
import argparse
import json
import sys
from collections import Counter
from pathlib import Path

sys.stdout.reconfigure(encoding="utf-8", errors="replace")
ROOT = Path(__file__).resolve().parent.parent
SRC = ROOT / "data" / "processed" / "triples_merged_all.jsonl"
VD = ROOT / "data" / "verdicts"
DST = ROOT / "data" / "processed" / "triples_checked.jsonl"
REJ = ROOT / "data" / "processed" / "rejected.tsv"
PER = 40   # 跟 make_verify_batches.py --per 一致


def uniq_rows():
    """跟切批脚本一模一样的去重，保证 index 对得上。"""
    seen, out = set(), []
    for line in open(SRC, encoding="utf-8"):
        if not line.strip():
            continue
        r = json.loads(line)
        k = (r["head"], r["rel"], r["tail"])
        if k in seen:
            continue
        seen.add(k)
        out.append(r)
    return out


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--keep-dir", action="store_true", help="方向反的也留着，只记录")
    ap.add_argument("--verdicts", default="", help="判定目录，默认 data/verdicts；合并过重判结果时给 data/verdicts_merged")
    args = ap.parse_args()

    rows = uniq_rows()
    verdict = {}
    vd = (ROOT / args.verdicts) if args.verdicts else VD
    files = sorted(vd.glob("vd_*.jsonl"))
    if not files:
        sys.exit(f"{VD} 里没有 vd_*.jsonl，第四轮还没跑")
    for f in files:
        try:
            n = int(f.stem.split("_")[1])
        except (IndexError, ValueError):
            continue
        for line in f.read_text(encoding="utf-8").splitlines():
            s = line.strip()
            if not s:
                continue
            try:
                v = json.loads(s)
            except json.JSONDecodeError:
                continue
            idx = v.get("index")
            if isinstance(idx, int):
                verdict[(n - 1) * PER + idx - 1] = v

    print(f"边 {len(rows)} 条，拿到判定 {len(verdict)} 条")

    kept, rejected = [], []
    stat = Counter()
    for i, r in enumerate(rows):
        v = verdict.get(i)
        if not v:
            stat["没有判定，保留"] += 1
            kept.append(r)
            continue
        sup = v.get("supported") is not False
        dir_ok = v.get("direction_ok") is not False
        rel_ok = v.get("rel_ok") is not False
        reason = (v.get("reason") or "").replace("\t", " ").strip()
        if not sup:
            rejected.append((r, "不支持", reason))
            stat["不支持"] += 1
            continue
        if not dir_ok and not args.keep_dir:
            rejected.append((r, "方向反", reason))
            stat["方向反"] += 1
            continue
        if not rel_ok:
            stat["关系类型存疑（保留）"] += 1
        kept.append(r)

    print("结果：", dict(stat))
    with open(DST, "w", encoding="utf-8") as fh:
        for r in kept:
            fh.write(json.dumps(r, ensure_ascii=False) + "\n")
    with open(REJ, "w", encoding="utf-8") as fh:
        fh.write("head\trel\ttail\t问题\t理由\n")
        for r, why, reason in rejected:
            fh.write(f"{r['head']}\t{r['rel']}\t{r['tail']}\t{why}\t{reason}\n")
    print(f"留下 {len(kept)} 条 → {DST}")
    print(f"筛掉 {len(rejected)} 条 → {REJ}（可以人工复核）")


if __name__ == "__main__":
    main()
