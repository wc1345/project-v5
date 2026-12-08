# 已退休（12-06）：评测和网页都改走 `E:/项目/知识图谱/` 那套（retrieval + ask_rules + agent_kg）。
# 这份留着备查，别再改它、也别再拿它出数。
"""检索层：问题 → 一批带原文的证据。不生成话，不碰模型。

三个函数一个拼装，两个入口共用：
  ask_v2.py     直接调（规则选关系），不走模型
  agent 层      把同一批包成 tools，模型自己决定查几次

为什么单独抽出来：12-05 定的是「一套实现，两个入口」。
两套代码会慢慢走岔，到时候「有 agent 没 agent」的对比就不作数了。

用法：
  from retriever import resolve, neighbors, paths, evidence
  r = resolve("检测结果出来标签是空的")
  rows = neighbors(r["name"], ["CAUSES", "SOLVES"])
  print(evidence(rows))
"""
import json, os, re, sys
from typing import Iterable

sys.stdout.reconfigure(encoding="utf-8", errors="replace")
HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(os.path.dirname(HERE))
LABEL = "UL"
NL = chr(10)
_DRIVER = None
_NAMES = None
_ALIAS = None
_MERGE = None
_ZH = None


# ══════════════ 基础设施 ══════════════

def _env():
    d = {}
    for line in open(os.path.join(ROOT, ".env"), encoding="utf-8"):
        line = line.strip()
        if line and not line.startswith("#") and "=" in line:
            k, v = line.split("=", 1)
            d[k.strip()] = v.strip()
    return d


def driver():
    global _DRIVER
    if _DRIVER is None:
        from neo4j import GraphDatabase
        e = _env()
        _DRIVER = GraphDatabase.driver(e.get("NEO4J_URI", "bolt://localhost:7687"),
                                       auth=(e.get("NEO4J_USER", "neo4j"),
                                             e.get("NEO4J_PASS", "")))
    return _DRIVER


def norm(s):
    """比名字用：去标点、空白、大小写。"""
    return re.sub(r"[\s:：,，。.？?！!（）()\[\]【】'\"`\-]", "", s).lower()


def _load_zh():
    global _ZH
    if _ZH is None:
        _ZH = {}
        for fn in ("name_zh_all.json", "name_zh.json"):
            p = os.path.join(HERE, "..", "data", fn)
            if not os.path.exists(p):
                continue
            d = json.load(open(p, encoding="utf-8"))
            _ZH = {k: v["zh"].strip() for k, v in d.items()
                   if isinstance(v, dict) and v.get("zh")}
            if _ZH:
                break
    return _ZH


def _load_merge():
    """合并表：旧名 → 保留名。前几轮的 merge_alias.tsv 和 12-06 的坑名同义表一起读。"""
    global _MERGE
    if _MERGE is None:
        _MERGE = {}
        for fn in ("merge_alias.tsv", "pitfall_merge.tsv"):
            p = os.path.join(HERE, "..", "data", "processed", fn)
            if not os.path.exists(p):
                continue
            for i, line in enumerate(open(p, encoding="utf-8")):
                if fn == "merge_alias.tsv" and i == 0:
                    continue
                if "\t" not in line:
                    continue
                parts = line.rstrip(NL).split("\t")
                if len(parts) >= 2 and parts[0].strip() and parts[1].strip():
                    _MERGE[parts[0].strip()] = parts[1].strip()
    return _MERGE


def resolve_name(name):
    """顺着合并表走到底（合并掉的旧名 → 保留名）。"""
    m, seen = _load_merge(), set()
    while name in m and name not in seen:
        seen.add(name)
        name = m[name]
    return name


def aliases():
    """别名表：问法里的说法 → (图上可能的名字, 英文原名)。

    图有时用中文建、有时用英文建（12-05 两个窗口各建过一版），
    所以两个候选都留着，由 resolve 去挑图上真有的那个。
    """
    global _ALIAS
    if _ALIAS is None:
        _ALIAS = {}
        p = os.path.join(HERE, "..", "data", "alias_v2.tsv")
        if os.path.exists(p):
            zh = _load_zh()
            for line in open(p, encoding="utf-8"):
                line = line.rstrip(NL)
                if "\t" not in line:
                    continue
                k, v = line.split("\t", 1)
                en = resolve_name(v.strip())
                # 译名表可能指到已被合并掉的旧名（12-06：empty labels → 「标签为空」，
                # 图上已并成「检测结果标签为空」），所以中文候选也过一遍合并表。
                _ALIAS[k] = (resolve_name(zh.get(en, en)), en)
    return _ALIAS


