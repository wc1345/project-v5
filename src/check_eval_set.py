"""校验评测集：evidence 能不能在原文里找到。

WorkBuddy 出的题最怕「原文是编的」。这里逐条去对应 md 里找，允许大小写和空白差异，
找不到就报出来——找不到的那条题不能进评测集。

用法：
  E:/项目/.venv/Scripts/python.exe src/check_eval_set.py
"""
import json
import re
import sys
from pathlib import Path

sys.stdout.reconfigure(encoding="utf-8", errors="replace")
ROOT = Path(__file__).resolve().parent.parent
EVAL = ROOT / "data" / "eval" / "eval_set.jsonl"
MD = ROOT / "data" / "raw" / "md"


def norm(s: str) -> str:
    s = s.lower().replace("`", "").replace("*", "")
    return re.sub(r"\s+", " ", s).strip()


def main():
    if not EVAL.exists():
        print(f"没有 {EVAL}，等 WorkBuddy 出完题")
        return 1
    rows = [json.loads(l) for l in EVAL.read_text(encoding="utf-8").splitlines() if l.strip()]
    print(f"{len(rows)} 道题")

    miss, bad_src, seen = [], [], {}
    for r in rows:
        for k in ("id", "type", "q", "expected", "evidence", "source"):
            if not (r.get(k) or "").strip():
                miss.append(f"{r.get('id','?')} 缺字段 {k}")
        src = MD / (r.get("source") or "")
        if not src.exists():
            # 抓下来的 md 是扁平存的：models/yolo26.md → models__yolo26.md
            alt = MD / (r.get("source") or "").replace("/", "__")
            if alt.exists():
                src = alt
            else:
                bad_src.append(f"{r.get('id')} 源文件不存在：{r.get('source')}")
                continue
        text = norm(src.read_text(encoding="utf-8", errors="replace"))
        if norm(r.get("evidence", "")) not in text:
            miss.append(f"{r.get('id')} evidence 在 {r.get('source')} 里找不到")
        seen[r.get("q", "")] = seen.get(r.get("q", ""), 0) + 1

    dup = [q for q, c in seen.items() if c > 1]
    for d in dup:
        miss.append(f"重复的题：{d}")

    if miss or bad_src:
        print(f"有 {len(miss) + len(bad_src)} 处问题：")
        for m in (bad_src + miss)[:20]:
            print("  " + m)
        return 1
    print("全部通过：字段齐、原文都能对上、没有重复。")
    types = {}
    for r in rows:
        types[r["type"]] = types.get(r["type"], 0) + 1
    print("题型分布：", types)
    return 0


if __name__ == "__main__":
    sys.exit(main())
