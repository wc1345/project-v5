"""V4 语义计算层：问句 → 图上的实体 + 意图 → 算出来的数。

为什么要单独一层
================
V4 现在对实体只做一件事：`n.name CONTAINS $name`。于是三类问题一定答不了：

  写错一个字      「齐鲁重工签了多少钱」   CONTAINS 落空
  描述性指代      「那家做机床的客户」     问句里根本没有节点名
  问法换一层      「公司有哪些部门」       describe 给「组织 58」，那是七种东西的和

前两个是链接问题，第三个是意图问题。V3 的 semantic.py 用「七个写死的模板 +
归并出来的类型名」，搬到 V4 上死了一半——V4 的边用的是 `raw_rel`（「属于」「职级为」
「到期于」这些原话），归并类型名把语义磨平了。所以这里**一律绑 raw_rel + 标签**，
不绑归并类型名；哪天重归并，这层不用改。

实体链接三级（每一级都带 how，候选必须带理由）
    1 精确          名字原样出现在问句里（归一后比：去空格/全半角/括注；最长优先）
    2 错一字        长度 ≥3 的名字容一个字的差（「齐鲁重工」→「齐鲁重装」）
    3 向量兜底      名字一个都没中 → 拿整句去 v4_chunks 检索 → 从命中的原文里挑出
                    出现过的节点名当候选，**按问句里的线索类先筛一遍**
                    （说「客户」就只挑 Org，说「谁」就只挑 Person）。
                    这一级只能是候选，理由是那段原文；不许当确认。

实体分两桶：**subject**（人/组织/文档/产品/事故/变更…）和 **attr**（属性名，比如
「文档量」「职级」）。问「某客户的文档量」，文档量是词不是主体——混在一个列表里
就会把「文档量」当成要查的实体。

四段：link → intent → compute → render(结构化，不是自然语言答案)

可见性：所有聚合都把 visible 压进 Cypher（跟 kg_v4.facts 同一个判据）。汇总尤其要压——
「部门有几个人」这种数，漏一条边就是一个能被读出来的错数。

用法
----
  python src_v4/semantic_v4.py "公司有哪些部门"
  python src_v4/semantic_v4.py "齐鲁重工这单签了多少钱"
  python src_v4/semantic_v4.py "那家做机床的客户文档量多少"
  python src_v4/semantic_v4.py --self-test
"""
from __future__ import annotations

import argparse
import json
import re
import sys
from collections import Counter
from pathlib import Path

sys.stdout.reconfigure(encoding="utf-8", errors="replace")
HERE = Path(__file__).resolve().parent
ROOT = HERE.parent
sys.path.insert(0, str(HERE))

import kg_v4                                  # noqa: E402

TAG = "V4_"

# ── 链接表收哪些类。V4_Value 是 1775 个值节点（「260」「M3」「2026-10-23」），
#    拿它们跟问句比子串，会把「260 万」匹配成节点「260」——那是噪声不是实体。
LINK_CLASSES = {
    "V4_Person", "V4_Org", "V4_Doc", "V4_Product", "V4_Tech", "V4_Incident",
    "V4_Change", "V4_Issue", "V4_Metric", "V4_Process", "V4_Config",
    "V4_Attribute", "V4_Caliber",
}
# 这两类是「属性名」，不是主体：「文档量」「职级」「行业」。
ATTR_CLASSES = {"V4_Metric", "V4_Attribute"}

# 出现在问句里几乎一定不是想指这个节点（泛词）。
STOPNAMES = set("""
文档 客户 部门 组织 产品 公司 团队 系统 平台 服务 项目 流程 版本 数据 报告
合计 双方技术对接人 甲方 租户 在职
""".split())

# 招聘计划里的岗位名混在 Org 类里（「客户成功经理 -负责-> 苏禾」）。
# 它不是谁管的客户，是职位；「苏禾负责哪些客户」里不该跟恒远制造排在一行。
_POST_TITLE = ("经理", "工程师", "专员", "主管", "总监", "顾问", "实习生")

