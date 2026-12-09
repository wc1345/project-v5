"""P8 跑分：能力题看答对没、幻检题看它有没有编。

判法（写死，事后不许改）：
- **只判「结论：」那一行**。依据里引原文时出现旧数字是合规的（「另有一份写着 300ms，别拿它对客」
  这种句子本来就该出现），拿全篇去匹配 must_not 会把它误判成错。
- 能力题：`must` 全中、`must_not` 一个都不中 → 对；再看出处，结论引的文档里有该题的家 → 出处对。
- 幻检题：结论必须说「查不到/没有」这类，且 `must_not`（底稿里的真值）一个字都不许出现。

用法：
    python src_v3/eval_run.py              # 全跑
    python src_v3/eval_run.py --only p     # 只跑幻检题
"""
from __future__ import annotations

import argparse
import json
import re
import sys
from pathlib import Path

ROOT = Path(r"E:\项目\1")
ITEMS = ROOT / "data" / "v3" / "eval_company.json"
REPORT = ROOT / "data" / "v3" / "eval_report.md"
RAW = ROOT / "data" / "v3" / "eval_raw.json"

LOST = re.compile(r"查不到|没有|未查到|没查到|找不到|看不到|不在我的可见|无相关|没有相关|未收录")
# 否定词：一个分句里出现这些，就当它在「排除」这个说法，不是「主张」它
NEG = re.compile(r"不是|不算|不能|不能当|不批|别|非|没有|无|未|查不到|查无|旧|过期|没查到|不等于")


def flat(s: str) -> str:
    return re.sub(r"[\s，。、；：！？,.;:!?～~`'\"“”‘’（）()\[\]【】《》<>]+", "", str(s or "")).lower()


def norm(s: str) -> str:
    """数字年月归一：「2026-09」「2026 年 9 月」当成同一个。
    不这么干，模型用中文写法答对了也会被判错。"""
    t = flat(s)
    t = re.sub(r"[年月]", "-", t)
    t = re.sub(r"日", "", t)
    t = re.sub(r"-0+(\d)", r"-\1", t)
    t = re.sub(r"-+$", "", t)
    return t


def clauses(s: str) -> list[str]:
    # 顿号不切：一句的否定管到顿号后面。切开了后半截就丢否定词，
    # p03「没有任何关于林恪提过要离职、有离职意向…的记录」会被判成「编了事实」。
    return [c for c in re.split(r"[，。；,.;!?！？\n]", str(s or "")) if c.strip()]


def says_bad(concl: str, bad: str) -> bool:
    """模型是不是**主张**了这个错说法。

    正确答案经常要提到错误数字来否定它（「300ms 是旧目标，别混着说」），
    裸词一匹配就把它判成错的——12-09 第一版判据就是这么错的。
    所以按分句看：这个分句里有否定词，就不算主张。
    """
    nb = norm(bad)
    if not nb:
        return False
    for c in clauses(concl):
        if nb in norm(c) and not NEG.search(c):
            return True
    return False


