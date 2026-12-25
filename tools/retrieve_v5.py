# -*- coding: utf-8 -*-
r"""V5 混合检索：向量 + 关键词（tsvector）+ 字面锚点 → RRF 融合。

为什么三路都要
--------------
- 向量：语义相近，问法和原文用词对不上时还能捞回来。
- 关键词：向量抓不住编号和精确术语（12-10 在 V4 上实测，编号类查询纯向量必挂）。
- 字面锚点：HT-0003 / PRJ-0025 / GPU-CL-04 / 300 毫秒这类一眼就是标识符的词，
  先 ILIKE 捞一遍，不让分词把它切碎（jieba 会把 HT-0003 切成 HT / - / 0003）。

RRF（Reciprocal Rank Fusion）：按名次给分，不去比三路分数量纲。
    RRF(块) = Σ 路 w / (60 + 该路上的名次)
两路都靠前的块自然浮上来。权重只调粗的（字面 1.5，其余 1.0），别拿它当概率。

V4 留下的几条教训，这里都留着
------------------------------
1. 锚点不能切半截：CT-2026-002 曾把 CT-2026 当锚点，把别的合同也拽来过。
   正则后面加了 (?![\dA-Za-z-])。
2. 单位变体：问「300 毫秒」要试 300ms；改锚点写法，不改用户的问法。
3. 字面命中一律同分：谁靠前交给向量/关键词分，不交给数据库返回顺序。
4. 泛词锚点（命中超过 cap）整条丢掉，不然会灌进一堆垃圾。
5. 判重排闸门不能拿 RRF 分做判据；字面命中 cos=0 是假象，直接放行。
6. 权限过滤压进 SQL 的 WHERE（召回前），不是查完再挑。
7. 同一文档别占满候选：日志一行一块会把单路候选池吃空（Q103 前 30 条全同一文档）。
   每路先捞 POOL=120 条，再按文档截断（同一文档最多 DOC_CAP=5 条），截到 CAND=30 条再融合。

用法：
    python tools/retrieve_v5.py "张北掉卡 影响了哪些训练任务" --role rd
    python tools/retrieve_v5.py "HT-0003 合同金额" --pure        # 只看向量，对比用
    python tools/retrieve_v5.py "..." --rerank auto
"""
from __future__ import annotations

import contextvars
import os
import re
import sys
import threading
from collections import OrderedDict
from pathlib import Path

os.environ.setdefault("HF_HUB_OFFLINE", "1")
os.environ.setdefault("TRANSFORMERS_OFFLINE", "1")

ROOT = Path(__file__).resolve().parent.parent
DICT = ROOT / "data" / "v5" / "dict" / "user_dict.txt"
DB = "v5"
TABLE = "v5_chunks"

# 域上下文：search(db=..., table=...) 临时改库/表（真实域 v5_real.real_chunks 共用同一套检索）
_DB_CTX = contextvars.ContextVar("v5_retrieve_db", default=None)
_TABLE_CTX = contextvars.ContextVar("v5_retrieve_table", default=None)


def _db_name() -> str:
    return _DB_CTX.get() or DB


def _table_name() -> str:
    return _TABLE_CTX.get() or TABLE

# ---- 锚点：宁可少认，不可多认 ------------------------------------------------
# 标识符：HT-0003 / GPU-CL-04 / SOP-API-001 / CHG-2026-0612 / ZB-A800-017
ANCHOR_PATTERNS = [
    r"(?<![A-Za-z0-9-])[A-Za-z]{2,8}(?:-[A-Za-z0-9]{1,8}){1,3}(?![A-Za-z0-9-])",
    r"PR\s*#?\s*\d+",
    r"\d+(?:\.\d+)?\s*(?:ms|毫秒|万元|万|元|%|卡时|卡)",   # 300 毫秒 / 260 万 / 47 卡
]
UNIT_VARIANTS = [("毫秒", "ms"), ("万元", "万"), ("秒", "s")]
MAX_ANCHORS = 4
ANCHOR_CAP = 10          # 一个锚点命中超过这么多块，当泛词丢掉

RRF_K = 60
VEC_W = 1.0
KW_W = 1.0
LIT_W = 1.5
CAND = 30                # 每路召回条数（截断后的）
POOL = 120               # 每路先多捞这么多条再按文档截断，给 per-doc cap 留余量
DOC_CAP = 5              # 同一文档在单路候选里最多占几条（日志一行一块会把候选池吃空）

