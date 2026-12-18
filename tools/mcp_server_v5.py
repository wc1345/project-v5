# -*- coding: utf-8 -*-
r"""V5 数据 MCP 服务（Streamable HTTP，供 Yuxi 等 MCP 客户端调用）。

把 V5 的两块数据以只读工具暴露出去：
  - PostgreSQL v5 库：v5_chunks 混合检索（v5_search）、68 张业务表的只读 SQL（v5_sql）、表结构（v5_schema）、
    实体注册表查找（v5_entity_lookup）
  - Kùzu 图 E:\v5_graph\v5.kuzu：只读 Cypher（kuzu_query）、图 schema（kuzu_schema）

启动：
    E:\项目\.venv\Scripts\python.exe E:\项目\v5\tools\mcp_server_v5.py
鉴权：
    每个请求带 X-V5-Token 头；token 从环境变量 V5_MCP_TOKEN 或 ~/.v5_mcp_token 文件读。
环境变量：
    V5_MCP_HOST（默认 0.0.0.0）、V5_MCP_PORT（默认 8771）、V5_MCP_TOKEN_FILE
"""
from __future__ import annotations

import asyncio
import hashlib
import hmac
import json
import os
import re
import sys
import threading
import time
from collections import defaultdict, deque
from datetime import date, datetime, time as dtime, timezone
from decimal import Decimal
from pathlib import Path

HERE = Path(__file__).resolve().parent
ROOT = HERE.parent
if str(HERE) not in sys.path:
    sys.path.insert(0, str(HERE))

GRAPH = Path(r"E:\v5_graph\v5.kuzu")
SCHEMA_JSON = ROOT / "data" / "v5" / "schema" / "schema.json"
HOST = os.environ.get("V5_MCP_HOST", "0.0.0.0")
PORT = int(os.environ.get("V5_MCP_PORT", "8771"))
MAX_ROWS = 100
ROLES = {"boss", "admin", "sales", "pm", "rd"}

_kuzu_lock = threading.Lock()
_search_lock = threading.Lock()
_schema_cache: dict = {}

from mcp.server.mcpserver import Context, MCPServer
from mcp.server.streamable_http import TransportSecuritySettings

server = MCPServer(
    name="v5-data",
    instructions=(
        "V5 知识图谱数据（只读）。V5 自己的 PostgreSQL 库和 Kùzu 图。"
        "问文档/制度/会议/事故复盘/合同条款，先用 v5_search 做混合检索，拿到 chunk_id、来源再回答；"
        "问统计、明细、金额、人员等表格数据，先用 v5_schema 看表结构，再用 v5_sql 写只读 SQL（PostgreSQL 语法）；"
        "问实体关系、上下游、路径、实体邻居，先用 kuzu_schema 看图的结构，再用 kuzu_query 写只读 Cypher。"
        "拿不准实体叫什么可以先用 v5_entity_lookup 查注册表。所有工具都只读。"
    ),
)


# ---------------- 平台委托身份（Yuxi 运行时按当前用户签发的 HMAC 头） ----------------

_DELEGATION_SECRET_FILE = Path.home() / ".v5_delegation_secret"
HR_TABLES = ("salary_record", "attendance_monthly")
PERMISSION_DDL = """
CREATE TABLE IF NOT EXISTS v5_permission_defs (
    perm text primary key,
    description text
);
CREATE TABLE IF NOT EXISTS v5_permission_scopes (
    perm text not null,
    scope text not null,
    primary key (perm, scope)
);
CREATE TABLE IF NOT EXISTS v5_permission_tables (
    perm text not null,
    table_name text not null,
    primary key (perm, table_name)
);
CREATE TABLE IF NOT EXISTS v5_user_permissions (
    uid text not null,
    perm text not null,
    granted_at timestamptz default now(),
    primary key (uid, perm)
);
"""


def _delegation_secret() -> str:
    s = os.environ.get("V5_DELEGATION_SECRET")
    if s and s.strip():
        return s.strip()
    if _DELEGATION_SECRET_FILE.exists():
        return _DELEGATION_SECRET_FILE.read_text(encoding="utf-8").strip()
    return ""


