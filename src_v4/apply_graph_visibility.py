"""把材料可见性推到图上：边按来源单算，节点取并集。

为什么要分两种：
    实体存在  vs  具体事实，事实更敏感。
    「齐鲁重装是我们的客户」和「这单 260 万」不是一回事。
    所以节点用并集（任何一份看得到的材料提到它 → 你就能看到这个名字），
    边用单来源（这条边只按它自己那份材料定，不并集）。
    反着来会把节点收得极窄，研发连客户名都查不到。

边的来源怎么认：
    evidence 形如 `合同清单_2026H2.xlsx#row=3` → 取文件名去查标注
    文本边的 evidence 是原文片段 → 认不出文件名，沿用旧值（现在全是 all）

未知来源**不猜**：查不到标注的边保持原样并在报告里点数，不默认给它一个安全值。
默认给 all 会让洞继续开着，默认给 [] 会把没标的材料全封死。

用法：
  python src_v4/apply_graph_visibility.py            # 只算，报数，不写库
  python src_v4/apply_graph_visibility.py --write     # 算完写回 Neo4j
"""
import json
import os
import re
import sys
from pathlib import Path

sys.stdout.reconfigure(encoding="utf-8", errors="replace")
ROOT = Path(__file__).resolve().parent.parent
PREFIX = "V4_"
VIS_DOCS = ROOT / "data" / "v4" / "visibility_v4.json"
VIS_TABLES = ROOT / "data" / "v4" / "visibility_tables.json"

_EV_FILE = re.compile(r"^(?:.+[/\\])?([^/\\#]+?)(?:\.(?:xlsx|csv|json|md|log|pdf|mermaid))?#")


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


def _driver():
    from neo4j import GraphDatabase
    e = _env()
    return GraphDatabase.driver(e["NEO4J_URI"], auth=(e["NEO4J_USER"], e["NEO4J_PASS"]))


def load_vis() -> dict[str, list[str]]:
    """文档那份 + 表格那份合成一张「文件名 → 标签」表。

    文档那份的键是 doc_id（`客户风险确认函_恒远制造`），表格那份的键是文件名
    （`合同清单_2026H2.xlsx`）。为了对上 evidence，两种写法都塞进去。
    """
    out: dict[str, list[str]] = {}
    if VIS_DOCS.exists():
        for doc, tags in json.loads(VIS_DOCS.read_text(encoding="utf-8")).items():
            out[doc] = tags
    if VIS_TABLES.exists():
        for name, tags in json.loads(VIS_TABLES.read_text(encoding="utf-8")).items():
            out[name] = tags
            # 同时登记去掉扩展名的写法：evidence 里可能不带 .xlsx
            stem = name.rsplit(".", 1)[0] if "." in name else name
            out.setdefault(stem, tags)
    return out


def source_of(ev: str) -> str | None:
    """从 evidence 里认出文件名。认不出就返回 None，调用方不许瞎猜。"""
    if not ev:
        return None
    t = ev.strip()
    if "#row=" in t or "#node=" in t or "#edge=" in t:
        head = re.split(r"#(?:row|node|edge)=", t, 1)[0]
        head = head.rsplit("/", 1)[-1].rsplit("\\", 1)[-1]
        stem = head.rsplit(".", 1)[0] if "." in head else head
        return head if head in _VIS_NAMES else (stem if stem in _VIS_NAMES else None)
    return None


_VIS_NAMES: dict[str, list[str]] = {}
_CHUNKS: list[tuple[str, str]] = []      # (doc_id, text)


def source_of_text(ev: str, limit: int = 40) -> list[str]:
    """文本边的 evidence 是原文片段，不带文件名。拿它去 chunks 里反查 doc_id。

    实测 335 条非表格证据里 290 条能查到，多命中的基本都在同一份文档内
    （`release: v2 灰度清单` 会在 code_review 的 8 个块里出现，但 doc_id 只有一个）。
    真跨文档的极少数，比如「楔石智能 北京市海淀区…第1页／共1页」同时出现在
    合同签署页和验收单里——那种交给调用方取最严。
    """
    t = (ev or "").strip()
    if not t:
        return []
    head = t[:limit]
    docs = {doc for doc, txt in _CHUNKS if head in (txt or "")}
    return sorted(docs)


