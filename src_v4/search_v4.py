"""V4 混合检索：向量 + 字面。

12-10 实测（18 题）：纯向量 hit@5 94.4%、MRR 0.847，看着不差，
但**编号类查询全废**：

    RSK-0001    → 返回验收单      而 LIKE '%RSK-0001%' → 风险确认函
    CT-2026-002 → 返回风险确认函   而 LIKE '%CT-2026-002%' → 合同签署页

不是模型不行，是我只给了它一路。编号不携带语义、只有字面，向量恰好把
字面丢了。同一次实测里「300 毫秒」vs「300ms」只差 0.02 且都命中，所以
写法差异不是问题，**只有编号是真的丢**。

做法：先从问题里认出「字面锚点」，有锚点就先用 LIKE 捞一遍；
再用 RRF 把字面那一路和向量那一路的排名合成一个分——
两路都靠前的块自然浮上来，不需要给某一路手调权重。

    RRF(块) = Σ_每一路 1 / (60 + 该路上的名次)

用法：
  python src_v4/search_v4.py "RSK-0001 是什么"
  python src_v4/search_v4.py --pure "RSK-0001 是什么"    # 关掉字面那一路，对比用
"""
import os
import re
import sys
from pathlib import Path

sys.stdout.reconfigure(encoding="utf-8", errors="replace")
ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "src_v3"))

DB = os.environ.get("UL_DB", "selfnotes")
TABLE = os.environ.get("VEC_TABLE", "v4_chunks")

# 字面锚点：只认「一眼就是标识符」的东西。宁可少认，不可多认——
# 多认一个泛词（比如「2026」），字面那一路就会灌进一堆垃圾，RRF 反而抬高了它们。
ANCHOR_PATTERNS = [
    r"[A-Za-z]{2,}-\d{4}-\d{3,}",      # CT-2026-002
    # 后面不许跟数字，也不许跟 -：否则 CT-2026-002 会被切出「CT-2026」这个
    # 半截锚点，把 CT-2026-001 的验收单一起拽进来（12-10 实测踩过）。
    r"[A-Za-z]{2,}-\d{3,}(?![\d-])",   # RSK-0001
    r"PR\s*#?\s*\d+",                  # PR#192 / PR 192
    r"\d+(?:\.\d+)?\s*(?:ms|毫秒|万元|万|元|%)",  # 420ms / 260万
]

# 中文单位 → 符号。库里写「300ms」，用户问「300 毫秒」，LIKE 直接对不上；
# 同一个锚点多生成几个写法去试，比改用户的问法诚实。
UNIT_VARIANTS = [("毫秒", "ms"), ("万元", "万"), ("秒", "s")]

RRF_K = 60          # 标准取值，两路量级一致
LIT_W = 1.5         # 字面那一路的权重：编号/数字是硬证据，语义相似是软证据。
                    # 不加权的话，只靠字面命中的块（cos=0）会和向量第 1 名同分，
                    # 谁在前全看排序稳定不稳定（12-10 实测：300ms 排到了第 2）。
MAX_ANCHORS = 4
ANCHOR_CAP = 8      # 一个锚点命中超过这么多块，就当它是泛词，整条丢掉


def anchors(q: str) -> list[str]:
    out: list[str] = []
    for pat in ANCHOR_PATTERNS:
        for m in re.finditer(pat, q):
            s = m.group(0).strip()
            if len(s) >= 4:
                out.append(s)
    # 去重保序；长的排前面（CT-2026-002 比 2026-002 更具体）
    seen, uniq = set(), []
    for s in sorted(out, key=len, reverse=True):
        if s.lower() not in seen:
            seen.add(s.lower())
            uniq.append(s)
    return uniq[:MAX_ANCHORS]


def _literal(cur, table: str, anc: list[str], cap: int = ANCHOR_CAP,
             visible: list[str] | None = None) -> list[dict]:
    """逐个锚点 LIKE。命中超过 cap 的算泛词，整条不要。

    可见性在这里也要挡一道：字面那一路如果不挡，问「CT-2026-002」就能把
    销售合同页捞出来，向量那路挡了等于没挡。
    """
    got: dict[str, dict] = {}
    where = ""
    if visible is not None:
        where = " AND visibility && %s::text[]"

    def try_one(a: str):
        sql = (f"SELECT doc_id, chunk_id, section, text FROM {table} "
               f"WHERE text ILIKE %s{where} LIMIT %s")
        params = [f"%{a}%"] + ([visible] if visible is not None else []) + [cap + 1]
        cur.execute(sql, params)
        rows = cur.fetchall()
        if not rows or len(rows) > cap:
            return
        for r in rows:
            got.setdefault(r[1], {"doc_id": r[0], "chunk_id": r[1],
                                  "section": r[2], "text": r[3], "lit_by": a})

    for a in anc:
        try_one(a)
        # 换写法再试一次：300 毫秒 → 300ms、300毫秒
        for cn, en in UNIT_VARIANTS:
            if cn in a:
                try_one(a.replace(cn, en))
                try_one(a.replace(cn, "").strip() + en)
                try_one(a.replace(" ", "").replace(cn, en))
    return list(got.values())