def _verified_uid(ctx) -> tuple[str | None, str | None]:
    """从 Yuxi 平台签名的请求头验证当前调用者 uid。返回 (uid, err)。"""
    try:
        hdrs = {str(k).lower(): str(v) for k, v in (ctx.headers or {}).items()}
    except Exception:  # noqa: BLE001
        hdrs = {}
    uid = hdrs.get("x-v5-user", "").strip()
    ts = hdrs.get("x-v5-timestamp", "").strip()
    sig = hdrs.get("x-v5-signature", "").strip()
    if not (uid and ts and sig):
        return None, "缺少平台用户身份（X-V5-User / X-V5-Timestamp / X-V5-Signature）"
    secret = _delegation_secret()
    if not secret:
        return None, "V5 未配置平台委托密钥（V5_DELEGATION_SECRET）"
    try:
        if abs(time.time() - int(ts)) > 300:
            return None, "身份签名已过期"
    except ValueError:
        return None, "时间戳无效"
    expect = hmac.new(secret.encode("utf-8"), f"{uid}:{ts}".encode("utf-8"), hashlib.sha256).hexdigest()
    if not hmac.compare_digest(sig, expect):
        return None, "身份签名无效"
    return uid, None


PACKAGE_JSON = Path(__file__).with_name("permission_packages.json")


# ---------------- 工具护栏：per-user 限流 / 并发上限 / 单次超时 / 熔断 / 审计日志 ----------------

_RATE_WINDOW = 60.0
_RATE_LIMIT = {
    "v5_search": 40, "v5_sql": 60, "v5_schema": 80,
    "v5_entity_lookup": 60, "kuzu_query": 40, "kuzu_schema": 40,
    "v5_inbox_add": 10,
}
_DEFAULT_RATE_LIMIT = 60
_CONCURRENCY_LIMIT = 4
_BREAKER_THRESHOLD = 3
_BREAKER_COOLDOWN = 20.0
_TOOL_TIMEOUT = {
    "v5_search": 30.0, "v5_sql": 15.0, "v5_schema": 8.0,
    "v5_entity_lookup": 10.0, "kuzu_query": 15.0, "kuzu_schema": 8.0,
    "v5_inbox_add": 15.0,
}
_DEFAULT_TIMEOUT = 20.0
AUDIT_LOG = ROOT / "data" / "v5" / "logs" / "tool_audit.jsonl"

_GUARD_LOCK = threading.Lock()
_GUARD_CALLS: dict[tuple[str, str], deque] = defaultdict(deque)
_GUARD_ACTIVE: dict[tuple[str, str], int] = defaultdict(int)
_GUARD_BREAKER: dict[str, tuple[int, float]] = {}
_AUDIT_LOCK = threading.Lock()


def _guard_begin(uid: str, tool: str) -> str | None:
    now = time.monotonic()
    with _GUARD_LOCK:
        fails, open_until = _GUARD_BREAKER.get(tool, (0, 0.0))
        if open_until > now:
            return f"工具 {tool} 暂时不可用（后端连接异常），约 {int(open_until - now) + 1} 秒后再试"
        dq = _GUARD_CALLS[(uid, tool)]
        while dq and now - dq[0] > _RATE_WINDOW:
            dq.popleft()
        limit = _RATE_LIMIT.get(tool, _DEFAULT_RATE_LIMIT)
        if len(dq) >= limit:
            return f"调用太频繁：同一账号 {int(_RATE_WINDOW)} 秒内最多 {limit} 次 {tool}，请稍后再试"
        if _GUARD_ACTIVE[(uid, tool)] >= _CONCURRENCY_LIMIT:
            return f"上一次 {tool} 调用还没结束，请等它返回后再试"
        dq.append(now)
        _GUARD_ACTIVE[(uid, tool)] += 1
    return None


def _guard_end(uid: str, tool: str, *, infra: bool) -> None:
    with _GUARD_LOCK:
        key = (uid, tool)
        _GUARD_ACTIVE[key] = max(0, _GUARD_ACTIVE[key] - 1)
        if infra:
            fails, open_until = _GUARD_BREAKER.get(tool, (0, 0.0))
            fails += 1
            if fails >= _BREAKER_THRESHOLD:
                _GUARD_BREAKER[tool] = (_BREAKER_THRESHOLD - 1, time.monotonic() + _BREAKER_COOLDOWN)
            else:
                _GUARD_BREAKER[tool] = (fails, open_until)
        else:
            _GUARD_BREAKER[tool] = (0, 0.0)


_INFRA_MARKERS = (
    "operationalerror", "connection", "timeout", "timed out", "超时", "打不开 kùzu",
    "could not connect", "server closed", "broken pipe", "unavailable", "connection refused",
)