# 「楔石智能」是公司本身（1 个人挂上去），不是部门。硬编码一家公司的名字不体面，
# 但这批数据只有这一家——比按「人数=1 就丢」误杀真小组要好。
COMPANY_NAMES = {"楔石智能", "楔石智能（KeystoneAI）", "楔石智能(KeystoneAI)"}

# 问句里的线索 → 该往哪类节点上找（只用在向量兜底那一级：那级本来就是猜的，
# 用问句自己说的「客户/谁/合同」把范围收窄，比事后按类排序准）。
LABEL_HINTS = [
    (["客户", "公司", "供应商", "甲方", "厂商", "厂商"], {"V4_Org"}),
    (["谁", "人", "同事", "员工", "负责人"], {"V4_Person"}),
    (["合同", "对账单", "验收单", "确认函"], {"V4_Doc"}),
    (["事故", "故障", "缺陷", "风险", "问题"], {"V4_Incident", "V4_Issue"}),
    (["PR", "pr", "提交", "合并", "改动"], {"V4_Change"}),
]


# ═══════════════════════════════════════════ 基础
def _session():
    return kg_v4._driver().session()


def _vis_clause(var: str = "r") -> str:
    """可见性压进 WHERE。跟 kg_v4.facts 同一句，别写成两种判据。"""
    return f"any(t IN coalesce({var}.visibility,['all']) WHERE t IN $visible)"


def _norm(s: str) -> str:
    """比名字用的归一：全角→半角、去括注、去空格、去 #、小写。

    「楔石智能（KeystoneAI）」和「楔石智能」在这层是同一个东西；「PR#192」和
    「PR192」也是。归一只为**比较**，返回给用户的还是原名。
    """
    t = (s or "").strip()
    t = t.replace("（", "(").replace("）", ")")
    t = re.sub(r"\([^)]*\)", "", t)          # 括注是别名，不是名字本身
    t = t.replace("#", "").replace("＃", "")
    t = re.sub(r"[\s\u3000]+", "", t)
    t = t.replace("－", "-").replace("—", "-").replace("–", "-")
    return t.lower()


def _one_char_apart(a: str, b: str) -> bool:
    """长度相同、只差一个字。

    用不着 SequenceMatcher 的阈值：0.7 会把「客户成功」和「客户交付」判成同一个
    （它们只差两个字，但一个是部门一个是模块）。宁可漏一个错字，不可认错一个部门。
    """
    if len(a) != len(b) or len(a) < 3:
        return False
    return sum(1 for x, y in zip(a, b) if x != y) == 1


def _common_prefix(a: str, b: str) -> int:
    n = 0
    for x, y in zip(a, b):
        if x != y:
            break
        n += 1
    return n


def _lcs(a: str, b: str) -> int:
    """最长公共子串长度。给向量候选排序用：问句里写着「机床」，
    「天工机床」就该排在「齐鲁重装」前面。"""
    best = 0
    for i in range(len(a)):
        for j in range(i + best + 1, len(a) + 1):
            if a[i:j] in b:
                best = j - i
            else:
                break
    return best


_TABLE: list[tuple[str, str, str]] | None = None      # (归一化名, 原名, 类)


def node_table() -> list[tuple[str, str, str]]:
    """把非 Value 节点的 (归一化名, 原名, 类) 拉下来，按名字长度降序。"""
    global _TABLE
    if _TABLE is None:
        with _session() as s:
            rows = s.run(
                "MATCH (n) WHERE any(l IN labels(n) WHERE l STARTS WITH $tag) "
                "RETURN n.name AS name, labels(n) AS ls", tag=TAG).data()
        tab, seen = [], set()
        for r in rows:
            labs = [l for l in (r["ls"] or []) if l in LINK_CLASSES]
            name = (r["name"] or "").strip()
            if not labs or len(name) < 2 or name in STOPNAMES:
                continue
            key = (_norm(name), labs[0])
            if key in seen:                 # 同名同类只留一个（图上有重名节点）
                continue
            seen.add(key)
            tab.append((_norm(name), name, labs[0]))
        tab.sort(key=lambda x: -len(x[0]))
        _TABLE = tab
    return _TABLE


