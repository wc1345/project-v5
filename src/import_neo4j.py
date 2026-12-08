"""v2（ultralytics 文档）三元组入 Neo4j。

标签 :UL，跟 v1 的 :Note 完全分开——跑这个不动 v1 那张图。
每行格式：{"head","head_type","rel","tail","tail_type","evidence","section","file"}

用法：
  E:/项目/.venv/Scripts/python.exe src/import_neo4j.py
  ... --dry     只统计不写库
"""
import argparse, collections, json, os, sys
from neo4j import GraphDatabase

sys.stdout.reconfigure(encoding="utf-8", errors="replace")
HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(os.path.dirname(HERE))   # E:\项目
LABEL = "UL"
SRC = os.path.join(HERE, "..", "data", "processed", "triples_norm.jsonl")


def load_env():
    env = {}
    p = os.path.join(ROOT, ".env")
    for line in open(p, encoding="utf-8"):
        line = line.strip()
        if line and not line.startswith("#") and "=" in line:
            k, v = line.split("=", 1)
            env[k.strip()] = v.strip()
    return env


def load_zh():
    """英文原名 → 中文译名；没有译名就空表，整张图维持英文。

    优先读 name_zh_all.json（全量那份），退回 name_zh.json。
    12-05：只用 521 条那份时，中文问法会落不到节点上（问句是中文，节点名是英文）。
    """
    for fn in ("name_zh_all.json", "name_zh.json"):
        p = os.path.join(HERE, "..", "data", fn)
        if not os.path.exists(p):
            continue
        d = json.load(open(p, encoding="utf-8"))
        m = {k: v["zh"].strip() for k, v in d.items() if isinstance(v, dict) and v.get("zh")}
        if m:
            print(f"译名表：{fn}，{len(m)} 条")
            return m
    return {}


def load_merge_alias():
    """同义归并的合并表：旧名 → 保留名。

    归并会把长描述压短（`detections come back with an empty label` → `empty labels`），
    问题里却往往写的是长那句。所以旧名要留成 alias，否则合完反而认不出来。

    两张表都读：
      merge_alias.tsv    前几轮同义归并（有表头）
      pitfall_merge.tsv  12-06 坑名同义（三列：旧名 / 保留名 / 理由）
    """
    m = {}
    for name in ("merge_alias.tsv", "pitfall_merge.tsv"):
        p = os.path.join(HERE, "..", "data", "processed", name)
        if not os.path.exists(p):
            continue
        for i, line in enumerate(open(p, encoding="utf-8")):
            if name == "merge_alias.tsv" and i == 0:
                continue
            if "\t" not in line:
                continue
            parts = line.rstrip("\n").split("\t")
            if len(parts) >= 2 and parts[0].strip() and parts[1].strip():
                m[parts[0].strip()] = parts[1].strip()
    return m


def load_rows(zh_map=None, src=None):
    """zh_map 非空时：节点名用中文，英文原名收进 alias。"""
    zh_map = zh_map or {}
    rows = [json.loads(l) for l in open(src or SRC, encoding="utf-8")]
    kind = collections.defaultdict(collections.Counter)
    alias = collections.defaultdict(list)
    edges = collections.defaultdict(lambda: {"evidence": "", "section": ""})
    for r in rows:
        h_raw = (r.get("head_raw") or r["head"]).strip()
        t_raw = (r.get("tail_raw") or r["tail"]).strip()
        h = zh_map.get(r["head"].strip(), r["head"].strip())
        t = zh_map.get(r["tail"].strip(), r["tail"].strip())
        if h != h_raw and h_raw not in alias[h]:
            alias[h].append(h_raw)
        if t != t_raw and t_raw not in alias[t]:
            alias[t].append(t_raw)
        if not h or not t or h == t:
            continue
        kind[h][r.get("head_type") or "Other"] += 1
        kind[t][r.get("tail_type") or "Other"] += 1
        k = (h, r["rel"], t)
        if not edges[k]["evidence"]:
            edges[k]["evidence"] = (r.get("evidence") or "")[:500]
            edges[k]["section"] = r.get("section") or ""
    nodes = {n: c.most_common(1)[0][0] for n, c in kind.items()}
    # 合并掉的旧名留成 alias，实体链接才还能按原来的说法认出来
    for old, keep in load_merge_alias().items():
        if keep in alias and old not in alias[keep]:
            alias[keep].append(old)
        elif keep in nodes:
            alias[keep] = [old]
    return nodes, edges, alias


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--dry", action="store_true")
    ap.add_argument("--zh", action="store_true", help="节点名用中文，英文原名存 alias")
    ap.add_argument("--src", default="", help="换一个三元组文件，默认 triples_norm.jsonl")
    args = ap.parse_args()
    zh_map = load_zh() if args.zh else {}
    nodes, edges, alias = load_rows(zh_map, args.src or None)
    if args.zh:
        print(f"译名 {len(zh_map)} 条；中文合并后节点 {len(nodes)}")
    print(f"节点 {len(nodes)}，边候选 {len(edges)}")
    if args.dry:
        print(collections.Counter(nodes.values()).most_common())
        print(collections.Counter(k[1] for k in edges).most_common())
        return

    env = load_env()
    d = GraphDatabase.driver(env.get("NEO4J_URI", "bolt://localhost:7687"),
                             auth=(env.get("NEO4J_USER", "neo4j"), env.get("NEO4J_PASS", "")))
    d.verify_connectivity()
    with d.session() as s:
        s.run(f"MATCH (n:{LABEL}) DETACH DELETE n").consume()
        s.run(f"CREATE CONSTRAINT ul_name IF NOT EXISTS FOR (n:{LABEL}) REQUIRE n.name IS UNIQUE")
        s.run(f"UNWIND $rows AS r MERGE (n:{LABEL} {{name:r.name}}) "
              "SET n.kind=r.kind, n.origin='ultralytics', n.alias=r.alias",
              rows=[{"name": n, "kind": k, "alias": alias.get(n, [])} for n, k in nodes.items()])
        by_rel = collections.defaultdict(list)
        skipped = 0
        for (f, rel, t), info in edges.items():
            if f not in nodes or t not in nodes:
                skipped += 1
                continue
            by_rel[rel].append({"f": f, "t": t, "e": info["evidence"], "sec": info["section"]})
        written = 0
        for rel, items in by_rel.items():
            if not rel.replace("_", "").isalnum():
                print("跳过非法关系名", rel); continue
            s.run(f"UNWIND $rows AS r MATCH (a:{LABEL} {{name:r.f}}),(b:{LABEL} {{name:r.t}}) "
                  f"MERGE (a)-[e:{rel}]->(b) SET e.evidence=r.e, e.section=r.sec", rows=items)
            written += len(items)
            print(f"  {rel}: {len(items)}")
        def one(q): return s.run(q).single()[0]
        print("\n节点", one(f"MATCH (n:{LABEL}) RETURN count(n)"),
              "边", one(f"MATCH (:{LABEL})-[r]->(:{LABEL}) RETURN count(r)"),
              "孤立", one(f"MATCH (n:{LABEL}) WHERE NOT EXISTS {{(n)--()}} RETURN count(n)"),
              "跳过", skipped)
        print("v1 :Note 还在：", one("MATCH (n:Note) RETURN count(n)"))
    d.close()


if __name__ == "__main__":
    main()
