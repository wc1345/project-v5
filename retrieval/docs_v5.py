"""V5 文档检索：v5_chunks 上的字面锚点 + 向量 + RRF。

V4 的 search_v4.py 是同一套做法的 V4 实现；这里只保留召回思路，SQL、
库表、权限字段全部换成 V5。向量模型不存在时退回字面/关键词召回，不假装
做过向量检索。
"""
from __future__ import annotations

import os
import re
import threading
from functools import lru_cache
from pathlib import Path
from typing import Any

import psycopg2

from . import sales_scope
from .policy import ROOT, can_see_doc_permission, current_actor, doc_permission_sql, doc_type_sql

DB_KW = {
    "dbname": os.getenv("V5_PG_DB", "v5"),
    "user": os.getenv("V5_PG_USER", "postgres"),
    "host": os.getenv("V5_PG_HOST", "127.0.0.1"),
    "port": int(os.getenv("V5_PG_PORT", "5432")),
}
_PASSWORD = os.getenv("V5_PG_PASSWORD")
if _PASSWORD:
    DB_KW["password"] = _PASSWORD

RRF_K = 60
LITERAL_WEIGHT = 1.5
VECTOR_LIMIT = 16
ANCHOR_CAP = 8
MAX_ANCHORS = 4

ANCHOR_PATTERNS = [
    r"(?<![A-Za-z0-9])[A-Za-z]{2,}-\d{4}-\d{3,}(?!\d)",
    r"(?<![A-Za-z0-9])[A-Za-z]{2,}-\d{3,}(?![\d-])",
    r"\d+(?:\.\d+)?\s*(?:ms|毫秒|万元|万|元|%)",
]
QUOTE_PATTERN = re.compile(r"[“\"「]([^”\"」]{2,30})[”\"」]")

_STOPWORDS = {
    "什么", "怎么", "如何", "哪些", "哪个", "多少", "是否", "有没有", "可以",
    "关于", "这个", "那个", "一下", "请问", "我们", "公司", "里面", "以及",
    "还是", "或者", "因为", "所以", "然后", "现在", "目前", "帮我", "告诉",
}

_ENCODER: tuple[Any, Any, str] | None = None
_ENCODER_FAILED = False
_ENCODER_REASON = ""
_ENCODER_LOCK = threading.Lock()


def _connect():
    kw = dict(DB_KW)
    kw.setdefault("connect_timeout", 5)
    kw.setdefault("options", "-c statement_timeout=15000")
    return psycopg2.connect(**kw)


def _anchor_terms(q: str) -> list[str]:
    found: list[str] = []
    for pattern in ANCHOR_PATTERNS:
        for match in re.finditer(pattern, q, flags=re.IGNORECASE):
            term = match.group(0).strip()
            if len(term) >= 3:
                found.append(term)
    for match in QUOTE_PATTERN.finditer(q):
        term = match.group(1).strip()
        if len(term) >= 2:
            found.append(term)
    seen: set[str] = set()
    out: list[str] = []
    for term in sorted(found, key=len, reverse=True):
        key = term.lower()
        if key not in seen:
            seen.add(key)
            out.append(term)
    return out[:MAX_ANCHORS]


def _keyword_terms(q: str) -> list[str]:
    try:
        import jieba

        pieces = jieba.lcut(q)
    except Exception:
        pieces = re.split(r"[\s，。！？、；：,.!?;:()（）\[\]【】]+", q)
    out: list[str] = []
    for piece in pieces:
        term = piece.strip()
        if len(term) < 2 or term in _STOPWORDS:
            continue
        if re.fullmatch(r"[\W_]+", term):
            continue
        if term not in out:
            out.append(term)
    return out[:8]


