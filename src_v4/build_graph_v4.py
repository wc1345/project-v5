# -*- coding: utf-8 -*-
"""V4 入图。前缀 V4_，跟前三版分开。

为什么不建一个新库：这台是 **Neo4j Community 5.26**，社区版只有一个 `neo4j` 库可用，
`CREATE DATABASE` 直接不支持。V3 当初也没建库，用的就是标签前缀（V3_Person…）。
V4 照同一条路：节点打 `V4_<类>`，关系类型用本体给的英文名。
真要物理隔离，得另起一个实例（换端口 + 换数据目录），那是另一件事。

节点的键：**有编号用编号，没编号用名字**。
表格通道引用一个人写成 `人员:EMP-0002`，文本通道只写得出「陈屿」。
名字桥已经把两边接到同一个工号上，所以同一个 key 不会再分裂成两个节点。

关系上带两样东西是 V3 没有的，必须留着：
    evidence_kind  row / graph_node / span —— 校验时靠它决定「去正文搜」还是「认行号」
    source         table / graph / text   —— 这条边从哪条通道来的

    python src_v4/build_graph_v4.py --check     # 只看要建多少，不写
    python src_v4/build_graph_v4.py             # 建（幂等，重跑不会翻倍）
    python src_v4/build_graph_v4.py --wipe      # 先清掉所有 V4_ 节点再建
"""
from __future__ import annotations

import argparse
import json
import os
import re
import sys
from collections import Counter, defaultdict

sys.stdout.reconfigure(errors="replace")

ROOT = r"E:\项目\1"
SRC_FILE = os.path.join(ROOT, "data", "v4", "triples_v1_v4.jsonl")
ONT_FILE = os.path.join(ROOT, "data", "v4", "ontology_v4.json")
PREFIX = "V4_"


def load_env() -> dict[str, str]:
    out: dict[str, str] = {}
    with open(r"E:\项目\.env", encoding="utf-8") as f:
        for line in f:
            if "=" in line and not line.strip().startswith("#"):
                k, v = line.split("=", 1)
                out[k.strip()] = v.strip()
    return out


def load_ontology() -> tuple[dict[str, str], set[str]]:
    """中文类名 → 英文 label；关系英文名集合（白名单）。"""
    o = json.load(open(ONT_FILE, encoding="utf-8"))
    cls_en = {c["name"]: c["en"] for c in o.get("classes") or [] if c.get("en")}
    rel_en = {r["en"] for r in o.get("relations") or [] if r.get("en")}
    rel_en.add("OTHER")
    return cls_en, rel_en


def name_bridge(rows: list[dict]) -> dict[tuple[str, str], str]:
    """(类, 名字) → 编号。从已有边里反推，不另读一遍花名册。

    文本通道抽出来的边只有「王砚」这个名字，没有工号；直接拿名字当键，
    图上就会多出一个独立的「王砚」，跟「王砚（EMP-0007）」并存——
    同一个人在图上变两个节点，路就断了（12-10 重建时探到：Person 97 个，
    花名册只有 86 人，多出来的 11 个全是纯名字）。
    """
    m: dict[tuple[str, str], str] = {}
    for r in rows:
        for side in ("head", "tail"):
            ident = r.get(f"{side}_id") or ""
            name = r.get(f"{side}") or ""
            cls = r.get(f"{side}_cls") or ""
            if ":" in ident and name and cls:
                m.setdefault((cls, name), ident.split(":", 1)[1])
    return m


def node_key(row: dict, side: str, bridge: dict[tuple[str, str], str]) -> tuple[str, str, str]:
    """(中文类名, key, 显示名)。编号优先，没编号就名字回查桥。"""
    cls = row.get(f"{side}_cls") or ""
    ident = row.get(f"{side}_id") or ""
    name = row.get(f"{side}") or ""
    if ":" in ident:                       # `人员:EMP-0001` → EMP-0001
        ident = ident.split(":", 1)[1]
    key = ident or bridge.get((cls, name)) or name
    return cls, key, name