def _err_text(out) -> str:
    if isinstance(out, dict) and out.get("error"):
        return str(out.get("error"))
    if isinstance(out, str) and out.strip().startswith("{"):
        try:
            d = json.loads(out)
            if isinstance(d, dict) and d.get("error"):
                return str(d.get("error"))
        except Exception:  # noqa: BLE001
            pass
    return ""


def _is_infra_error(text: str) -> bool:
    low = text.lower()
    return any(m in low for m in _INFRA_MARKERS)


def _record_audit(uid: str, tool: str, ms: int, status: str, detail: str) -> None:
    try:
        line = {
            "ts": datetime.now(timezone.utc).isoformat(timespec="milliseconds"),
            "uid": uid, "tool": tool, "ms": ms, "status": status, "detail": detail[:200],
        }
        with _AUDIT_LOCK:
            AUDIT_LOG.parent.mkdir(parents=True, exist_ok=True)
            with AUDIT_LOG.open("a", encoding="utf-8") as f:
                f.write(json.dumps(line, ensure_ascii=False) + "\n")
    except Exception:  # noqa: BLE001 — 审计写不进去不影响工具返回
        pass


def _ctx_uid(ctx) -> str:
    try:
        uid, _ = _verified_uid(ctx)
        return uid or "anon"
    except Exception:  # noqa: BLE001
        return "anon"


async def _guarded(ctx, tool: str, fn, *args):
    """统一护栏：先限流/并发/熔断，再在独立线程里限时执行，记审计日志。"""
    uid = _ctx_uid(ctx)
    blocked = _guard_begin(uid, tool)
    if blocked:
        _record_audit(uid, tool, 0, "blocked", blocked)
        return _dumps({"error": blocked})
    t0 = time.monotonic()
    timeout = _TOOL_TIMEOUT.get(tool, _DEFAULT_TIMEOUT)
    arg_preview = str(args[0])[:120] if args and isinstance(args[0], str) else ""
    try:
        out = await asyncio.wait_for(asyncio.to_thread(fn, *args), timeout=timeout)
    except asyncio.TimeoutError:
        _guard_end(uid, tool, infra=True)
        msg = f"工具 {tool} 超时（{timeout:.0f} 秒内没返回），请稍后重试或换别的工具"
        _record_audit(uid, tool, int((time.monotonic() - t0) * 1000), "timeout", msg)
        return _dumps({"error": msg})
    except Exception as e:  # noqa: BLE001
        _guard_end(uid, tool, infra=True)
        msg = f"{type(e).__name__}: {str(e)[:300]}"
        _record_audit(uid, tool, int((time.monotonic() - t0) * 1000), "exception", msg)
        return _dumps({"error": msg})
    ms = int((time.monotonic() - t0) * 1000)
    err = _err_text(out)
    _guard_end(uid, tool, infra=bool(err and _is_infra_error(err)))
    _record_audit(uid, tool, ms, "error" if err else "ok", err or arg_preview)
    return out if isinstance(out, str) else _dumps(out)


def ensure_permission_model() -> None:
    """建权限中间表并灌默认定义（幂等）。权限包定义在 permission_packages.json：
    权限 → 可见 chunk scope / 可查表；用户 → 权限。"""
    cfg = {}
    try:
        cfg = json.loads(PACKAGE_JSON.read_text(encoding="utf-8"))
    except Exception:  # noqa: BLE001
        cfg = {}
    conn = _pg()
    try:
        cur = conn.cursor()
        cur.execute(PERMISSION_DDL)
        for perm, defn in (cfg.get("defs") or {}).items():
            cur.execute(
                "INSERT INTO v5_permission_defs (perm, description) VALUES (%s,%s) ON CONFLICT (perm) DO NOTHING",
                (perm, defn.get("description", "")),
            )
            for sc in defn.get("scopes") or []:
                cur.execute(
                    "INSERT INTO v5_permission_scopes (perm, scope) VALUES (%s,%s) ON CONFLICT DO NOTHING",
                    (perm, sc),
                )
            cur.executemany(
                "INSERT INTO v5_permission_tables (perm, table_name) VALUES (%s,%s) ON CONFLICT DO NOTHING",
                [(perm, t) for t in defn.get("tables") or []],
            )
        # 第一次才灌用户授权（已有授权的库不覆盖，改授权走 apply_permissions_v5.py）
        cur.execute("SELECT count(*) FROM v5_user_permissions")
        if cur.fetchone()[0] == 0:
            for uid, perms in (cfg.get("users") or {}).items():
                cur.executemany(
                    "INSERT INTO v5_user_permissions (uid, perm) VALUES (%s,%s) ON CONFLICT DO NOTHING",
                    [(uid, p) for p in perms],
                )
        conn.commit()
    finally:
        conn.close()