def _get_encoder():
    global _ENCODER, _ENCODER_FAILED, _ENCODER_REASON
    if _ENCODER is not None or _ENCODER_FAILED:
        return _ENCODER
    with _ENCODER_LOCK:
        if _ENCODER is not None or _ENCODER_FAILED:
            return _ENCODER
        if os.getenv("V5_EMBED_DISABLE", "").lower() in {"1", "true", "yes"}:
            _ENCODER_FAILED = True
            _ENCODER_REASON = "V5_EMBED_DISABLE=1"
            return None
        try:
            import torch
            from transformers import AutoModel, AutoTokenizer

            configured = os.getenv("V5_EMBED_MODEL_PATH", "models/bge-m3")
            path = Path(configured)
            if not path.is_absolute():
                path = ROOT / path
            source = str(path) if (path / "config.json").exists() else "BAAI/bge-m3"
            local_only = not bool(os.getenv("V5_EMBED_ALLOW_DOWNLOAD"))
            if local_only and source == "BAAI/bge-m3":
                raise FileNotFoundError(
                    f"本地模型目录不存在：{path}（可设 V5_EMBED_MODEL_PATH）"
                )
            tokenizer = AutoTokenizer.from_pretrained(
                source, local_files_only=local_only
            )
            model = AutoModel.from_pretrained(source, local_files_only=local_only)
            device = os.getenv("V5_EMBED_DEVICE", "cpu")
            if device == "cuda" and not torch.cuda.is_available():
                device = "cpu"
            model = model.to(device)
            model.eval()
            _ENCODER = (tokenizer, model, device)
            _ENCODER_REASON = f"bge-m3 ({source}, {device})"
        except Exception as exc:  # 缺模型/缺依赖时仍可降级检索
            _ENCODER_FAILED = True
            _ENCODER_REASON = f"{type(exc).__name__}: {exc}"
        return _ENCODER


def vector_status() -> tuple[bool, str]:
    """给测试/运维看：当前能不能用向量、为什么。不会主动加载大模型。"""
    if _ENCODER is not None:
        return True, _ENCODER_REASON
    if _ENCODER_FAILED:
        return False, _ENCODER_REASON
    configured = os.getenv("V5_EMBED_MODEL_PATH", "models/bge-m3")
    path = Path(configured)
    if not path.is_absolute():
        path = ROOT / path
    if (path / "config.json").exists():
        return True, f"待加载：{path}"
    return False, f"本地模型目录不存在：{path}"


def warmup() -> tuple[bool, str]:
    """启动时后台预热向量模型并跑一次空查询，消除首个请求的加载/首次推理等待。"""
    encoder = _get_encoder()
    if encoder is not None:
        try:
            _embed_query("检索预热")
        except Exception:
            pass
    return vector_status()


@lru_cache(maxsize=128)
def _embed_query(q: str) -> str | None:
    encoder = _get_encoder()
    if encoder is None:
        return None
    tokenizer, model, device = encoder
    try:
        import torch

        encoded = tokenizer(
            [q],
            padding=True,
            truncation=True,
            max_length=512,
            return_tensors="pt",
        )
        encoded = {key: value.to(device) for key, value in encoded.items()}
        with torch.no_grad():
            vector = model(**encoded).last_hidden_state[:, 0]
            vector = torch.nn.functional.normalize(vector, p=2, dim=1)
        return "[" + ",".join(f"{x:.6f}" for x in vector[0].tolist()) + "]"
    except Exception as exc:
        global _ENCODER_FAILED, _ENCODER_REASON
        _ENCODER_FAILED = True
        _ENCODER_REASON = f"{type(exc).__name__}: {exc}"
        return None


def _literal_hits(
    cur,
    q: str,
    role: str,
    terms: list[str],
    per_term: int = 6,
    employee_id: str = "",
    dataset: str = "synthetic",
) -> list[dict[str, Any]]:
    if not terms:
        return []
    permission_sql, permission_params = _doc_filter(role, employee_id, dataset)
    found: dict[str, dict[str, Any]] = {}
    for term in terms:
        cur.execute(
            f"""
            SELECT chunk_id, doc_id, chunk_type, heading, text, source_file,
                   line_start, line_end, doc_date, doc_type, permission
            FROM v5_chunks
            WHERE (text ILIKE %s OR doc_id ILIKE %s OR heading ILIKE %s)
              AND {permission_sql}
            ORDER BY (doc_id ILIKE %s) DESC, length(text) ASC
            LIMIT %s
            """,
            [f"%{term}%", f"%{term}%", f"%{term}%", *permission_params,
             f"%{term}%", per_term],
        )
        for row in cur.fetchall():
            hit = _row_to_hit(row)
            if hit["chunk_id"] in found:
                found[hit["chunk_id"]]["_term_hits"] += 1
            else:
                hit["_term_hits"] = 1
                found[hit["chunk_id"]] = hit
    ordered = sorted(
        found.values(),
        key=lambda hit: (-hit["_term_hits"], hit["doc"].lower(), hit["chunk_id"]),
    )
    return ordered[: max(per_term, 8)]