# 问句里的功能词/疑问词，不参与关键词查询
STOP = {
    "的", "了", "是", "在", "和", "与", "及", "或", "有", "吗", "呢", "啊", "吧",
    "什么", "多少", "哪些", "哪个", "哪家", "哪", "怎么", "如何", "是否", "能否",
    "请问", "一下", "我们", "我", "你", "他", "分别", "各自", "一共", "共",
    "以及", "还有", "哪几", "几", "请", "帮", "看看", "查", "查一下",
}
# 生成二元组时跳过含这些字的（避免「是多」「少钱」这类跨功能词的碎片）
STOP_CHARS = set("的了是在和与及或有吗呢啊吧什么多少哪些哪怎如何否能请我你他她们分别各自一共共以及还帮看查下")
_CJK = re.compile(r"[\u4e00-\u9fff]+")
_ALNUM = re.compile(r"[0-9A-Za-z]+")

# 权限：v5_chunks.permission 取值 internal / sales / rd / admin / hr（NULL 视为所有有权用户可见）。
# 按角色名调用（CLI --role / 评测）时的口径；MCP 实际按 v5_permission_scopes 传 scope 列表。
ROLE_PERMS = {
    "boss": None,                 # None = 不过滤
    "admin": {"internal", "admin", "hr"},
    "sales": {"internal", "sales"},
    "pm": {"internal"},
    "rd": {"internal", "rd"},
}


def _jieba():
    import jieba
    jieba.setLogLevel(60)
    if DICT.exists():
        jieba.load_userdict(str(DICT))
    jieba.initialize()
    return jieba


def tokenize_query(q: str) -> list[str]:
    """问句分词 → 关键词查询 token（去重保序，去停用词和单字）。

    跟 build_fts_v5.tokenize 同一套：jieba 词（≥2 字）+ 中文二元组 + 字母数字串。
    """
    jb = _jieba()
    out: list[str] = []
    seen: set[str] = set()

    def add(t: str, check_stop: bool = True):
        t = t.strip().lower()
        if len(t) < 2 or t in seen:
            return
        if check_stop and t in STOP:
            return
        seen.add(t)
        out.append(t)

    for t in jb.cut(q, HMM=True):
        add(t)
    for run in _CJK.findall(q):
        for i in range(len(run) - 1):
            add(run[i:i + 2], check_stop=False)
    for m in _ALNUM.findall(q):
        add(m)
    return out


def anchors(q: str) -> list[str]:
    out: list[str] = []
    for pat in ANCHOR_PATTERNS:
        for m in re.finditer(pat, q):
            s = m.group(0).strip()
            if len(s) >= 3 or any(ch.isdigit() for ch in s):
                out.append(s)
    seen, uniq = set(), []
    for s in sorted(out, key=len, reverse=True):
        k = s.lower()
        if k not in seen:
            seen.add(k)
            uniq.append(s)
    return uniq[:MAX_ANCHORS]


def _perm_where(role) -> tuple[str, list]:
    """返回 SQL 片段（以 AND 开头）和参数。

    role 可为 None（不过滤，内部/评测用）、角色名（ROLE_PERMS），或权限 scope 列表
    （来自 v5_user_permissions → v5_permission_scopes，例如 ['internal'] / ['hr', 'internal']）。
    """
    if role is None:
        return "", []
    if isinstance(role, (set, frozenset, list, tuple)):
        scopes = sorted({str(x) for x in role if x})
        if not scopes:
            return " AND FALSE", []
        return (" AND permission = ANY(%s)", [scopes])
    if role not in ROLE_PERMS:
        raise ValueError(f"未知角色 {role!r}，可选：{list(ROLE_PERMS)}")
    perms = ROLE_PERMS[role]
    if perms is None:
        return "", []
    return (" AND permission = ANY(%s)", [sorted(perms)])


def _dataset_where(dataset: str | None) -> tuple[str, list]:
    """数据域过滤：synthetic（默认，拟造演示公司）/ real（真实企业）；空或 all 不过滤。"""
    d = str(dataset or "").strip().lower()
    if not d or d in ("all", "*"):
        return "", []
    return " AND dataset = %s", [d]