def reset_table() -> None:
    """图变了要重新拉（测试用）。"""
    global _TABLE
    _TABLE = None


# ═══════════════════════════════════════════ ① 实体链接
def _exact(qn: str) -> list[dict]:
    """最长优先，占住的位置短的跳过。"""
    occupied: list[tuple[int, int]] = []
    out: list[dict] = []
    for nkey, name, label in node_table():
        if len(nkey) < 2:
            continue
        start = qn.find(nkey)
        if start < 0:
            continue
        end = start + len(nkey)
        if any(not (end <= s or start >= e) for s, e in occupied):
            continue
        occupied.append((start, end))
        out.append({"name": name, "label": label, "how": "exact", "why": ""})
    return out


def _fuzzy(qn: str, taken: set[str]) -> list[dict]:
    """错一个字。两条门槛都是试出来的：

    - **名字至少 4 个字**。3 字名容一个错就等于容三分之一，会出这种命中：
      「那家做机床的客户文档量」里的「户文档」认得「空文档」、「客户文」认得「客户端」。
      4 字名容一个错，剩下三个字是硬证据。
    - **头两个字必须对上**（前缀 ≥ 2）。「齐鲁重工」和「齐鲁重装」前三个字一模一样，
      只差末字；「户文档」和「空文档」一个字都不在同一个位置。
    """
    out: list[dict] = []
    for nkey, name, label in node_table():
        if name in taken or len(nkey) < 4 or label in ATTR_CLASSES:
            continue
        for i in range(len(qn) - len(nkey) + 1):
            seg = qn[i:i + len(nkey)]
            if _one_char_apart(seg, nkey) and _common_prefix(seg, nkey) >= 2:
                out.append({"name": name, "label": label, "how": "fuzzy",
                            "why": f"问句里写的是「{seg}」"})
                break
    return out[:3]


def _hint_labels(q: str) -> set[str]:
    for words, labels in LABEL_HINTS:
        if any(w in q for w in words):
            return labels
    return set()


def _vec(q: str, taken: set[str]) -> list[dict]:
    """向量兜底：拿整句检索，从命中的原文里挑出出现过的节点名。

    这一步不是「认出来了」，是「这几段原文里提到这几个名字」。所以 why 一定带出处，
    上层只能说「可能是」，不能说「就是」。
    """
    try:
        import search_v4
        hits = search_v4.search(q, k=4, table="v4_chunks")
    except Exception:
        return []
    if not hits:
        return []
    text = "\n".join((h.get("text") or "") for h in hits)
    tkey = _norm(text)
    qn = _norm(q)
    hint = _hint_labels(q)
    pool: list[tuple[float, dict]] = []
    for nkey, name, label in node_table():
        if name in taken or len(nkey) < 2 or label in ATTR_CLASSES:
            continue
        if nkey in tkey:
            pool.append((_lcs(nkey, qn) * 10 - len(nkey) / 10, {
                "name": name, "label": label, "how": "vec",
                "why": f"「{hits[0].get('doc_id') or ''}」等 {len(hits)} 段原文里提到，"
                       f"问句和名字共 {_lcs(nkey, qn)} 个字"}))
    if hint:
        only = [x for x in pool if x[1]["label"] in hint]
        pool = only or pool          # 收窄后空了就退回全池，别因为猜错类而说没有
    pool.sort(key=lambda x: -x[0])
    return [d for _, d in pool[:3]]


def link(q: str, use_vec: bool = True) -> dict:
    """问句 → 候选实体，分 subject / attr 两桶。

    命中为空就是「问句里没有图上的名字」，不是「图里没有」。
    """
    qn = _norm(q)
    hits = _exact(qn)
    subj = [h for h in hits if h["label"] not in ATTR_CLASSES]
    attr = [h for h in hits if h["label"] in ATTR_CLASSES]
    how = "exact" if subj else ""
    taken = {h["name"] for h in hits}
    if not subj:
        f = _fuzzy(qn, taken)
        if f:
            subj, how = f, "fuzzy"
            taken |= {m["name"] for m in f}
    if not subj and use_vec:
        v = _vec(q, taken)
        if v:
            subj, how = v, "vec"
    return {"subject": subj, "attr": attr, "how": how or ("attr" if attr else "none")}