def _vector_hits(
    cur, q: str, role: str, employee_id: str = "", dataset: str = "synthetic"
) -> list[dict[str, Any]]:
    vector = _embed_query(q)
    if not vector:
        return []
    permission_sql, permission_params = _doc_filter(role, employee_id, dataset)
    cur.execute(
        f"""
        SELECT chunk_id, doc_id, chunk_type, heading, text, source_file,
               line_start, line_end, doc_date, doc_type, permission,
               1 - (vec <=> %s::vector) AS score
        FROM v5_chunks
        WHERE {permission_sql}
        ORDER BY vec <=> %s::vector
        LIMIT %s
        """,
        [vector, *permission_params, vector, VECTOR_LIMIT],
    )
    out = []
    for row in cur.fetchall():
        hit = _row_to_hit(row[:11])
        hit["vector_score"] = round(float(row[11]), 4)
        out.append(hit)
    return out


def _row_to_hit(row) -> dict[str, Any]:
    keys = [
        "chunk_id", "doc_id", "chunk_type", "heading", "text", "source_file",
        "line_start", "line_end", "doc_date", "doc_type", "permission",
    ]
    item = dict(zip(keys, row))
    item["doc"] = item["doc_id"]
    item["section"] = item["heading"] or item["chunk_type"] or ""
    return item


def _doc_filter(role: str, employee_id: str = "", dataset: str = "synthetic") -> tuple[str, list[Any]]:
    permission_sql, permission_params = doc_permission_sql(role)
    type_sql, type_params = doc_type_sql(role)
    parts = [f"({permission_sql})"]
    params: list[Any] = [*permission_params]
    if type_sql:
        parts.append(f"({type_sql})")
        params.extend(type_params)
    d = str(dataset or "").strip().lower()
    if d and d not in ("all", "*"):
        parts.append("dataset = %s")
        params.append(d)
    if role == "sales" and current_actor() is None:
        # 旧角色卡入口（agent.server）：销售只开放通用 SOP 与本人名下合同文档。
        # 有 actor（我们的权限包入口）时文档可见范围只由 v5_chunks.permission 决定。
        owner, _customer_names = sales_scope.doc_scope(employee_id)
        # 销售只开放通用 SOP 与本人名下合同文档；不开放内部经营报告、
        # 会议纪要和故障复盘（即使文中提到本人客户，也含训练任务/集群等内部信息）。
        scope_sql = (
            "(doc_type = 'sop'"
            " OR (doc_type = 'contract' AND doc_id LIKE 'contracts/%%' AND doc_id IN ("
            "     SELECT 'contracts/' || contract_id FROM contract WHERE owner = %s)))"
        )
        parts.append(scope_sql)
        params.extend([owner])
    return " AND ".join(parts), params


def _visible_chunk_count(cur, role: str, employee_id: str = "", dataset: str = "synthetic") -> int:
    filter_sql, params = _doc_filter(role, employee_id, dataset)
    cur.execute(f"SELECT count(*) FROM v5_chunks WHERE {filter_sql}", params)
    row = cur.fetchone()
    return int(row[0] if row else 0)


