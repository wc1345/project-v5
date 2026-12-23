# -*- coding: utf-8 -*-
"""kg_rag.py — 文档检索与引用（FTS5 + jieba）。

P4 只做关键词通道；向量通道（pgvector + RRF）在 P5。
"""
from __future__ import annotations

import logging
import os
import re
import sqlite3
import time
from datetime import date
from pathlib import Path

import jieba

from .kg_config import ROLE_PERM_MAP

jieba.setLogLevel(logging.ERROR)

ROOT = Path(__file__).resolve().parents[1]
RAG_DB = Path(os.environ.get("KG_RAG_DB", str(ROOT / "data" / "db" / "rag.db")))

STOP = set("的 了 是 在 和 与 及 为 对 从 到 有 无 怎么 如何 为什么 什么 哪些 哪个 "
           "多少 是否 可以 需要 一个 我们 你们 他们 这个 那个 以及 还是 就是".split())
TOKEN = re.compile(r"[\u4e00-\u9fffA-Za-z0-9]+")


def tokens(text: str) -> list[str]:
    out = []
    for t in jieba.cut(text or ""):
        t = t.strip()
        if not t or t in STOP or not TOKEN.fullmatch(t):
            continue
        if t not in out:
            out.append(t)
    return out


def match_query(query: str) -> str | None:
    ts = tokens(query)
    if not ts:
        return None
    return " OR ".join('"' + t.replace('"', '""') + '"' for t in ts)


def _con():
    con = sqlite3.connect(RAG_DB)
    con.row_factory = sqlite3.Row
    return con


def has_index() -> bool:
    if not RAG_DB.exists():
        return False
    try:
        con = _con()
        n = con.execute("SELECT COUNT(*) FROM doc").fetchone()[0]
        con.close()
        return n > 0
    except sqlite3.Error:
        return False


def _levels(role: str) -> tuple[str, ...]:
    return tuple(ROLE_PERM_MAP.get(role, ("public",)))


# 文档族锚定：语料标题是「2026 年·采购制度」，用户口头会说「采购规范」；
# 纯 BM25 会命中「代码规范」，章节回补就会补到错误文档上。
_DOC_TYPES: list[str] | None = None
_GENERIC_HEADS = {"制度", "说明", "报告", "记录", "复盘", "分析", "纪要", "方案",
                  "大纲", "规则", "解读", "处理", "评估", "章程", "验收单",
                  "FAQ", "SOP", "Postmortem", "Bug", "清单",
                  # 流程/动作类词：常出现在文档标题前缀里（"战略评审·制度"），
                  # 拿它当锚点会把「评审记录」之类的族误当成题目点名的文档族。
                  "评审", "项目", "技术", "成本", "竞品", "客户", "绩效", "考勤",
                  "培训", "投诉", "丢单", "回款", "发版", "压测", "口径",
                  "里程碑", "实验报告", "合同条款"}
_DOC_SUFFIXES = {"规范", "制度", "说明", "规定", "SOP", "sop", "规则", "大纲",
                 "纪要", "报告", "方案", "记录", "解读", "章程", "清单",
                 "手册", "复盘", "分析", "处理", "评估", "标准"}


def doc_types() -> list[str]:
    """文档类型词表（进程内缓存；索引没建时返回空）。"""
    global _DOC_TYPES
    if _DOC_TYPES is None:
        try:
            con = _con()
            try:
                _DOC_TYPES = [r[0] for r in con.execute(
                    "SELECT DISTINCT doc_type FROM doc "
                    "WHERE doc_type IS NOT NULL AND doc_type <> ''")]
            finally:
                con.close()
        except sqlite3.Error:
            _DOC_TYPES = []
    return _DOC_TYPES


def infer_doc_family(query: str) -> str | None:
    """把口语化的文档名映射到语料的 doc_type（采购规范 → 采购制度）。

    只取 doc_type 的第一个词当锚点（采购 / 资产 / 预算 / 合同条款 …）；
    “制度/说明/报告”这类通用后缀不作锚点，避免把范围放得过大。
    锚点还必须紧挨着文档类型词（采购+规范），否则“战略评审的规范”
    会把「评审记录」误当成题目点名的文档族。
    """
    ts = tokens(query)
    qset = set(ts)
    best: tuple[str, str] | None = None
    for dt in doc_types():
        head = next(iter(tokens(dt)), None)
        if not head or len(head) < 2 or head in _GENERIC_HEADS:
            continue
        if head not in qset:
            continue
        near = any(ts[i] == head and i + 1 < len(ts) and ts[i + 1] in _DOC_SUFFIXES
                   for i in range(len(ts)))
        if not near:
            continue
        if best is None or len(head) > len(best[0]):
            best = (head, dt)
    return best[1] if best else None