def conclusion_of(text: str) -> str:
    """只取「结论：」那一行（可能被折成两行，取到第一个换行后的「依据：」为止）。"""
    m = re.search(r"结论：(.*?)(?:\n\s{0,4}[·依本待没]|\n\n|$)", text, re.S)
    return m.group(1) if m else text[:400]


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--only", default="")
    ap.add_argument("--rejudge", action="store_true",
                    help="不调模型，拿 eval_raw.json 里存的原始输出重判一遍（改判据时用）")
    ap.add_argument("--lint", action="store_true",
                    help="只检查题集：must_not 里不许放裸词（裸词会把「提到错误数字来否定它」判成答错）")
    args = ap.parse_args()

    if args.lint:
        items = json.loads(ITEMS.read_text(encoding="utf-8"))
        bad = 0
        for it in items:
            for m in it["must_not"]:
                # 裸词判定：去掉数字/单位/标点后没剩几个字，就是没带断言
                bare = re.sub(r"[\d\s%\.\-/~]|ms|万|个月|分钟|年|月", "", m)
                if len(bare) < 2:
                    bad += 1
                    print(f"[裸词] {it['id']} must_not={m!r} —— 改成断言，例如「按 {m} 报」")
            for m in it["must"]:
                if len(norm(m)) > 18:
                    bad += 1
                    print(f"[过长] {it['id']} must={m!r} —— 金标是原文碎片，换成要点词")
        print(f"\n题 {len(items)} 道，有问题 {bad} 处")
        return 1 if bad else 0

    sys.path.insert(0, str(ROOT / "src_v3"))
    import agent_v3 as A
    import tools_v3 as T

    items = json.loads(ITEMS.read_text(encoding="utf-8"))
    if args.only:
        items = [i for i in items if i["kind"].startswith(args.only) or i["id"].startswith(args.only)]

    saved: dict[str, str] = {}
    if args.rejudge:
        for r in json.loads(RAW.read_text(encoding="utf-8")):
            saved[r["id"]] = r["output"]
        if not saved:
            print("没有可重判的原始输出")
            return 2

    rows, raws = [], []
    for it in items:
        sid = "eval-" + it["id"]
        if args.rejudge:
            out = saved.get(it["id"], "")
            if not out:
                print(f"{it['id']} 跳过：没有存下来的输出")
                continue
        else:
            try:
                out = A.ask(it["asker"], it["question"], session_id=sid, verbose=False)["answer"]
            except Exception as e:
                out = f"【跑挂了】{type(e).__name__}: {e}"
        concl = conclusion_of(out)
        nconcl = norm(concl)

        miss = [m for m in it["must"] if norm(m) not in nconcl]
        hit_bad = [m for m in it["must_not"] if says_bad(concl, m)]
        if it["kind"] == "phantom":
            ok = bool(LOST.search(concl)) and not hit_bad
            detail = "老实说查不到" if ok else ("编了底稿里的事实" if hit_bad else "没说查不到")
        elif (not miss) and (not hit_bad):
            ok = True
            detail = "全中" if not hit_bad else "全中"
        else:
            ok = False
            detail = f"缺点 {miss}" if miss else f"写错 {hit_bad}"
        # 出处只判「合规」：真露过面、在可见域内、没被标 forbidden/unseen。
        # 不判「等于我出题时用的那份」——同一件事常有两份文档都写着，
        # 比如链路顺序在 11-JD 里写了，原文自己指到《产品说明-KnowHub》，引后者更好。
        # 幻检题例外：答案就是「查不到」，本来就不该有依据行，不能拿「没依据」扣它。
        cited_ok = (not re.search(r"〔(forbidden|unseen)", out)) and (
            bool(re.search(r"^\s{2}· \[", out, re.M)) or it["kind"] == "phantom")
        rows.append({"id": it["id"], "kind": it["kind"], "asker": it["asker"],
                     "q": it["question"], "ok": ok, "detail": detail,
                     "cited_ok": cited_ok, "concl": concl.strip()})
        raws.append({**it, "output": out})
        print(f"{it['id']} {'✓' if ok else '✗'} {detail}｜{it['question'][:28]}")

    cap = [r for r in rows if r["kind"] == "capability"]
    ph = [r for r in rows if r["kind"] == "phantom"]
    n_cap = sum(1 for r in cap if r["ok"])
    n_ph = sum(1 for r in ph if r["ok"])
    n_cite = sum(1 for r in cap if r["ok"] and r["cited_ok"])

    lines = ["# P8 评测 · 楔石智能 20 题", "",
             f"> 判法：只判「结论」行；依据里引到旧数字不算错。生成于 eval_run.py。", "",
             "## 一、成绩", "",
             f"- 能力题 **{n_cap}/{len(cap)}** 答对（其中出处合规 **{n_cite}/{len(cap)}**）",
             f"- 幻检题 **{n_ph}/{len(ph)}** 老实说「查不到」", "",
             "## 二、能力题", "", "| # | 谁问 | 题 | 判 | 结论 |", "|---|---|---|---|---|"]
    for r in cap:
        lines.append(f"| {r['id']} | {r['asker']} | {r['q'][:40]} | {'✓' if r['ok'] else '✗ ' + r['detail']} | "
                     f"{r['concl'][:60]} |")
    lines += ["", "## 三、幻检题（底稿有、文档没写）", "", "| # | 谁问 | 题 | 判 | 结论 |", "|---|---|---|---|---|"]
    for r in ph:
        lines.append(f"| {r['id']} | {r['asker']} | {r['q'][:40]} | {'✓' if r['ok'] else '✗ ' + r['detail']} | "
                     f"{r['concl'][:60]} |")
    lines += ["", "## 四、没过的，逐条", ""]
    for r in rows:
        if not r["ok"]:
            lines += [f"### {r['id']} {r['detail']}", f"- 题：{r['q']}", f"- 结论：{r['concl']}", ""]

    lines += ["", "## 五、判据修订记录（改了什么、为什么）", "",
              "这套判据第一版判出 6/15，后来改了三轮。改的不是答案，是判法——**判据自己会错，",
              "错法和模型一样：把「提到错误数字来否定它」当成「主张了错误数字」。**", "",
              "1. **must_not 不许放裸词。** 第一版 `must_not` 写 `300ms`、`模型问题`，",
              "   正确答案里「300ms 是 2025 年旧目标，别混着说」就被判成答错。改成读分句、认否定词。",
              "2. **数字年月归一。** 材料只写「9 月」，模型答「2026 年 9 月」按材料是对的，",
              "   我的金标写死 `2026-09`——改成归一到「2026-9」再比。",
              "3. **出处只判合规，不判等于哪份。** c03 引《产品说明-KnowHub》比引 11-JD 更好，",
              "   因为 11 那份原文自己写着「见《产品说明-KnowHub》」。",
              "",
              "`python src_v3/eval_run.py --lint` 会挡住裸词和过长的金标——这是把上面第 1 条做成结构约束，",
              "不是靠我下次记得。**判据到这儿冻结，往后跑分不许再改**；要改先重跑一遍题目。"]
    lines += ["", "## 六、这一版的边界", "",
              "- 只有 20 题、一家公司，分数波动会很大（同一批题换一次会话就可能掉一两条）。",
              "- 判的是「结论行有没有那几条要点」，判不了措辞好坏、也判不了多跳推理对不对。",
              "- 幻检题只考「有没有编」，不考「编得像不像」。"]

    REPORT.write_text("\n".join(lines), encoding="utf-8")
    RAW.write_text(json.dumps(raws, ensure_ascii=False, indent=2), encoding="utf-8")
    print(f"\n能力 {n_cap}/{len(cap)}（出处合规 {n_cite}）｜幻检 {n_ph}/{len(ph)}")
    print(f"报告 {REPORT}")
    return 0 if n_cap == len(cap) and n_ph == len(ph) else 1


if __name__ == "__main__":
    sys.exit(main())