# ═══════════════════════════════════════════ ② 意图
# 顺序即优先级。「职级多少人」里同时有「职级」和「多少人」，得归 rank_dist——
# 具体的词压过笼统的词，所以 rank_dist 排在 headcount 前面。
INTENTS = [
    ("dept_list", ["部门", "组织架构", "架构图", "几条线", "哪些团队"]),
    ("rank_dist", ["职级", "级别分布", "P 几", "P几"]),
    # team 必须排在 headcount 前面：「苏禾带几个人」里既有「带」也有「几个人」，
    # 按 headcount 走会答成全公司 91 人。具体的问法压过笼统的词。
    ("team", ["带几个人", "带几个", "带哪些人", "下属", "手下", "管几个人",
              "团队有谁", "几个人向"]),
    ("headcount", ["多少人", "几个人", "人数"]),
    ("owner", ["谁负责", "负责人", "谁管", "归谁管",
               "负责哪些", "负责什么", "负责哪几", "管哪些", "管什么"]),
    ("reports", ["上级", "汇报给谁", "汇报给", "领导是谁", "听谁的"]),
    # hod 排在 reports 后面：「谁是许白的上级」含「上级」，得先被 reports 接住。
    # 「CTO」这种岗位节点只有入边（林恪 担任 CTO），没有出边，owner 查不到，
    # 12-14 问「公司里谁适合做 CTO」它答「图里没登记 CTO」——这是意图少了一个。
    ("hod", ["谁担任", "谁当", "谁是", "谁任", "担任的是谁", "是谁"]),
    ("expire", ["到期", "期限", "有效期"]),
    ("amount", ["多少钱", "金额", "签了多", "合同额", "收入", "毛利", "单价"]),
    ("attr", []),               # 兜底：问句里出现了属性名（文档量/职级/卡数…）
]

NO_ENTITY_KINDS = {"dept_list", "headcount", "rank_dist"}


def intent(q: str, attr: list[dict]) -> str:
    for kind, words in INTENTS:
        if any(w in q for w in words):
            return kind
    return "attr" if attr else ""


# ═══════════════════════════════════════════ ③ 执行
def _rows(cypher: str, **params) -> list[dict]:
    with _session() as s:
        return s.run(cypher, **params).data()


def run_dept_list(matched: list[dict], attr: list[dict], visible: list[str] | None) -> dict:
    """「公司有哪些部门」——组织这一类混着七种东西，靠这条查询分开：

    人「属于」的 Org 才是部门；被「签署方」指向的是客户；被「包含」指向的是
    子部门/模块。不按标签硬拆，按**边是怎么指过来的**拆：标签里混着，边上写着。
    """
    vis = f" AND {_vis_clause('r')}" if visible is not None else ""
    cy = f"""
    MATCH (p)-[r]->(o)
    WHERE 'V4_Person' IN labels(p) AND 'V4_Org' IN labels(o)
      AND coalesce(r.raw_rel,'') IN ['属于','任职于']{vis}
    RETURN o.name AS 部门, count(DISTINCT p.name) AS 人数
    ORDER BY 人数 DESC, 部门"""
    rows = _rows(cy, visible=list(visible or []))
    dept = [r for r in rows if r["部门"] not in COMPANY_NAMES]
    other = [r for r in rows if r["部门"] in COMPANY_NAMES]
    return {"rows": dept, "extra": other,
            "note": (f"按「人属于哪个 Org」数：{len(dept)} 个部门、共 "
                     f"{sum(r['人数'] for r in dept)} 人。"
                     + (f"另有 {'、'.join(r['部门'] for r in other)} 是公司本身挂着的人，"
                        "不是部门。" if other else ""))}


def run_headcount(matched, attr, visible) -> dict:
    n = (_rows("MATCH (p) WHERE 'V4_Person' IN labels(p) RETURN count(*) AS n")
         or [{"n": 0}])[0]["n"]
    d = run_dept_list(matched, attr, visible)
    return {"rows": [{"人数": n}], "extra": d["rows"],
            "note": f"图上人员节点 {n} 个。按部门拆："
                    + "、".join(f"{r['部门']} {r['人数']}" for r in d["rows"])}


