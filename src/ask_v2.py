# 已退休（12-06）：评测和网页都改走 `E:/项目/知识图谱/` 那套（retrieval + ask_rules + agent_kg）。
# 这份留着备查，别再改它、也别再拿它出数。
"""v2 应用层（最小版）：实体链接 + 意图模板 + 证据，不走模型。

v1 的 ask.py 不能照搬：那边边类型是 PART_OF/USES/... + step_order，
v2 多了 REQUIRES/HAS_PARAM/COMPARES_WITH/SUPPORTS，旧的七类模板会答错。
这里只做一件干净的事——把问题落到一个节点，按问法挑关系，原文一起带出来。

用法：
  E:/项目/.venv/Scripts/python.exe src/ask_v2.py "SAM 3 能做哪些任务"
  E:/项目/.venv/Scripts/python.exe src/ask_v2.py --batch data/questions_v2.json
  ... --batch data/questions_v2.json --md docs/12道题-v2-答题.md
"""
import json, os, re, sys
from neo4j import GraphDatabase

import retriever as R

sys.stdout.reconfigure(encoding="utf-8", errors="replace")
HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(os.path.dirname(HERE))
LABEL = "UL"
ALIAS = os.path.join(HERE, "..", "data", "alias_v2.tsv")
MERGE_ALIAS = os.path.join(HERE, "..", "data", "processed", "merge_alias.tsv")
NL = chr(10)
_MERGE = None


def merge_map():
    """同义归并之后，旧名字 → 保留的名字。

    alias_v2.tsv 是归并之前写的，里面有些指向已经被合掉的名字；
    不解析这一层，匹配到旧名就查不到节点（12-05 重建后 B1 就是这么崩的）。
    """
    global _MERGE
    if _MERGE is None:
        _MERGE = {}
        if os.path.exists(MERGE_ALIAS):
            for i, line in enumerate(open(MERGE_ALIAS, encoding="utf-8")):
                if i == 0 or "\t" not in line:
                    continue
                k, v = line.rstrip(NL).split("\t", 1)
                _MERGE[k.strip()] = v.strip()
    return _MERGE


def resolve(name):
    """顺着合并链走到底，防环。"""
    m = merge_map()
    seen = set()
    while name in m and name not in seen:
        seen.add(name)
        name = m[name]
    return name

PATTERNS = [
    (r"支持|能做|能干什么|可以做什么|能选", ["SUPPORTS"]),
    (r"靠什么|用什么|基于|依赖|底层", ["USES"]),
    (r"要装|需要什么|前提|至少要|得装|要求|init|权重|下载", ["REQUIRES"]),
    (r"参数|怎么调|调大|调小", ["HAS_PARAM"]),
    (r"区别|比较|哪个|差异|对比", ["COMPARES_WITH"]),
    (r"为什么|坑|怎么回事|报错|怎么修|解决|避免", ["CAUSES", "SOLVES"]),
    (r"指标|格式|量的是", ["USES"]),
]

_NAMES = None


def cs():
    env = {}
    for line in open(os.path.join(ROOT, ".env"), encoding="utf-8"):
        line = line.strip()
        if line and not line.startswith("#") and "=" in line:
            k, v = line.split("=", 1)
            env[k.strip()] = v.strip()
    return GraphDatabase.driver(env.get("NEO4J_URI", "bolt://localhost:7687"),
                                auth=(env.get("NEO4J_USER", "neo4j"), env.get("NEO4J_PASS", "")))


def load_zh():
    """英文原名 → 中文译名；图里没转中文时是空表。

    优先读 name_zh_all.json（全量），退回 name_zh.json。
    12-05：只读 521 条那份时，别名表指过去的名字翻不出中文，图上是中文名就查不到。
    """
    for fn in ("name_zh_all.json", "name_zh.json"):
        p = os.path.join(HERE, "..", "data", fn)
        if not os.path.exists(p):
            continue
        d = json.load(open(p, encoding="utf-8"))
        m = {k: v["zh"].strip() for k, v in d.items() if isinstance(v, dict) and v.get("zh")}
        if m:
            return m
    return {}


def aliases():
    m = {}
    if os.path.exists(ALIAS):
        zh = load_zh()
        for line in open(ALIAS, encoding="utf-8"):
            line = line.rstrip(NL)
            if "\t" in line:
                k, v = line.split("\t", 1)
                # 先走合并表（英文名 → 保留的英文名），再翻成图上的名字。
                # 反过来做会落在合并前的旧译名上，图上查不到（B1 就是这么丢的）。
                v = resolve(v.strip())
                m[k] = zh.get(v, v)
    return m


