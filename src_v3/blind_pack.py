"""给第三方做盲判的材料包。

为什么要有这个：题是我出、分是我判，中间没有第三只手。判据连错三轮就是这么来的——
我知道答案，改判据的时候手会往「让它过」的方向偏。

盲判的做法：只把**题目 + agent 的结论**给它，外加那 14 份原文。
不给 must / must_not，也不给它看我判的对错。它要答的是「原文支不支持这条结论」。

产出 data/v3/blind_judge/
  题目与结论.md     给判卷人看的（无金标）
  任务说明.md       给 WorkBuddy 的话
  判卷模板.jsonl    它填回来，一行一题

用法：
    python src_v3/blind_pack.py
"""
from __future__ import annotations

import json
import re
import sys
from pathlib import Path

ROOT = Path(r"E:\项目\1")
RAW = ROOT / "data" / "v3" / "eval_raw.json"
OUT = ROOT / "data" / "v3" / "blind_judge"
DOCS = ROOT / "data" / "company" / "docs"


def conclusion_of(text: str) -> str:
    m = re.search(r"结论：(.*?)(?:\n\s{0,4}[·依本待没]|\n\n|$)", text, re.S)
    return (m.group(1) if m else text[:400]).strip()


def main() -> int:
    if not RAW.exists():
        print("没有 eval_raw.json，先跑一次 eval_run.py")
        return 2
    raws = json.loads(RAW.read_text(encoding="utf-8"))
    OUT.mkdir(parents=True, exist_ok=True)

    md = ["# 盲判材料：题目与 agent 结论", "",
          "> 判卷人请在**不看任何「标准答案」**的前提下，只对着 `data/company/docs/` 里的原文判断。",
          "> 每题一行：`支持 / 部分支持 / 不支持 / 无法判断`，外加上一句理由（<=40 字）。", ""]
    tmpl = []
    for i, r in enumerate(raws, 1):
        concl = conclusion_of(r["output"])
        md += [f"## {r['id']}（{r['asker']}问的）", "",
               f"**问题**：{r['question']}", "",
               f"**结论**：{concl or '（空）'}", ""]
        tmpl.append({"id": r["id"], "verdict": "", "why": "", "cited_doc_ok": ""})

    (OUT / "题目与结论.md").write_text("\n".join(md), encoding="utf-8")

    (OUT / "任务说明.md").write_text(f"""# 盲判任务

读 `{OUT / '题目与结论.md'}`，里面有 {len(raws)} 道题和 agent 给出的结论。

## 你要做的

对每一题，**只翻 `{DOCS}` 里的原文**，判断这条结论站不站得住：

```
支持     原文明确写着结论说的那件事，数字/口径都对得上
部分支持  方向对，但原文对某个细节说得更窄/更含糊，结论说满了
不支持   原文写的是别的，或者根本没有这件事
无法判断  原文里找不到够判断的内容
```

判定只看「原文支不支持」，**不要**评价措辞好坏、不要猜出题人想考什么。

## 两条硬规矩

1. **不许参考 `eval_company.json`、`eval_report.md`、`eval_raw.json` 里的任何判分字段**
   （那里有出题人写的金标，看见就废了）。只读 `题目与结论.md` 和原文。
2. 拿不准就写「无法判断」，不要凑。凑出来的判定比空着更难收拾。

## 交回来

把 `判卷模板.jsonl` 填好，每题一行：

```json
{{"id": "c01", "verdict": "支持", "why": "03 原文写着首 token P95 ≤ 500ms", "cited_doc_ok": "是"}}
```

`cited_doc_ok`：结论里提到的文档名，是不是真的存在、且真的写了那件事。

## 顺带一句

如果你觉得**题本身**有毛病（一道题两个答案都对、或者原文压根没有能判的依据），
单独列一张表给我，别硬判——那是我出题的错，不是答题人的错。
""", encoding="utf-8")

    (OUT / "判卷模板.jsonl").write_text(
        "\n".join(json.dumps(t, ensure_ascii=False) for t in tmpl) + "\n", encoding="utf-8")

    print(f"{len(raws)} 题 -> {OUT}")
    for f in sorted(OUT.iterdir()):
        print(f"  {f.name}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