def anchor_doc_family(role: str, query: str, res: dict, section: str | None,
                      top_k: int = 5, domain: str | None = None,
                      doc_type: str | None = None) -> dict:
    """章节题里首条不属于题目点名的文档族时，按族补召回并前置。

    语料标题是「2026 年·采购制度」，用户会说「采购规范」；纯 BM25 命中
    「代码规范」，章节回补就会补到错误文档上。这里只在两个条件同时成立时介入：
    题目指定了章节、且当前首条不属于该族。已命中该族的排序一律不动，
    避免改变 D-024 这类已经答对的问题。
    """
    meta: dict = {"family": infer_doc_family(query), "expanded": False}
    items = list(res.get("items") or [])
    if doc_type or not section or not items or not meta["family"]:
        return res
    if (items[0].get("doc_type") or "") == meta["family"]:
        return res
    fam = search_bm25(role, query, 20, domain, meta["family"], section).get("items") or []
    if not fam:
        return res
    seen: set = set()
    out: list[dict] = []
    for it in fam + items:
        cid = it.get("chunk_id")
        if cid in seen:
            continue
        seen.add(cid)
        out.append(it)
    out = out[:max(top_k * 2, 20)]
    meta["expanded"] = True
    res = dict(res)
    res["items"] = out
    res["total"] = len(out)
    res["note"] = (res.get("note") or "") + f" · 族内补召回 {meta['family']}"
    res["anchor"] = meta
    return res


def search_bm25(role: str, query: str, top_k: int = 20,
                domain: str | None = None, doc_type: str | None = None,
                section: str | None = None) -> dict:
    mq = match_query(query)
    if not mq:
        return {"items": [], "total": 0, "note": "检索词为空或全是停用词"}
    levels = _levels(role)
    marks = ",".join("?" * len(levels))
    sql = (
        "SELECT c.chunk_id, c.doc_id, c.section_path, c.text, "
        "d.title, d.version, d.effective_date, d.permission_level, d.doc_type, "
        "bm25(chunk_fts) AS score "
        "FROM chunk_fts "
        "JOIN chunk c ON c.chunk_id = chunk_fts.rowid "
        "JOIN doc d ON d.doc_id = c.doc_id "
        f"WHERE chunk_fts MATCH ? AND c.level='child' "
        f"AND d.permission_level IN ({marks}) ")
    params: list = [mq, *levels]
    if domain:
        sql += "AND d.domain = ? "
        params.append(domain)
    if doc_type:
        sql += "AND d.doc_type = ? "
        params.append(doc_type)
    sql += ("ORDER BY CASE WHEN ? IS NOT NULL AND c.section_path = ? "
            "THEN 0 ELSE 1 END, score LIMIT ?")
    params.extend([section, section, top_k])
    con = _con()
    try:
        rows = [dict(r) for r in con.execute(sql, params).fetchall()]
    finally:
        con.close()
    today = date.today().isoformat()
    items = []
    for r in rows:
        items.append({
            "chunk_id": r["chunk_id"], "doc_id": r["doc_id"],
            "title": r["title"], "section": r["section_path"],
            "text": r["text"], "snippet": (r["text"] or "")[:180],
            "score": round(-float(r["score"] or 0), 4),
            "version": r["version"], "effective_date": r["effective_date"],
            "permission_level": r["permission_level"],
            "doc_type": r["doc_type"],
            "stale": bool(r["effective_date"] and r["effective_date"] < today),
            "source": "doc",
        })
    return {"items": items, "total": len(items),
            "note": f"文档检索「{query}」命中 {len(items)} 块"}


