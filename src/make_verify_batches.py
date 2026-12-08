"""给第四轮校验切批：每条边配回它所在的原文块，交给人/模型逐条判。

⚠️ 重跑会删掉 data/verify/ 下现有的 grp_*.txt 再重写。
   判定文件 vd_NN.jsonl 是按「批号 + 条号」对应回边的，批次一变，对应关系全错。
   所以：**已经判过的批次不要重跑**；要重切就先把 data/verdicts 挪走，判完再按新批次重判。
   12-05 那次 21 条「没找到原文」是靠 verify_fix/ 单独补的，没有重切全部。

输入：
  data/processed/triples_merged_all.jsonl   三轮合并后的边（未验方向）
  data/processed/chunks.jsonl               原始块
输出：
  data/verify/grp_NN.txt   每批一个，里面是若干条「原文 + 待判的边」

用法：
  E:/项目/.venv/Scripts/python.exe src/make_verify_batches.py --per 40
"""
import argparse
import json
import re
import sys
from pathlib import Path

sys.stdout.reconfigure(encoding="utf-8", errors="replace")
ROOT = Path(__file__).resolve().parent.parent
SRC = ROOT / "data" / "processed" / "triples_merged_all.jsonl"
CHUNKS = ROOT / "data" / "processed" / "chunks.jsonl"
OUT = ROOT / "data" / "verify"


def norm(s):
    """压成纯文字再比。

    12-05 修：原来只去掉非字母数字，markdown 链接的 URL 会当成内容留下来——
    `[YOLOE](/models/yoloe)` 变成 `yoloemodelsyoloe`，而 evidence 里是 `yoloeyoloworld`，
    中间插进一个 models，永远比不上。第四轮那 21 条「没找到原文」全栽在这儿。
    """
    s = re.sub(r"\[([^\]]+)\]\([^)]*\)", r"\1", s or "")   # [文字](链接) -> 文字
    return re.sub(r"[^a-z0-9\u4e00-\u9fff]", "", s.lower())


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--per", type=int, default=40, help="每批多少条边")
    ap.add_argument("--max-src", type=int, default=1400, help="每条配的原文最多多少字")
    args = ap.parse_args()

    chunks = [json.loads(l) for l in open(CHUNKS, encoding="utf-8") if l.strip()]
    texts = [(c.get("file", ""), c.get("section", ""), c.get("text", ""), norm(c.get("text", ""))) for c in chunks]

    rows = [json.loads(l) for l in open(SRC, encoding="utf-8") if l.strip()]
    # 去重，跟建图时一致
    seen, uniq = set(), []
    for r in rows:
        k = (r["head"], r["rel"], r["tail"])
        if k in seen:
            continue
        seen.add(k)
        uniq.append(r)

    OUT.mkdir(parents=True, exist_ok=True)
    for f in OUT.glob("grp_*.txt"):
        f.unlink()

    miss = 0
    for i in range(0, len(uniq), args.per):
        part = uniq[i:i + args.per]
        lines = []
        for j, r in enumerate(part, 1):
            ev = norm(r.get("evidence", ""))
            src = ""
            if ev:
                # 先用前 60 字找；找不到再拿中段、尾段各 25 字找（evidence 可能是拼的或跨块）
                probes = [ev[:60]]
                if len(ev) > 50:
                    mid = len(ev) // 2
                    probes += [ev[mid:mid + 25], ev[-25:]]
                for probe in probes:
                    if len(probe) < 12:
                        continue
                    for _f, _s, text, nt in texts:
                        if probe in nt:
                            src = text[: args.max_src]
                            break
                    if src:
                        break
            if not src:
                # 兜底：evidence 对不上时，找 head 和 tail 同时出现的那块（短的优先）
                h, t = norm(r["head"]), norm(r["tail"])
                cands = [(len(text), text) for _f, _s, text, nt in texts
                         if h and t and h in nt and t in nt]
                if cands:
                    cands.sort(key=lambda x: x[0])
                    src = cands[0][1][: args.max_src]
            if not src:
                miss += 1
                src = "（没找到对应原文块，evidence 是：" + (r.get("evidence") or "")[:200] + "）"
            lines.append(f"### 条 {j}")
            lines.append("原文：")
            lines.append(src.replace("\n", " ").strip())
            lines.append("待判：")
            lines.append(json.dumps({"head": r["head"], "head_type": r["head_type"], "rel": r["rel"],
                                     "tail": r["tail"], "tail_type": r["tail_type"]},
                                    ensure_ascii=False))
            lines.append("")
        num = i // args.per + 1
        (OUT / f"grp_{num:02d}.txt").write_text("\n".join(lines), encoding="utf-8")

    print(f"边 {len(uniq)} 条，切成 {(len(uniq) + args.per - 1) // args.per} 批 → {OUT}")
    print(f"没配上原文块的 {miss} 条（批文件里如实标了）")


if __name__ == "__main__":
    main()