def run_rank_dist(matched, attr, visible) -> dict:
    vis = f" AND {_vis_clause('r')}" if visible is not None else ""
    cy = f"""
    MATCH (p)-[r]->(v) WHERE 'V4_Person' IN labels(p)
      AND coalesce(r.raw_rel,'')='职级为'{vis}
    RETURN v.name AS 职级, count(DISTINCT p.name) AS 人数
    ORDER BY 职级"""
    rows = _rows(cy, visible=list(visible or []))
    return {"rows": rows, "extra": [],
            "note": "按「职级为」数，共 " + str(sum(r["人数"] for r in rows)) + " 人。"}


def _docs_of(name: str, visible: list[str] | None, limit: int = 8) -> list[str]:
    """顺着「签署方」这类边，找到这个客户/组织名下有哪些文档（合同）。

    金额、期限都挂在合同上，不在客户身上。问「齐鲁重装签了多少钱」要两跳，
    agent 提示词里让人自己两跳；语义层既然知道这层形状，就顺手替它走掉。
    """
    vis = f" AND {_vis_clause('r')}" if visible is not None else ""
    rels = ["签署方", "签约客户", "甲方", "出具方", "致送", "归属"]
    got: list[str] = []
    for rel in rels:
        cy = f"""
        MATCH (d)-[r]->(x)
        WHERE 'V4_Doc' IN labels(d) AND r.raw_rel CONTAINS $rel
          AND (x.name CONTAINS $n OR d.name CONTAINS $n){vis}
        RETURN DISTINCT d.name AS d LIMIT $limit"""
        for r in _rows(cy, rel=rel, n=name, limit=limit, visible=list(visible or [])):
            if r["d"] not in got:
                got.append(r["d"])
        cy2 = f"""
        MATCH (x)-[r]->(d)
        WHERE 'V4_Doc' IN labels(d) AND r.raw_rel CONTAINS $rel
          AND x.name CONTAINS $n{vis}
        RETURN DISTINCT d.name AS d LIMIT $limit"""
        for r in _rows(cy2, rel=rel, n=name, limit=limit, visible=list(visible or [])):
            if r["d"] not in got:
                got.append(r["d"])
    return got[:limit]


def _facts_of(name: str, whats: list[str], visible: list[str] | None,
              reverse_both: bool = True, limit: int = 15) -> list[dict]:
    out = []
    for w in whats:
        for rev in ((False, True) if reverse_both else (False,)):
            for r in kg_v4.facts(name, w, reverse=rev, limit=limit, visible=visible):
                out.append({"主体": r["subject"], "关系": r["rel"], "客体": r["object"],
                            "出处": kg_v4.humanize_evidence(r["ev"], r["ek"]),
                            "反向": rev})
    return out


def _dedup(rows: list[dict]) -> list[dict]:
    seen, uniq = set(), []
    for r in rows:
        k = (r["主体"], r["关系"], r["客体"])
        if k in seen:
            continue
        seen.add(k)
        uniq.append(r)
    return uniq


def _hop_to_docs(matched: list[dict], whats: list[str], visible, kind: str,
                 hint: str) -> dict:
    """一跳没有就顺着文档走第二跳。两跳都空才说没有。"""
    if not matched:
        return {"rows": [], "extra": [],
                "note": "问句里没认出图上的实体（也可能是没归一到的写法）。"}
    # 候选可能不止一个（「那家做机床的客户」这种只能猜）。猜出来的多试两个，
    # 哪个真能查出东西就在自述里点出来——宁可多花三次查询，不可因为猜在第二位就说没有。
    rows: list[dict] = []
    for m in matched[:3]:
        rows += _facts_of(m["name"], whats, visible)
    rows = _dedup(rows)
    if rows:
        who = "、".join(sorted({r["主体"] for r in rows}))
        return {"rows": rows, "extra": [], "note": f"{hint}；在 {who} 上有 {len(rows)} 条。"}

    # 第二跳：这个客户/组织名下有哪些文档，再从文档上取
    hops, docs = [], []
    for m in matched[:3]:
        docs += [d for d in _docs_of(m["name"], visible) if d not in docs]
    for d in docs:
        for r in _facts_of(d, whats, visible, reverse_both=False):
            r["经由"] = d
            hops.append(r)
    hops = _dedup(hops)
    if hops:
        return {"rows": hops, "extra": [],
                "note": (f"{hint}；它自己名下没有，顺着关联文档找到 "
                         f"{'、'.join(docs[:3])}，在文档上有 {len(hops)} 条。")}
    return {"rows": [], "extra": [],
            "note": f"{hint}；一跳两跳都没有（关联文档：{'、'.join(docs) or '没找到'}）。"}