def _user_scopes(uid: str) -> list[str]:
    """用户 → 权限 → 可见 chunk scope（internal / hr ...）。"""
    conn = _pg()
    try:
        cur = conn.cursor()
        cur.execute(
            "SELECT DISTINCT s.scope FROM v5_user_permissions up "
            "JOIN v5_permission_scopes s ON s.perm = up.perm WHERE up.uid = %s ORDER BY s.scope",
            (uid,),
        )
        return [r[0] for r in cur.fetchall()]
    except Exception:  # noqa: BLE001
        return []
    finally:
        conn.close()


def _allowed_tables(uid: str) -> set[str]:
    """用户 → 权限 → 可查的表名集合。"""
    conn = _pg()
    try:
        cur = conn.cursor()
        cur.execute(
            "SELECT DISTINCT t.table_name FROM v5_user_permissions up "
            "JOIN v5_permission_tables t ON t.perm = up.perm WHERE up.uid = %s",
            (uid,),
        )
        return {r[0] for r in cur.fetchall()}
    except Exception:  # noqa: BLE001
        return set()
    finally:
        conn.close()


def _dumps(obj) -> str:
    return json.dumps(obj, ensure_ascii=False, default=str)


def _jsonable(v):
    if v is None or isinstance(v, (str, int, float, bool)):
        return v
    if isinstance(v, Decimal):
        return str(v)
    if isinstance(v, (datetime, date, dtime)):
        return v.isoformat()
    if isinstance(v, (bytes, bytearray, memoryview)):
        return f"<{len(bytes(v))} bytes>"
    if isinstance(v, dict):
        return {str(k): _jsonable(x) for k, x in v.items()}
    if isinstance(v, (list, tuple, set)):
        return [_jsonable(x) for x in v]
    return str(v)


def _pg():
    import psycopg2

    return psycopg2.connect(dbname="v5", user="postgres", host="127.0.0.1", connect_timeout=5)


# ---------------- v5_chunks 混合检索 ----------------

def _search_sync(query: str, k: int, scopes: list[str], mode: str, rerank: str):
    import retrieve_v5

    rr = {"auto": "auto", "on": True, "off": False}.get(rerank, "auto")
    with _search_lock:
        hits = retrieve_v5.search(query, k=k, role=list(scopes), mode=mode, rerank=rr)
    return [_jsonable(h) for h in hits]


@server.tool(
    name="v5_search",
    description=(
        "在 V5 知识库里做三路混合检索（向量 + 关键词 + 字面锚点），返回最相关的文档块和来源（chunk_id、doc_id、标题、正文、"
        "source_file、日期、权限等）。适合回答制度、会议纪要、事故复盘、合同、报告类问题。"
        "权限由系统按当前登录用户（Yuxi 平台签发的身份）自动过滤，模型不需要也不能传角色。"
        "mode: hybrid（默认，三路）/ vec（纯向量）/ kw（纯关键词）/ lit（纯字面锚点）；"
        "rerank: auto（默认，粗排有歧义时精排）/ off。"
    ),
)
async def v5_search(
    ctx: Context,
    query: str,
    k: int = 5,
    mode: str = "hybrid",
    rerank: str = "auto",
) -> str:
    if not query or not query.strip():
        return _dumps({"error": "query 不能为空"})
    k = max(1, min(int(k), 30))
    if mode not in ("hybrid", "vec", "kw", "lit"):
        return _dumps({"error": "mode 只能是 hybrid / vec / kw / lit"})
    if rerank not in ("auto", "on", "off"):
        return _dumps({"error": "rerank 只能是 auto / on / off"})
    uid, err = _verified_uid(ctx)
    if err:
        return _dumps({"error": err})
    scopes = await asyncio.to_thread(_user_scopes, uid)
    if not scopes:
        return _dumps({"error": "当前用户没有数据权限（v5_user_permissions 未授权）"})
    return await _guarded(ctx, "v5_search", _search_sync, query.strip(), k, scopes, mode, rerank)


# ---------------- 只读 SQL ----------------