def all_names(s):
    """图上全部节点名和它们的 alias，缓存住。"""
    global _NAMES
    if _NAMES is None:
        _NAMES = [(r["n"], r["a"] or []) for r in
                  s.run(f"MATCH (n:{LABEL}) RETURN n.name AS n, coalesce(n.alias,[]) AS a")]
    return _NAMES


# ══════════════ ① 实体链接 ══════════════

def resolve(q, s=None):
    """问句 → 图上的节点。

    顺序：名字/别名匹配 → 别名表（含合并掉的旧名）。
    **排的是出现位置，不是名字长度**：中文里「YOLOE 做开放词汇检测」的宾语比主语长，
    按长度会选中宾语——A3 整题答错过（12-05）。命中后面紧跟「的」的降一级
    （「RT-DETR 的 num_queries」问的是后者）。
    认不出不硬猜：给候选，让上层决定怎么答。
    返回 {"name", "cands", "how"}，how 记靠哪条路认出来的。

    别名表里存的是「中文译名」，但图不一定用中文建（12-05 两个窗口分别建过
    1000 节点的中文版和 1016 节点的英文版）。所以候选名要两个都试，取图上真有的那个。
    """
    own = s is None
    s = s or driver().session()
    try:
        qn = norm(q)
        names = all_names(s)
        on_graph = {n for n, _ in names}
        hits = []
        for name, als in names:
            for v in [name] + list(als):
                n = norm(v)
                if not n or n not in qn:
                    continue
                # 中文两字的太泛（「结果」「模式」），任何问句都能中，留给别名表和候选那步。
                need = 3
                if len(v) >= need:
                    pos = qn.find(n)
                    after = qn[pos + len(n): pos + len(n) + 3]
                    qualifier = 1 if after.startswith("的") else 0
                    hits.append((0, qualifier, pos, -len(n), name, "name" if v == name else "alias"))
                    break
        for k, v in aliases().items():
            if k not in q:
                continue
            for cand in (v if isinstance(v, tuple) else (v, v)):
                if cand in on_graph:
                    # 别名表排在最前：问句常用同义说法，字面上认不到。
                    hits.append((-1, 0, qn.find(norm(k)), -len(norm(k)), cand, "table"))
                    break
        if not hits:
            return {"name": None, "cands": [], "how": "none"}
        hits.sort()
        best = hits[0]
        names_ = sorted({h[4] for h in hits if h[:4] == best[:4]})
        if len(names_) == 1:
            return {"name": names_[0], "cands": [], "how": best[5]}
        return {"name": None, "cands": names_, "how": "ambiguous"}
    finally:
        if own:
            s.close()


# ══════════════ ② 取证据 ══════════════