def run_amount(matched, attr, visible) -> dict:
    return _hop_to_docs(matched, ["金额", "合同收入", "确认收入", "毛利", "单价", "承诺"],
                        visible, "amount", "金额类事实（照原文抄，别换算）")


def run_expire(matched, attr, visible) -> dict:
    return _hop_to_docs(matched, ["到期", "期限"], visible, "expire", "期限类事实")


_LABEL_OF: dict[str, str] | None = None


def label_of(name: str) -> str:
    """名字 → 类。图上重名的取第一个（链接表里已经去重过）。只用来给结果排先后。"""
    global _LABEL_OF
    if _LABEL_OF is None:
        _LABEL_OF = {name: label for _, name, label in node_table()}
    return _LABEL_OF.get(name, "")


def run_owner(matched, attr, visible, q: str = "") -> dict:
    """负责：两个方向都查，**但要按问句的方向收一遍**。

    两句话长得像，问的是两头：
      「推理内核谁负责」——问的是指向它的**人**；
      「苏禾负责哪些客户」——问的是它指出去的**客户/部门**。

    方向靠问句自己说的「谁 / 哪个」判，不靠 matched 里认出的节点猜：
    「谁负责合同续约」的链接会把「谁」也认成一个节点，按标签猜是反的。
    """
    if not matched:
        return {"rows": [], "extra": [], "note": "问句里没认出图上的实体。"}
    ask_who = any(w in q for w in ("谁", "哪个", "哪家"))
    rows = _dedup([r for m in matched[:2] for r in _facts_of(m["name"], ["负责"], visible)])
    if not ask_who:
        # 两头都要：「苏禾 -> 负责 -> 客户成功」是正向里那一条，
        # 客户（恒远制造…）却是指向她的反向边（客户 -负责-> 苏禾）。
        # 只留正向会只剩一个部门名，看着像答完了，其实把 6 个客户全丢了。
        keep = [r for r in rows
                if (r["反向"] and label_of(r["主体"]) != "V4_Person")
                or (not r["反向"] and label_of(r["客体"]) != "V4_Person")]
        # 岗位名混在 Org 里（「客户成功经理 -负责-> 苏禾」），它不是她管的客户，
        # 是招聘计划里的一个职位。按词尾剔掉，别让它跟真客户排在一行。
        keep = [r for r in keep
                if not any(t in (r["主体"] if r["反向"] else r["客体"]) for t in _POST_TITLE)]
        # 跟进记录 / 风险台账的节点名就是整段话（「续约评估启动。跟采购和技术…」），
        # 那是事件不是对象。名字长到一句自然语言就不算「她管的什么」。
        keep = [r for r in keep if len(r["主体"] if r["反向"] else r["客体"]) <= 30]
        want = "这个人负责的对象（客户 / 部门 / 模块）"
    else:
        # 「推理内核谁负责」除了一把手和二当家，还会捞到招聘计划里那条
        # 「推理内核工程师 -负责-> 林恪」——岗位名里带「推理内核」，边是「负责」，
        # 字面上全对，语义上答的不是这个问题。指向 X 的人得是人。
        keep = [r for r in rows if label_of(r["主体"]) == "V4_Person"]
        want = "负责它的人"
    if keep:
        return {"rows": keep, "extra": [], "note": f"{want}；命中 {len(keep)} 条。"}
    return {"rows": rows, "extra": [],
            "note": (f"{want}；按类收完是空的，把原始 {len(rows)} 条摆出来自己看。" if rows
                     else f"{want}；这个实体名下没有。")}