_SQL_ALLOWED_HEAD = re.compile(r"(?is)^(select|with|show|explain|values|table)\b")
_TABLE_REF_RE = re.compile(r"(?is)\b(?:from|join)\s+(?:only\s+)?[\"`]?([A-Za-z_][A-Za-z0-9_]*)[\"`]?")
_CTE_RE = re.compile(r"(?is)(?:with|,)\s*[\"`]?([A-Za-z_][A-Za-z0-9_]*)[\"`]?\s+as\s*\(")


def _sql_table_refs(sql: str) -> set[str]:
    """粗略抽 SQL 里 FROM/JOIN 后的表名（小写）；CTE 名排除。不是完整 SQL 解析器，够做白名单。"""
    refs = {m.group(1).lower() for m in _TABLE_REF_RE.finditer(sql)}
    ctes = {m.group(1).lower() for m in _CTE_RE.finditer(sql)}
    return refs - ctes


def _sql_sync(sql: str, allowed_tables: set[str] | None = None):
    s = (sql or "").strip()
    if not s:
        return {"error": "空的 SQL"}
    s = s.rstrip(";").strip()
    if ";" in s:
        return {"error": "一次只能执行一条 SQL（不能带分号分隔的多条语句）"}
    if not _SQL_ALLOWED_HEAD.match(s):
        return {"error": "只允许只读查询：SELECT / WITH / SHOW / EXPLAIN / VALUES / TABLE"}
    if allowed_tables is not None:
        refs = _sql_table_refs(s)
        bad = sorted(t for t in refs if t not in allowed_tables)
        if bad:
            return {"error": f"当前用户没有权限查询这些表: {', '.join(bad)}"}
    conn = _pg()
    try:
        conn.set_session(readonly=True, autocommit=True)
        cur = conn.cursor()
        cur.execute("SET statement_timeout = '10000'")
        cur.execute(s)
        if cur.description is None:
            return {"error": "这条语句没有返回结果"}
        cols = [d[0] for d in cur.description]
        rows = cur.fetchmany(MAX_ROWS + 1)
        truncated = len(rows) > MAX_ROWS
        rows = rows[:MAX_ROWS]
        return {
            "columns": cols,
            "rows": [[_jsonable(v) for v in r] for r in rows],
            "row_count": len(rows),
            "truncated": truncated,
        }
    except Exception as e:  # noqa: BLE001
        return {"error": f"{type(e).__name__}: {str(e).strip()[:400]}"}
    finally:
        conn.close()


@server.tool(
    name="v5_sql",
    description=(
        "对 V5 的 PostgreSQL 库执行只读 SQL（单条 SELECT/WITH，最长 10 秒，最多返回 100 行）。"
        "库里是 V5 的业务数据：68 张表（客户、合同、订单、发票、回款、项目、任务、缺陷、员工、考勤、薪酬、GPU 集群/用量/成本、"
        "训练任务、费用、预算、收入等）+ v5_chunks + entity_registry。表名和字段先用 v5_schema 查。"
        "例：SELECT customer_id, name, industry FROM customer LIMIT 5。聚合统计可以直接写 GROUP BY。"
    ),
)
async def v5_sql(ctx: Context, sql: str) -> str:
    uid, err = _verified_uid(ctx)
    if err:
        return _dumps({"error": err})
    allowed = await asyncio.to_thread(_allowed_tables, uid)
    if not allowed:
        return _dumps({"error": "当前用户没有数据权限（v5_user_permissions 未授权）"})
    return await _guarded(ctx, "v5_sql", _sql_sync, sql, allowed)


# ---------------- 表结构 ----------------

def _load_schema_json() -> dict:
    if not _schema_cache:
        try:
            data = json.loads(SCHEMA_JSON.read_text(encoding="utf-8"))
            _schema_cache.update(data if isinstance(data, dict) else {})
        except Exception as e:  # noqa: BLE001
            _schema_cache["__error__"] = f"{type(e).__name__}: {e}"
    return _schema_cache


def _short(v, n: int = 80):
    s = v if isinstance(v, str) else str(v)
    return s if len(s) <= n else s[:n] + "…"