def main() -> int:
    ap = argparse.ArgumentParser(description="V4 入图（前缀 V4_）")
    ap.add_argument("--check", action="store_true", help="只统计，不写库")
    ap.add_argument("--wipe", action="store_true", help="先删所有 V4_ 节点")
    ap.add_argument("--src", default=SRC_FILE)
    ap.add_argument("--batch", type=int, default=500)
    a = ap.parse_args()

    cls_en, rel_ok = load_ontology()
    rows = [json.loads(l) for l in open(a.src, encoding="utf-8") if l.strip()]
    bridge = name_bridge(rows)
    print(f"名字桥 {len(bridge)} 条（名字 → 编号）")

    nodes: dict[tuple[str, str], dict] = {}
    edges: dict[str, list[dict]] = defaultdict(list)
    skipped_cls: Counter = Counter()
    skipped_rel: Counter = Counter()

    for r in rows:
        ends = []
        for side in ("head", "tail"):
            cls, key, name = node_key(r, side, bridge)
            en = cls_en.get(cls)
            if not en or not key:
                skipped_cls[f"{cls or '(空)'}:{r.get(side) or '(空)'}"] += 1
                ends.append(None)
                continue
            ends.append((f"{PREFIX}{en}", key))
            nodes.setdefault((f"{PREFIX}{en}", key), {
                "label": f"{PREFIX}{en}", "key": key,
                "name": name or key, "cls": cls, "visibility": ["all"]})
        if any(e is None for e in ends):
            continue
        rel_en = r.get("rel_en") or "OTHER"
        if rel_en not in rel_ok or not re.fullmatch(r"[A-Za-z][A-Za-z0-9_]*", rel_en):
            skipped_rel[rel_en] += 1
            rel_en = "OTHER"
        edges[rel_en].append({
            "h_label": ends[0][0], "h_key": ends[0][1],
            "t_label": ends[1][0], "t_key": ends[1][1],
            "evidence": (r.get("evidence") or "")[:500],
            "evidence_kind": r.get("evidence_kind") or "span",
            "source": r.get("source") or "",
            "raw_rel": r.get("rel") or "",
        })

    print(f"边 {len(rows)} → 可入图 {sum(len(v) for v in edges.values())}")
    print(f"节点 {len(nodes)} 个：{dict(Counter(v['label'] for v in nodes.values()).most_common())}")
    print(f"关系类型 {len(edges)} 种：" + "，".join(f"{k}({len(v)})" for k, v in
                                              sorted(edges.items(), key=lambda x: -len(x[1]))[:10]))
    if skipped_cls:
        print(f"⚠ 端点归不了类，跳过的边：{sum(skipped_cls.values())} 处")
        for k, n in skipped_cls.most_common(5):
            print(f"    {k} × {n}")
    if skipped_rel:
        print(f"⚠ 关系英文名不合法，落到 OTHER：{dict(skipped_rel)}")

    if a.check:
        print("\n（--check：没写库）")
        return 0

    env = load_env()
    from neo4j import GraphDatabase
    drv = GraphDatabase.driver(env["NEO4J_URI"], auth=(env["NEO4J_USER"], env["NEO4J_PASS"]))

    with drv.session() as s:
        if a.wipe:
            n = s.run("MATCH (n) WHERE any(l IN labels(n) WHERE l STARTS WITH $p) "
                      "DETACH DELETE n RETURN count(n) AS c", p=PREFIX).single()["c"]
            print(f"\n清掉旧 V4 节点 {n} 个")

        # 唯一约束：同一个类下 key 唯一。重跑靠它幂等，不靠「我记得删」
        for lab in sorted({v["label"] for v in nodes.values()}):
            s.run(f"CREATE CONSTRAINT {lab}_key IF NOT EXISTS "
                  f"FOR (n:{lab}) REQUIRE n.key IS UNIQUE")

        # 节点按 label 分组批量写
        by_label: dict[str, list[dict]] = defaultdict(list)
        for v in nodes.values():
            by_label[v["label"]].append(v)
        for lab, items in by_label.items():
            for i in range(0, len(items), a.batch):
                s.run(
                    f"UNWIND $rows AS row MERGE (n:{lab} {{key: row.key}}) "
                    f"SET n.name = row.name, n.cls = row.cls, n.visibility = row.visibility",
                    rows=items[i:i + a.batch])
            print(f"  {lab:16s} {len(items):5d} 节点")

        # 关系：类型不能参数化，只能拼字符串；上面已经过白名单和正则
        for rel, items in edges.items():
            total = 0
            for i in range(0, len(items), a.batch):
                chunk = items[i:i + a.batch]
                # head/tail 可能不同 label，按对分组
                pairs: dict[tuple[str, str], list[dict]] = defaultdict(list)
                for e in chunk:
                    pairs[(e["h_label"], e["t_label"])].append(e)
                for (hl, tl), group in pairs.items():
                    # evidence 全留：同一对节点同一关系有多处出处时，MERGE 只会剩最后一条，
                    # 而那一条未必信息最全（12-10：'王砚 → 林恪' 就把'要求修改（2条建议）'丢了）。
                    # 所以 evidence_all 累加，evidence 取最长的一条当主证据。
                    s.run(
                        f"UNWIND $rows AS row "
                        f"MATCH (h:{hl} {{key: row.h_key}}) "
                        f"MATCH (t:{tl} {{key: row.t_key}}) "
                        f"MERGE (h)-[r:{rel}]->(t) "
                        f"SET r.evidence_all = coalesce(r.evidence_all, []) + [row.evidence], "
                        f"    r.evidence_kind = row.evidence_kind, r.source = row.source, "
                        f"    r.raw_rel = row.raw_rel, "
                        f"    r.evidence = CASE WHEN size(row.evidence) > "
                        f"        size(coalesce(r.evidence, '')) THEN row.evidence "
                        f"        ELSE coalesce(r.evidence, row.evidence) END",
                        rows=group)
                    total += len(group)
            print(f"  {rel:16s} {len(items):5d} 关系")

        # 核一遍库里的真实数字，不拿「我 SET 了多少」当结果
        nc = s.run("MATCH (n) WHERE any(l IN labels(n) WHERE l STARTS WITH $p) "
                   "RETURN count(n) AS c", p=PREFIX).single()["c"]
        rc = s.run("MATCH (a)-[r]->(b) WHERE any(l IN labels(a) WHERE l STARTS WITH $p) "
                   "AND any(l IN labels(b) WHERE l STARTS WITH $p) "
                   "RETURN count(r) AS c", p=PREFIX).single()["c"]
        print(f"\n库里现在：V4 节点 {nc} 个｜V4 关系 {rc} 条")
        if nc != len(nodes):
            print(f"  ⚠ 节点数对不上（期望 {len(nodes)}）——可能有 key 撞了")
        want = sum(len(v) for v in edges.values())
        if rc != want:
            print(f"  ⚠ 关系数对不上（期望 {want}）——可能有重边被 MERGE 合并了")
    drv.close()
    return 0


if __name__ == "__main__":
    sys.exit(main())