def _maybe_rerank(query: str, rows: list[dict], top_k: int,
                  score_key: str, channel: str) -> tuple[list[dict], dict]:
    """按需精排：默认只对长问题触发；分差触发需显式开启（评测用）。

    为什么改默认：keep-top 模式下精排对 Recall/Hit@1 没有增益（98%/87% 与 RRF 相同），
    但每次要调一次 cross-encoder（实测文档题 ~1s）。线上只在长问题（>40 字，
    检索噪声最大）触发，短问题保持 RRF 原序。
    """
    meta = {"enabled": False, "triggered": False, "applied": False,
            "reason": None, "candidates": 0, "ms": 0,
            "channel": channel, "rel_gap": None, "threshold": None,
            "gap_trigger": False, "min_len": None}
    try:
        from .kg_embed import config as _embed_cfg, rerank
        cfg = _embed_cfg()
        meta["enabled"] = bool(cfg.get("rerank"))
        if not (meta["enabled"] and len(rows) > 1):
            return rows[:top_k], meta
        cand_n = max(top_k, int(os.environ.get("KG_RERANK_CANDIDATES", "10")))
        cand = rows[:cand_n]
        s1 = float(cand[0].get(score_key) or 0)
        s2 = float(cand[1].get(score_key) or 0)
        rel_gap = (s1 - s2) / s1 if s1 else 1.0
        threshold = float(os.environ.get("KG_RERANK_REL_GAP", "0.005"))
        force = os.environ.get("KG_RERANK_FORCE", "0") == "1"
        gap_on = os.environ.get("KG_RERANK_GAP_TRIGGER", "0") == "1"
        min_len = int(os.environ.get("KG_RERANK_MIN_LEN", "40"))
        reason = None
        if force:
            reason = "force"
        elif gap_on and rel_gap < threshold:
            reason = f"rel_gap<{threshold:g}"
        elif len(query) > min_len:
            reason = "long_query"
        meta.update({"triggered": bool(reason), "reason": reason,
                     "candidates": len(cand), "rel_gap": round(rel_gap, 6),
                     "threshold": threshold, "gap_trigger": gap_on,
                     "min_len": min_len})
        if reason:
            keep_top = os.environ.get("KG_RERANK_KEEP_TOP", "0") == "1"
            head = cand[:1] if keep_top else []
            pool = cand[len(head):]
            meta["keep_top"] = keep_top
            t1 = time.monotonic()
            order = rerank(query, [r.get("text") or "" for r in pool],
                           top_n=len(pool)) if pool else None
            meta["ms"] = int((time.monotonic() - t1) * 1000)
            meta["applied"] = bool(order)
            if order:
                cand = head + [pool[i] for i in order if 0 <= i < len(pool)]
                for r in cand[:top_k]:
                    r["reranked"] = True
                rows = cand
    except Exception as e:  # noqa: BLE001
        meta["error"] = f"{type(e).__name__}: {str(e)[:80]}"
    return rows[:top_k], meta


def ensure_section(role: str, section: str | None, items: list[dict],
                   limit: int = 5) -> list[dict]:
    """把前几个命中文档的指定章节块补进来。

    有些文档的"教训"块不含题面里的实体词，纯 BM25 排不进 top5；
    先按全文找到文档，再回补该文档的指定章节，避免 gold 被挤出。
    """
    if not section or not items:
        return items
    docs: list[str] = []
    for it in items:
        did = it.get("doc_id")
        if did and did not in docs:
            docs.append(did)
    docs = docs[:2]
    if not docs:
        return items
    levels = _levels(role)
    marks = ",".join("?" * len(docs))
    lmarks = ",".join("?" * len(levels))
    con = _con()
    try:
        rows = [dict(r) for r in con.execute(
            "SELECT c.chunk_id, c.doc_id, c.section_path, c.text, "
            "d.title, d.version, d.effective_date, d.permission_level, d.doc_type "
            "FROM chunk c JOIN doc d ON d.doc_id=c.doc_id "
            f"WHERE c.doc_id IN ({marks}) AND c.section_path=? AND c.level='child' "
            f"AND d.permission_level IN ({lmarks}) ORDER BY c.chunk_id",
            (*docs, section, *levels)).fetchall()]
    finally:
        con.close()
    if not rows:
        return items
    today = date.today().isoformat()
    add = []
    for r in rows:
        add.append({
            "chunk_id": r["chunk_id"], "doc_id": r["doc_id"],
            "title": r["title"], "section": r["section_path"],
            "text": r["text"], "snippet": (r["text"] or "")[:180],
            "score": 1.0, "version": r["version"],
            "effective_date": r["effective_date"],
            "permission_level": r["permission_level"],
            "doc_type": r["doc_type"],
            "stale": bool(r["effective_date"] and r["effective_date"] < today),
            "source": "doc", "section_fill": True,
        })
    seen = set()
    out = []
    for it in add + list(items):
        cid = it.get("chunk_id")
        if cid in seen:
            continue
        seen.add(cid)
        out.append(it)
    return out[:limit]


