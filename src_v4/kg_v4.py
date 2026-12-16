"""V4 图查询：按 `raw_rel` 查，不按归并出来的类型名查。

V3 的 semantic.py 有 7 个写死的模板（who_owns / metric_of / incident_of …），
每个绑定一个关系类型。搬到 V4 上死了一半，因为类型名变了。照那个思路修，
下次归并再漂一轮又得重写。

翻图的时候发现两件事，比修模板重要：

  ① 每条边都带 `raw_rel`，就是它进来时的原话：「职级为」「金额为」「汇报于」
     「毛利为」「签署方」。180 种，全是人能听懂的。归并给出的 `MANIFESTS_AS`
     「OCCURRED_AT」反而把语义磨平了——「林恪 -发生于-> 2023-03-06」这句
     人看不懂，原话是「入职日期为」。

  ② Value 节点的 `key` 自带语义：`EMP-0001.职级`、`CUST-001.文档量`。
     所以「恒远制造 -度量为-> 80000」里的 80000 不是孤零零一个数，
     它是「文档量」。之前我以为图答不了「这数是啥」，是我没看 key。

所以 V4 的查询走两条路，都不依赖归并类型名：
    属性查询  按 raw_rel 模糊匹配（职级、金额、毛利…）
    结构查询  按归并类型名（隶属、汇报、位于、签署方…这几条语义没被磨平）

用法：
  python src_v4/kg_v4.py 林恪                    # 这个人的全部事实
  python src_v4/kg_v4.py 林恪 职级               # 收窄
  python src_v4/kg_v4.py 齐鲁重装 金额 反向      # 谁指向它
"""
import os
import re
import sys
from pathlib import Path

sys.stdout.reconfigure(encoding="utf-8", errors="replace")
ROOT = Path(__file__).resolve().parent.parent
PREFIX = "V4_"

# 语义没被磨平、人和模器都看得懂的结构关系。属性类一律走 raw_rel。
STRUCT = {
    "BELONGS_TO": "隶属于", "REPORTS_TO": "汇报于", "LOCATED_AT": "位于",
    "CONTRACT_PARTY": "签署方", "RESPONSIBLE": "负责", "REVIEWED": "审核",
    "USES": "使用", "CONTAINS": "包含", "SUBMITS": "提交", "SUBMITS": "提交",
    "REMEDIED_BY": "修复于", "FLOWS_TO": "流向", "PLANNED": "计划",
}


def _env() -> dict:
    out = {}
    p = ROOT.parent / ".env"
    if p.exists():
        for line in p.read_text(encoding="utf-8").splitlines():
            line = line.strip()
            if line and not line.startswith("#") and "=" in line:
                k, v = line.split("=", 1)
                out[k.strip()] = v.strip()
    return out


_DRV = None


def _driver():
    global _DRV
    if _DRV is None:
        from neo4j import GraphDatabase
        e = _env()
        _DRV = GraphDatabase.driver(e["NEO4J_URI"], auth=(e["NEO4J_USER"], e["NEO4J_PASS"]))
    return _DRV


_ROW_RE = re.compile(r"^(.+?)#row=(\d+)$")
_NODE_RE = re.compile(r"^(.+?)#node=(.+)$")
# 只有这种形状才当「实体编号.字段」：CUST-001.文档量 / EMP-0001.职级。
# 一开始写成「有 . 就算」，结果把邮箱 linke@keystone.ai 当成了 key，
# 后缀取出来是「ai」，事实变成「林恪 邮箱是 linke@keystone.ai（ai）」。
_KEY_RE = re.compile(r"^[A-Za-z]{2,}-\d+\.(.+)$")


def humanize_evidence(ev: str, kind: str = "") -> str:
    """把 `员工花名册_2026-12.xlsx#row=2` 说成人话：花名册第 2 行。

    V3 的 evidence 全是原文片段，可以直接念。V4 多了一种：表格的行号。
    原样吐给用户看不懂，而且「#row=2」这种写法一进答案就像机器泄漏。
    """
    if not ev:
        return ""
    t = ev.strip()
    m = _ROW_RE.match(t)
    if m:
        stem = m.group(1).rsplit(".", 1)[0]          # 去掉扩展名
        return f"{stem.split('/')[-1]}第 {m.group(2)} 行"
    m = _NODE_RE.match(t)
    if m:
        stem = m.group(1).rsplit(".", 1)[0]
        return f"{stem.split('/')[-1]}（节点 {m.group(2)}）"
    return t


def key_column(key: str | None) -> str:
    """从 `CUST-001.文档量` 取出「文档量」。取不到就返回空串，不硬编。"""
    if not key:
        return ""
    m = _KEY_RE.match(key)
    return m.group(1) if m else ""


def _label_filter(var: str = "a") -> str:
    return f"any(l IN labels({var}) WHERE l STARTS WITH '{PREFIX}')"


def find_entity(name: str, limit: int = 5) -> list[dict]:
    """按名字找节点。同名会返回多个（人、组织、文档都可能叫一个名字），
    所以先给调用方看有几个，别默认取第一个。"""
    cypher = f"""
    MATCH (n) WHERE {_label_filter('n')} AND n.name CONTAINS $name
    RETURN n.name AS name, n.cls AS cls, n.key AS key, [l IN labels(n) WHERE l STARTS WITH '{PREFIX}'][0] AS label
    LIMIT $limit"""
    with _driver().session() as s:
        return s.run(cypher, name=name, limit=limit).data()