def need_rerank(coarse: list[dict], gap: float = 0.05) -> bool:
    """粗排第一名够不够突出，够就不必花那几秒精排。

    12-10 在 18 题上量的：按「第 1 名与第 2 名的余弦相对差」切开，
    ≥5% 的 9 题粗排全对，<5% 的 7 题里含全部 2 个错题。所以 5% 是干净的界。

    两个坑：
    - **不能拿 RRF 分做判据**。RRF 是名次算出来的，第 1 名永远比第 2 名高
      1.6%，跟两块真实差多少无关（15 道题测出来全是 1.6%）。
    - **`lit` 进来的块 cos 是 0**（它压根不在向量 top10 里），那是假象。
      字面精确命中是最强的信号，直接放行。
    """
    if not coarse:
        return False
    top = coarse[0]
    if top.get("how") in ("lit", "lit+vec"):
        return False
    s1 = top.get("cos") or 0.0
    s2 = (coarse[1].get("cos") or 0.0) if len(coarse) > 1 else 0.0
    if s2 <= 0:
        return False
    return (s1 - s2) / s1 < gap


def search(q: str, k: int = 5, table: str | None = None, hybrid: bool = True,
           rerank: bool | str = False, coarse: int | None = None,
           visible: list[str] | None = None):
    """返回 [{doc_id, chunk_id, section, text, score, how}]。

    score 是 RRF 分（不是余弦，跨查询不可比，也不能当置信度）；`how` 标这块
    是怎么进来的：lit+vec 两路都中 / lit 只有字面 / vec 只有向量。

    rerank:
      False  只粗排
      True   一定精排（先取 coarse 条，默认 10）
      "auto" 按需——粗排第一名够突出就直接给，不够才精排

    visible:
      None   不过滤（评测、内部工具用）
      ["all","exec"]  这类标签集合，条件压进 SQL 的 WHERE，**不是查完再挑**。
      查完再挑的话，模型手里已经拿到过不该看的块了，它可能已经写进答案，
      再删就晚了。空列表 = 什么都看不见，返回空。
    """
    import psycopg2
    from vec_search import embed_query

    table = table or TABLE
    if not re.fullmatch(r"[a-z][a-z0-9_]*", table):
        raise ValueError(f"表名不合法：{table!r}")
    if visible is not None and not visible:
        return []

    want_rr = rerank is True or rerank == "auto"
    limit = coarse if coarse is not None else (10 if want_rr else k)
    anc = anchors(q) if hybrid else []
    vec = embed_query(q)
    conn = psycopg2.connect(dbname=DB, user="postgres")
    try:
        cur = conn.cursor()
        where = " WHERE visibility && %s::text[]" if visible is not None else ""
        sql = (f"SELECT doc_id, chunk_id, section, text, 1 - (vec <=> %s::vector) AS score "
               f"FROM {table}{where} ORDER BY vec <=> %s::vector LIMIT %s")
        params = [vec] + ([visible] if visible is not None else []) + [vec, max(limit, 10)]
        cur.execute(sql, params)
        vrows = cur.fetchall()
        lit = _literal(cur, table, anc, visible=visible) if anc else []

        # RRF：两路各按名次给分，同一块累加
        fused: dict[str, dict] = {}
        for rank, r in enumerate(vrows, 1):
            fused[r[1]] = {"doc_id": r[0], "chunk_id": r[1], "section": r[2],
                           "text": r[3], "rrf": 1.0 / (RRF_K + rank),
                           "cos": round(float(r[4]), 4), "how": "vec"}
        for r in lit:
            f = fused.setdefault(r["chunk_id"], {
                "doc_id": r["doc_id"], "chunk_id": r["chunk_id"], "section": r["section"],
                "text": r["text"], "rrf": 0.0, "cos": None, "how": "lit"})
            # 字面命中一律同分：谁更靠前交给向量分决定。
            # 一开始按 SQL 返回顺序排名次，结果同是字面命中的两块顺序随机，
            # 合同和营收对账单谁在前全看数据库心情（12-10 实测）。
            f["rrf"] += LIT_W / (RRF_K + 1)
            f["how"] = "lit+vec" if f["how"] == "vec" else "lit"

        out = sorted(fused.values(), key=lambda x: (-x["rrf"], -(x["cos"] or 0)))[:limit]
        for o in out:
            o["score"] = round(o.pop("rrf"), 5)
            if o["cos"] is None:
                o["cos"] = 0.0
        if rerank == "auto":
            if need_rerank(out):
                from rerank import rerank as _rerank
                res = _rerank(q, out, top_k=k)
                for h in res:
                    h["rr"] = True
                return res
            return out[:k]          # 粗排够突出，直接给，一次模型不调
        if rerank is True:
            from rerank import rerank as _rerank
            res = _rerank(q, out, top_k=k)
            for h in res:
                h["rr"] = True
            return res
        return out[:k]
    finally:
        conn.close()


if __name__ == "__main__":
    argv = sys.argv[1:]
    pure = "--pure" in argv
    if pure:
        argv.remove("--pure")
    tb = None
    if "--table" in argv:
        i = argv.index("--table")
        tb = argv[i + 1]
        del argv[i:i + 2]
    q = " ".join(argv) or "首 token 的 SLA 是多少"
    a = anchors(q)
    print(f"（表 {tb or TABLE}｜字面锚点：{a or '无'}）")
    for h in search(q, k=5, table=tb, hybrid=not pure):
        print(f"{h['score']:.5f}  [{h['how']:8s} cos={h['cos']:.3f}]  {h['doc_id']} · {h['section']}")
        print("      ", (h["text"] or "")[:120].replace("\n", " "))