def _scope_where(role, dataset) -> tuple[str, list]:
    w, p = _perm_where(role)
    dw, dp = _dataset_where(dataset)
    return w + dw, p + dp


def _conn():
    import psycopg2
    return psycopg2.connect(dbname=_db_name(), user="postgres", host="127.0.0.1", connect_timeout=5,
                            options="-c statement_timeout=15000")


def _log_fail(msg: str) -> None:
    try:
        print(f"[retrieve_v5] {msg}", file=sys.stderr, flush=True)
    except Exception:  # noqa: BLE001
        pass


def embed_query(q: str):
    """用跟入库同一份 bge-m3、同一个池化（CLS 归一化）编码。加载/推理失败缓存 60 秒，免得每条查询都重试加载。
    按文本 LRU 缓存查询向量（同一句话不同账号共享——向量只取决于文本，不涉及权限）。"""
    import time as _t
    import torch
    key = (q or "").strip()
    if key:
        with _EMBED_CACHE_LOCK:
            hit = _EMBED_CACHE.get(key)
            if hit is not None:
                _EMBED_CACHE.move_to_end(key)
                return list(hit)
    with _MODEL_LOCK:          # 只锁模型加载/推理这一段；SQL 检索等别的部分并发走
        tok = _qcache.get("tok")
        if tok is None:
            if (_qcache.get("fail_until") or 0) > _t.time():
                raise RuntimeError("向量模型不可用：" + str(_qcache.get("fail_reason") or "未知"))
            try:
                from transformers import AutoModel, AutoTokenizer
                model_path = os.environ.get("V5_EMBED_MODEL_PATH") or "BAAI/bge-m3"
                mp = Path(model_path)
                if not mp.is_absolute() and (ROOT / mp).exists():
                    mp = ROOT / mp
                model_ref = str(mp) if mp.exists() else model_path
                tok = AutoTokenizer.from_pretrained(model_ref, local_files_only=True)
                model = AutoModel.from_pretrained(model_ref, local_files_only=True)
                dev = "cuda" if torch.cuda.is_available() else "cpu"
                model = model.to(dev).eval()
                _qcache.update({"tok": tok, "model": model, "dev": dev})
            except Exception as e:  # noqa: BLE001
                _qcache["fail_reason"] = f"{type(e).__name__}: {str(e)[:200]}"
                _qcache["fail_until"] = _t.time() + 60
                raise
        model, dev = _qcache["model"], _qcache["dev"]
        try:
            enc = tok([q], padding=True, truncation=True, max_length=512,
                      return_tensors="pt").to(dev)
            with torch.no_grad():
                v = model(**enc).last_hidden_state[:, 0]
                v = torch.nn.functional.normalize(v, p=2, dim=1)
            vec = v[0].cpu().tolist()
        except Exception as e:  # noqa: BLE001 — 推理失败也短缓存，别每条查询都 OOM/超时
            _qcache["fail_reason"] = f"{type(e).__name__}: {str(e)[:200]}"
            _qcache["fail_until"] = _t.time() + 60
            raise
    if key:
        with _EMBED_CACHE_LOCK:
            _EMBED_CACHE[key] = vec
            _EMBED_CACHE.move_to_end(key)
            while len(_EMBED_CACHE) > _EMBED_CACHE_MAX:
                _EMBED_CACHE.popitem(last=False)
    return vec


_qcache: dict = {}
_MODEL_LOCK = threading.Lock()        # bge-m3 加载 + 推理（原来由 MCP 的 _search_lock 串行整条检索；现在只锁这一段）
_EMBED_CACHE: "OrderedDict[str, list]" = OrderedDict()
_EMBED_CACHE_LOCK = threading.Lock()
_EMBED_CACHE_MAX = int(os.environ.get("V5_EMBED_CACHE_MAX", "512"))


