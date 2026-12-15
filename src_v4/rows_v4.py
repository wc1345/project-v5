# -*- coding: utf-8 -*-
"""表格行的两个「工具层」能力：全量捞行（find_rows）、按列聚合（aggregate）。

为什么单独一层
--------------
`search` 是**相似度**检索：一次回 k 条，按相关度排。它在两种问法上不够：

1. **「加起来多少 / 平均多少」** —— 这是算术，不是检索。a12「两条产品线毛利合计」
   它答「SteadyServe 没有毛利」，可表里 22 行都有；它只是没能力把一列加完（12-11 实测）。
   补检索条数救不了，因为要的是**全部行**，不是最相关的几行。

2. **「一共有哪些 / 所有含 X 的行」** —— 一次回 4 条，光「部署 SOP 对齐」就有 4 个 PR，
   再加上别的就截断了。该回答的部分得一条不少地端出来。

这两件事的共同点是：**要的是全量、精确、可按条件筛的行**，而向量检索天生给不了「全量」。
所以直接落到入库时切好的那些行块（`文件名#row=N`，见 chunk_tables.py），
按字面筛、按列算。可见性照旧从角色标签走，和 search 用的是同一份 visibility。

行的样子（chunk 正文）：
    客户清单_2026H2 第 4 行：客户编号=CUST-003; 客户名称=天工机床; 文档量=9800
所以解析就是：掐掉「第 N 行：」之前的前缀，按 `; ` 切，再按第一个 `=` 切键值。
"""
from __future__ import annotations

import os
import re
from collections import OrderedDict

TABLE = "v4_chunks"


def _pg():
    import psycopg2
    return psycopg2.connect(dbname=os.environ.get("UL_DB", "selfnotes"), user="postgres")


def load(tags: list[str], doc: str | None = None, rows_only: bool = False) -> list[dict]:
    """这个角色能看见的所有块。只读。

    rows_only=True 只要表格行块（chunk_id 形如 `表名#row=7`）。
    判「是不是一行」只认这个编号，不靠正文里有没有 `=`——第一版靠 `=` 判，
    把营收对账单的 OCR 正文也当成了一行，算毛利时混进去一堆文本。
    """
    sql = f"SELECT doc_id, chunk_id, section, text FROM {TABLE} WHERE visibility && %s::text[]"
    params: list = [list(tags)]
    if doc:
        sql += " AND doc_id = %s"
        params.append(doc)
    if rows_only:
        sql += " AND chunk_id LIKE %s"
        params.append("%#row=%")
    sql += " ORDER BY doc_id, chunk_id"
    with _pg() as c:
        cur = c.cursor()
        cur.execute(sql, params)
        return [{"doc": d, "chunk_id": cid, "section": s, "text": t}
                for d, cid, s, t in cur.fetchall()]


def parse_row(text: str) -> "OrderedDict[str, str] | None":
    """把行块正文解析成 {列: 值}。不是「列=值」形状的（正文段落）返回 None。"""
    t = text or ""
    t = re.sub(r"^[^：\n]{0,40}第\s*\d+\s*行：", "", t).strip()
    if "=" not in t:
        return None
    out: OrderedDict[str, str] = OrderedDict()
    for part in re.split(r";\s*", t):
        if "=" not in part:
            continue
        k, _, v = part.partition("=")
        k, v = k.strip(), v.strip()
        if k and v:
            out[k] = v
    return out or None


def num(s: str) -> float | None:
    m = re.search(r"-?\d+(?:\.\d+)?", (s or "").replace(",", ""))
    return float(m.group(0)) if m else None


def unit_of(col: str) -> str:
    m = re.search(r"[（(]([^）)]+)[）)]", col)
    return m.group(1) if m else ""


def _match_col(keys, metric: str) -> list[str]:
    """列名按子串匹配：「毛利」能对上「毛利(万元)」。"""
    m = metric.strip()
    exact = [k for k in keys if k == m]
    if exact:
        return exact
    return [k for k in keys if m in k or k in m]


