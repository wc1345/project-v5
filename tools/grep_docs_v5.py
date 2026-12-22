# -*- coding: utf-8 -*-
"""原文件 grep 检索通道（不经向量模型）。

场景：制度、SOP、条款、规则、编号、原话类问题——直接按关键词搜源文件，命中带
文件名 + 行号 + 原行 + 前后文；比切片后的向量检索更准，也不需要加载 bge-m3/reranker。

只有当前账号有权限的 source_file 才进扫描（v5_chunks.source_file → permission
是一文件一权限）。只扫文本型源文件（.md/.log/.yaml/.sql 等）；PDF/docx/xlsx
不是纯文本，仍走切片后的 v5_search。
"""
from __future__ import annotations

import math
import os
import re
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
TEXT_EXT = {".md", ".txt", ".log", ".yaml", ".yml", ".json", ".jsonl", ".sql"}
# 临时目录：inbox 里的 docx/pdf/xlsx 等非纯文本的解析文本副本（inbox_entry 写入，同名 .txt）
TEXT_TMP_DIR = Path(os.environ.get("V5_TEXT_TMP_DIR") or (ROOT / "data" / "v5" / "tmp_text"))

STOP = {
    "的", "了", "是", "在", "和", "与", "及", "或", "有", "吗", "呢", "啊", "吧",
    "什么", "多少", "哪些", "哪个", "哪家", "哪", "怎么", "如何", "是否", "能否",
    "请问", "一下", "我们", "我", "你", "他", "分别", "各自", "一共", "共",
    "以及", "还有", "这", "那", "这个", "那个", "可以", "需要", "怎样", "应该",
    "有没有", "一个", "哪些", "什么", "怎么样",
}


def _data_dir() -> Path:
    raw = os.environ.get("V5_DATA_DIR")
    if raw:
        p = Path(raw)
        return p if p.is_absolute() else ROOT / p
    try:
        import common
        return common.data_dir()
    except Exception:  # noqa: BLE001
        return ROOT / "新数据"


def _terms(query: str) -> list[str]:
    q = (query or "").strip()
    if not q:
        return []
    out: list[str] = []
    seen: set[str] = set()

    def add(t: str) -> None:
        t = t.strip().lower()
        if len(t) < 2 or t in STOP or t in seen:
            return
        if re.fullmatch(r"\d+", t):
            return
        seen.add(t)
        out.append(t)

    # 空白/标点切出来的片段原样优先（"报销制度 报销标准" 这类模型给的查询词）
    parts = [p for p in re.split(r"[\s,，。；;、?？!！:：/\\|()（）\[\]【】\"'“”‘’]+", q) if p]
    for p in parts:
        add(p)
    # 编号 / 数字单位整段保留
    for m in re.finditer(r"[A-Za-z]{2,8}(?:-[A-Za-z0-9]{1,8})+|\d+(?:\.\d+)?\s*(?:ms|毫秒|万元|万|元|%|卡时|卡)", q):
        add(m.group(0))
    # 自然语言再补 jieba 词（≥2 字）
    if len(parts) <= 1:
        try:
            import jieba
            jieba.setLogLevel(60)
            for w in jieba.lcut(q):
                add(w)
        except Exception:  # noqa: BLE001
            pass
    return out


def _read_lines(path: Path) -> list[str]:
    try:
        data = path.read_bytes()
    except Exception:  # noqa: BLE001
        return []
    if len(data) > 8 * 1024 * 1024:   # 单文件上限 8MB
        data = data[: 8 * 1024 * 1024]
    for enc in ("utf-8-sig", "utf-8", "gb18030", "latin-1"):
        try:
            return data.decode(enc).splitlines()
        except Exception:  # noqa: BLE001
            continue
    return []