def _schema_sync(table: str, keyword: str):
    data = _load_schema_json()
    if not table:
        names = [k for k in data if not k.startswith("__")]
        if keyword:
            kw = keyword.lower()
            names = [n for n in names if kw in n.lower()]
        out = []
        for n in names:
            ent = data.get(n) or {}
            if isinstance(ent, dict):
                out.append({"table": n, "rows": ent.get("rows"), "file": ent.get("file")})
            else:
                out.append({"table": n})
        return {
            "count": len(out),
            "tables": out,
            "note": "另有运行期表：v5_chunks（文档块+向量）、entity_registry（实体注册表）、entity_candidates、alias_evidence、alias_conflicts、inbox_messages、inbox_items、pipeline_runs、ontology_version",
        }
    if table in data and isinstance(data[table], dict):
        ent = data[table]
        cols = {}
        for cname, cinfo in (ent.get("columns") or {}).items():
            if isinstance(cinfo, dict):
                samples = cinfo.get("samples")
                if isinstance(samples, list):
                    samples = [_short(x, 60) for x in samples][:3]
                cols[cname] = {
                    "type": cinfo.get("type"),
                    "distinct": cinfo.get("distinct"),
                    "null_rate": cinfo.get("null_rate"),
                    "samples": samples,
                }
            else:
                cols[cname] = cinfo
        return {"table": table, "rows": ent.get("rows"), "file": ent.get("file"), "columns": cols}
    # 不在 schema.json 里：直接问 information_schema
    conn = _pg()
    try:
        cur = conn.cursor()
        cur.execute(
            "select column_name, data_type from information_schema.columns where table_schema='public' and table_name=%s order by ordinal_position",
            (table,),
        )
        rows = cur.fetchall()
        if not rows:
            return {"error": f"没有这张表: {table}"}
        return {"table": table, "columns": [{"name": c, "type": t} for c, t in rows]}
    finally:
        conn.close()


@server.tool(
    name="v5_schema",
    description=(
        "查看 V5 数据库的表结构。table 不传：列出全部 68 张业务表（表名、行数、来源文件）；"
        "传 keyword：按表名子串过滤；传 table：返回该表的字段（类型、唯一值数、空值率、样本值）。"
    ),
)
async def v5_schema(ctx: Context, table: str = "", keyword: str = "") -> str:
    return await _guarded(ctx, "v5_schema", _schema_sync, (table or "").strip(), (keyword or "").strip())


# ---------------- 实体注册表查找 ----------------

def _entity_sync(name: str):
    q = f"%{name.strip()}%"
    conn = _pg()
    try:
        cur = conn.cursor()
        cur.execute(
            "select id, type, name, source_table, status from entity_registry "
            "where name ilike %s or id ilike %s order by id limit 20",
            (q, q),
        )
        ents = [
            {"id": r[0], "type": r[1], "name": r[2], "source_table": r[3], "status": r[4]}
            for r in cur.fetchall()
        ]
        cur.execute(
            "select alias, node_id, type, method, score from alias_evidence "
            "where alias ilike %s order by score desc limit 10",
            (q,),
        )
        aliases = [
            {"alias": r[0], "node_id": r[1], "type": r[2], "method": r[3], "score": _jsonable(r[4])}
            for r in cur.fetchall()
        ]
        return {"entities": ents, "alias_evidence": aliases}
    finally:
        conn.close()


@server.tool(
    name="v5_inbox_add",
    description=(
        "把用户明确要求「记一下 / 补充进知识库」的零散信息写进 V5 的 inbox（marked=true 入队）。"
        "后台会在大约十几秒内自动切块、向量化并更新关键词索引（ingest job），之后 v5_search 就能检索到。"
        "只在用户明确要求记录时调用；同一段文字重复提交会按内容 hash 去重。"
        "参数：text 必填（要被记住的话，≤4000 字）；permission: internal（默认）/ sales / rd / admin / hr，"
        "只能写当前账号有权限的范围；entities 可选（提到的实体名列表，注册表里没有的会进候选）；"
        "occurred_at 可选（ISO 时间，比如 2026-12-17）。"
    ),
)
async def v5_inbox_add(
    ctx: Context,
    text: str,
    permission: str = "internal",
    entities: list[str] | None = None,
    occurred_at: str | None = None,
) -> str:
    if not text or not text.strip():
        return _dumps({"error": "text 不能为空"})
    if len(text) > 4000:
        return _dumps({"error": "text 太长（上限 4000 字），请压缩成一条要点再记"})
    uid, err = _verified_uid(ctx)
    if err:
        return _dumps({"error": err})
    scopes = await asyncio.to_thread(_user_scopes, uid)
    if not scopes:
        return _dumps({"error": "当前用户没有数据权限（v5_user_permissions 未授权）"})
    perm = (permission or "internal").strip().lower()
    if perm not in scopes:
        return _dumps({"error": f"当前账号没有写入 {perm} 权限范围的权限（可用: {', '.join(scopes)}）"})

    def _do():
        import ingest_jobs

        return ingest_jobs.enqueue_inbox(
            text, source="agent", permission=perm, entities=entities or [], occurred_at=occurred_at
        )

    return await _guarded(ctx, "v5_inbox_add", _do)