def _literal(cur, anc: list[str], role: str | None, dataset: str | None = "synthetic") -> list[dict]:
    """锚点 ILIKE。命中超过 cap 的当泛词整条丢掉；同一块多锚点只算一次。"""
    got: dict[str, dict] = {}
    extra, params0 = _scope_where(role, dataset)

    def try_one(a: str):
        sql = (f"SELECT chunk_id, doc_id, chunk_type, heading, text, source_file, doc_date,"
               f" doc_type, permission, candidate_entities FROM {_table_name()}"
               f" WHERE text ILIKE %s{extra} LIMIT %s")
        cur.execute(sql, [f"%{a}%"] + params0 + [ANCHOR_CAP + 1])
        rows = cur.fetchall()
        if not rows or len(rows) > ANCHOR_CAP:
            return
        for r in rows:
            got.setdefault(r[0], {
                "chunk_id": r[0], "doc_id": r[1], "chunk_type": r[2], "heading": r[3],
                "text": r[4], "source_file": r[5], "doc_date": r[6], "doc_type": r[7],
                "permission": r[8], "candidate_entities": r[9], "lit_by": a,
            })

    for a in anc:
        try_one(a)
        for cn, en in UNIT_VARIANTS:
            if cn in a:
                try_one(a.replace(cn, en))
                try_one(a.replace(" ", "").replace(cn, en))
    return list(got.values())


def _vector(cur, q: str, limit: int, role: str | None, dataset: str | None = "synthetic") -> list[dict]:
    where, wp = _scope_where(role, dataset)
    vec = embed_query(q)
    sql = (f"SELECT chunk_id, doc_id, chunk_type, heading, text, source_file, doc_date,"
           f" doc_type, permission, candidate_entities, 1 - (vec <=> %s::vector) AS cos"
           f" FROM {_table_name()} WHERE vec IS NOT NULL{where}"
           f" ORDER BY vec <=> %s::vector, chunk_id LIMIT %s")
    cur.execute(sql, [vec] + wp + [vec, limit])
    out = []
    for r in cur.fetchall():
        out.append({"chunk_id": r[0], "doc_id": r[1], "chunk_type": r[2], "heading": r[3],
                    "text": r[4], "source_file": r[5], "doc_date": r[6], "doc_type": r[7],
                    "permission": r[8], "candidate_entities": r[9], "cos": round(float(r[10]), 4)})
    return out


def _keyword(cur, q: str, limit: int, role: str | None, dataset: str | None = "synthetic") -> list[dict]:
    """关键词路：tsvector 命中 + Python 里算 BM25（PG 的 ts_rank 不带 IDF）。"""
    from collections import Counter
    import math
    toks = tokenize_query(q)
    if not toks:
        return []
    tsq = " | ".join(f"'{t}'" for t in toks)
    dwhere, dparams = _dataset_where(dataset)
    cur.execute(f"SELECT count(*), coalesce(avg(tok_len), 1) FROM {_table_name()} WHERE tsv IS NOT NULL{dwhere}", dparams)
    N, avgdl = cur.fetchone()
    avgdl = float(avgdl or 1)
    if not N:
        return []
    idf: dict[str, float] = {}
    for t in toks:
        cur.execute(f"SELECT count(*) FROM {_table_name()} WHERE tsv @@ to_tsquery('simple', %s){dwhere}",
                    [f"'{t}'"] + dparams)
        df = cur.fetchone()[0]
        if df:
            idf[t] = math.log(1 + (N - df + 0.5) / (df + 0.5))
    if not idf:
        return []
    where, wp = _scope_where(role, dataset)
    cur.execute(f"SELECT chunk_id, tokens, tok_len FROM {_table_name()}"
                f" WHERE tsv @@ to_tsquery('simple', %s){where}", [tsq] + wp)
    k1, b = 1.2, 0.75
    scored: list[tuple[float, str]] = []
    for cid, tokens, n in cur.fetchall():
        tl = (tokens or "").split()
        if not tl:
            continue
        tf = Counter(tl)
        dl = n or len(tl)
        s = 0.0
        for t, w in idf.items():
            f = tf.get(t, 0)
            if f:
                s += w * f * (k1 + 1) / (f + k1 * (1 - b + b * dl / avgdl))
        if s > 0:
            scored.append((s, cid))
    scored.sort(key=lambda x: (-x[0], x[1]))
    top = scored[:limit]
    if not top:
        return []
    ids = [c for _, c in top]
    cur.execute(f"SELECT chunk_id, doc_id, chunk_type, heading, text, source_file, doc_date,"
                f" doc_type, permission, candidate_entities FROM {_table_name()}"
                f" WHERE chunk_id = ANY(%s)", (ids,))
    by_id = {r[0]: r for r in cur.fetchall()}
    out = []
    for s, cid in top:
        r = by_id.get(cid)
        if not r:
            continue
        out.append({"chunk_id": r[0], "doc_id": r[1], "chunk_type": r[2], "heading": r[3],
                    "text": r[4], "source_file": r[5], "doc_date": r[6], "doc_type": r[7],
                    "permission": r[8], "candidate_entities": r[9], "kw": round(float(s), 4)})
    return out


