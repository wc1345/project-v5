"""按 edge_fixes.json 修边，产出 triples_fixed.jsonl。

修的是「抽取层留下的个别错边」，不是重抽。每条修动都带 why，改完能在 git 里看见 diff。

跑法：
  E:/项目/.venv/Scripts/python.exe src_v3/fix_edges.py
  ... --dry   只看会改什么，不写文件
"""
from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

sys.stdout.reconfigure(encoding="utf-8", errors="replace")
ROOT = Path(__file__).resolve().parent.parent
SRC = ROOT / "data" / "v3" / "triples_v1.jsonl"
FIX = ROOT / "data" / "v3" / "edge_fixes.json"
OUT = ROOT / "data" / "v3" / "triples_fixed.jsonl"


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--dry", action="store_true")
    args = ap.parse_args()

    rows = [json.loads(l) for l in SRC.read_text(encoding="utf-8").splitlines() if l.strip()]
    fixes = json.loads(FIX.read_text(encoding="utf-8"))

    used, out, dropped = set(), [], 0
    for r in rows:
        hit = None
        for i, f in enumerate(fixes):
            if (r["chunk_id"] == f["chunk_id"] and r["head"] == f["head"]
                    and r["tail"] == f["tail"] and r["rel_en"] == f["rel_en"]):
                hit = (i, f)
                break
        if hit:
            i, f = hit
            used.add(i)
            if f["action"] == "drop":
                dropped += 1
                print(f"  删  {r['head']} -{r['rel_en']}-> {r['tail']}   ({f['why'][:30]})")
                continue
            if f["action"] == "set_rel":
                print(f"  改  {r['head']} -{r['rel_en']}-> {r['tail']}  ⇒  -{f['new_rel_en']}->")
                r["rel_en"] = f["new_rel_en"]
                r["rel_cls"] = f.get("new_rel_cls", "其他")
                r["rel_note"] = f["why"]
        out.append(r)

    missed = [f for i, f in enumerate(fixes) if i not in used]
    for f in missed:
        print(f"  [warn] 没匹配到：{f['head']} -{f['rel_en']}-> {f['tail']}")

    print(f"边 {len(rows)} → {len(out)}（删 {dropped}，改 {len(used) - dropped}）")
    if not args.dry:
        with OUT.open("w", encoding="utf-8") as fh:
            for r in out:
                fh.write(json.dumps(r, ensure_ascii=False) + "\n")
        print(f"→ {OUT.name}")
    return 1 if missed else 0


if __name__ == "__main__":
    sys.exit(main())
