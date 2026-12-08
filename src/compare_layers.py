"""生成对照表：同一批题，检索层（规则）和 agent（模型调度）各答一遍。

**两份都用 A 套实现**（`知识图谱/retrieval.py` + `ask_rules.py` + `agent_kg.py`）。
12-06 定下来的：`1/src` 那套（retriever/ask_v2/agent_v2）退休，不再参与评测。
之前这张表走 B 套、网页走 A 套，同一道题两处答案不一样，没法对照着判。

只摆事实、不判对错——判分得人来，模型自己判自己没意义。
指标都是客观的：边数、工具调用次数。

用法：
  E:/项目/.venv/Scripts/python.exe src/compare_layers.py
"""
import json
import os
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(HERE)
sys.stdout.reconfigure(encoding="utf-8", errors="replace")
KB = os.path.join(os.path.dirname(ROOT), "知识图谱")   # E:\项目\知识图谱
sys.path.insert(0, KB)
sys.path.insert(0, HERE)

import retrieval as RA       # noqa: E402
import ask_rules             # noqa: E402
import agent_kg              # noqa: E402

QS = os.path.join(HERE, "..", "data", "questions_v2.json")
OUT = os.path.join(HERE, "..", "docs", "对照-agent-vs-检索.md")

qs = json.load(open(QS, encoding="utf-8"))
conn = RA.connect()
ag = agent_kg.build()

rows = []
for q in qs:
    a = ask_rules.answer(q["q"], conn)      # 检索层：规则选关系，不走模型
    b = agent_kg.ask(ag, q["q"])            # agent：模型自己决定查几次
    rows.append({
        "id": q["id"], "q": q["q"],
        "a_name": a.get("name") or "（没认出）",
        "a_how": a.get("how", ""),
        "a_ans": a["answer"], "a_n": a.get("n", 0),
        "b_ans": b["answer"], "b_n": b["n_tools"], "b_calls": b["calls"],
        "b_focus": b.get("focus") or "",
    })
    print(f"{q['id']} 检索层 {a.get('n',0):>2} 边 | agent {b['n_tools']} 次工具 | 焦点 {b.get('focus') or '-'}")

conn.close()

md = ["# 对照：检索层 vs agent（A 套）", "",
      "同一批 12 道题，两条路各答一遍。**判分栏留空——对错得人来判。**", "",
      "| | 检索层 `ask_rules` | agent `agent_kg` |",
      "|---|---|---|",
      "| 做什么 | 认实体 → 按问法挑关系 → 列边 | 模型决定查谁、查几次，再组织成句 |",
      "| 模型调用 | 0 | 每题 2~4 次 |",
      "| 产出 | 边 + 原文 | 一段话 + 引用 |", ""]
tot = 0
for r in rows:
    tot += r["b_n"]
    md += [f"## {r['id']}　{r['q']}", "",
           f"**检索层**（认出：{r['a_name']}｜{r['a_how']}｜{r['a_n']} 条边）", "",
           "```", r["a_ans"][:900], "```", "",
           f"**agent**（{r['b_n']} 次工具｜焦点：{r['b_focus'] or '—'}）", "",
           "```", r["b_ans"][:1200], "```", ""]
    if r["b_calls"]:
        md += ["调用路径：" + " → ".join(r["b_calls"]), ""]
    md += ["**判分**：检索层 ☐ 对 ☐ 部分 ☐ 错　　agent ☐ 对 ☐ 部分 ☐ 错", ""]
md += ["## 合计", "",
       f"- 题目 {len(rows)} 道",
       f"- agent 工具调用 {tot} 次，平均 {tot/len(rows):.1f} 次/题",
       f"- 检索层 0 次模型调用", ""]

open(OUT, "w", encoding="utf-8").write("\n".join(md))
print("写到", OUT)