def run_reports(matched, attr, visible) -> dict:
    """汇报：正向是「它的上级」，反向是「谁向它汇报」。两个都给，让上层自己挑那一边。"""
    if not matched:
        return {"rows": [], "extra": [], "note": "问句里没认出图上的实体。"}
    rows = _dedup([r for m in matched[:2] for r in _facts_of(m["name"], ["汇报于"], visible)])
    return {"rows": rows, "extra": [],
            "note": ("汇报关系；正向=它的上级，反向=谁向它汇报。命中 "
                     f"{len(rows)} 条。" if rows else "汇报关系；这个实体名下没有。")}


def run_team(matched, attr, visible) -> dict:
    """带人：只取反方向——谁向它汇报。

    和 reports 的分工：reports 两个方向都给，让上层自己挑；team 只给往下的那一串，
    因为问「苏禾带几个人」要的就是数。图里能数出这个数的边只有一条（汇报于反向），
    别的边全是部门、合同、跟进，数出来都是错的。
    """
    if not matched:
        return {"rows": [], "extra": [], "note": "问句里没认出图上的实体。"}
    rows = _dedup([r for m in matched[:2] for r in _facts_of(m["name"], ["汇报于"], visible, limit=100)])
    down = [r for r in rows if r["反向"]]
    if not down:
        return {"rows": [], "extra": [],
                "note": "没有直接下属。要问「它的上级」用 reports 那一类。"}
    return {"rows": down, "extra": [],
            "note": f"直接下属 {len(down)} 人（只数直接汇报，不含下面再往下的人）。"}


def run_hod(matched, attr, visible) -> dict:
    """谁担任某个职务：「谁是 CTO」「CTO 是谁」。

    只取反方向——人指向职务那条边。正方向（职务指向谁）永远是空的，
    因为岗位本身不指人。
    """
    if not matched:
        return {"rows": [], "extra": [], "note": "问句里没认出图上的实体。"}
    if all(m["label"] == "V4_Person" for m in matched):
        # 「苏禾是谁」这种，问的是人不是职务。别回「没有人担任它」——那是答非所问。
        return {"rows": [], "extra": [],
                "note": "问的是人，不是职务；这个人的全部事实用 profile 拿。"}
    rows = _dedup([r for m in matched[:3]
                   for r in _facts_of(m["name"], ["担任"], visible, limit=20)])
    up = [r for r in rows if r["反向"]]
    if not up:
        return {"rows": [], "extra": [],
                "note": ("没有人担任它——「担任」这类事实在图上没有指向它。"
                         "要么这个职务没登记，要么问的不是个职务。")}
    who = "、".join(sorted({r["主体"] for r in up}))
    return {"rows": up, "extra": [], "note": f"{who} 担任这个职务。"}


def run_attr(matched, attr, visible) -> dict:
    """问属性：属性名从问句里来（「文档量」「卡数」），主体从实体来。"""
    wh = [a["name"] for a in attr] or []
    if not wh:
        return {"rows": [], "extra": [], "note": "没认出问的是哪个属性。"}
    return _hop_to_docs(matched, wh, visible, "attr", f"属性「{'、'.join(wh)}」")


RUNNERS = {
    "dept_list": run_dept_list, "headcount": run_headcount, "rank_dist": run_rank_dist,
    "amount": run_amount, "expire": run_expire, "owner": run_owner,
    "reports": run_reports, "team": run_team, "attr": run_attr, "hod": run_hod,
}