@server.tool(
    name="v5_entity_lookup",
    description=(
        "在 V5 的实体注册表里按名字/编号模糊查实体（实体 id、类型、来源表）以及别名证据。"
        "拿到实体 id 后，可在 Kùzu 图里用 _key 找到对应的节点再查关系。"
    ),
)
async def v5_entity_lookup(ctx: Context, name: str) -> str:
    if not name or not name.strip():
        return _dumps({"error": "name 不能为空"})
    return await _guarded(ctx, "v5_entity_lookup", _entity_sync, name)


# ---------------- Kùzu 图 ----------------

_KUZU_WRITE = re.compile(
    r"(?is)\b(CREATE|MERGE|DELETE|DETACH|SET|COPY|LOAD|ATTACH|INSTALL|EXPORT|IMPORT|"
    r"BEGIN|COMMIT|ROLLBACK|CHECKPOINT|ALTER|DROP|TRUNCATE)\b"
)
_IDENT = re.compile(r"^[A-Za-z_][A-Za-z0-9_]*$")


def _kuzu_connect():
    import kuzu

    db = kuzu.Database(str(GRAPH), read_only=True)
    conn = kuzu.Connection(db)
    return db, conn


def _kuzu_query_sync(cypher: str):
    s = (cypher or "").strip()
    if not s:
        return {"error": "空的 Cypher"}
    if _KUZU_WRITE.search(s):
        return {"error": "只允许只读 Cypher 查询（MATCH / WITH / RETURN / CALL 查询类）"}
    with _kuzu_lock:
        try:
            db, conn = _kuzu_connect()
        except Exception as e:  # noqa: BLE001
            return {"error": f"打不开 Kùzu 图（可能被别的进程占用）: {type(e).__name__}: {str(e)[:200]}"}
        try:
            res = conn.execute(s)
            cols = res.get_column_names()
            rows = []
            while res.has_next() and len(rows) <= MAX_ROWS:
                rows.append(res.get_next())
            truncated = len(rows) > MAX_ROWS
            rows = rows[:MAX_ROWS]
            return {
                "columns": cols,
                "rows": [[_jsonable(v) for v in r] for r in rows],
                "row_count": len(rows),
                "truncated": truncated,
            }
        except Exception as e:  # noqa: BLE001
            return {"error": f"{type(e).__name__}: {str(e).strip()[:400]}"}
        finally:
            try:
                conn.close()
            except Exception:  # noqa: BLE001
                pass
            try:
                db.close()
            except Exception:  # noqa: BLE001
                pass


@server.tool(
    name="kuzu_query",
    description=(
        "在 V5 的 Kùzu 图（20,514 个节点 / 41,093 条边；40 种节点表、39 种关系表）上执行只读 Cypher，"
        "最多返回 100 行。只允许学习型查询（MATCH / WITH / RETURN / CALL show_tables 等），写操作会被拒绝。"
        "节点的主键属性名是 _key（比如 MATCH (c:customer) WHERE c._key = 'CUS-0001' RETURN c），"
        "关系用 (a)-[r:rel_xxx]->(b) 形式；关系名和节点属性先看 kuzu_schema。"
        "例：MATCH (e:employee)-[r:rel_employee_department]->(d:department) RETURN e.name, d.name LIMIT 20"
    ),
)
async def kuzu_query(ctx: Context, cypher: str) -> str:
    return await _guarded(ctx, "kuzu_query", _kuzu_query_sync, cypher)