def _doc_meta(scopes: list[str], dataset: str = "synthetic") -> dict[str, dict]:
    """当前账号可看的文档：source_file → {permission, doc_type, doc_date}。"""
    import psycopg2

    sc = sorted({str(s) for s in (scopes or []) if s})
    if not sc:
        return {}
    d = str(dataset or "").strip().lower()
    dsql, dparams = ("", [])
    if d and d not in ("all", "*"):
        dsql, dparams = " AND dataset = %s", [d]
    conn = psycopg2.connect(dbname="v5", user="postgres", host="127.0.0.1", connect_timeout=5,
                            options="-c statement_timeout=15000")
    try:
        with conn.cursor() as cur:
            cur.execute(
                "SELECT source_file, max(permission), max(doc_type), max(doc_date) "
                "FROM v5_chunks WHERE (permission IS NULL OR permission = ANY(%s))" + dsql + " "
                "GROUP BY source_file",
                [sc] + dparams,
            )
            return {
                str(r[0]): {"permission": r[1], "doc_type": r[2], "doc_date": r[3]}
                for r in cur.fetchall()
            }
    finally:
        conn.close()


def _grep_text_path(sf: str, base: Path):
    """一个 source_file 对应的可读文本文件：纯文本读源文件；docx/pdf/xlsx 读解析文本副本。"""
    p = Path(sf)
    if p.suffix.lower() in TEXT_EXT:
        cand = base / p
        if cand.exists():
            return cand
    alt = TEXT_TMP_DIR / p.with_suffix(".txt")
    return alt if alt.exists() else None


def grep_docs(query: str, k: int = 5, scopes: list[str] | None = None,
              ctx: int = 2, dataset: str = "synthetic") -> list[dict]:
    """直接 grep 原文件。返回命中列表（按匹配词数降序，每文件最多 2 条）。"""
    terms = _terms(query)
    if not terms:
        return []
    try:
        meta = _doc_meta(list(scopes or []), dataset)
    except Exception:  # noqa: BLE001
        return []
    base = _data_dir()
    need = max(1, int(math.ceil(len(terms) * 0.6)))
    qlow = (query or "").strip().lower()

    candidates: list[tuple[float, str, int, int, list[str]]] = []
    for sf, info in meta.items():
        fp = _grep_text_path(sf, base)
        if fp is None:
            continue
        try:
            lines = _read_lines(fp)
        except Exception:  # noqa: BLE001
            continue
        for idx, line in enumerate(lines, 1):
            low = line.lower()
            if not low.strip():
                continue
            hit_terms = [t for t in terms if t in low]
            score = float(len(hit_terms))
            if len(qlow) >= 4 and qlow in low:
                score += 100.0
            if score < need:
                continue
            candidates.append((score, sf, idx, len(line), hit_terms))

    if not candidates:
        return []
    candidates.sort(key=lambda x: (-x[0], x[3], x[1], x[2]))
    out: list[dict] = []
    per_doc: dict[str, int] = {}
    seen_lines: set[tuple[str, int]] = set()
    for score, sf, ln, _ln_len, hit_terms in candidates:
        if per_doc.get(sf, 0) >= 2 or len(out) >= k:
            break
        if (sf, ln) in seen_lines:
            continue
        seen_lines.add((sf, ln))
        per_doc[sf] = per_doc.get(sf, 0) + 1
        try:
            fp2 = _grep_text_path(sf, base)
            lines = _read_lines(fp2) if fp2 is not None else []
        except Exception:  # noqa: BLE001
            lines = []
        if not lines or ln > len(lines):
            continue
        lo = max(1, ln - int(ctx))
        hi = min(len(lines), ln + int(ctx))
        ctx_lines = []
        for j in range(lo, hi + 1):
            mark = "→" if j == ln else "  "
            ctx_lines.append(f"{mark}{j}: {lines[j - 1].strip()}")
        info = meta.get(sf) or {}
        out.append({
            "chunk_id": f"grep:{sf}#L{ln}",
            "doc_id": sf,
            "chunk_type": "grep",
            "heading": f"第 {ln} 行",
            "text": "\n".join(ctx_lines),
            "line_no": ln,
            "line": lines[ln - 1].strip()[:500],
            "source_file": sf,
            "doc_date": info.get("doc_date"),
            "doc_type": info.get("doc_type"),
            "permission": info.get("permission"),
            "score": round(score, 3),
            "routes": ["grep"],
            "how": "grep",
            "match_terms": hit_terms,
        })
    return out