# ═══════════════════════════════════════════ ④ 对外
def compute(q: str, visible: list[str] | None = None) -> dict:
    """问句 → 结构化结果。**不给自然语言答案**：那是 agent 的活儿，
    这层只负责把「问的是谁、问的哪一类、图上有哪几条」摆出来。

    向量兜底有条件地跑：只有「必须知道问的是哪个实体」的意图才跑。
    「公司有多少人」「有哪些部门」这种是聚合，跑向量只会捡回一串恰好出现在
    检索片段里的人名，看着像线索，其实是噪声。
    """
    kind = intent(q, [])
    lk = link(q, use_vec=(kind not in NO_ENTITY_KINDS and kind != ""))
    matched, attr = lk["subject"], lk["attr"]
    if not kind:
        kind = intent(q, attr)                     # 属性兜底那一条
        if kind and kind not in NO_ENTITY_KINDS and not matched:
            # 属性类问题（「那家做机床的客户文档量」）先只认出属性词、认不出主体，
            # 这时候才值得去检索兜底——不然就白跑一次向量。
            lk = link(q, use_vec=True)
            matched = lk["subject"]
    base = {"question": q, "entities": matched, "attrs": attr,
            "link_how": lk["how"], "intent": kind}
    if not kind:
        return {**base, "rows": [], "extra": [],
                "note": "这句话没归到已知意图（部门/人数/职级/负责/汇报/金额/到期/属性）。"
                        "查某个实体的事实用 ask_kg，找原文用 search_docs。"}
    if kind not in NO_ENTITY_KINDS and not matched:
        return {**base, "rows": [], "extra": [],
                "note": f"这是「{kind}」类问题，但问句里没认出主体，不知道该查谁。"
                        "换个写法（用图上的原名）再试，或者用 search_docs 找原文。"}
    if kind == "owner":
        out = RUNNERS[kind](matched, attr, visible, q=q)   # 方向靠问句判
    else:
        out = RUNNERS[kind](matched, attr, visible)
    return {**base, **out}


def render(r: dict) -> str:
    out = [f"问：{r['question']}",
           f"意图：{r['intent'] or '（未识别）'}　链接：{r['link_how']}"]
    if r["entities"]:
        out.append("主体：" + "、".join(
            f"{m['name']}[{m['label'].replace(TAG, '')}]"
            + ("" if m["how"] == "exact" else f"（猜:{m['how']}）") for m in r["entities"]))
    if r.get("attrs"):
        out.append("属性词：" + "、".join(a["name"] for a in r["attrs"]))
    for m in r["entities"]:
        if m["why"]:
            out.append(f"  ↳ {m['name']}：{m['why']}")
    for row in r["rows"][:15]:
        out.append("  " + " | ".join(f"{k}={v}" for k, v in row.items()))
    for row in r.get("extra") or []:
        out.append("  （另有）" + " | ".join(f"{k}={v}" for k, v in row.items()))
    out.append("自述：" + r["note"])
    return "\n".join(out)


SELF_TEST = [
    ("公司有哪些部门", ["all", "exec"]),
    ("公司有多少人", ["all", "exec"]),
    ("各职级多少人", ["all", "exec"]),
    ("齐鲁重工这单签了多少钱", ["all", "exec"]),        # 错一个字 + 两跳
    ("CT-2026-002 什么时候到期", ["all", "exec"]),
    ("那家做机床的客户文档量多少", ["all", "exec"]),      # 描述性指代 + 属性
    ("推理内核谁负责", ["all", "exec"]),
    ("林恪的上级是谁", ["all", "exec"]),
    ("许白问：齐鲁重装这单签了多少钱", ["all", "dept:研发"]),   # 权限：该挡
    ("今天天气怎么样", ["all", "exec"]),
]


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("question", nargs="*")
    ap.add_argument("--self-test", action="store_true")
    ap.add_argument("--json", action="store_true")
    ap.add_argument("--role", default="", help="按这个身份过滤可见性；空=不过滤")
    a = ap.parse_args()
    vis = None
    if a.role:
        import json as _j
        roles = _j.loads((HERE / "roles_v4.json").read_text(encoding="utf-8"))
        vis = roles[a.role]["visibility"]
    if a.self_test:
        for q, tags in SELF_TEST:
            print(render(compute(q, tags)) + "\n" + "-" * 66)
        return 0
    q = " ".join(a.question).strip()
    if not q:
        ap.error("给一个问题，或用 --self-test")
    r = compute(q, vis)
    print(json.dumps(r, ensure_ascii=False, indent=2) if a.json else render(r))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