def _kuzu_schema_sync(table: str, keyword: str):
    with _kuzu_lock:
        try:
            db, conn = _kuzu_connect()
        except Exception as e:  # noqa: BLE001
            return {"error": f"打不开 Kùzu 图（可能被别的进程占用）: {type(e).__name__}: {str(e)[:200]}"}
        try:
            res = conn.execute("CALL show_tables() RETURN *")
            tables = []
            while res.has_next():
                row = res.get_next()
                tables.append({"name": row[1], "type": row[2]})
            if not table:
                out = tables
                if keyword:
                    kw = keyword.lower()
                    out = [t for t in out if kw in t["name"].lower()]
                return {"count": len(out), "tables": out}
            if not _IDENT.match(table):
                return {"error": "table 名不合法"}
            kind = next((t["type"] for t in tables if t["name"] == table), None)
            if kind is None:
                return {"error": f"没有这张表: {table}"}
            res = conn.execute(f"CALL table_info('{table}') RETURN *")
            cols = []
            while res.has_next():
                row = res.get_next()
                cols.append({"name": row[1], "type": row[2], "primary_key": row[4]})
            out = {"table": table, "kind": kind, "columns": cols}
            if kind == "REL":
                res = conn.execute(f"CALL show_connection('{table}') RETURN *")
                conns = []
                while res.has_next():
                    conns.append([str(x) for x in res.get_next()][:2])
                out["connections"] = conns  # [source table, destination table]
            return out
        except Exception as e:  # noqa: BLE001
            return {"error": f"{type(e).__name__}: {str(e).strip()[:400]}"}
        finally:
            try:
                conn.close()
            except Exception:  # noqa: BLE001
                pass
            try:
                db.close()
            except Exception:  # noqa: BLE001
                pass


@server.tool(
    name="kuzu_schema",
    description=(
        "查看 V5 的 Kùzu 图结构。不传 table：列出所有节点表和关系表（name、type：NODE/REL），可用 keyword 过滤；"
        "传 table：返回该表的属性列（名称、类型、是否主键）；关系表还会返回从哪张表连到哪张表。"
    ),
)
async def kuzu_schema(ctx: Context, table: str = "", keyword: str = "") -> str:
    return await _guarded(ctx, "kuzu_schema", _kuzu_schema_sync, (table or "").strip(), (keyword or "").strip())


# ---------------- 鉴权 + 启动 ----------------

class _TokenGuard:
    """ASGI wrapper: every request must carry X-V5-Token (constant-time compare)."""

    def __init__(self, app, token: str):
        self.app = app
        self.token = token.encode("utf-8")

    async def __call__(self, scope, receive, send):
        if scope.get("type") == "http":
            hdrs = {k.lower(): v for k, v in scope.get("headers", [])}
            got = hdrs.get(b"x-v5-token", b"")
            if not hmac.compare_digest(got, self.token):
                from starlette.responses import JSONResponse

                resp = JSONResponse({"detail": "unauthorized"}, status_code=401)
                await resp(scope, receive, send)
                return
        await self.app(scope, receive, send)


def _load_token() -> str:
    t = os.environ.get("V5_MCP_TOKEN")
    if t and t.strip():
        return t.strip()
    p = os.environ.get("V5_MCP_TOKEN_FILE")
    path = Path(p) if p else Path.home() / ".v5_mcp_token"
    if path.exists():
        t = path.read_text(encoding="utf-8").strip()
        if t:
            return t
    raise SystemExit(f"缺少 token：设 V5_MCP_TOKEN，或在 {path} 写一行 token")


@server.custom_route("/health", methods=["GET"])
async def health(request):
    from starlette.responses import JSONResponse

    return JSONResponse({"status": "ok", "service": "v5-data"})


def _ingest_loop() -> None:
    """后台扫 ingest_jobs：入队 → 4_inbox → 新块向量化 → 关键词索引。"""
    try:
        import ingest_jobs
    except Exception as e:  # noqa: BLE001
        print("[ingest] worker import failed:", e, flush=True)
        return
    while True:
        try:
            res = ingest_jobs.process_one()
            if res:
                print("[ingest]", _dumps(res), flush=True)
        except Exception as e:  # noqa: BLE001
            print("[ingest] error", type(e).__name__, str(e)[:200], flush=True)
        time.sleep(3)


def main() -> None:
    token = _load_token()
    try:
        ensure_permission_model()
    except Exception as e:  # noqa: BLE001
        print("[perm] init failed:", type(e).__name__, str(e)[:200], flush=True)
    threading.Thread(target=_ingest_loop, daemon=True, name="v5-ingest-worker").start()
    app = server.streamable_http_app(
        streamable_http_path="/mcp",
        transport_security=TransportSecuritySettings(enable_dns_rebinding_protection=False),
    )
    import uvicorn

    uvicorn.run(_TokenGuard(app, token), host=HOST, port=PORT, log_level="info", lifespan="on")


if __name__ == "__main__":
    main()
