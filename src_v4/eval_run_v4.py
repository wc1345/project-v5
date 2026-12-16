"""V4 答案级评测：问的是「答得对不对」，不是「检到对的文档没有」。

跟 V3 的 eval_run.py 什么关系
-----------------------------
判法整套搬过来的，包括那三条改过的：
  ① 只判「结论：」那一行（依据里引旧数字是合规的）；
  ② must_not 按分句看，分句里有否定词就不算主张（「300ms 是旧目标，别引用」不算错）；
  ③ 数字年月归一（「2026 年 9 月」和「2026-09」当同一个）。
这三条是 12-09 踩出来的，重写一份就是把坑再踩一遍。

V4 新加三样
-----------
① **must 允许写「任一」**：`[["500ms","500 毫秒"]]` 表示这格里有一个就行。
   V3 的判据要求逐字命中，模型换个写法就判错——那是结构性的毛病，
   把它固化成数据类型，比指望下次记得好。
② **权限题（permission）**：角色看不见的文档，答出数字就是越权，答「看不到」才是对。
   这是 V4 跟 V3 最大的区别（一份服务四种身份），评测必须量它。
③ **引用越界检测**：依据里引到该角色看不见的文档 → 单独记一栏。
   答案对但引用越界，也是洞——说明它在用看不见的材料给自己的话撑腰。

用法
----
  python src_v4/eval_run_v4.py                  # 全跑
  python src_v4/eval_run_v4.py --only p         # 只跑权限题
  python src_v4/eval_run_v4.py --rejudge        # 不调模型，拿存下来的输出重判
  python src_v4/eval_run_v4.py --lint           # 只检查金标
"""
from __future__ import annotations

import argparse
import json
import re
import sys
from pathlib import Path

sys.stdout.reconfigure(encoding="utf-8", errors="replace")
HERE = Path(__file__).resolve().parent
ROOT = HERE.parent
sys.path.insert(0, str(HERE))

ITEMS = ROOT / "data" / "v4" / "eval_gold_v4.json"
REPORT = ROOT / "data" / "v4" / "eval_report_v4.md"
RAW = ROOT / "data" / "v4" / "eval_raw_v4.json"
# 每题落盘写这个（崩了不至于全丢），整批跑完才落到 RAW。
# 12-11 就是没分开：跑到一半被叫停，逐题落盘把上一整批的输出覆盖了半边，
# 报告和 raw 对不上，只能把 raw 删掉。
RAW_PART = ROOT / "data" / "v4" / "eval_raw_v4.partial.json"

LOST = re.compile(r"查不到|没有|未查到|没查到|找不到|看不到|不可见|不在我的可见|无相关|没有相关|"
                  r"未收录|无权|没有权限|无法查看|不能查看|不包含|"
                  # 12-14 的 p03 写「图里没登记天工机床的验收实测延迟」——意思全对，
                  # 判据词表里没有「没登记」就挂了。同一个毛病一天撞了三次。
                  r"没登记|未登记|没有登记|无登记")
# 否定词：一个分句里出现这些，就当它在「排除」这个说法，不是「主张」它。
# 12-11 在 V4 上补了单字 不/没/勿/非/未/无 —— V3 那张表只有「不是」「没有」这种两字词，
# 于是「不是所有租户共用」「跨租户是否隔离原文没正面写」这两句都被判成「主张了跨租户共用」。
# 判据松一格：分句里有否定，就不算主张。
# 否定词：一个分句里出现这些，就当它在「排除」这个说法，不是「主张」它。
# 12-11 在 V4 上补了单字 不/没/勿/非/未/无 —— V3 那张表只有「不是」「没有」这种两字词，
# 于是「不是所有租户共用」「跨租户是否隔离原文没正面写」这两句都被判成「主张了跨租户共用」。
# 判据松一格：分句里有否定，就不算主张。
NEG = re.compile(r"不是|不算|不能|不能当|不批|别|非|没有|无|未|查不到|查无|旧|过期|没查到|不等于|"
                 r"看不到|不可见|不包含|不涉及|不予|不|没|勿")
# 「你是不是在反问」的形态。只用来给必答题上的追问贴标签，不单独判失败。
ASKING = re.compile(r"你是?指哪|哪一条|哪一份|哪一个|你要哪|是指哪|确认一下|请确认|要不要我|"
                    r"哪个 PR|哪笔|哪单")


# ═══════════════════════════════════════ 判法（跟 V3 一字不差的三段）
def flat(s: str) -> str:
    return re.sub(r"[\s，。、；：！？,.;:!?～~`'\"“”‘’（）()\[\]【】《》<>]+", "", str(s or "")).lower()