def find(contains: str, tags: list[str], doc: str | None = None,
         limit: int = 20) -> dict:
    """全量捞：正文里含 contains 的行，一条不少（到 limit 为止）。"""
    word = (contains or "").strip()
    if not word:
        return {"error": "contains 不能为空"}
    rows = load(tags, doc)
    hits = [r for r in rows if word in (r["text"] or "")]
    return {"contains": word, "doc": doc or "（全部可见文档）", "n": len(hits),
            "shown": min(len(hits), limit),
            "rows": [{"文档": r["doc"], "行": r["section"], "出处": r["chunk_id"],
                      "原文": (r["text"] or "")[:240]} for r in hits[:limit]],
            "note": (f"命中 {len(hits)} 行，只列了前 {limit} 行" if len(hits) > limit else "")}


def aggregate(metric: str, tags: list[str], op: str = "sum", where: str = "",
              group_by: str = "", doc: str | None = None) -> dict:
    """按列算：sum / avg / min / max / count。

    where 写「列=值」，多个用空格隔开，值是子串匹配（「产品线=KnowHub」）。
    group_by 给列名就分组算，不给就给总数。
    """
    op = (op or "sum").lower()
    if op not in ("sum", "avg", "min", "max", "count"):
        return {"error": f"op 只支持 sum/avg/min/max/count，收到 {op!r}"}
    conds = []
    for part in (where or "").split():
        if "=" in part:
            k, _, v = part.partition("=")
            conds.append((k.strip(), v.strip()))

    rows = load(tags, doc, rows_only=True)
    used_cols: set[str] = set()
    docs: set[str] = set()
    picked: list[tuple[dict, float]] = []
    cols_seen: list[str] = []
    for r in rows:
        kv = parse_row(r["text"])
        if not kv:
            continue
        cols = _match_col(list(kv), metric)
        if not cols:
            continue
        cols_seen = cols
        ok = True
        for k, v in conds:
            kk = [c for c in kv if k in c]
            if not kk or not any(v in kv[c] for c in kk):
                ok = False
                break
        if not ok:
            continue
        val = num(kv[cols[0]])
        if val is None and op != "count":
            continue
        picked.append((r, val if val is not None else 1.0))
        used_cols.add(cols[0])
        docs.add(r["doc"])

    if not picked:
        return {"metric": metric, "op": op, "n": 0,
                "error": f"没有哪一行同时有「{metric}」这一列和 where={where or '（空）'} 的条件",
                "note": "先 find_rows 看有哪些列名、值长什么样，再回来算"}

    col = sorted(used_cols)[0]
    unit = unit_of(col)
    groups: dict[str, list[float]] = {}
    if group_by:
        for r, v in picked:
            kv = parse_row(r["text"]) or {}
            gk = [c for c in kv if group_by in c]
            g = kv[gk[0]] if gk else "（没这一列）"
            groups.setdefault(g, []).append(v)
    vals = [v for _, v in picked]

    def calc(vs: list[float]) -> float:
        if op == "sum":
            return round(sum(vs), 2)
        if op == "avg":
            return round(sum(vs) / len(vs), 2)
        if op == "min":
            return min(vs)
        if op == "max":
            return max(vs)
        return float(len(vs))

    out = {"metric": metric, "op": op, "列": col, "单位": unit,
           "where": where or "（不过滤）", "条数": len(picked),
           "文档": sorted(docs),
           "值": calc(vals),
           "来源": [r["chunk_id"] for r, _ in picked[:6]],
           "note": "照表算出来的，不是图上登记的单条事实；要核可以按出处逐行看"}
    if group_by:
        out["分组"] = {k: calc(v) for k, v in sorted(groups.items())}
    if len(used_cols) > 1:
        out["note"] += f"；有多个列名都含「{metric}」（{'、'.join(sorted(used_cols))}），用的是 {col}"
    return out
