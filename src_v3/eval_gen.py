"""P8 出题：让模型从 14 份文档里出候选题，我核原文。

分工：
- 模型负责「想出题目、指定答案要点、抄一句原文当证据」
- 我负责「那句话真的在这份文档里」和「要点判得对不对」
  金标不许凭记性，必须 grep 得到。

产出 data/v3/eval_candidates.json，人工筛过之后另存 eval_company.json。

用法：
    python src_v3/eval_gen.py            # 出题
    python src_v3/eval_gen.py --verify   # 只核已有候选的 evidence 能不能对上原文
"""
from __future__ import annotations

import argparse
import json
import re
import sys
from pathlib import Path

ROOT = Path(r"E:\项目\1")
DOCS = ROOT / "data" / "company" / "docs"
OUT = ROOT / "data" / "v3" / "eval_candidates.json"
VIS = ROOT / "data" / "company" / "visibility.json"

SYS = """你在给一家 AI 基础设施公司的内部知识库出评测题。

要求：
1. 每题必须**只能**用给到的那份文档回答，不许考需要跨文档拼接的东西。
2. `evidence` 必须从文档里**原样抄一句连续的话**，不许改写、不许省略中间、不许拼接两处。
   这一句要能单独支撑答案。
3. `must` 是答案里必须出现的关键事实（数字、名称、口径），2-3 个，写短，别写整句。
4. `must_not` 是容易被答错的说法（比如把旧口径当现行口径），没有就空数组。
5. 题目要像一个真员工会问的，别出「这份文档讲了什么」这种。
6. 至少一道题要考「同一件事有两个数/两个说法」。

只回 JSON 数组，不要解释：
[
  {"question": "...", "must": ["500ms"], "must_not": ["300ms"], "evidence": "文档里的原句", "why": "这题考什么"}
]
"""


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--verify", action="store_true")
    ap.add_argument("--per-doc", type=int, default=2)
    args = ap.parse_args()

    sys.path.insert(0, str(ROOT / "src_v3"))

    if args.verify:
        cands = json.loads(OUT.read_text(encoding="utf-8"))
        bad = 0
        for c in cands:
            doc = c["doc"]
            text = (DOCS / f"{doc}.md").read_text(encoding="utf-8")
            flat = re.sub(r"\s+", "", text)
            ev = re.sub(r"\s+", "", c.get("evidence") or "")
            ok = bool(ev) and ev in flat
            if not ok:
                bad += 1
                print(f"[对不上] {doc}｜{c['question']}\n    抄的：{c.get('evidence')}")
        print(f"\n候选 {len(cands)} 条，evidence 对不上原文的 {bad} 条")
        return 1 if bad else 0

    from llm import chat_json
    from visibility_policy import frontmatter

    all_cands = []
    for p in sorted(DOCS.glob("*.md")):
        doc = p.stem
        text = p.read_text(encoding="utf-8")
        fm = frontmatter(p)
        body = text[:6000]
        try:
            got = chat_json([
                {"role": "system", "content": SYS},
                {"role": "user", "content": f"文档名：{doc}\n标题：{fm.get('title','')}\n\n{body}\n\n"
                                            f"请出 {args.per_doc} 道题。"},
            ], max_tokens=6000)
        except Exception as e:
            print(f"[跳过] {doc}: {type(e).__name__}: {e}")
            continue
        if isinstance(got, dict):
            got = got.get("questions") or [got]
        for g in got:
            if not isinstance(g, dict):
                continue
            all_cands.append({
                "doc": doc,
                "question": str(g.get("question") or "").strip(),
                "must": [str(x) for x in (g.get("must") or [])],
                "must_not": [str(x) for x in (g.get("must_not") or [])],
                "evidence": str(g.get("evidence") or "").strip(),
                "why": str(g.get("why") or "").strip(),
            })
        print(f"{doc}: 出 {len(got)} 道")

    OUT.write_text(json.dumps(all_cands, ensure_ascii=False, indent=2), encoding="utf-8")
    print(f"\n候选 {len(all_cands)} 条 -> {OUT}")
    print("下一步：--verify 核原文，再人工筛成 eval_company.json")
    return 0


if __name__ == "__main__":
    sys.exit(main())
