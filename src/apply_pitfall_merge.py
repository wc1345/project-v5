"""把 WorkBuddy 判出来的坑名同义组转成一张合并表，供 build_graph 用。

输入：data/merge2_out/gp_NN.jsonl（每行 {"group","names","keep","reason"}）
输出：data/pitfall_merge.tsv（旧名 \t 保留名 \t 理由）

校验（有一条不过就停下，不写文件）：
  - keep 必须在 names 里
  - 组里至少有 2 个名字
  - 同一个旧名不能出现在两组
  - 名字不能自己指自己

用法：
  E:/项目/.venv/Scripts/python.exe src/apply_pitfall_merge.py [--dry] [--out 路径]
"""
import json
import sys
from pathlib import Path

sys.stdout.reconfigure(encoding="utf-8", errors="replace")
ROOT = Path(__file__).resolve().parent.parent
SRC = ROOT / "data" / "merge2_out"
OUT = ROOT / "data" / "processed" / "pitfall_merge.tsv"


def main():
    args = sys.argv[1:]
    dry = "--dry" in args
    out = Path(args[args.index("--out") + 1]) if "--out" in args else OUT

    files = sorted(SRC.glob("gp_*.jsonl"))
    if not files:
        print(f"没找到判定文件（{SRC}/gp_*.jsonl），先让 WorkBuddy 跑完")
        return 1

    groups, problems = [], []
    seen: dict[str, str] = {}
    for f in files:
        for lineno, line in enumerate(f.read_text(encoding="utf-8").splitlines(), 1):
            line = line.strip()
            if not line:
                continue
            try:
                g = json.loads(line)
            except Exception as e:  # noqa: BLE001
                problems.append(f"{f.name}:{lineno} 不是合法 JSON：{e}")
                continue
            names = [str(x).strip() for x in (g.get("names") or []) if str(x).strip()]
            keep = str(g.get("keep") or "").strip()
            if len(names) < 2:
                problems.append(f"{f.name}:{lineno} 组里只有 {len(names)} 个名字")
                continue
            if keep not in names:
                problems.append(f"{f.name}:{lineno} keep「{keep}」不在 names 里")
                continue
            for n in names:
                if n == keep:
                    continue
                if n in seen and seen[n] != keep:
                    problems.append(f"{f.name}:{lineno}「{n}」同时指向「{seen[n]}」和「{keep}」")
                    continue
                seen[n] = keep
            groups.append((names, keep, g.get("reason") or ""))

    if problems:
        print(f"有 {len(problems)} 处问题，没写文件：")
        for p in problems[:20]:
            print("  " + p)
        return 1

    rows = sorted(seen.items())
    print(f"{len(files)} 个文件，{len(groups)} 组，{len(rows)} 个旧名要并")
    if dry:
        for k, v in rows[:15]:
            print(f"  {k}  →  {v}")
        return 0
    out.parent.mkdir(parents=True, exist_ok=True)
    reason_of = {n: r for names, keep, r in groups for n in names if n != keep}
    out.write_text(
        "\n".join(f"{k}\t{v}\t{(reason_of.get(k) or '').strip()}" for k, v in rows) + "\n",
        encoding="utf-8")
    print(f"写到 {out}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