def search_docs(role: str, query: str, top_k: int = 5,
                domain: str | None = None, doc_type: str | None = None,
                section: str | None = None) -> dict:
    """BM25 + 向量 → RRF；向量不可用时自动退化为纯 BM25。"""
    bm = search_bm25(role, query, 20, domain, doc_type, section)
    b_items = bm.get("items") or []
    v_items = []
    try:
        from . import kg_vector
        vec = kg_vector.search(role, query, 20, domain, doc_type)
        v_items = vec.get("items") or []
    except Exception:  # noqa: BLE001
        v_items = []

    if not v_items:
        top_k = max(1, int(top_k))
        # 向量不可用时仍允许精排救回 BM25 的首屏顺序
        out, meta = _maybe_rerank(query, b_items, top_k, "score", "bm25")
        note = bm.get("note")
        if meta["triggered"]:
            note = f"{note} · 精排 {meta['reason']}"
        return {"items": out, "total": len(out), "note": note,
                "channels": {"bm25": len(b_items), "vector": 0, "rrf": len(out)},
                "rerank": meta}

    K = 60
    w_bm = float(os.environ.get("KG_RRF_W_BM25", "1.0"))
    w_vec = float(os.environ.get("KG_RRF_W_VEC", "0.3"))
    merged: dict[int, dict] = {}
    for rank, it in enumerate(b_items, 1):
        cid = it["chunk_id"]
        merged.setdefault(cid, {"item": it, "rrf": 0.0,
                                "bm25_rank": None, "vec_rank": None})
        merged[cid]["rrf"] += w_bm / (K + rank)
        merged[cid]["bm25_rank"] = rank
    for rank, it in enumerate(v_items, 1):
        cid = it["chunk_id"]
        if cid not in merged:
            merged[cid] = {"item": dict(it), "rrf": 0.0,
                           "bm25_rank": None, "vec_rank": None}
        merged[cid]["rrf"] += w_vec / (K + rank)
        merged[cid]["vec_rank"] = rank
        for k in ("text", "snippet", "title", "version", "effective_date",
                  "permission_level", "stale"):
            if not merged[cid]["item"].get(k) and it.get(k):
                merged[cid]["item"][k] = it[k]

    rows = []
    for m in merged.values():
        it = dict(m["item"])
        it["rrf"] = round(m["rrf"], 6)
        it["score"] = it["rrf"]
        it["bm25_rank"] = m["bm25_rank"]
        it["vec_rank"] = m["vec_rank"]
        rows.append(it)
    # section 已经在 BM25 排序里做过偏好，RRF 阶段不再硬性把某章节全部提前，
    # 否则“题目说教训、文档命中段在原因”时会把 gold 挤出 top5。
    rows.sort(key=lambda x: -x["rrf"])

    top_k = max(1, int(top_k))
    rows, rerank_meta = _maybe_rerank(query, rows, top_k, "rrf", "rrf")
    note = (f"混合检索「{query}」BM25 {len(b_items)} + 向量 {len(v_items)} → RRF {len(rows)}"
            f"（w_bm={w_bm}, w_vec={w_vec}）")
    if rerank_meta["triggered"]:
        note += f" · 精排 {rerank_meta['reason']}"

    return {
        "items": rows, "total": len(rows), "note": note,
        "channels": {"bm25": len(b_items), "vector": len(v_items), "rrf": len(rows),
                     "w_bm25": w_bm, "w_vec": w_vec},
        "rerank": rerank_meta,
    }


def cite_chunks(role: str, chunk_ids: list[int]) -> dict:
    ids = [int(x) for x in (chunk_ids or []) if str(x).isdigit()][:20]
    if not ids:
        return {"citations": [], "blocked": 0, "note": "chunk_ids 为空"}
    levels = _levels(role)
    marks = ",".join("?" * len(ids))
    lmarks = ",".join("?" * len(levels))
    con = _con()
    try:
        rows = [dict(r) for r in con.execute(
            "SELECT c.chunk_id, c.doc_id, c.section_path, c.text, "
            "d.title, d.version, d.effective_date, d.permission_level "
            "FROM chunk c JOIN doc d ON d.doc_id = c.doc_id "
            f"WHERE c.chunk_id IN ({marks}) AND d.permission_level IN ({lmarks})",
            (*ids, *levels)).fetchall()]
    finally:
        con.close()
    today = date.today().isoformat()
    by_id = {r["chunk_id"]: r for r in rows}
    citations = []
    # 保持调用方 chunk_ids 的顺序：章节回补块本来就排在最前，
    # 不能因为 SQL IN 的返回顺序把"教训"又排到"原因"后面。
    for r in [by_id[i] for i in ids if i in by_id]:
        citations.append({
            "chunk_id": r["chunk_id"], "doc_id": r["doc_id"],
            "title": r["title"], "section": r["section_path"],
            "snippet": (r["text"] or "")[:200],
            "version": r["version"], "effective_date": r["effective_date"],
            "permission_level": r["permission_level"],
            "stale": bool(r["effective_date"] and r["effective_date"] < today),
            "source": "doc",
        })
    blocked = len(ids) - len(citations)
    return {"citations": citations, "blocked": blocked,
            "note": f"请求 {len(ids)} 块，返回 {len(citations)} 条引用，挡掉 {blocked} 块"}


def stats() -> dict:
    if not RAG_DB.exists():
        return {"docs": 0, "chunks": 0}
    con = _con()
    try:
        return {
            "docs": con.execute("SELECT COUNT(*) FROM doc").fetchone()[0],
            "chunks": con.execute(
                "SELECT COUNT(*) FROM chunk WHERE level='child'").fetchone()[0],
        }
    finally:
        con.close()