def neighbors(name, rels: Iterable[str] | None = None, limit: int = 20, s=None, q: str | None = None):
    """一个点周围一跳的边。

    返回 [{rel, other, dir, evidence, section}]，
    dir='out' 表示 name 是起点，'in' 表示是终点（拼答案时箭头靠它）。

    q 是用户原话：传了就按「边的原文 + 另一端名字」跟问句的字面重合度排。
    不传就按 rel、other 的字典序——那等于没排，COMPARES_WITH 排到 USES 前头，
    A3「YOLOE 底层靠什么」的答案边就这么被截掉过（12-06）。
    """
    own = s is None
    s = s or driver().session()
    fetch = limit * 3 if q else limit
    try:
        if rels:
            rows = s.run(
                f"MATCH (a:{LABEL} {{name:$n}})-[e]-(b:{LABEL}) "
                "WHERE type(e) IN $rels "
                "RETURN type(e) AS rel, b.name AS other, e.evidence AS ev, e.section AS sec, "
                "CASE WHEN startNode(e).name = $n THEN 'out' ELSE 'in' END AS dir "
                "ORDER BY rel, other LIMIT $lim", n=name, rels=list(rels), lim=fetch).data()
        else:
            rows = s.run(
                f"MATCH (a:{LABEL} {{name:$n}})-[e]-(b:{LABEL}) "
                "RETURN type(e) AS rel, b.name AS other, e.evidence AS ev, e.section AS sec, "
                "CASE WHEN startNode(e).name = $n THEN 'out' ELSE 'in' END AS dir "
                "ORDER BY rel, other LIMIT $lim", n=name, lim=fetch).data()
        out = [{"rel": r["rel"], "other": r["other"], "dir": r["dir"],
                "evidence": r["ev"] or "", "section": r["sec"] or ""} for r in rows]
    finally:
        if own:
            s.close()
    if q:
        qg = _bigrams(q)

        def score(r):
            rg = _bigrams((r["evidence"] or "") + " " + (r["other"] or ""))
            return len(qg & rg) / (len(qg) or 1)

        out.sort(key=lambda r: -score(r))
    return out[:limit]


def _bigrams(s: str) -> set[str]:
    s = "".join(ch for ch in (s or "").lower() if ch.strip())
    return {s[i:i + 2] for i in range(len(s) - 1)} if len(s) >= 2 else {s}


def paths(a, b, max_hops: int = 2, s=None):
    """两点之间的路。

    返回 [{nodes, rels, arrows, hops}]。arrows 每段是 '->' 或 '<-'——
    不带箭头的话，模型分不清谁指向谁，会把「A 属于 B」答成「B 属于 A」（v1 真答反过）。
    """
    own = s is None
    s = s or driver().session()
    try:
        rows = s.run(
            f"MATCH (a:{LABEL} {{name:$x}}), (b:{LABEL} {{name:$y}}) "
            f"MATCH p=(a)-[*1..{int(max_hops)}]-(b) "
            "RETURN [n IN nodes(p) | n.name] AS nodes, "
            "[r IN relationships(p) | type(r)] AS rels, "
            "[r IN relationships(p) | startNode(r).name] AS froms, "
            "length(p) AS hops ORDER BY hops LIMIT 12", x=a, y=b).data()
        out = []
        for r in rows:
            nodes, rels = r["nodes"], r["rels"]
            arrows = []
            for i, rel in enumerate(rels):
                arrows.append("->" if r["froms"][i] == nodes[i] else "<-")
            out.append({"nodes": nodes, "rels": rels, "arrows": arrows, "hops": r["hops"]})
        return out
    finally:
        if own:
            s.close()


# ══════════════ ③ 拼装 ══════════════

def evidence(rows, name: str = "", max_chars: int = 180) -> str:
    """把结果拼成模型能读的格式。

    出处由代码拼，不交给模型——让它标来源，它一律写「（查询结果）」。
    """
    if not rows:
        return f"{name}：图里没有连边。" if name else "图里没有查到东西。"
    lines = [f"{name}（图上的点）"] if name else []
    for r in rows:
        if "rel" in r:      # neighbors 的形状
            arrow = "->" if r["dir"] == "out" else "<-"
            lines.append(f"{arrow} {r['rel']} {r['other']}")
            if r.get("evidence"):
                lines.append("    " + r["evidence"][:max_chars])
        elif "nodes" in r:  # paths 的形状
            chain = [r["nodes"][0]]
            for i, rel in enumerate(r["rels"]):
                chain.append(f"{rel}{r['arrows'][i]}")
                chain.append(r["nodes"][i + 1] if i + 1 < len(r["nodes"]) else "?")
            lines.append(" ".join(chain))
    return NL.join(lines)


if __name__ == "__main__":
    q = sys.argv[1] if len(sys.argv) > 1 else "检测结果出来标签是空的"
    with driver().session() as s:
        r = resolve(q, s)
        print("recognized:", r)
        if r["name"]:
            rows = neighbors(r["name"], ["CAUSES", "SOLVES"], s=s)
            print(evidence(rows, r["name"]))
