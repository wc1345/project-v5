"""用评测集跑 agent（A 套），出一张能人工判分的表。

不算分——只把「预期答案」和「agent 实际答的」并排摆出来，判分栏留空。
另外算一个参考量：agent 的答案有没有碰到 evidence 里的关键词（字面重合），
只是提示，不是分数。

用法：
  E:/项目/.venv/Scripts/python.exe src/eval_agent.py
"""
import json
import os
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(HERE)
sys.stdout.reconfigure(encoding="utf-8", errors="replace")
KB = os.path.join(os.path.dirname(ROOT), "知识图谱")
sys.path.insert(0, KB)

import agent_kg  # noqa: E402

EVAL = os.path.join(HERE, "..", "data", "eval", "eval_set.jsonl")
OUT = os.path.join(HERE, "..", "docs", "评测-2026-12-06.md")


def bigrams(s: str) -> set[str]:
    s = "".join(ch for ch in (s or "").lower() if ch.strip())
    return {s[i:i + 2] for i in range(len(s) - 1)} if len(s) >= 2 else {s}


rows = [json.loads(l) for l in open(EVAL, encoding="utf-8") if l.strip()]
ag = agent_kg.build()

md = ["# 评测：agent（A 套）", "",
      f"题集 `data/eval/eval_set.jsonl`，{len(rows)} 道。**判分栏留空。**", "",
      "「字面重合」只是提示：agent 的答案和原文证据有多少二元组重合，低不一定错（它用自己的话），高也不一定对（可能抄了没理解）。", ""]
hits = 0
used_vec = 0
for r in rows:
    out = agent_kg.ask(ag, r["q"])
    ans = out["answer"]
    ev = r.get("evidence", "")
    sc = len(bigrams(ans) & bigrams(ev)) / (len(bigrams(ev)) or 1)
    hits += sc >= 0.25
    vec = sum(1 for c in out["calls"] if c.startswith("search_docs"))
    used_vec += vec > 0
    print(f"{r['id']} 工具{out['n_tools']}次(向量{vec}) 重合{sc:.2f} {ans[:36].replace(chr(10),' ')}")
    md += [f"## {r['id']}　{r['q']}", "",
           f"*类型*：{r['type']}　*工具*：{out['n_tools']} 次（向量 {vec} 次）　*字面重合*：{sc:.2f}", "",
           "**预期**：", "", "```", r["expected"], "```", "",
           "**原文**：", "", f"> {ev}", f"> — {r['source']}", "",
           "**agent 答**：", "", "```", ans, "```", "",
           "**判分**：☐ 对　☐ 部分对　☐ 错　☐ 答非所问", ""]

md += ["## 汇总", "",
       f"- 字面重合 ≥0.25 的有 {hits}/{len(rows)} 道（只作参考）",
       f"- 用到 `search_docs`（向量）的有 {used_vec}/{len(rows)} 道", ""]
open(OUT, "w", encoding="utf-8").write("\n".join(md))
print("写到", OUT)