def facts(name: str, what: str | None = None, reverse: bool = False,
          limit: int = 20, visible: list[str] | None = None,
          per_kind: int = 0) -> list[dict]:
    """查某个实体的事实。

    what 收窄：先试 raw_rel 模糊匹配，再试结构类型的中文名。
    reverse：查谁指向它（例如「谁签署了这份合同」）。
    per_kind：每种关系类型最多留几条，0 = 不限制（老行为）。
        「周琳」名下二十多条全是审核 PR，LIMIT 15 一截，「职级为 M2」就被挤出窗口，
        agent 于是说「周琳职级未查到」——数据在，是条数把位置占满了。
        12-14 撞到，跟「苏禾最近表现如何」早期只看到合同是同一个毛病。
    """
    # 反向 = 查指向它的边。一开始写成 a,b 对调却把条件还挂在 a 上，
    # 结果反查和正查一模一样（「齐鲁重装 签署方 反向」返回 0 条就是这么来的）。
    # 反查 = 条件挂在终点。**别对调 a/b 的位置**——对调就变成「从它出发」，
    # 跟正查一样了。这个错我犯了两遍，两次都是「齐鲁重装 签署方 反向」返回 0 条。
    a, b = "a", "b"
    probe = b if reverse else a
    cond = f"{_label_filter(a)} AND {probe}.name CONTAINS $name"
    # 要按类型配额，就得先多捞一些，否则够不上配额的那几类根本不在结果里
    params = {"name": name, "limit": limit * 6 if per_kind else limit}
    if visible is not None:
        # 可见性挂在边上，压进 WHERE。删完再筛等于模型手里已经拿到过。
        cond += " AND any(t IN coalesce(r.visibility,['all']) WHERE t IN $visible)"
        params["visible"] = list(visible)
    if what:
        # 两种说法都认：「职级」这种原话，和「隶属于」这种结构名
        struct_en = [en for en, cn in STRUCT.items() if what in cn]
        cond += (" AND (coalesce(r.raw_rel,'') CONTAINS $what"
                 + (f" OR type(r) IN {struct_en}" if struct_en else "") + ")")
        params["what"] = what
    cypher = f"""
    MATCH ({a})-[r]->({b}) WHERE {cond}
    RETURN {a}.name AS subject, coalesce(r.raw_rel, type(r)) AS rel, type(r) AS rtype,
           {b}.name AS object, {b}.key AS okey,
           coalesce(r.evidence,'') AS ev, coalesce(r.evidence_kind,'') AS ek
    LIMIT $limit"""
    with _driver().session() as s:
        rows = s.run(cypher, **params).data()
    if not per_kind:
        return rows
    # 按关系类型轮流取，两类分开：先给「一个人身上只有一条」的定位类
    # （职级、部门、上级、状态、所在地、入职），再拿高频边（审核、提交）补满。
    # 只按先到先得，审核记录这种边会把 15 个位置全占完，「职级为 M2」永远露不出来——
    # 12-14 agent 说「周琳职级未查到」，就是这么来的。
    first = ("MANIFESTS_AS", "BELONGS_TO", "REPORTS_TO", "RESPONSIBLE",
             "LOCATED_AT", "OCCURRED_AT", "JOINED", "MEASURES",
             "CONTRACT_PARTY", "TERM", "HOLDS_ROLE")
    seen: dict[str, int] = {}
    out: list[dict] = []
    for group in (first, None):
        for r in rows:
            if r in out:
                continue
            k = r["rtype"]
            if group is first and k not in first:
                continue
            if group is None and k in first:
                continue
            if seen.get(k, 0) >= per_kind:
                continue
            seen[k] = seen.get(k, 0) + 1
            out.append(r)
            if len(out) >= limit:
                return out
    return out


def fmt(rows: list[dict]) -> str:
    """一行一条事实，用原话说，带人话出处。"""
    out = []
    for r in rows:
        rel = r["rel"]
        obj = r["object"]
        # 值节点的 key 后缀是列名，补一句让数字有名字：80000（文档量）
        col = key_column(r.get("okey"))
        if col and col not in rel:
            obj = f"{obj}（{col}）"
        out.append(f"{r['subject']} {rel} {obj}　← {humanize_evidence(r['ev'], r['ek'])}")
    return "\n".join(out)


if __name__ == "__main__":
    argv = [a for a in sys.argv[1:] if a != "反向"]
    rev = "反向" in sys.argv
    if not argv:
        print("用法: python src_v4/kg_v4.py <实体名> [收窄词] [反向]")
        raise SystemExit(1)
    name, what = argv[0], (argv[1] if len(argv) > 1 else None)
    ents = find_entity(name)
    print(f"找「{name}」→ {len(ents)} 个节点")
    for e in ents:
        print(f"  {e['name']}  [{e['label']}] key={e['key']}")
    rows = facts(name, what, reverse=rev)
    print(f"\n{len(rows)} 条事实" + (f"（收窄：{what}）" if what else "") + ("（反向）" if rev else ""))
    print(fmt(rows))