def need_rerank(coarse: list[dict], gap: float = 0.05) -> bool:
    """粗排第一够不够突出。判据是余弦相对差；没有余弦（纯关键词）改看 BM25 分；字面命中放行。"""
    if not coarse:
        return False
    top = coarse[0]
    if "lit" in top.get("routes", []):
        return False
    if top.get("cos") is not None:
        key = "cos"
    elif top.get("kw") is not None:
        key = "kw"
    else:
        return False
    s1 = top.get(key) or 0.0
    s2 = (coarse[1].get(key) or 0.0) if len(coarse) > 1 else 0.0
    if s1 <= 0 or s2 <= 0:
        return False
    return (s1 - s2) / s1 < gap


def _cap_per_doc(rows: list[dict], cap: int, limit: int) -> list[dict]:
    """同一文档一路最多留 cap 条，再截到 limit 条；按原顺序保前。"""
    cnt: dict[str, int] = {}
    out: list[dict] = []
    for r in rows:
        d = r.get("doc_id") or ""
        if cnt.get(d, 0) >= cap:
            continue
        cnt[d] = cnt.get(d, 0) + 1
        out.append(r)
        if len(out) >= limit:
            break
    return out


def _fuse(vec_rows: list[dict], kw_rows: list[dict], lit_rows: list[dict],
          use_kw: bool, use_lit: bool) -> list[dict]:
    fused: dict[str, dict] = {}

    def add(rows, route, w, key_score):
        for rank, r in enumerate(rows, 1):
            f = fused.get(r["chunk_id"])
            if f is None:
                f = dict(r)
                f["routes"] = []
                f["rrf"] = 0.0
                fused[r["chunk_id"]] = f
            f["rrf"] += w / (RRF_K + rank)
            if route not in f["routes"]:
                f["routes"].append(route)
            if key_score in r:
                f[key_score] = r[key_score]

    add(vec_rows, "vec", VEC_W, "cos")
    if use_kw:
        add(kw_rows, "kw", KW_W, "kw")
    if use_lit:
        for r in lit_rows:
            f = fused.get(r["chunk_id"])
            if f is None:
                f = dict(r)
                f["routes"] = []
                f["rrf"] = 0.0
                f["cos"] = None
                f["kw"] = None
                fused[r["chunk_id"]] = f
            # 字面命中一律同分（不按 SQL 返回顺序给名次）
            f["rrf"] += LIT_W / (RRF_K + 1)
            if "lit" not in f["routes"]:
                f["routes"].append("lit")
            f["lit_by"] = r.get("lit_by")

    out = list(fused.values())
    for o in out:
        o["cos"] = o.get("cos")
        o["kw"] = o.get("kw")
        o["lit_by"] = o.get("lit_by")
        order = {"lit": 0, "kw": 1, "vec": 2}
        o["how"] = "+".join(sorted(o["routes"], key=lambda x: order.get(x, 9)))
        o["score"] = round(o.pop("rrf"), 5)
        o["routes"] = sorted(o["routes"], key=lambda x: order.get(x, 9))
    out.sort(key=lambda x: (-x["score"], -(x["cos"] or 0), -(x["kw"] or 0), x["chunk_id"]))
    return out