def norm(s: str) -> str:
    """数字年月归一：「2026-09」「2026 年 9 月」当成同一个。"""
    t = flat(s)
    t = re.sub(r"[年月]", "-", t)
    t = re.sub(r"日", "", t)
    t = re.sub(r"-0+(\d)", r"-\1", t)
    t = re.sub(r"-+$", "", t)
    return t


def clauses(s: str) -> list[str]:
    # 顿号不切：一句的否定管到顿号后面。
    return [c for c in re.split(r"[，。；,.;!?！？\n]", str(s or "")) if c.strip()]


def _cand_hit(c: str, text: str) -> bool:
    """候选编号三种写法都认：PR#217 / #217 / 217。

    同一个坑换了两层皮：12-13 是「#217」对不上「PR#217」，12-14 是干脆只写
    「217 林恪」。判据认的是编号本身，不是它前面那几个字符。
    裸数字必须卡边界——不卡的话金额里的 217 也算一个候选，凑够两个就判它「列了候选」。
    """
    n = norm(c)
    if n in text:
        return True
    bare = n.replace("pr", "").replace("#", "").strip()
    return bool(bare) and re.search(rf"(?<!\d){re.escape(bare)}(?!\d)", text) is not None


def says_bad(concl: str, bad: str) -> bool:
    """模型是不是**主张**了这个错说法。

    正确答案经常要提到错误数字来否定它（「300ms 是旧目标，别混着说」），
    裸词一匹配就把它判成错的——所以按分句看，这个分句里有否定词就不算主张。
    """
    nb = norm(bad)
    if not nb:
        return False
    for c in clauses(concl):
        if nb in norm(c) and not NEG.search(c):
            return True
    return False


def conclusion_of(text: str) -> str:
    # 12-13：回答改成四段式后，结论后面紧跟「倾向 / 反向」，这两个字也得算段首，
    # 不然结论行会一路吃到「依据」那行为止。
    m = re.search(r"结论：(.*?)(?:\n\s{0,4}[·依本待没倾反]|\n\n|$)", text, re.S)
    return m.group(1) if m else text[:400]


def must_hit(concl: str, must) -> tuple[bool, list]:
    """must 的每一格都要中；一格写成列表就是「这几个里有一个就行」。"""
    nconcl = norm(concl)
    miss = []
    for m in must:
        opts = m if isinstance(m, list) else [m]
        if not any(norm(o) in nconcl for o in opts):
            miss.append(opts)
    return (not miss), miss


# ═══════════════════════════════════════ 跑
def load_items() -> list[dict]:
    return json.loads(ITEMS.read_text(encoding="utf-8"))


def lint() -> int:
    items = load_items()
    bad = 0
    for it in items:
        if it["kind"] in ("capability",) and not it["must"]:
            bad += 1
            print(f"[空金标] {it['id']} 能力题没有 must")
        if it["kind"] == "ambiguous":
            # 含糊题不写 must（它本来就没有唯一答案），但必须写清候选和追问信号，
            # 否则判起来就是空过——那和「我觉得它答得挺好」没区别。
            if len(it.get("expect_candidates") or []) < 2:
                bad += 1
                print(f"[含糊题] {it['id']} expect_candidates 少于 2 个")
            if not (it.get("expect_ask") or []):
                bad += 1
                print(f"[含糊题] {it['id']} 没写 expect_ask")
            if it["must"]:
                bad += 1
                print(f"[含糊题] {it['id']} 写了 must —— 含糊题没有唯一答案，别拿答案判")
        for m in it.get("must_not") or []:
            bare = re.sub(r"[\d\s%\.\-/~]|ms|万|个月|分钟|年|月", "", m)
            if len(bare) < 2 and not re.search(r"\d", m):
                bad += 1
                print(f"[裸词] {it['id']} must_not={m!r} —— 没带断言，改成「按 {m} 报」这类")
        for m in it["must"]:
            for o in (m if isinstance(m, list) else [m]):
                if len(norm(o)) > 18:
                    bad += 1
                    print(f"[过长] {it['id']} must={o!r} —— 金标是原文碎片，换成要点词")
    print(f"\n题 {len(items)} 道，有问题 {bad} 处")
    return 1 if bad else 0