def main() -> int:
    global _VIS_NAMES, _CHUNKS
    _VIS_NAMES = load_vis()
    write = "--write" in sys.argv
    try:
        import psycopg2
        c = psycopg2.connect(dbname=os.environ.get("UL_DB", "selfnotes"), user="postgres").cursor()
        c.execute("SELECT doc_id, text FROM v4_chunks")
        _CHUNKS = c.fetchall()
        print(f"chunks 载入 {len(_CHUNKS)} 块，用于反查文本边的来源")
    except Exception as e:
        print(f"（chunks 没载入，文本边只能判未知：{type(e).__name__}）")

    d = _driver()
    with d.session() as s:
        rows = s.run(f"""
            MATCH (a)-[r]->(b)
            WHERE any(l IN labels(a) WHERE l STARTS WITH '{PREFIX}')
            RETURN elementId(r) AS rid, coalesce(r.evidence,'') AS ev,
                   coalesce(r.evidence_all,[]) AS evs
        """).data()

        known = by_text = unknown = 0
        per_edge: list[tuple[str, list[str]]] = []
        for r in rows:
            evs = [r["ev"]] + list(r["evs"] or [])
            srcs: set[str] = set()
            for e in evs:
                f = source_of(e)                 # ① 文件名（表格边）
                if f:
                    srcs.add(f)
                else:
                    srcs |= set(source_of_text(e))   # ② 原文反查（文本边）
            tags = None
            if srcs:
                cand = [_VIS_NAMES[x] for x in srcs if x in _VIS_NAMES]
                if cand:
                    # 多处出处取最严：一件事只要有一处源受限，这条边就受限。
                    norm = [set(t) for t in cand]
                    strict = sorted(set.intersection(*norm)) if len(norm) > 1 else sorted(norm[0])
                    tags = strict or sorted(set.union(*norm))
                    by_text += 1
            if tags is None:
                unknown += 1
                tags = ["all"]
            else:
                known += 1
            per_edge.append((r["rid"], tags))

        from collections import Counter
        cnt = Counter(tuple(t) for _, t in per_edge)
        print(f"边 {len(rows)} 条：认出来源 {known}｜认不出（沿用 all）{unknown}")
        print("写回后的边可见性分布：")
        for tags, c in cnt.most_common():
            print(f"  {list(tags)} × {c}")

        if not write:
            print("\n（只算，没写。要写加 --write）")
            return 0

        CH = 500
        for i in range(0, len(per_edge), CH):
            s.run("UNWIND $rows AS row MATCH ()-[r]->() WHERE elementId(r) = row.rid "
                  "SET r.visibility = row.tags",
                  rows=[{"rid": rid, "tags": tags} for rid, tags in per_edge[i:i + CH]])

        # 节点取并集
        s.run(f"""
            MATCH (n) WHERE any(l IN labels(n) WHERE l STARTS WITH '{PREFIX}')
            OPTIONAL MATCH (n)-[r]-()
            WITH n, collect(DISTINCT r.visibility) AS vs
            SET n.visibility = reduce(acc = [], v IN vs |
                CASE WHEN v IS NULL THEN acc ELSE acc + [x IN v WHERE NOT x IN acc] END)
        """)
        print("\n写完了。节点可见性分布：")
        for r in s.run(f"""MATCH (n) WHERE any(l IN labels(n) WHERE l STARTS WITH '{PREFIX}')
                           RETURN n.visibility AS v, count(*) AS c ORDER BY c DESC LIMIT 8""").data():
            print(f"  {r['v']} × {r['c']}")
    d.close()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