def search_docs(
    q: str, role: str, k: int = 4, employee_id: str = "", dataset: str = "synthetic"
) -> dict[str, Any]:
    """检索 v5_chunks；返回 V4 形状的 hits（带 V5 出处字段）。"""
    question = (q or "").strip()
    k = max(1, min(int(k or 4), 12))
    if not question:
        return {"hits": [], "note": "检索词为空", "mode": "empty"}

    anchors = _anchor_terms(question)
    vector_ready = _get_encoder() is not None
    lexical_terms = anchors or (
        _keyword_terms(question) if not vector_ready else []
    )

    conn = _connect()
    try:
        with conn.cursor() as cur:
            literal = _literal_hits(
                cur, question, role, lexical_terms, employee_id=employee_id, dataset=dataset
            )
            vector = (
                _vector_hits(cur, question, role, employee_id=employee_id, dataset=dataset)
                if vector_ready
                else []
            )
            visible_chunks = _visible_chunk_count(cur, role, employee_id, dataset)
    finally:
        conn.close()

    if not vector_ready and not _ENCODER_REASON.startswith("V5_EMBED_DISABLE"):
        mode = "lexical"
    elif vector_ready:
        mode = "hybrid"
    else:
        mode = "lexical"
    if vector_ready and not vector and anchors:
        # 模型在但在锚点上没召回时，仍保留字面结果。
        mode = "hybrid"

    fused: dict[str, dict[str, Any]] = {}
    for rank, hit in enumerate(literal, 1):
        item = fused.setdefault(hit["chunk_id"], {**hit, "rrf": 0.0, "literal_rank": None})
        item["rrf"] += LITERAL_WEIGHT / (RRF_K + rank)
        item["literal_rank"] = rank
    for rank, hit in enumerate(vector, 1):
        item = fused.setdefault(hit["chunk_id"], {**hit, "rrf": 0.0, "literal_rank": None})
        item["rrf"] += 1.0 / (RRF_K + rank)
        item["vector_rank"] = rank
        item["vector_score"] = hit.get("vector_score")
        # 字面命中的记录优先级更高
        if "text" not in item:
            item.update(hit)

    ordered = sorted(
        fused.values(),
        key=lambda hit: (-hit["rrf"], hit.get("chunk_id", "")),
    )[:k]
    hits = []
    for item in ordered:
        item.pop("_term_hits", None)
        item["score"] = round(item["rrf"], 6)
        item["retrieval"] = mode
        hits.append(item)

    source_label = "混合检索" if mode == "hybrid" else "字面/关键词检索"
    if hits:
        docs = sorted({hit["doc"] for hit in hits})
        note = (
            f"{source_label}命中 {len(hits)} 条，来自 {len(docs)} 份文档："
            f"{'、'.join(docs[:6])}{'等' if len(docs) > 6 else ''}。"
        )
    else:
        note = f"在你可见的 {visible_chunks} 个块里没有匹配；{source_label}没有返回结果。"
        if not vector_ready:
            note += f"（向量未启用：{_ENCODER_REASON}）"
    if role == "sales" and current_actor() is None:
        note += (
            " 已按销售个人账号的文档范围过滤：本人在职客户归属的合同文档和通用 SOP；"
            "不含内部经营报告、会议纪要和故障复盘；没有绑定员工 id 的销售演示账号只能看到 SOP。"
        )
    return {
        "hits": hits,
        "note": note,
        "mode": mode,
        "visible_chunks": visible_chunks,
        "vector_ready": vector_ready,
        "query": question,
        "role": role,
    }


def list_documents(
    role: str, employee_id: str = "", dataset: str = "synthetic"
) -> tuple[dict[str, int], list[str]]:
    """返回 (可见文档 -> 块数, 不可见文档名)。只用于 describe 的边界说明。"""
    filter_sql, params = _doc_filter(role, employee_id, dataset)
    d = str(dataset or "").strip().lower()
    conn = _connect()
    try:
        with conn.cursor() as cur:
            cur.execute(
                f"SELECT doc_id, count(*) FROM v5_chunks "
                f"WHERE {filter_sql} GROUP BY doc_id ORDER BY doc_id",
                params,
            )
            visible = {row[0]: int(row[1]) for row in cur.fetchall()}
            if d and d not in ("all", "*"):
                cur.execute("SELECT DISTINCT doc_id FROM v5_chunks WHERE dataset = %s ORDER BY doc_id", (d,))
            else:
                cur.execute("SELECT DISTINCT doc_id FROM v5_chunks ORDER BY doc_id")
            all_docs = [row[0] for row in cur.fetchall()]
    finally:
        conn.close()
    return visible, [doc_id for doc_id in all_docs if doc_id not in visible]