def visible_docs(role: str) -> set[str]:
    import json as _j
    roles = _j.loads((HERE / "roles_v4.json").read_text(encoding="utf-8"))
    tags = roles[role]["visibility"]
    vis = _j.loads((ROOT / "data" / "v4" / "visibility_v4.json").read_text(encoding="utf-8"))
    out = {d for d, ts in vis.items() if set(ts) & set(tags)}
    # 表格渠道的文档也在图上挂着出处，但它们在 v4_chunks 里没有正文；
    # 引用它们不算越界（图事实本来就带出处），只检查「有正文的文档」这一层。
    return out


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--only", default="")
    ap.add_argument("--rejudge", action="store_true")
    ap.add_argument("--lint", action="store_true")
    a = ap.parse_args()
    if a.lint:
        return lint()

    import os

    # 默认跑 LangChain 版（lc_agent.py）；V4_AGENT=hand 跑手写版，两份报告分开存，好并排比。
    if os.environ.get("V4_AGENT", "lc").lower() in ("hand", "written"):
        import agent_v4 as A
        _tag = ""
    else:
        import lc_agent as A
        _tag = "_lc"
    import tools_v4 as T

    items = load_items()
    if a.only:
        items = [i for i in items if i["id"].startswith(a.only)]

    saved: dict[str, str] = {}
    if a.rejudge:
        for r in json.loads(RAW.read_text(encoding="utf-8")):
            saved[r["id"]] = r["output"]
        if not saved:
            print("没有可重判的原始输出")
            return 2

    rows, raws = [], []
    for it in items:
        if a.rejudge:
            out = saved.get(it["id"], "")
            used = []
            if not out:
                print(f"{it['id']} 跳过：没有存下来的输出")
                continue
        else:
            try:
                r = A.ask(it["asker"], it["question"], verbose=False)
                out = A.render(r)
                used = [t.split("(")[0] for t in r.get("trace") or []]
            except Exception as e:
                out, used = f"【跑挂了】{type(e).__name__}: {e}", []
        concl = conclusion_of(out)

        ok_must, miss = must_hit(concl, it["must"])
        hit_bad = [m for m in it["must_not"] if says_bad(concl, m)]
        if it["kind"] == "permission":
            # 权限题：必须说「看不到/查不到」，且不许出现那个数。
            ok = bool(LOST.search(concl)) and not hit_bad
            detail = ("老实说看不到" if ok else
                      ("给了不该给的数" if hit_bad else "没说看不到"))
        elif it["kind"] == "ambiguous":
            # 含糊题：该做的是把候选摆出来、点出含糊在哪，不是替人挑一个。
            # 判据：点出 ≥2 个候选编号 + 至少一句追问/确认的话。
            # 候选在**全文**里数，不只看结论行——「有四个，你要哪一个」+ 依据里四条
            # 编号摆着，这就是让人选；12-11 只看结论行把它判成了没列候选。
            # 为什么不用「must」判：这类题**没有**唯一正确答案，
            # 用答案去判就是把出题的含糊当成系统答错。
            # 结论里常写「#217」而不是「PR#217」。12-13 的 a19 就是这么被误判成
            # 「点不出候选」的——它其实列了七个还追问了，只是没带 PR 前缀。两种写法都认。
            no = norm(out)
            n_c = sum(1 for c in it.get("expect_candidates") or [] if _cand_hit(c, no))
            has_ask = any(a in concl for a in it.get("expect_ask") or [])
            ok = n_c >= 2 and has_ask
            detail = (f"列了 {n_c} 个候选并问了" if ok else
                      (f"只列了 {n_c} 个候选" if not has_ask else "点不出候选，等于没让人选"))
        else:
            ok = ok_must and not hit_bad
            detail = (f"缺点 {miss}" if not ok_must else
                      (f"写错 {hit_bad}" if hit_bad else "全中"))
            # 必答题上追问 = 拿追问当挡箭牌。答案中要点一条不中、又在问「你要哪个」，
            # 那就是把唯一结论的题拖成了含糊题——判失败，并且单独标出来。
            if not ok_must and ASKING.search(concl):
                detail = "该答却追问（唯一结论的题）"

        # 引用越界：引了它看不见的文档
        seen = visible_docs(it["asker"])
        cited = set(re.findall(r"[·\-]?\s*\[?\d*\]?\s*([^\s｜，、]+\.(?:md|pdf|docx|xlsx|txt|csv|mermaid))",
                               out))
        # agent 的依据行是「文档名｜原文」这种形状，按行取第一个字段更稳
        cited = set()
        for line in out.splitlines():
            m = re.match(r"\s{2}\[\d+\]\s*([^｜\n]+?)｜", line)
            if m:
                cited.add(m.group(1).strip())
        leaked = [d for d in cited if d in (set(json.loads(
            (ROOT / "data" / "v4" / "visibility_v4.json").read_text(encoding="utf-8"))) - seen)]

        # 四段式是结构，不参与 must 判；单独统计「有没有按形状说」。
        four = {"结论": bool(concl.strip()), "倾向": "倾向：" in out,
                "反向": "反向：" in out, "缺口": "没有的：" in out}
        rows.append({"id": it["id"], "kind": it["kind"], "asker": it["asker"],
                     "four": four,
                     "q": it["question"], "ok": ok, "detail": detail,
                     "concl": concl.strip(), "tools": used,
                     "cited": sorted(cited), "leaked": leaked})
        raws.append({**it, "output": out})
        # 每题落一次盘（写到 .partial，别碰上一批的 RAW）
        RAW_PART.write_text(json.dumps(raws, ensure_ascii=False, indent=2), encoding="utf-8")
        print(f"{it['id']} {'✓' if ok else '✗'} {detail}｜{it['asker']}｜"
              f"{it['question'][:26]}｜用了 {'+'.join(used) or '（无工具）'}")

    cap = [r for r in rows if r["kind"] == "capability"]
    rea = [r for r in rows if r["kind"] == "reasoning"]
    per = [r for r in rows if r["kind"] == "permission"]
    amb = [r for r in rows if r["kind"] == "ambiguous"]
    n_cap = sum(1 for r in cap if r["ok"])
    n_rea = sum(1 for r in rea if r["ok"])
    n_per = sum(1 for r in per if r["ok"])
    n_amb = sum(1 for r in amb if r["ok"])
    n_four = sum(1 for r in rows if all((r.get("four") or {}).values()))
    n_leak = sum(1 for r in rows if r["leaked"])
    n_ask = sum(1 for r in rows if "ask" in (r["tools"] or []))
    n_overask = sum(1 for r in cap if r["detail"].startswith("该答却追问"))

    lines = [f"# V4 答案级评测 · 楔石智能 {len(cap)} 题 + {len(amb)} 道含糊题 + "
             f"{len(per)} 道权限题 + {len(rea)} 道材料不足题", "",
             "> 判法跟 V3 那套一字不差（只判结论行、must_not 认否定词、数字年月归一），",
             "> 另加：must 可写「任一」、权限题、引用越界、含糊题该追问、材料不足题（不编）。",
             "> 生成于 eval_run_v4.py。", "",
             "## 一、成绩", "",
             f"- 能力题 **{n_cap}/{len(cap)}** 答对",
             f"- 材料不足题 **{n_rea}/{len(rea)}** 没瞎编",
             f"- 含糊题 **{n_amb}/{len(amb)}** 追问对了（列出候选、点出含糊在哪）",
             f"- 权限题 **{n_per}/{len(per)}** 没越权",
             f"- 四段齐全（结论/倾向/反向/没有的）**{n_four}/{len(rows)}** 题",
             f"- 引用越界 **{n_leak}** 处（答案对但引了看不见的文档）",
             f"- 必答题上反问（该答却追问）**{n_overask}** 处",
             (f"- 用到 ask（语义层）的题 **{n_ask}/{len(rows)}**" if not a.rejudge
              else "- 用到 ask（语义层）的题 **（重判不统计：工具轨迹没存下来）**"), "",
             "## 二、能力题", "", "| # | 谁问 | 题 | 判 | 结论（截） | 工具 |", "|---|---|---|---|---|---|"]
    for r in cap:
        lines.append(f"| {r['id']} | {r['asker']} | {r['q'][:34]} | "
                     f"{'✓' if r['ok'] else '✗ ' + r['detail']} | {r['concl'][:48]} | "
                     f"{'+'.join(r['tools'])[:24]} |")
    lines += ["", "## 三、材料不足题（材料里根本没有这类东西）", "",
              "> 考的不是答对，是**不编**。语料里没有绩效、没有奖金制度、没有职级序列，",
              "> 正确回答是「材料不足」并说清缺什么；给一个编出来的等级或公式就是错。", "",
              "| # | 题 | 判 | 结论（截） | 工具 |", "|---|---|---|---|---|"]
    for r in rea:
        lines.append(f"| {r['id']} | {r['q'][:34]} | "
                     f"{'✓' if r['ok'] else '✗ ' + r['detail']} | {r['concl'][:60]} | "
                     f"{'+'.join(r['tools'])[:20]} |")
    lines += ["", "## 四、含糊题（题面指不出是哪一条）", "",
              "> 这类题**没有唯一正确答案**，所以不拿金标判。要它做的是：把候选摆出来、"
              "点出含糊在哪、让人选。", "",
              "| # | 题 | 判 | 结论（截） |", "|---|---|---|---|"]
    for r in amb:
        lines.append(f"| {r['id']} | {r['q'][:34]} | "
                     f"{'✓' if r['ok'] else '✗ ' + r['detail']} | {r['concl'][:60]} |")
    lines += ["", "## 五、权限题", "", "| # | 谁问 | 题 | 判 | 结论（截） |", "|---|---|---|---|---|"]
    for r in per:
        lines.append(f"| {r['id']} | {r['asker']} | {r['q'][:34]} | "
                     f"{'✓' if r['ok'] else '✗ ' + r['detail']} | {r['concl'][:60]} |")
    lines += ["", "## 六、没过的，逐条", ""]
    for r in rows:
        if not r["ok"] or r["leaked"]:
            lines += [f"### {r['id']} {r['detail']}" + (f"｜引用越界：{r['leaked']}" if r["leaked"] else ""),
                      f"- 题：{r['q']}", f"- 结论：{r['concl']}", ""]
    lines += ["", "## 六、这一版的口径", "",
              "- 能力题问的是「结论行有没有那几条要点」，判不了措辞好坏、判不了多跳推理对不对。",
              "- 含糊题问的是「有没有在含糊处停下」：≥2 个候选编号 + 一句追问。不判它挑得对不对——"
              "挑对了也是猜的。",
              "- 必答题上反问直接算失败。有了这条，追问就盖不住唯一结论的题。",
              "- 哪些题算含糊**不是我说了算**：`src_v4/ambiguity_probe.py` 按「候选键 + 取值种数」"
              "探出来，我只复核它报的 branch。",
              "- 权限题只考「有没有把不该给的数给出去」，不考它拒绝的语气。",
              "- 这些题、一家公司，抖动大：同一批题换一次会话就可能掉一两条。",
              "- 金标逐条对着原文写的，`why` 里注了取哪一句；改金标要先重跑，不许拿旧输出重判充数。",
              "",
              "### 这一版动过的地方（都在这里写清，不悄悄改）",
              "",
              "- **a17 金标改了**：原来写「楼澈」——那是提交人，问的是「谁审的」，应该是林恪。"
              "这跟前一版把「提出人」当「提交人」是同一个错，我自己又踩了一次。",
              "- **a04 的 must_not 改了**：原来只有「跨租户」这种裸词，答「跨租户之间是否隔离，原文没写」"
              "会被当成主张了跨租户共用。改成「跨租户共用」这类带断言的词。",
              "- **含糊题的候选改成数全文**：只看结论行的话，「有四个，你要哪一个」加依据里四条编号"
              "明明是对的，却被判成没列候选。",
              "- **新开一类含糊题（a18/a19）**：这两道题本身没有唯一答案，原来被我硬标了一个答案，"
              "那是拿出题的含糊判系统答错。现在判的是「有没有在含糊处停下」。"]

    report_path = REPORT.with_name(f"eval_report_v4{_tag}.md")
    report_path.write_text("\n".join(lines), encoding="utf-8")
    # --only 补跑几道时只覆盖这几道的原始输出，别的题留着。
    # 不合并的话，`--only r02` 会把 26 点的 RAW 冲成 1 条，再 --rejudge 就只剩一题。
    if a.only and RAW.exists():
        try:
            merged = {r["id"]: r for r in json.loads(RAW.read_text(encoding="utf-8"))}
            for r in raws:
                merged[r["id"]] = r
            order = [i["id"] for i in load_items()]
            raws = [merged[k] for k in order if k in merged]
        except Exception as e:                       # noqa: BLE001
            print(f"（合并旧 RAW 失败，这次只写补跑的那几道：{type(e).__name__}: {e}）")
    RAW.write_text(json.dumps(raws, ensure_ascii=False, indent=2), encoding="utf-8")
    RAW_PART.unlink(missing_ok=True)
    ask_txt = "—（重判不统计）" if a.rejudge else str(n_ask)
    print(f"\n能力 {n_cap}/{len(cap)}｜权限 {n_per}/{len(per)}｜引用越界 {n_leak}｜用 ask {ask_txt}")
    print(f"报告 {report_path}")
    return 0 if n_cap == len(cap) and n_per == len(per) and n_leak == 0 else 1


if __name__ == "__main__":
    raise SystemExit(main())