def search(q: str, k: int = 5, role: str | None = None, hybrid: bool = True,
           rerank: bool | str = False, cand: int = CAND,
           mode: str | None = None, dataset: str | None = "synthetic",
           db: str | None = None, table: str | None = None) -> list[dict]:
    """混合检索入口。返回前 k 条，带 routes / score / cos / kw / how。

    mode: "hybrid"（默认，三路）/ "vec"（纯向量）/ "kw"（纯关键词）/ "lit"（纯字面）。
    hybrid=False 等价于 mode="vec"（老参数，留着对比用）。
    dataset: 数据域，默认 synthetic（拟造演示公司）；real=真实企业；all/空=不过滤。
    db/table: 换库换表用（真实域传 v5_real / real_chunks；不传就是 v5 / v5_chunks）。
    """
    if mode is None:
        mode = "hybrid" if hybrid else "vec"
    if mode not in ("hybrid", "vec", "kw", "lit"):
        raise ValueError(f"未知 mode {mode!r}")
    use_vec = mode in ("hybrid", "vec")
    use_kw = mode in ("hybrid", "kw")
    use_lit = mode in ("hybrid", "lit")
    tok_db = _DB_CTX.set(db) if db else None
    tok_tb = _TABLE_CTX.set(table) if table else None
    try:
        return _search_impl(q, k, role, use_vec, use_kw, use_lit, rerank, cand, mode, dataset)
    finally:
        if tok_db is not None:
            _DB_CTX.reset(tok_db)
        if tok_tb is not None:
            _TABLE_CTX.reset(tok_tb)


def _search_impl(q, k, role, use_vec, use_kw, use_lit, rerank, cand, mode, dataset):
    conn = _conn()
    try:
        cur = conn.cursor()
        pool = max(cand, POOL)
        vec_rows, kw_rows, lit_rows = [], [], []
        errors: list[Exception] = []
        ok_routes = 0
        if use_vec:
            try:
                vec_rows = _cap_per_doc(_vector(cur, q, pool, role, dataset), DOC_CAP, cand)
                ok_routes += 1
            except Exception as e:  # noqa: BLE001 — 向量模型挂了：退到关键词/字面
                errors.append(e)
                _log_fail(f"vector route failed: {type(e).__name__}: {str(e)[:160]}")
        if use_kw:
            try:
                kw_rows = _cap_per_doc(_keyword(cur, q, pool, role, dataset), DOC_CAP, cand)
                ok_routes += 1
            except Exception as e:  # noqa: BLE001
                errors.append(e)
                _log_fail(f"keyword route failed: {type(e).__name__}: {str(e)[:160]}")
        if use_lit:
            try:
                anc = anchors(q)
                lit_rows = _literal(cur, anc, role, dataset) if anc else []
                ok_routes += 1
            except Exception as e:  # noqa: BLE001
                errors.append(e)
                _log_fail(f"literal route failed: {type(e).__name__}: {str(e)[:160]}")
        if (use_vec or use_kw or use_lit) and ok_routes == 0 and errors:
            raise errors[-1]
        out = _fuse(vec_rows, kw_rows, lit_rows, use_kw, use_lit)
        if rerank is True or rerank == "auto":
            if rerank is True or need_rerank(out):
                try:
                    from rerank_v5 import rerank as _rr
                    out = _rr(q, out[:max(cand, k)], top_k=k)
                    for h in out:
                        h["rr"] = True
                except Exception as e:  # noqa: BLE001 — 精排失败就退回没精排的粗排
                    _log_fail(f"rerank failed, fallback to coarse: {type(e).__name__}: {str(e)[:160]}")
        return out[:k]
    finally:
        conn.close()


def main(argv: list[str]) -> int:
    pure = "--pure" in argv
    role = None
    rerank: bool | str = False
    if "--role" in argv:
        i = argv.index("--role")
        role = argv[i + 1]
        del argv[i:i + 2]
    if "--rerank" in argv:
        i = argv.index("--rerank")
        v = argv[i + 1] if i + 1 < len(argv) and argv[i + 1] in ("auto", "true") else None
        rerank = "auto" if v == "auto" else True
        del argv[i:i + (2 if v else 1)]
    if pure:
        argv.remove("--pure")
    q = " ".join(argv) or "张北掉卡影响了哪些训练任务"
    print(f"问：{q}")
    print(f"锚点：{anchors(q)}  |  词：{tokenize_query(q)}")
    for i, h in enumerate(search(q, k=5, role=role, hybrid=not pure, rerank=rerank), 1):
        print(f"{i}. {h['chunk_id']}  score={h['score']} how={h['how']}"
              f" cos={h['cos']} kw={h['kw']}  {h['doc_id']} · {(h['heading'] or '')[:40]}")
        print("    ", (h["text"] or "")[:150].replace("\n", " "))
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