def _norm(s):
    return re.sub(r"[\s:：,，。.？?！!（）()\[\]【】'\"`\-]", "", s).lower()


def _all_names(s):
    global _NAMES
    if _NAMES is None:
        _NAMES = [(r["n"], r["a"] or []) for r in
                  s.run(f"MATCH (n:{LABEL}) RETURN n.name AS n, coalesce(n.alias,[]) AS a")]
    return _NAMES


def link(s, q):
    """整个问题里找节点名：归一化后取最长的那个；同样长的多个就报候选，不硬猜。

    中文名两个字也算（「训练」「跟踪」），英文名三字起。
    """
    qn = _norm(q)
    hits = []
    for name, als in _all_names(s):
        for v in [name] + list(als):
            n = _norm(v)
            if not n or n not in qn:
                continue
            need = 2 if re.search(r"[\u4e00-\u9fff]", v) else 3
            if len(v) >= need:
                hits.append((len(n), name))
                break
    for k, v in aliases().items():
        if k in q:
            hits.append((len(_norm(k)) + 6, v))
    if hits:
        top = max(x[0] for x in hits)
        best = sorted({n for L, n in hits if L == top})
        if len(best) == 1:
            return best[0], []
        return None, best
    return None, []


def answer(q):
    """规则选关系 → 检索层取证据。

    12-05 改成调 retriever：实体链接、取邻居、拼装都从那边来，
    agent 层包 tool 时用的也是同一批函数（一套实现，两个入口）。
    """
    rels = []
    for pat, rs in PATTERNS:
        if re.search(pat, q):
            rels += [x for x in rs if x not in rels]
    with R.driver().session() as s:
        got = R.resolve(q, s)
        name = got["name"]
        if not name:
            cands = got.get("cands") or []
            return {"ok": False, "n": 0,
                    "answer": "没认出实体" + ("，相近：" + " / ".join(cands) if cands else "")}
        kind = s.run(f"MATCH (n:{LABEL} {{name:$n}}) RETURN n.kind AS k", n=name).single()
        rows = R.neighbors(name, rels, limit=30, s=s) if rels else []
        fallback = False
        if not rows:
            fallback = bool(rels)
            rows = R.neighbors(name, None, limit=20, s=s)
        lines = [f"{name}（{kind['k'] if kind else '?'}）"]
        if fallback:
            lines.append("（按问法一条边都没有，放开列它周围的全部关系）")
        if not rows:
            lines.append("这个点在图里没有连边。")
        for r in rows:
            arrow = "→" if r["dir"] == "out" else "←"
            lines.append(f"{arrow} {r['rel']} {r['other']}")
            if r.get("evidence"):
                lines.append("    " + r["evidence"][:180])
        return {"ok": True, "name": name, "rels": rels, "n": len(rows), "answer": NL.join(lines)}


def main():
    if "--batch" in sys.argv:
        fp = sys.argv[sys.argv.index("--batch") + 1]
        qs = json.load(open(fp, encoding="utf-8"))
        hit = 0
        md = ["# 12 道题 · v2 答题结果", "",
              "生成：`src/ask_v2.py --batch data/questions_v2.json --md ...`。只走图，不走模型；没答案的标 ✗。", ""]
        for q in qs:
            r = answer(q["q"])
            ok = bool(r["ok"] and r["n"] > 0)
            hit += ok
            print(f"{q['id']} {'✓' if ok else '✗'} {q['q']}  [{r.get('name','')} | {r.get('rels')} | {r.get('n',0)} 条边]")
            md += [f"## {q['id']} {'✓' if ok else '✗'}", "", f"**问**：{q['q']}", "", "```", r["answer"], "```", ""]
        md += [f"**{hit}/{len(qs)} 有答案**", ""]
        if "--md" in sys.argv:
            out = sys.argv[sys.argv.index("--md") + 1]
            open(out, "w", encoding="utf-8").write(NL.join(md))
            print("写到", out)
        print(NL + f"有答案 {hit}/{len(qs)}")
    else:
        print(answer(" ".join(sys.argv[1:]) or "SAM 3")["answer"])


if __name__ == "__main__":
    main()
