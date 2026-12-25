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
    V5_MCP_HOST（默认 127.0.0.1——只在误填时才会绑公网；要跨机/容器访问显式设）、
    V5_MCP_PORT（默认 8771）、V5_MCP_TOKEN_FILE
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
from collections import OrderedDict, defaultdict, deque
from datetime import date, datetime, time as dtime, timezone
from decimal import Decimal
from pathlib import Path
from typing import Annotated, Any
from pydantic import Field

HERE = Path(__file__).resolve().parent
ROOT = HERE.parent
if str(HERE) not in sys.path:
    sys.path.insert(0, str(HERE))
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

try:
    import common as _common

    _common.load_env()
except Exception:  # noqa: BLE001
    pass
GRAPH = Path(os.environ.get("V5_GRAPH_PATH") or "v5_export/kuzu/v5.kuzu")
HOST = os.environ.get("V5_MCP_HOST", "127.0.0.1")
PORT = int(os.environ.get("V5_MCP_PORT", "8771"))
MAX_ROWS = 100
ROLES = {"boss", "admin", "sales", "pm", "rd"}

_kuzu_lock = threading.Lock()
_KUZU_LOCK_WAIT = 8.0
_DB_TABLES_CACHE: tuple[float, set[str]] | None = None

# 查询结果缓存（LRU）：把「同一问题反复问」挡在嵌入/SQL/精排前面。
# key 必须含 scopes 和 dataset —— 权限/数据域不同绝不能共享结果。TTL 90s（数据或授权改动最迟 90s 生效）。
_SEARCH_CACHE_TTL = float(os.environ.get("V5_SEARCH_CACHE_TTL", "90"))
_SEARCH_CACHE_MAX = int(os.environ.get("V5_SEARCH_CACHE_MAX", "256"))
_SEARCH_CACHE: "OrderedDict[tuple, tuple[float, list]]" = OrderedDict()
_SEARCH_CACHE_LOCK = threading.Lock()


def _search_cache_get(key):
    now = time.time()
    with _SEARCH_CACHE_LOCK:
        hit = _SEARCH_CACHE.get(key)
        if hit is None:
            return None
        if hit[0] <= now:
            _SEARCH_CACHE.pop(key, None)
            return None
        _SEARCH_CACHE.move_to_end(key)
        return hit[1]


def _search_cache_put(key, value) -> None:
    now = time.time()
    with _SEARCH_CACHE_LOCK:
        _SEARCH_CACHE[key] = (now + _SEARCH_CACHE_TTL, value)
        _SEARCH_CACHE.move_to_end(key)
        while len(_SEARCH_CACHE) > _SEARCH_CACHE_MAX:
            _SEARCH_CACHE.popitem(last=False)


def _search_cache_clear() -> None:
    """主动清检索结果缓存（inbox 写入后 / 数据重建后）。"""
    with _SEARCH_CACHE_LOCK:
        _SEARCH_CACHE.clear()

from mcp.server.mcpserver import Context, MCPServer
from mcp.server.streamable_http import TransportSecuritySettings

server = MCPServer(
    name="v5-data",
    instructions=(
        "V5 知识图谱数据（只读）。V5 自己的 PostgreSQL 库和 Kùzu 图。"
        "问文档/制度/会议/事故复盘/合同条款：规则/条款/编号/原文类先用 v5_search(mode=\"grep\") 直接搜原文件（文件+行号）；概念问法用默认混合检索；"
        "问统计、明细、金额、人员等表格数据，先用 describe（传 table 看字段）查结构，再用 v5_sql 写只读 SQL（PostgreSQL 语法）；"
        "问实体关系、上下游、路径、实体邻居，先用 describe(scope=\"graph\", table=...) 看图结构，再用 kuzu_query 写只读 Cypher。"
        "拿不准实体叫什么先用 resolve_entity 认实体。"
        "另有结构化工具：describe（目录/表字段/图结构）、metric_query（白名单指标）、link_query（受控多跳）、"
        "table_query（单表明细与聚合）、verify / compare / assess（核验与对照）、entity_facts（图谱事实/全量档案）。"
        "权限由系统按当前登录用户自动过滤，工具参数里没有角色。所有工具都只读。"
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
    # 同学版智能体工具
    "describe": 30, "ask_kg": 60, "ask": 60, "find_rows": 60, "aggregate": 60,
    "profile": 60, "compare": 30, "verify": 30, "assess": 30,
    "semantic_query": 60, "link_query": 60, "resolve_entity": 60,
    "table_query": 60, "metric_query": 60, "entity_facts": 60,
}
_DEFAULT_RATE_LIMIT = 60
_CONCURRENCY_LIMIT = 4
_GLOBAL_CONCURRENCY_LIMIT = int(os.environ.get("V5_GLOBAL_CONCURRENCY", "6"))   # 全服务在途工具调用总上限
_GUARD_ACTIVE_GLOBAL = 0
_BREAKER_THRESHOLD = 3
_BREAKER_COOLDOWN = 20.0
_TOOL_TIMEOUT = {
    "v5_search": 75.0, "v5_sql": 15.0, "v5_schema": 8.0,
    "v5_entity_lookup": 10.0, "kuzu_query": 15.0, "kuzu_schema": 8.0,
    "v5_inbox_add": 15.0,
    # 同学版智能体工具
    "describe": 15.0, "ask_kg": 12.0, "ask": 15.0, "find_rows": 12.0, "aggregate": 12.0,
    "profile": 15.0, "compare": 20.0, "verify": 20.0, "assess": 25.0,
    "semantic_query": 20.0, "link_query": 20.0, "resolve_entity": 10.0,
    "table_query": 20.0, "metric_query": 20.0, "entity_facts": 20.0,
}
_DEFAULT_TIMEOUT = 20.0
AUDIT_LOG = ROOT / "data" / "v5" / "logs" / "tool_audit.jsonl"

_GUARD_LOCK = threading.Lock()
_GUARD_CALLS: dict[tuple[str, str], deque] = defaultdict(deque)
_GUARD_ACTIVE: dict[tuple[str, str], int] = defaultdict(int)
_GUARD_BREAKER: dict[str, tuple[int, float]] = {}
_AUDIT_LOCK = threading.Lock()
_ROLES_REBUILD_LOCK = threading.Lock()


def _guard_begin(uid: str, tool: str) -> str | None:
    global _GUARD_ACTIVE_GLOBAL
    now = time.monotonic()
    with _GUARD_LOCK:
        fails, open_until = _GUARD_BREAKER.get(tool, (0, 0.0))
        if open_until > now:
            return f"工具 {tool} 暂时不可用（后端连接异常），约 {int(open_until - now) + 1} 秒后再试"
        if _GUARD_ACTIVE_GLOBAL >= _GLOBAL_CONCURRENCY_LIMIT:
            return f"服务正忙：在途工具调用已达上限（{_GLOBAL_CONCURRENCY_LIMIT} 个），请稍后再试"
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
        _GUARD_ACTIVE_GLOBAL += 1
    return None


def _guard_end(uid: str, tool: str, *, infra: bool) -> None:
    global _GUARD_ACTIVE_GLOBAL
    with _GUARD_LOCK:
        _GUARD_ACTIVE_GLOBAL = max(0, _GUARD_ACTIVE_GLOBAL - 1)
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


def _ctx_request_id(ctx) -> str:
    """体验层传进来的 requestId（X-V5-Request 头），用于把审计和一次问答对上账。"""
    try:
        hdrs = {str(k).lower(): str(v) for k, v in (ctx.headers or {}).items()}
        return hdrs.get("x-v5-request", "").strip()[:80]
    except Exception:  # noqa: BLE001
        return ""


def _record_audit(uid: str, tool: str, ms: int, status: str, detail: str, request_id: str = "") -> None:
    try:
        line = {
            "ts": datetime.now(timezone.utc).isoformat(timespec="milliseconds"),
            "uid": uid, "tool": tool, "ms": ms, "status": status, "detail": detail[:200],
        }
        if request_id:
            line["requestId"] = request_id
        with _AUDIT_LOCK:
            AUDIT_LOG.parent.mkdir(parents=True, exist_ok=True)
            try:
                if AUDIT_LOG.exists() and AUDIT_LOG.stat().st_size > 20 * 1024 * 1024:
                    bak = AUDIT_LOG.with_name(AUDIT_LOG.name + ".1")
                    if bak.exists():
                        bak.unlink()
                    AUDIT_LOG.rename(bak)
            except Exception:  # noqa: BLE001
                pass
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


async def _guarded(ctx, tool: str, fn, *args, preview: str = ""):
    """统一护栏：先限流/并发/熔断，再在独立线程里限时执行，记审计日志。"""
    uid = _ctx_uid(ctx)
    rid = _ctx_request_id(ctx)
    blocked = _guard_begin(uid, tool)
    if blocked:
        _record_audit(uid, tool, 0, "blocked", blocked, rid)
        return _dumps({"error": blocked})
    t0 = time.monotonic()
    timeout = _TOOL_TIMEOUT.get(tool, _DEFAULT_TIMEOUT)
    arg_preview = preview or (str(args[0])[:120] if args and isinstance(args[0], str) else "")
    try:
        out = await asyncio.wait_for(asyncio.to_thread(fn, *args), timeout=timeout)
    except asyncio.TimeoutError:
        _guard_end(uid, tool, infra=True)
        msg = f"工具 {tool} 超时（{timeout:.0f} 秒内没返回），请稍后重试或换别的工具"
        _record_audit(uid, tool, int((time.monotonic() - t0) * 1000), "timeout", msg, rid)
        return _dumps({"error": msg})
    except Exception as e:  # noqa: BLE001
        _guard_end(uid, tool, infra=True)
        msg = f"{type(e).__name__}: {str(e)[:300]}"
        _record_audit(uid, tool, int((time.monotonic() - t0) * 1000), "exception", msg, rid)
        return _dumps({"error": msg})
    ms = int((time.monotonic() - t0) * 1000)
    err = _err_text(out)
    _guard_end(uid, tool, infra=bool(err and _is_infra_error(err)))
    _record_audit(uid, tool, ms, "error" if err else "ok", err or arg_preview, rid)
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
        scopes = [r[0] for r in cur.fetchall()]
        if scopes:
            # 作者自己的 inbox 块（permission='inbox:<uid>'）只看得到自己的
            scopes = sorted(set(scopes) | {f"inbox:{uid}"})
        return scopes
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


# ---------------- 真实企业数据域（独立库 v5_real，与模拟库完全隔离） ----------------
# 真实域账号（v5_real.real_user_permissions 有 data:real）只能查 real_employee / real_department /
# real_documents 和 real_chunks（经 v5_search），不暴露任何模拟库的表 / 指标 / 图谱。

REAL_DB = os.environ.get("V5_REAL_PG_DB", "v5_real")
_REAL_TABLES = {"real_employee", "real_department", "real_documents"}
_REAL_ROLE = "v5_real_ro"
_REAL_GRANT_CACHE: dict[str, tuple[float, bool]] = {}
_REAL_ROLE_READY = False
_REAL_ROLE_LOCK = threading.Lock()


def _real_pg():
    import psycopg2

    kw = {
        "dbname": REAL_DB,
        "user": os.environ.get("V5_REAL_PG_USER", "postgres"),
        "host": os.environ.get("V5_PG_HOST", "127.0.0.1"),
        "port": int(os.environ.get("V5_PG_PORT", "5432")),
        "connect_timeout": 5,
    }
    pwd = os.environ.get("V5_PG_PASSWORD")
    if pwd:
        kw["password"] = pwd
    return psycopg2.connect(**kw)


def _is_real(uid: str) -> bool:
    """账号是否为真实企业域（v5_real 独立授权 data:real 且账号 active）。30s 缓存。"""
    uid = str(uid or "").strip()
    if not uid:
        return False
    now = time.time()
    with _GUARD_LOCK:
        hit = _REAL_GRANT_CACHE.get(uid)
        if hit and now - hit[0] < 30.0:
            return hit[1]
    ok = False
    try:
        conn = _real_pg()
        try:
            with conn.cursor() as cur:
                cur.execute(
                    "SELECT 1 FROM real_user_permissions p JOIN real_accounts a ON a.uid = p.uid "
                    "WHERE p.uid = %s AND p.perm = 'data:real' AND a.status = 'active' LIMIT 1",
                    (uid,),
                )
                ok = cur.fetchone() is not None
        finally:
            conn.close()
    except Exception:  # noqa: BLE001
        ok = False
    with _GUARD_LOCK:
        _REAL_GRANT_CACHE[uid] = (now, ok)
    return ok


def _real_block(tool: str) -> str:
    return _dumps({"error": (
        f"真实企业数据域未接入工具 {tool}：真实域与模拟域隔离，"
        "请改用 v5_search(dataset='real')、v5_sql 或 table_query 查询 real_employee / real_department / real_documents"
    )})


async def _real_guard(ctx, tool: str) -> str | None:
    """真实域账号调模拟域工具时直接返回隔离提示（返回 None 表示放行）。"""
    uid, err = _verified_uid(ctx)
    if err:
        return _dumps({"error": err})
    if await asyncio.to_thread(_is_real, uid):
        return _real_block(tool)
    return None


def ensure_real_sql_role() -> None:
    """v5_real 只读低权限角色：只授 real_employee / real_department / real_documents 的 SELECT。"""
    global _REAL_ROLE_READY
    if _REAL_ROLE_READY:
        return
    with _REAL_ROLE_LOCK:
        if _REAL_ROLE_READY:
            return
        conn = _real_pg()
        try:
            conn.autocommit = True
            with conn.cursor() as cur:
                cur.execute(
                    "DO $$ BEGIN IF NOT EXISTS (SELECT FROM pg_roles WHERE rolname='v5_real_ro') "
                    "THEN CREATE ROLE v5_real_ro NOLOGIN; END IF; END $$;"
                )
                cur.execute("GRANT SELECT ON TABLE real_employee, real_department, real_documents TO v5_real_ro")
            _REAL_ROLE_READY = True
        finally:
            conn.close()


def _real_search_sync(query: str, uid: str, k: int, mode: str, rerank: str = "auto"):
    """真实域检索走 retrieval.real_v5 → 共用 retrieve_v5（独立库 real_chunks，含 rerank / 文档配额）。"""
    try:
        from retrieval import real_v5 as R  # noqa: PLC0415

        return R.search(query, uid, k=int(k), mode=mode, rerank=rerank)
    except PermissionError as e:
        return {"error": str(e)}
    except Exception as e:  # noqa: BLE001
        return {"error": f"真实域检索失败（{type(e).__name__}）: {str(e)[:200]}"}


def _real_describe_sync(scope: str, table: str, keyword: str, page: int, page_size: int, include_docs: bool):
    sc = str(scope or "all").strip().lower()
    if sc == "graph":
        return {"error": "真实企业数据域没有接入模拟图谱工具；可用 v5_search(dataset='real') 查制度/组织文档"}
    tb = str(table or "").strip()
    kw = str(keyword or "").strip().lower()
    conn = _real_pg()
    try:
        with conn.cursor() as cur:
            cur.execute(
                "SELECT table_name, column_name, data_type FROM information_schema.columns "
                "WHERE table_schema='public' AND table_name = ANY(%s) ORDER BY table_name, ordinal_position",
                (list(_REAL_TABLES),),
            )
            cols: dict[str, list[dict]] = {}
            for t, c, d in cur.fetchall():
                cols.setdefault(t, []).append({"name": c, "type": d})
            names = sorted(cols)
            if kw:
                names = [n for n in names if kw in n.lower()]
            if tb:
                if tb not in _REAL_TABLES:
                    return {"error": f"真实企业数据域没有表 {tb}；可用表：{', '.join(sorted(_REAL_TABLES))}"}
                return {"domain": "real", "database": REAL_DB, "table": tb, "columns": cols.get(tb, [])}
            out: dict[str, Any] = {
                "domain": "real",
                "database": REAL_DB,
                "base_tables": names,
                "tables": {"base_tables": names, "columns": {n: cols[n] for n in names}},
                "metrics": [],
                "semantic_metrics": [],
                "note": "真实企业独立库 v5_real：只有 real_employee / real_department / real_documents 表；"
                        "没有模拟指标/图谱；统计用 v5_sql 直接查表，制度/组织文档用 v5_search(dataset='real')。",
            }
            if include_docs:
                pg = max(1, int(page or 1))
                ps = max(1, min(int(page_size or 20), 100))
                cur.execute("SELECT count(*) FROM real_documents")
                total = int(cur.fetchone()[0])
                cur.execute(
                    "SELECT doc_id, title, category, source_file, permission FROM real_documents "
                    "ORDER BY doc_id LIMIT %s OFFSET %s",
                    (ps, (pg - 1) * ps),
                )
                docs = [
                    {"doc_id": r[0], "title": r[1], "category": r[2], "source_file": r[3], "permission": r[4]}
                    for r in cur.fetchall()
                ]
                out.update({"docs_visible": len(docs), "docs_visible_total": total, "docs": docs})
            return out
    finally:
        conn.close()


def _real_sql_sync(sql: str):
    s = (sql or "").strip().rstrip(";").strip()
    if not s:
        return {"error": "空的 SQL"}
    if ";" in s:
        return {"error": "一次只能执行一条 SQL（不能带分号分隔的多条语句）"}
    if not _SQL_ALLOWED_HEAD.match(s):
        return {"error": "只允许只读查询：SELECT / WITH / SHOW / EXPLAIN / VALUES / TABLE"}
    refs = _sql_table_refs(s)
    if not refs:
        return {"error": "真实域只读 SQL 必须查询白名单表：real_employee、real_department、real_documents"}
    bad = sorted(t for t in refs if t not in _REAL_TABLES)
    if bad:
        return {"error": f"真实企业数据域只允许查 real_employee / real_department / real_documents，"
                         f"禁止查询：{', '.join(bad)}"}
    try:
        ensure_real_sql_role()
    except Exception as e:  # noqa: BLE001
        return {"error": f"真实域只读角色初始化失败：{type(e).__name__}: {str(e)[:160]}"}
    conn = _real_pg()
    try:
        conn.set_session(readonly=True, autocommit=False)
        cur = conn.cursor()
        cur.execute(f'SET LOCAL ROLE "{_REAL_ROLE}"')
        cur.execute("SET LOCAL statement_timeout = '10000'")
        cur.execute(s)
        if cur.description is None:
            conn.rollback()
            return {"error": "这条语句没有返回结果"}
        cols = [d[0] for d in cur.description]
        rows = cur.fetchmany(MAX_ROWS + 1)
        truncated = len(rows) > MAX_ROWS
        rows = rows[:MAX_ROWS]
        conn.rollback()
        return {
            "columns": cols,
            "rows": [[_jsonable(v) for v in r] for r in rows],
            "row_count": len(rows),
            "truncated": truncated,
            "domain": "real",
        }
    except Exception as e:  # noqa: BLE001
        try:
            conn.rollback()
        except Exception:  # noqa: BLE001
            pass
        msg = str(e).strip()[:400]
        if "permission denied" in msg.lower():
            return {"error": f"当前账号没有权限查询这些表或执行该语句：{msg}"}
        return {"error": f"{type(e).__name__}: {msg}"}
    finally:
        conn.close()


def _real_table_query_sync(table: str, where, columns, group_by, op: str, column: str, limit: int):
    t = str(table or "").strip()
    if t not in _REAL_TABLES:
        return {"error": f"真实域 table_query 只支持 {', '.join(sorted(_REAL_TABLES))}；{t or '空表名'} 不可用"}
    if not _IDENT.match(t):
        return {"error": "table 名不合法"}
    conn = _real_pg()
    try:
        with conn.cursor() as cur:
            cur.execute(
                "SELECT column_name FROM information_schema.columns WHERE table_schema='public' AND table_name=%s",
                (t,),
            )
            valid = [r[0] for r in cur.fetchall()]
    finally:
        conn.close()

    def _chk(c) -> str:
        c = str(c or "").strip()
        if c not in valid:
            raise ValueError(f"表 {t} 没有列 {c or '（空）'}；可用列：{', '.join(valid)}")
        return c

    try:
        from psycopg2 import sql as pgsql  # noqa: PLC0415

        wh = where if isinstance(where, dict) else {}
        wh_items = [(str(k), v) for k, v in wh.items()]
        for k, _ in wh_items:
            _chk(k)
        lim = max(1, min(int(limit or 20), 50))
        opv = str(op or "").strip().lower()
        params: list[Any] = []
        if opv:
            if opv not in ("count", "sum", "avg", "min", "max"):
                return {"error": f"不支持的聚合运算：{opv}（可用 count/sum/avg/min/max）"}
            gcols = [_chk(c) for c in (group_by or [])][:2]
            sel = [pgsql.SQL("{}").format(pgsql.Identifier(c)) for c in gcols]
            if opv == "count" and not str(column or "").strip():
                agg = pgsql.SQL("count(*)")
                alias = "count"
            else:
                col = _chk(column)
                agg = pgsql.SQL(f"{opv}({{}})").format(pgsql.Identifier(col))
                alias = f"{opv}_{col}"
            sel.append(pgsql.SQL("{} AS {}").format(agg, pgsql.Identifier(alias)))
            q = pgsql.SQL("SELECT {} FROM {}").format(pgsql.SQL(", ").join(sel), pgsql.Identifier(t))
            if wh_items:
                q = q + pgsql.SQL(" WHERE ") + pgsql.SQL(" AND ").join(
                    pgsql.SQL("{} = %s").format(pgsql.Identifier(k)) for k, _ in wh_items
                )
                params.extend(v for _, v in wh_items)
            if gcols:
                q = q + pgsql.SQL(" GROUP BY ") + pgsql.SQL(", ").join(pgsql.Identifier(c) for c in gcols)
                q = q + pgsql.SQL(" ORDER BY {} DESC").format(pgsql.Identifier(alias))
            q = q + pgsql.SQL(" LIMIT %s")
            params.append(lim)
            cols_out = gcols + [alias]
            title = f"{t} {opv} 分组" if gcols else f"{t} {opv}"
        else:
            ccols = [_chk(c) for c in (columns or [])] or valid
            q = pgsql.SQL("SELECT {} FROM {}").format(
                pgsql.SQL(", ").join(pgsql.Identifier(c) for c in ccols), pgsql.Identifier(t)
            )
            if wh_items:
                q = q + pgsql.SQL(" WHERE ") + pgsql.SQL(" AND ").join(
                    pgsql.SQL("{} = %s").format(pgsql.Identifier(k)) for k, _ in wh_items
                )
                params.extend(v for _, v in wh_items)
            q = q + pgsql.SQL(" LIMIT %s")
            params.append(lim)
            cols_out = ccols
            title = f"{t} 明细"
    except ValueError as e:
        return {"error": str(e)}

    try:
        ensure_real_sql_role()
        conn = _real_pg()
        try:
            conn.set_session(readonly=True, autocommit=False)
            with conn.cursor() as cur:
                cur.execute(f'SET LOCAL ROLE "{_REAL_ROLE}"')
                cur.execute("SET LOCAL statement_timeout = '5000'")
                cur.execute(q, params)
                rows = cur.fetchmany(lim)
            conn.rollback()
        finally:
            conn.close()
    except Exception as e:  # noqa: BLE001
        return {"error": f"{type(e).__name__}: {str(e)[:300]}"}

    json_rows = [[_jsonable(v) for v in r] for r in rows]
    return {
        "tool": "table_query",
        "title": title,
        "source": f"PostgreSQL {REAL_DB}",
        "table": {"columns": cols_out, "rows": json_rows, "title": title},
        "rows": [dict(zip(cols_out, r)) for r in json_rows],
        "n": len(json_rows),
        "domain": "real",
    }


# ---------------- 当前用户的检索策略 actor（权限包 → 同学 retrieval 模块的角色配置） ----------------

_ACTOR_CACHE: dict[str, tuple[float, dict | None]] = {}
_ACTOR_CACHE_TTL = 30.0


def _actor_for(uid: str):
    """当前用户的检索策略（权限包 → role / tables / scopes / 图类型 / 员工绑定）；没授权返回 None。
    30 秒 TTL 缓存：一次问答里多个工具调用不重复查权限表；改授权后最多 30 秒生效。"""
    now = time.time()
    with _GUARD_LOCK:
        hit = _ACTOR_CACHE.get(uid)
        if hit and now - hit[0] < _ACTOR_CACHE_TTL:
            return hit[1]
    from retrieval.actor import build_actor

    a = build_actor(uid)
    with _GUARD_LOCK:
        _ACTOR_CACHE[uid] = (now, a)
    return a


def _call_in_actor(fn, actor, args: tuple, kwargs: dict):
    """在工作线程里绑定 actor 上下文后执行 retrieval 的检索函数。"""
    from retrieval import policy

    token = policy.set_actor(actor)
    try:
        return fn(*args, **kwargs)
    finally:
        policy.reset_actor(token)


async def _actor_from_ctx(ctx):
    uid, err = _verified_uid(ctx)
    if err:
        return None, _dumps({"error": err})
    actor = await asyncio.to_thread(_actor_for, uid)
    if not actor or not actor.get("scopes"):
        return None, _dumps({"error": "当前用户没有数据权限（v5_user_permissions 未授权）"})
    return actor, None


async def _run_agent_tool(ctx, tool: str, fn, actor, *args, preview: str = "", **kwargs) -> str:
    return await _guarded(ctx, tool, _call_in_actor, fn, actor, args, kwargs, preview=preview)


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


def _pg_kwargs() -> dict:
    """v5 PG 连接参数（V5_PG_* 环境变量可改；默认本机 v5 库 postgres）。"""
    kw = {
        "dbname": os.environ.get("V5_PG_DB", "v5"),
        "user": os.environ.get("V5_PG_USER", "postgres"),
        "host": os.environ.get("V5_PG_HOST", "127.0.0.1"),
        "port": int(os.environ.get("V5_PG_PORT", "5432")),
    }
    pwd = os.environ.get("V5_PG_PASSWORD")
    if pwd:
        kw["password"] = pwd
    return kw


_PG_POOL = None
_PG_POOL_LOCK = threading.Lock()


class _PooledConn:
    """池里借出来的连接：属性/方法透传给真连接；close() 先 rollback 再还池。"""
    __slots__ = ("_pool", "_raw")

    def __init__(self, pool, raw):
        self._pool = pool
        self._raw = raw

    def __getattr__(self, name):
        return getattr(self._raw, name)

    def __setattr__(self, name, value):
        # 像 conn.autocommit = True 这种赋值要落到真连接上（不是落到包装对象）
        if name in ("_pool", "_raw"):
            object.__setattr__(self, name, value)
        else:
            setattr(self._raw, name, value)

    def close(self):
        raw, self._raw = self._raw, None
        if raw is None:
            return
        try:
            raw.rollback()
            if raw.autocommit:
                raw.autocommit = False
        except Exception:  # noqa: BLE001
            pass
        try:
            self._pool.putconn(raw)
        except Exception:  # noqa: BLE001
            try:
                raw.close()
            except Exception:  # noqa: BLE001
                pass

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        self.close()


def _pg():
    """内部查询用的连接（池：ThreadedConnectionPool，最多 V5_PG_POOL_MAX=12）。close() = 还池。
    池满时退回现开一条直连（跟原来一样，不挡人）。"""
    global _PG_POOL
    import psycopg2
    kw = _pg_kwargs()
    if _PG_POOL is None:
        with _PG_POOL_LOCK:
            if _PG_POOL is None:
                import psycopg2.pool as _pgpool
                _PG_POOL = _pgpool.ThreadedConnectionPool(
                    1, int(os.environ.get("V5_PG_POOL_MAX", "12")),
                    connect_timeout=5, options="-c statement_timeout=15000", **kw)
    try:
        raw = _PG_POOL.getconn()
        if raw.closed:
            _PG_POOL.putconn(raw, close=True)
            raw = _PG_POOL.getconn()
        return _PooledConn(_PG_POOL, raw)
    except Exception:  # noqa: BLE001 — 池满或拿不到：现开一条
        return psycopg2.connect(connect_timeout=5, options="-c statement_timeout=15000", **kw)


def _pg_tool():
    """v5_sql 专用连接：低权限登录角色 v5_tool（不是 postgres）。
    每条查询在事务里 SET LOCAL ROLE 到该用户自己的 SQL 只读角色（只被 GRANT 了允许的表的 SELECT）。"""
    import psycopg2

    return psycopg2.connect(dbname="v5", user="v5_tool", host="127.0.0.1", connect_timeout=5,
                            options="-c statement_timeout=15000")


def _sql_role_name(uid: str) -> str:
    return "v5_u_" + re.sub(r"[^A-Za-z0-9_]", "_", str(uid)).lower()


def ensure_sql_roles() -> None:
    """给 v5_sql 建数据库层权限（启动时全量重算；权限变更后重启 MCP 生效）：
    v5_tool 低权限登录角色 + 每个用户一个 NOLOGIN 角色，按「权限包的表 − v5_sql 受限表」
    只 GRANT SELECT。表级越权由 PostgreSQL 自己拦，正则只当早报错的提示。"""
    from psycopg2 import sql as pgsql

    from retrieval.actor import sql_blocked_tables

    conn = _pg()
    conn.autocommit = True
    try:
        cur = conn.cursor()
        cur.execute("SELECT 1 FROM pg_roles WHERE rolname = 'v5_tool'")
        if cur.fetchone():
            cur.execute("ALTER ROLE v5_tool LOGIN NOINHERIT")
        else:
            cur.execute("CREATE ROLE v5_tool LOGIN NOINHERIT")
        cur.execute("GRANT CONNECT ON DATABASE v5 TO v5_tool")
        cur.execute("GRANT USAGE ON SCHEMA public TO v5_tool")
        cur.execute("SELECT DISTINCT uid FROM v5_user_permissions ORDER BY uid")
        uids = [r[0] for r in cur.fetchall()]
        for uid in uids:
            role = _sql_role_name(uid)
            actor = _actor_for(uid)
            allowed: set[str] = set()
            if actor and actor.get("tables"):
                allowed = set(actor["tables"]) - sql_blocked_tables(actor)
            cur.execute("SELECT 1 FROM pg_roles WHERE rolname = %s", (role,))
            if not cur.fetchone():
                cur.execute(pgsql.SQL("CREATE ROLE {} NOLOGIN").format(pgsql.Identifier(role)))
            cur.execute(pgsql.SQL("REVOKE ALL ON ALL TABLES IN SCHEMA public FROM {}").format(pgsql.Identifier(role)))
            cur.execute(pgsql.SQL("GRANT USAGE ON SCHEMA public TO {}").format(pgsql.Identifier(role)))
            for t in sorted(allowed):
                cur.execute(pgsql.SQL("GRANT SELECT ON TABLE {} TO {}").format(
                    pgsql.Identifier(t), pgsql.Identifier(role)))
            cur.execute(pgsql.SQL("GRANT {} TO v5_tool").format(pgsql.Identifier(role)))
        print(f"[sql-roles] ensured {len(uids)} user roles", flush=True)
    finally:
        conn.close()


# ---------------- v5_chunks 混合检索 ----------------

def _search_sync(query: str, k: int, scopes: list[str], mode: str, rerank: str,
                 dataset: str = "synthetic"):
    key = (str(mode), str(query), int(k), str(rerank), str(dataset).strip().lower(),
           tuple(sorted(str(s) for s in scopes)))
    cached = _search_cache_get(key)
    if cached is not None:
        return cached
    if mode == "grep":
        import grep_docs_v5

        hits = grep_docs_v5.grep_docs(query, k=k, scopes=list(scopes), dataset=dataset)
        out = [_jsonable(h) for h in hits]
        _search_cache_put(key, out)
        return out
    import retrieve_v5

    rr = {"auto": "auto", "on": True, "off": False}.get(rerank, "auto")
    # 不在整条检索外面加锁：检索 SQL 并发走；只有模型加载/推理在 retrieve_v5 / rerank_v5 里各自串行
    hits = retrieve_v5.search(query, k=k, role=list(scopes), mode=mode, rerank=rr, dataset=dataset)
    out = [_jsonable(h) for h in hits]
    _search_cache_put(key, out)
    return out


@server.tool(
    name="v5_search",
    description=(
        "文档检索（按当前账号权限过滤）。返回文档块，不是结构化数表。"
        "【何时用】制度、SOP、条款、规则、编号、原话、会议纪要、复盘类问题。"
        "【何时不用】统计/排名/计数/趋势→v5_sql / table_query / metric_query；实体档案→entity_facts；找字段→describe。"
        "【数据域 dataset】默认 synthetic=拟造的 V5 演示公司数据；real=真实企业的制度规范（人事/财务/合同模板）与组织架构、人员名单。"
        "问真实企业相关问题时传 dataset=\"real\"，其他问题保持默认，别把两家混在一起答；all 只在明确要求对照时用。\n"
        "【模式】mode=\"grep\"：直接扫文本源文件(.md/.log等)，返回文件+行号+原行+前后文，不走向量；inbox 来的 docx/pdf/xlsx 读入库时落下的解析文本副本（行号按解析文本行，同样能 grep）；制度/条款/编号/原话优先 grep；问「有哪些制度/制度清单」→ grep + query=\"文档编号\" 一次列全。mode=\"hybrid\"（默认）：向量+关键词+字面锚点三路融合，用于概念/改写/模糊问法，或 grep 没命中时。其他：vec/kw/lit。"
        "【返回】list，每条含 chunk_id、doc_id、heading、text、source_file、doc_date、doc_type、permission；grep 命中另带 line_no、line、match_terms。空列表=当前账号在当前数据域里没命中，不代表系统里没有。"
    ),
)
async def v5_search(
    ctx: Context,
    query: Annotated[str, Field(description="检索词；grep 模式给关键词/编号/短语（多词空格分隔），hybrid 模式给问题或短语")],
    k: Annotated[int, Field(description="返回条数，1–30，默认 5")] = 5,
    mode: Annotated[str, Field(description="hybrid（默认，三路）/ vec / kw / lit / grep（直接搜原文件）")] = "hybrid",
    rerank: Annotated[str, Field(description="仅 hybrid 生效：auto（默认，粗排有歧义时精排）/ off")] = "auto",
    dataset: Annotated[str, Field(description="数据域：synthetic（默认，拟造演示公司）/ real（真实企业）/ all")] = "synthetic",
) -> str:
    if not query or not query.strip():
        return _dumps({"error": "query 不能为空"})
    k = max(1, min(int(k), 30))
    if mode not in ("hybrid", "vec", "kw", "lit", "grep"):
        return _dumps({"error": "mode 只能是 hybrid / vec / kw / lit / grep"})
    if rerank not in ("auto", "on", "off"):
        return _dumps({"error": "rerank 只能是 auto / on / off"})
    uid, err = _verified_uid(ctx)
    if err:
        return _dumps({"error": err})
    ds = (dataset or "synthetic").strip().lower()
    if await asyncio.to_thread(_is_real, uid):
        # 真实域账号：一律走独立库 v5_real.real_chunks，不查模拟库
        return await _guarded(ctx, "v5_search", _real_search_sync, query.strip(), uid, k, mode, rerank)
    if ds != "synthetic":
        return _dumps({"error": "当前账号没有真实数据域权限（真实企业数据独立授权，模拟账号不能查真实域）"})
    scopes = await asyncio.to_thread(_user_scopes, uid)
    if not scopes:
        return _dumps({"error": "当前用户没有数据权限（v5_user_permissions 未授权）"})
    return await _guarded(ctx, "v5_search", _search_sync, query.strip(), k, scopes, mode, rerank, ds)


# ---------------- 只读 SQL ----------------

_SQL_ALLOWED_HEAD = re.compile(r"(?is)^(select|with|show|explain|values|table)\b")
_TABLE_REF_RE = re.compile(r"(?is)\b(?:from|join)\s+(?:only\s+)?[\"`]?([A-Za-z_][A-Za-z0-9_]*)[\"`]?")
_CTE_RE = re.compile(r"(?is)(?:\bwith\s+(?:recursive\s+)?|,)\s*[\"`]?([A-Za-z_][A-Za-z0-9_]*)[\"`]?\s*(?:\([^)]*\)\s*)?as\s*\(")
_SQL_NON_TABLE = {
    "select", "only", "lateral", "values", "case", "when", "cast",
    "current_date", "current_timestamp", "current_time", "localtime", "localtimestamp",
}


def _sql_table_refs(sql: str) -> set[str]:
    """粗略抽 SQL 里 FROM/JOIN 后的表名（小写）；CTE 名排除。
    跳过函数调用（FROM CAST(...)）和列引用（EXTRACT(YEAR FROM t.col) → t.），不是完整解析器。"""
    refs = set()
    for m in _TABLE_REF_RE.finditer(sql):
        name = m.group(1).lower()
        tail = sql[m.end():m.end() + 80].lstrip()
        if tail.startswith("."):
            # schema.table（public.contract）：把点后面的表名也算上
            m2 = re.match(r"\.\s*[\"`]?([A-Za-z_][A-Za-z0-9_]*)[\"`]?", tail)
            if m2 and m2.group(1).lower() not in _SQL_NON_TABLE:
                refs.add(m2.group(1).lower())
            continue
        if tail.startswith("("):
            continue
        if name in _SQL_NON_TABLE:
            continue
        refs.add(name)
    ctes = {m.group(1).lower() for m in _CTE_RE.finditer(sql)}
    return refs - ctes


def _public_tables() -> set[str]:
    """库里真实存在的 public 表（含内部表）——用来分辨「真表但没权限」和解析残留（如 EXTRACT 里的列名）。"""
    global _DB_TABLES_CACHE
    now = time.time()
    if _DB_TABLES_CACHE and now - _DB_TABLES_CACHE[0] < 300:
        return _DB_TABLES_CACHE[1]
    try:
        conn = _pg()
        try:
            with conn.cursor() as cur:
                cur.execute("select table_name from information_schema.tables where table_schema='public'")
                names = {r[0].lower() for r in cur.fetchall()}
        finally:
            conn.close()
        _DB_TABLES_CACHE = (now, names)
        return names
    except Exception:  # noqa: BLE001
        return set()


def _sql_sync(sql: str, allowed_tables: set[str] | None = None, hint: str = "", uid: str | None = None):
    s = (sql or "").strip()
    if not s:
        return {"error": "空的 SQL"}
    s = s.rstrip(";").strip()
    if ";" in s:
        return {"error": "一次只能执行一条 SQL（不能带分号分隔的多条语句）"}
    if not _SQL_ALLOWED_HEAD.match(s):
        return {"error": "只允许只读查询：SELECT / WITH / SHOW / EXPLAIN / VALUES / TABLE"}
    if not uid:
        return {"error": "缺少调用者身份"}
    if allowed_tables is not None:
        refs = _sql_table_refs(s)
        known = _public_tables()
        # 只对「库里真实存在的表」早报错；真正的表级拦截在 PostgreSQL 的角色权限（v5_u_<uid>）
        if known:
            bad = sorted(t for t in refs if t in known and t not in allowed_tables)
        else:
            bad = sorted(t for t in refs if t not in allowed_tables)
        if bad:
            return {"error": f"当前用户没有权限查询这些表: {', '.join(bad)}{hint}"}
    role = _sql_role_name(uid)
    try:
        conn = _pg_tool()
    except Exception as e:  # noqa: BLE001
        return {"error": f"SQL 只读角色通道不可用: {type(e).__name__}: {str(e)[:200]}"}
    try:
        conn.set_session(readonly=True, autocommit=False)
        cur = conn.cursor()
        # 事务里切到该用户的低权限角色（不是 postgres）：越权表/函数由 PG 直接 permission denied
        cur.execute(f'SET LOCAL ROLE "{role}"')
        cur.execute("SET LOCAL statement_timeout = '10000'")
        cur.execute(s)
        if cur.description is None:
            conn.rollback()
            return {"error": "这条语句没有返回结果"}
        cols = [d[0] for d in cur.description]
        rows = cur.fetchmany(MAX_ROWS + 1)
        truncated = len(rows) > MAX_ROWS
        rows = rows[:MAX_ROWS]
        conn.rollback()
        return {
            "columns": cols,
            "rows": [[_jsonable(v) for v in r] for r in rows],
            "row_count": len(rows),
            "truncated": truncated,
        }
    except Exception as e:  # noqa: BLE001
        try:
            conn.rollback()
        except Exception:  # noqa: BLE001
            pass
        msg = str(e).strip()[:400]
        if "permission denied" in msg.lower():
            return {"error": f"当前用户没有权限查询这些表或执行该语句：{msg}{hint}"}
        if "does not exist" in msg.lower() and "role" in msg.lower():
            return {"error": f"当前账号没有可用的 SQL 只读角色（{role}），需要重启 MCP 服务重建角色"}
        return {"error": f"{type(e).__name__}: {msg}"}
    finally:
        conn.close()


@server.tool(
    name="v5_sql",
    description=(
        "对 V5 的 PostgreSQL 库执行单条只读 SQL（SELECT/WITH，10 秒超时，最多返回 100 行，truncated 标记是否截断）。"
        "【何时用】跨表关联、按部门/负责人等分组统计、排名、分布、条件计数、复杂条件——metric_query / table_query 做不到时。"
        "【按部门统计合同额】contract.owner 存的是 employee.name，不是部门；用 JOIN employee e ON c.owner=e.name WHERE e.department='销售部'（或子查询）——metric_query 的 contract_amount 不支持「部门」维度，不要传 dimension=部门。"
        "【前置】表名和列名先用 describe(table=...) 查，不要猜。常用表：contract 合同、customer 客户、order 订单、receipt 回款、invoice 发票、training_job 训练任务、gpu_cluster GPU集群、employee 员工、attendance_monthly 考勤、budget 预算、project 项目、task 任务、bug 缺陷、acceptance 验收、revenue_monthly 营收。"
        "【限制】只读；一次一条语句（不能分号多句）；不要 SELECT * 大表；销售行级表与脱敏表（如 contract/order/receipt/customer 等）会被拒并返回 error 与提示——此时改用 table_query / metric_query / link_query（它们自动按本人范围和脱敏过滤）。"
        "【返回】columns / rows / row_count / truncated；失败返回 error。"
    ),
)
async def v5_sql(
    ctx: Context,
    sql: Annotated[str, Field(description="单条只读 PostgreSQL SELECT/WITH 语句")],
) -> str:
    uid, err = _verified_uid(ctx)
    if err:
        return _dumps({"error": err})
    if await asyncio.to_thread(_is_real, uid):
        return await _guarded(ctx, "v5_sql", _real_sql_sync, sql, preview=sql[:120])
    actor = await asyncio.to_thread(_actor_for, uid)
    if not actor or not actor.get("tables"):
        return _dumps({"error": "当前用户没有数据权限（v5_user_permissions 未授权）"})
    from retrieval.actor import sql_blocked_tables

    blocked = sql_blocked_tables(actor)
    allowed = set(actor["tables"]) - blocked
    hint = ""
    if blocked:
        hint = "（这些表涉及行级/字段级权限，请改用 table_query / metric_query / link_query 等工具）"
    return await _guarded(ctx, "v5_sql", _sql_sync, sql, allowed, hint, uid)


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
        "往 V5 的 inbox 写一条信息（唯一写操作）。\n"
        "【何时用】只有用户明确说「记一下 / 记住 / 补充进知识库」时才用，没让记不要写。"
        "【能做什么】text 压成一条要点（≤4000 字）；写入后**只有当前账号自己能检索到**（permission=inbox:<uid>，审核通过前不公开）；entities 可选（提到的实体名，注册表没有的进候选）；occurred_at 可选（ISO 时间）。"
        "【之后】后台十几秒内自动切块、向量化并更新关键词索引，之后当前账号 v5_search 可检索到；相同文字按 hash 去重。"
        "【返回】入队结果（job id、状态等）。"
    ),
)
async def v5_inbox_add(
    ctx: Context,
    text: Annotated[str, Field(description="要被记住的话，≤4000 字，压成一条要点")],
    permission: Annotated[str, Field(description="已不再用于放范围：写入后只有当前账号自己能检索到（inbox:<uid>）；保留参数只为兼容旧调用")] = "internal",
    entities: Annotated[list[str] | None, Field(description="可选：提到的实体名列表")] = None,
    occurred_at: Annotated[str | None, Field(description="可选：发生时间 ISO，如 2026-12-17")] = None,
) -> str:
    if not text or not text.strip():
        return _dumps({"error": "text 不能为空"})
    if len(text) > 4000:
        return _dumps({"error": "text 太长（上限 4000 字），请压缩成一条要点再记"})
    uid, err = _verified_uid(ctx)
    if err:
        return _dumps({"error": err})
    if await asyncio.to_thread(_is_real, uid):
        return _real_block("v5_inbox_add")
    scopes = await asyncio.to_thread(_user_scopes, uid)
    if not scopes:
        return _dumps({"error": "当前用户没有数据权限（v5_user_permissions 未授权）"})
    # 写进去的块只有作者自己可见（permission='inbox:<uid>'），不让调用方挑可见范围；
    # 审核 / 提升为正式资料以后另做（promote），见审查报告 P0-5
    perm = f"inbox:{uid}"

    def _do():
        import ingest_jobs

        return ingest_jobs.enqueue_inbox(
            text, source="agent", permission=perm, entities=entities or [], occurred_at=occurred_at
        )

    return await _guarded(ctx, "v5_inbox_add", _do)


# ---------------- Kùzu 图 ----------------

_KUZU_WRITE = re.compile(
    r"(?is)\b(CREATE|MERGE|DELETE|DETACH|SET|COPY|LOAD|ATTACH|INSTALL|EXPORT|IMPORT|"
    r"BEGIN|COMMIT|ROLLBACK|CHECKPOINT|ALTER|DROP|TRUNCATE)\b"
)
_IDENT = re.compile(r"^[A-Za-z_][A-Za-z0-9_]*$")


def _kuzu_connect():
    import kuzu

    path = GRAPH
    if not path.is_absolute():
        # main() 启动时已 chdir 到 ROOT；这里只在被别处直接调用（cwd 不在 ROOT）时兜一次，
        # 不在每次查询的工作线程里改进程 cwd
        if Path.cwd().resolve() != ROOT.resolve():
            os.chdir(ROOT)
    db = kuzu.Database(str(path), read_only=True)
    conn = kuzu.Connection(db)
    return db, conn


_KUZU_DB = None
_KUZU_CONN = None
_KUZU_LAST_USED = 0.0
_KUZU_IDLE_CLOSE = float(os.environ.get("V5_KUZU_IDLE_CLOSE", "60"))  # 闲置这么久就关（让管线换图文件）


def _kuzu_conn():
    """持 _kuzu_lock 时调：首次打开图，之后复用同一个只读连接（不再每次查询开/关 256MB 的图）。"""
    global _KUZU_DB, _KUZU_CONN, _KUZU_LAST_USED
    if _KUZU_CONN is None:
        db, conn = _kuzu_connect()
        _KUZU_DB, _KUZU_CONN = db, conn
    _KUZU_LAST_USED = time.time()
    return _KUZU_CONN


def _kuzu_close() -> None:
    """关掉缓存的 Kùzu 连接（调用方要持 _kuzu_lock，或启动/退出时单线程）。"""
    global _KUZU_DB, _KUZU_CONN
    conn, db = _KUZU_CONN, _KUZU_DB
    _KUZU_CONN = _KUZU_DB = None
    for o in (conn, db):
        try:
            if o is not None:
                o.close()
        except Exception:  # noqa: BLE001
            pass


def _kuzu_idle_loop() -> None:
    """闲置 _KUZU_IDLE_CLOSE 秒就关连接：本服务没在查图时，管线才能把 v5.kuzu 换名换上去。"""
    while True:
        time.sleep(10)
        try:
            if _KUZU_CONN is not None and time.time() - _KUZU_LAST_USED > _KUZU_IDLE_CLOSE:
                if _kuzu_lock.acquire(timeout=1):
                    try:
                        if _KUZU_CONN is not None and time.time() - _KUZU_LAST_USED > _KUZU_IDLE_CLOSE:
                            _kuzu_close()
                    finally:
                        _kuzu_lock.release()
        except Exception:  # noqa: BLE001
            pass


def _kuzu_query_sync(cypher: str):
    s = (cypher or "").strip()
    if not s:
        return {"error": "空的 Cypher"}
    if _KUZU_WRITE.search(s):
        return {"error": "只允许只读 Cypher 查询（MATCH / WITH / RETURN / CALL 查询类）"}
    if not _kuzu_lock.acquire(timeout=_KUZU_LOCK_WAIT):
        return {"error": "图查询正忙（上一条查询还没返回），请稍后再试"}
    try:
        try:
            conn = _kuzu_conn()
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
            _kuzu_close()     # 出错就丢掉这条连接，下次重新打开
            return {"error": f"{type(e).__name__}: {str(e).strip()[:400]}"}
    finally:
        _kuzu_lock.release()


@server.tool(
    name="kuzu_query",
    description=(
        "在 V5 的 Kùzu 图（20,514 节点 / 45,102 边；40 种节点表、58 种关系表）上执行只读 Cypher，最多返回 100 行。"
        "【何时用】追问实体间的关系链路、上下游、影响路径，而 entity_facts / link_query / compare 覆盖不了的自定义图查询。"
        "【何时不用】普通统计/明细→v5_sql / table_query；相关文字材料→v5_search；单实体一跳事实→entity_facts。"
        "【前置】先 describe(scope=\"graph\") 看节点/关系表和属性列（关系表还给 from→to）；关系写作 (a)-[r:rel_xxx]->(b)；节点主键属性名是 _key。"
        "【限制】只读（MATCH/WITH/RETURN/CALL 等），写操作会被拒。例：MATCH (e:employee)-[r:rel_employee_department]->(d:department) RETURN e.name, d.name LIMIT 20"
        "【返回】columns / rows / row_count / truncated；失败返回 error。"
    ),
)
async def kuzu_query(
    ctx: Context,
    cypher: Annotated[str, Field(description="只读 Cypher 查询语句")],
) -> str:
    # 图是整行全列（含 contract.total_amount 等），Kùzu 0.11 没有行/列级权限：
    # 只对全权限账号（boss）开放；其他账号用按权限过滤的 entity_facts / link_query / describe 等
    uid, err = _verified_uid(ctx)
    if err:
        return _dumps({"error": err})
    if await asyncio.to_thread(_is_real, uid):
        return _real_block("kuzu_query")
    actor = await asyncio.to_thread(_actor_for, uid)
    if not actor or actor.get("role") != "boss":
        return _dumps({"error": "kuzu_query 只对全权限账号开放；当前账号请改用 entity_facts / link_query / compare / describe 等按权限过滤的图谱工具"})
    return await _guarded(ctx, "kuzu_query", _kuzu_query_sync, cypher)


def _ontology_relations() -> dict:
    try:
        data = json.loads((ROOT / "ontology" / "v5_ontology.json").read_text(encoding="utf-8"))
        return {k: (v.get("from"), v.get("to")) for k, v in (data.get("relation_types") or {}).items()}
    except Exception:  # noqa: BLE001
        return {}


def _kuzu_schema_sync(table: str, keyword: str, allowed_labels: list[str] | None = None):
    """allowed_labels=None 不过滤；否则只给允许的节点表（关系表要求 from/to 都在允许里）。"""
    allowed = None
    if allowed_labels is not None:
        allowed = {str(x) for x in allowed_labels}
        if "*" in allowed:
            allowed = None
    if not _kuzu_lock.acquire(timeout=_KUZU_LOCK_WAIT):
        return {"error": "图查询正忙（上一条查询还没返回），请稍后再试"}
    try:
        try:
            conn = _kuzu_conn()
        except Exception as e:  # noqa: BLE001
            return {"error": f"打不开 Kùzu 图（可能被别的进程占用）: {type(e).__name__}: {str(e)[:200]}"}
        try:
            res = conn.execute("CALL show_tables() RETURN *")
            tables = []
            while res.has_next():
                row = res.get_next()
                tables.append({"name": row[1], "type": row[2]})
            if allowed is not None:
                rels = _ontology_relations()
                def _ok(t):
                    if t.get("type") == "NODE":
                        return t["name"] in allowed
                    r = rels.get(t["name"])
                    return bool(r and r[0] in allowed and r[1] in allowed)
                tables = [t for t in tables if _ok(t)]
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
                if allowed is not None:
                    # 区分「不存在」和「存在但无权看」：不泄露被隐藏的表
                    return {"error": f"当前账号无权查看图结构表：{table}"}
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
            _kuzu_close()
            return {"error": f"{type(e).__name__}: {str(e).strip()[:400]}"}
    finally:
        _kuzu_lock.release()


# ---------------- 同学版智能体工具（12 个）：同一套 HMAC 身份 + 护栏 + 权限包 ----------------
# 来自 classmate 的 agent/mcp_server.py：身份从 X-Role/X-Employee-Id 换成我们的平台委托签名，
# 可见范围由「权限包 + 员工绑定」经 retrieval/actor.py 动态决定（不再读 roles_v5.json 的表白名单）。

@server.tool(
    name="describe",
    description=(
        "查看 V5 的数据目录与结构（现场查询，按当前账号权限过滤）。"
        "【何时用】不知道有哪些表/字段/指标/文档/图关系时——写 v5_sql、table_query、metric_query 前先用它确认，不要猜列名。"
        "【scope=all（默认）】返回当前账号可见的图谱类/关系、文档清单（分页）、表目录 base_tables、可用指标；keyword 按表名子串过滤（给 matched_tables）；include_docs=false 只看计数不列文档。"
        "【scope=table 或传 table=xxx】返回该表字段（名称、类型）。"
        "【scope=graph】不传 table 列全部节点表/关系表（keyword 过滤）；传 table 返回该图表的属性列与连接方向。"
        "【数据域】文档清单默认 dataset=\"synthetic\"（拟造 V5 演示公司）；传 dataset=\"real\" 看真实企业的文档清单（制度规范、组织架构/人员名单，docx）。"
        "【返回】JSON；docs_hidden / docs_hidden_total 说明有文档当前账号看不到——别把「看不到」说成「没有」。"
    ),
)
async def describe(
    ctx: Context,
    scope: Annotated[str, Field(description="all（默认目录）/ table（看表字段）/ graph（看图谱结构）")] = "all",
    table: Annotated[str, Field(description="表名（看字段）或图节点/关系表名（scope=graph）")] = "",
    keyword: Annotated[str, Field(description="按表名子串过滤（表目录或图结构）")] = "",
    page: Annotated[int, Field(description="文档清单页码，默认 1")] = 1,
    page_size: Annotated[int, Field(description="文档清单每页条数，默认 20")] = 20,
    include_docs: Annotated[bool, Field(description="是否列出可见文档清单，默认 true；false 只看计数")] = True,
    dataset: Annotated[str, Field(description="文档清单的数据域：synthetic（默认，拟造演示公司）/ real（真实企业）")] = "synthetic",
) -> str:
    sc = (scope or "all").strip().lower()
    tb = (table or "").strip()
    kw = (keyword or "").strip()
    uid_chk, err = _verified_uid(ctx)
    if err:
        return _dumps({"error": err})
    if await asyncio.to_thread(_is_real, uid_chk):
        return await _guarded(
            ctx, "describe", _real_describe_sync, sc, tb, kw, page, page_size, bool(include_docs),
            preview=tb or kw or "describe",
        )
    if sc == "graph":
        actor, err = await _actor_from_ctx(ctx)
        if err:
            return err
        return await _guarded(ctx, "describe", _kuzu_schema_sync, tb, kw, actor.get("graph_labels") or [])
    if sc == "table" and not tb:
        return _dumps({"error": "scope=table 需要传 table"})
    actor, err = await _actor_from_ctx(ctx)
    if err:
        return err
    import agent_tools as T

    use_table = tb if tb else ""
    raw = await _run_agent_tool(
        ctx, "describe", T.tool_describe, actor, actor["role"],
        table=use_table, employee_id=actor["employee_id"],
        page=page, page_size=page_size, include_docs=bool(include_docs),
        dataset=(dataset or "synthetic").strip().lower(),
        preview=use_table or kw or "describe",
    )
    if use_table or not kw:
        return raw
    try:
        d = json.loads(raw)
        tables = d.get("tables")
        if isinstance(tables, dict) and isinstance(tables.get("base_tables"), list):
            matched = [t for t in tables["base_tables"] if kw.lower() in str(t).lower()]
            tables["keyword"] = kw
            tables["matched_tables"] = matched
            tables["matched_count"] = len(matched)
        return _dumps(d)
    except Exception:  # noqa: BLE001
        return raw


@server.tool(
    name="entity_facts",
    description=(
        "查 V5 图谱中一个实体的事实（节点属性）和相邻关系（一跳）。"
        "【何时用】问「某人/某客户/某项目是什么、和谁有关、有哪些属性」；先用 resolve_entity 认实体。"
        "【参数】full=false（默认）返回 facts（每条带 subject、rel、object、source）；full=true 返回完整档案（按关系类分组 groups）；name 用实体名或编号（字节跳动、HT-0001、HF-054）；what 按字段/关系名收窄；reverse=true 只查指向它的关系。"
        "【何时不用】数值统计/排名→metric_query / v5_sql / table_query；多实体对照→compare；单实体可算维度→assess。"
        "【返回】facts 或 groups（可能带 graph）；有歧义时 error=ambiguous + candidates——先 resolve_entity 或向用户确认；权限按账号过滤。"
    ),
)
async def entity_facts(
    ctx: Context,
    name: Annotated[str, Field(description="实体名或编号，如 字节跳动 / HT-0001 / HF-054")],
    what: Annotated[str, Field(description="可选：字段名/关系名，收窄返回")] = "",
    reverse: Annotated[bool, Field(description="只查指向该实体的关系（入边）")] = False,
    full: Annotated[bool, Field(description="false=事实列表；true=完整档案（按关系分组）")] = False,
    limit: Annotated[int, Field(description="full=true 时每组/总条数上限，默认 160")] = 160,
) -> str:
    uid, err = _verified_uid(ctx)
    if err:
        return _dumps({"error": err})
    if await asyncio.to_thread(_is_real, uid):
        return _real_block("entity_facts")
    actor, err = await _actor_from_ctx(ctx)
    if err:
        return err
    import agent_tools as T

    if full:
        return await _run_agent_tool(
            ctx, "entity_facts", T.tool_profile, actor, name, actor["role"],
            what=what or "", limit=limit, employee_id=actor["employee_id"], preview=name,
        )
    return await _run_agent_tool(
        ctx, "entity_facts", T.tool_kg, actor, name, actor["role"],
        what=what or "", reverse=bool(reverse), employee_id=actor["employee_id"], preview=name,
    )


@server.tool(
    name="metric_query",
    description=(
        "查 V5 白名单指标（只读、自动按当前账号权限过滤）。"
        "【何时用】白名单指标的统计、按维度拆分、排名、趋势。两种用法二选一："
        "a) 结构化：metric + period + dimension + filters。metric 可传 key 或中文名；常用 key：contract_amount、contract_count、order_amount、receipt_amount、revenue_amount、gross_margin、headcount、budget_execution、api_usage、api_requests、api_tokens、api_error_rate、gpu_utilization、gpu_card_hours、project_count、bug_count、customer_count、invoice_amount、receipt_overdue_rate、refund_amount。period：2026 / 2026 Q3 / 2026-11 / 2026-01~2026-11（空=全部）；dimension 最多两个（中文别名或字段名），但可用维度随指标而变：contract_amount 可用 客户/产品线/状态/类型/负责人/合同编号/月份/季度，**不支持「部门」**——按部门统计合同额请改走 v5_sql（contract.owner JOIN employee，department='销售部'）；传错维度返回 error=invalid_request，note 里有可用维度——按 note 改一次，不要连续猜。filters 等值过滤，或 {\"amount\": {\"op\": \"gte\", \"value\": 100000}}。"
        "b) 自然语言：传 q（如「2026 年 6 月营收」），走指标语义层匹配。"
        "【何时不用】明细行/单列聚合→table_query；复杂统计/跨表/按部门→v5_sql；文字材料→v5_search。"
        "【返回】rows / table / chart / total / n / note。指标不支持返回 error=unsupported（改走 v5_sql 或 table_query）；没权限返回 error=denied。"
    ),
)
async def metric_query(
    ctx: Context,
    metric: Annotated[str, Field(description="指标 key 或中文名（结构化模式）；与 q 二选一")] = "",
    q: Annotated[str, Field(description="自然语言指标问题（自然语言模式）；与 metric 二选一")] = "",
    period: Annotated[str, Field(description="期间：2026 / 2026 Q3 / 2026-11 / 2026-01~2026-11，空=全部")] = "",
    dimension: Annotated[str, Field(description="分组维度，最多两个；中文别名或字段名；可用维度随指标不同，invalid_request 时看 note 的可用维度")] = "",
    filters: Annotated[dict[str, Any] | list[dict[str, Any]] | None, Field(description="等值过滤对象，或带 op 的操作符写法")] = None,
    limit: Annotated[int, Field(description="返回行数上限，默认 20")] = 20,
) -> str:
    uid, err = _verified_uid(ctx)
    if err:
        return _dumps({"error": err})
    if await asyncio.to_thread(_is_real, uid):
        return _dumps({"error": "unsupported", "note": (
            "当前是真实企业数据域（独立库 v5_real），没有模拟指标/白名单；"
            "请改用 v5_sql 或 table_query 查 real_employee / real_department 统计，制度问答用 v5_search(dataset='real')"
        )})
    actor, err = await _actor_from_ctx(ctx)
    if err:
        return err
    import agent_tools as T

    if (metric or "").strip():
        return await _run_agent_tool(
            ctx, "metric_query", T.tool_semantic_query, actor, actor["role"], metric,
            period=period or "", dimension=dimension or "", filters=filters, limit=limit,
            employee_id=actor["employee_id"], preview=metric[:120],
        )
    if (q or "").strip():
        return await _run_agent_tool(
            ctx, "metric_query", T.tool_ask, actor, q, actor["role"],
            employee_id=actor["employee_id"], preview=q[:120],
        )
    return _dumps({"error": "metric_query 需要 metric（结构化）或 q（自然语言）"})


@server.tool(
    name="table_query",
    description=(
        "只读查一张 V5 业务表（按当前账号权限包的表白名单开放；销售个人账号自动按本人名下过滤，RD 敏感字段脱敏）。"
        "【何时用】① 明细（不传 op）：where 等值筛选，columns 选列，limit 1–50；② 单列聚合（传 op）：op=count/sum/avg/min/max（必须同时传 column），可 group_by 最多两个字段，结果按聚合值降序，limit 1–50。"
        "【前置】table 用 describe 返回的表名；where 是 {\"列名\": 等值}。"
        "【限制】只读、不写 SQL、不跨表 JOIN。"
        "【何时不用】跨表/按部门等需要 JOIN→v5_sql；比率/跨表指标→metric_query；跨表链路→link_query。"
        "【返回】rows / table / n / 来源（聚合可能带 chart）。"
    ),
)
async def table_query(
    ctx: Context,
    table: Annotated[str, Field(description="表名，如 contract / training_job / employee")],
    where: Annotated[dict[str, Any] | None, Field(description="等值筛选，如 {\"status\": \"失败\"}")] = None,
    columns: Annotated[list[str] | None, Field(description="明细模式要返回的列；省略=全部可见列")] = None,
    group_by: Annotated[list[str] | None, Field(description="聚合模式分组列，最多 2 个")] = None,
    op: Annotated[str, Field(description="聚合运算：count / sum / avg / min / max；空=查明细")] = "",
    column: Annotated[str, Field(description="聚合模式必填：要聚合的列名")] = "",
    limit: Annotated[int, Field(description="返回行数，1–50，默认 20")] = 20,
) -> str:
    uid, err = _verified_uid(ctx)
    if err:
        return _dumps({"error": err})
    if await asyncio.to_thread(_is_real, uid):
        return await _guarded(
            ctx, "table_query", _real_table_query_sync, table, where, columns, group_by,
            op, column, limit, preview=f"{table} {where or ''}"[:120],
        )
    actor, err = await _actor_from_ctx(ctx)
    if err:
        return err
    import agent_tools as T

    opv = (op or "").strip().lower()
    if opv:
        if not (column or "").strip():
            return _dumps({"error": "table_query 聚合模式需要 column（如 column='status', op='count'）"})
        return await _run_agent_tool(
            ctx, "table_query", T.tool_aggregate, actor, actor["role"], table, column, opv,
            where=where, group_by=group_by, limit=limit, employee_id=actor["employee_id"],
            preview=f"{table}.{column} {opv}"[:120],
        )
    return await _run_agent_tool(
        ctx, "table_query", T.tool_find_rows, actor, actor["role"], table,
        where=where, columns=columns, limit=limit, employee_id=actor["employee_id"],
        preview=f"{table} {where or ''}"[:120],
    )


@server.tool(
    name="approval_query",
    description=(
        "真实企业审批查询/统计（仅真实企业域账号可用；数据来自独立库 v5_real，按当前账号可见范围过滤）。"
        "【何时用】问「有多少待审批/已通过/已驳回」「按类型/部门统计审批单」「我提交了哪些申请」「待我审批的申请」等。"
        "mode=stats（默认）返回统计表+图表数据；group_by=status（默认）/kind/dept 选择统计维度；"
        "mode=list 返回申请列表（box=mine/todo/done/all，status/kind 可筛选）。"
        "【返回】table/chart/summary/byStatus/byKind/byDept/recent 或 items；失败返回 error。"
    ),
)
async def approval_query(
    ctx: Context,
    mode: Annotated[str, Field(description="stats（默认，统计）或 list（申请列表）")] = "stats",
    group_by: Annotated[str, Field(description="统计维度：status（默认）/ kind / dept")] = "status",
    box: Annotated[str, Field(description="范围：空=按权限自动（管理角色全部可见，否则我提交的）；mine/todo/done/all")] = "",
    status: Annotated[str, Field(description="list 模式按状态筛选：draft/submitted/approved/rejected/cancelled")] = "",
    kind: Annotated[str, Field(description="list 模式按类型筛选，如 travel_application/expense")] = "",
    limit: Annotated[int, Field(description="list 模式返回条数上限，默认 20")] = 20,
) -> str:
    uid, err = _verified_uid(ctx)
    if err:
        return _dumps({"error": err})
    if not await asyncio.to_thread(_is_real, uid):
        return _dumps({"error": "approval_query 仅真实企业账号可用"})
    try:
        from experience import approval as APV  # noqa: PLC0415
    except Exception as e:  # noqa: BLE001
        return _dumps({"error": f"审批模块不可用：{type(e).__name__}: {str(e)[:160]}"})
    md = str(mode or "stats").strip().lower()
    if md == "list":
        res = await asyncio.to_thread(
            APV.list_requests, uid, box or "mine", False, min(max(int(limit or 20), 1), 100)
        )
        if res.get("error"):
            return _dumps(res)
        items = list(res.get("items") or [])
        st = str(status or "").strip().lower()
        kd = str(kind or "").strip().lower()
        if st:
            items = [x for x in items if str(x.get("status") or "").lower() == st]
        if kd:
            items = [x for x in items if str(x.get("kind") or "").lower() == kd]
        cols = ["编号", "类型", "标题", "申请人", "部门", "状态", "金额", "当前审批人"]
        rows = [[
            x.get("id") or "", x.get("kindName") or x.get("kind") or "", x.get("title") or "",
            x.get("applicantName") or "", x.get("applicantDept") or "", x.get("status") or "",
            x.get("amount") if x.get("amount") is not None else "", x.get("currentApprover") or "",
        ] for x in items]
        title = "真实审批申请列表"
        return _dumps({
            "tool": "approval_query", "domain": "real", "mode": "list", "box": res.get("box"),
            "title": title, "table": {"columns": cols, "rows": rows, "title": title},
            "rows": [dict(zip(cols, r)) for r in rows], "n": len(rows), "items": items,
            "source": "真实企业审批库 v5_real",
        })
    st = await asyncio.to_thread(APV.stats, uid, box or "")
    if st.get("error"):
        return _dumps(st)
    gb = str(group_by or "status").strip().lower()
    if gb in ("kind", "type", "类型"):
        gb = "kind"
        rows = [[x["label"], x["count"]] for x in (st.get("byKind") or [])]
        col, title = "申请类型", "真实审批申请 · 按类型统计"
    elif gb in ("dept", "department", "部门"):
        gb = "dept"
        rows = [[x["dept"], x["count"]] for x in (st.get("byDept") or [])]
        col, title = "申请部门", "真实审批申请 · 按部门统计"
    else:
        gb = "status"
        rows = [[x["label"], x["count"]] for x in (st.get("byStatus") or []) if int(x.get("count") or 0) > 0]
        col, title = "审批状态", "真实审批申请 · 按状态统计"
    if not rows:
        rows = [[col, 0]]
    cols = [col, "申请数"]
    chart = {
        "type": "bar", "title": title,
        "categories": [str(r[0]) for r in rows],
        "series": [{"name": "申请数", "data": [float(r[1]) for r in rows]}],
    }
    return _dumps({
        "tool": "approval_query", "domain": "real", "mode": "stats", "box": st.get("box"),
        "scope": st.get("scope"), "groupBy": gb, "title": title,
        "table": {"columns": cols, "rows": rows, "title": title},
        "rows": [dict(zip(cols, r)) for r in rows], "n": len(rows), "chart": chart,
        "summary": {k: st.get(k) for k in (
            "total", "pending", "draft", "approved", "rejected", "cancelled",
            "approvalRate", "avgHours", "totalAmount", "todoCount", "mineCount",
        )},
        "byStatus": st.get("byStatus"), "byKind": st.get("byKind"), "byDept": st.get("byDept"),
        "recent": st.get("recent"), "source": "真实企业审批库 v5_real",
    })


def _policy_stats_sync(category: str = ""):
    cat = str(category or "").strip()
    conn = _real_pg()
    try:
        with conn.cursor() as cur:
            if cat:
                cur.execute(
                    "SELECT coalesce(category, '未分类'), count(*), coalesce(sum(chunk_count), 0) "
                    "FROM real_documents WHERE category = %s GROUP BY category "
                    "ORDER BY count(*) DESC, category",
                    (cat,),
                )
            else:
                cur.execute(
                    "SELECT coalesce(category, '未分类'), count(*), coalesce(sum(chunk_count), 0) "
                    "FROM real_documents GROUP BY category ORDER BY count(*) DESC, category"
                )
            rows = [
                {"category": r[0], "docs": int(r[1]), "chunks": int(r[2] or 0)}
                for r in cur.fetchall()
            ]
            cur.execute("SELECT count(*), coalesce(sum(chunk_count), 0) FROM real_documents")
            total_docs, total_chunks = cur.fetchone()
        return {"rows": rows, "documents": int(total_docs or 0), "chunks": int(total_chunks or 0)}
    finally:
        conn.close()


@server.tool(
    name="policy_query",
    description=(
        "真实企业制度查询/分类统计（独立库 v5_real.real_documents / real_chunks，仅真实企业账号可用）。"
        "mode=stats（默认，按制度分类统计文档数/条款块数，返回表格+图表）；"
        "mode=search（按关键词检索真实制度条款，返回制度/条款块/原文摘录表格）。"
        "【何时用】问「公司有哪些制度/制度分类」「制度文档数量统计」用 stats；需要把匹配制度条款列成表用 search。"
        "需要引用原文回答制度问题时仍优先 v5_search(dataset='real')。"
    ),
)
async def policy_query(
    ctx: Context,
    mode: Annotated[str, Field(description="stats（默认，分类统计）或 search（关键词检索表格）")] = "stats",
    q: Annotated[str, Field(description="mode=search 时的检索词，如 差旅/住宿标准")] = "",
    category: Annotated[str, Field(description="mode=stats 时可按制度分类筛选")] = "",
    limit: Annotated[int, Field(description="search 返回条数上限，默认 10")] = 10,
) -> str:
    uid, err = _verified_uid(ctx)
    if err:
        return _dumps({"error": err})
    if not await asyncio.to_thread(_is_real, uid):
        return _dumps({"error": "policy_query 仅真实企业账号可用"})
    md = str(mode or "stats").strip().lower()
    if md == "search":
        text = str(q or "").strip()
        if not text:
            return _dumps({"error": "policy_query 的 search 模式需要 q"})
        try:
            from retrieval import real_v5 as RV  # noqa: PLC0415

            hits = await asyncio.to_thread(
                RV.search, text, uid, min(max(int(limit or 10), 1), 20)
            )
        except PermissionError as e:
            return _dumps({"error": str(e)})
        except Exception as e:  # noqa: BLE001
            return _dumps({"error": f"真实制度检索失败：{type(e).__name__}: {str(e)[:200]}"})
        cols = ["制度文档", "条款块", "原文摘录"]
        rows = [[
            h.get("title") or h.get("doc_id") or "真实制度",
            h.get("chunk_id") or "",
            str(h.get("text") or "")[:120],
        ] for h in (hits or [])]
        title = f"真实制度检索：{text}"
        return _dumps({
            "tool": "policy_query", "domain": "real", "mode": "search", "query": text,
            "title": title, "table": {"columns": cols, "rows": rows, "title": title},
            "rows": [dict(zip(cols, r)) for r in rows], "n": len(rows),
            "items": [{"doc": h.get("title") or h.get("doc_id") or "",
                       "chunkId": h.get("chunk_id") or "", "quote": str(h.get("text") or "")[:160],
                       "source": h.get("source_file") or ""} for h in (hits or [])],
            "source": "真实企业制度库 v5_real",
        })
    try:
        raw = await asyncio.to_thread(_policy_stats_sync, category or "")
    except Exception as e:  # noqa: BLE001
        return _dumps({"error": f"真实制度统计失败：{type(e).__name__}: {str(e)[:200]}"})
    rows_data = raw.get("rows") or []
    cols = ["制度分类", "文档数", "条款块数"]
    rows = [[x["category"], x["docs"], x["chunks"]] for x in rows_data]
    title = "真实制度文档分类统计"
    chart = {
        "type": "bar", "title": title,
        "categories": [str(x["category"]) for x in rows_data],
        "series": [{"name": "文档数", "data": [float(x["docs"]) for x in rows_data]}],
    }
    return _dumps({
        "tool": "policy_query", "domain": "real", "mode": "stats",
        "category": category or "", "title": title,
        "table": {"columns": cols, "rows": rows, "title": title},
        "rows": [dict(zip(cols, r)) for r in rows], "n": len(rows), "chart": chart,
        "documents": raw.get("documents", 0), "chunks": raw.get("chunks", 0),
        "categories": rows_data, "source": "真实企业制度库 v5_real",
    })


@server.tool(
    name="real_graph",
    description=(
        "真实企业关系图谱（独立 real.kuzu + real_ontology.json，仅真实企业账号可用）。"
        "【何时用】问真实组织关系（某员工上级/部门负责人/部门成员/治理角色）、制度文档与条款/审批场景/规则之间的关系、"
        "「依据哪个制度」「哪些场景引用某条款」等。"
        "focus 传实体名或 id（如 余工程师/技术部/胡部长/差旅费用管理办法/差旅费用报销）；depth=auto/1/2/3；"
        "mode=neighbors（默认，返回以 focus 为中心的子图）或 search（按 q 搜索实体）。"
        "【返回】graph（center/nodes/edges/stats）与 facts（subject/rel/object）；失败返回 error。"
    ),
)
async def real_graph(
    ctx: Context,
    focus: Annotated[str, Field(description="中心实体名或 id，如 余工程师 / 技术部 / 差旅费用管理办法")] = "",
    depth: Annotated[str, Field(description="展开跳数：auto（默认）/1/2/3")] = "auto",
    mode: Annotated[str, Field(description="neighbors（默认，子图）或 search（实体搜索）")] = "neighbors",
    q: Annotated[str, Field(description="mode=search 时的搜索词")] = "",
    limit: Annotated[int, Field(description="search 返回条数上限，默认 16")] = 16,
) -> str:
    uid, err = _verified_uid(ctx)
    if err:
        return _dumps({"error": err})
    if not await asyncio.to_thread(_is_real, uid):
        return _dumps({"error": "real_graph 仅真实企业账号可用"})
    try:
        from retrieval import real_graph as RG  # noqa: PLC0415
    except Exception as e:  # noqa: BLE001
        return _dumps({"error": f"真实图谱模块不可用：{type(e).__name__}: {str(e)[:160]}"})
    md = str(mode or "neighbors").strip().lower()
    if md == "search":
        try:
            res = await asyncio.to_thread(
                RG.search_entities, q or focus, uid, min(max(int(limit or 16), 1), 60)
            )
        except PermissionError as e:
            return _dumps({"error": str(e)})
        except Exception as e:  # noqa: BLE001
            return _dumps({"error": f"真实图谱搜索失败：{type(e).__name__}: {str(e)[:200]}"})
        return _dumps({
            "tool": "real_graph", "domain": "real", "mode": "search", "query": q or focus,
            "items": res.get("items") or [], "n": len(res.get("items") or []),
        })
    if not str(focus or "").strip():
        return _dumps({"error": "real_graph 需要 focus（实体名或 id）"})
    try:
        g = await asyncio.to_thread(RG.subgraph, focus, uid, depth, 80, None)
    except PermissionError as e:
        return _dumps({"error": str(e)})
    except Exception as e:  # noqa: BLE001
        return _dumps({"error": f"真实图谱查询失败：{type(e).__name__}: {str(e)[:200]}"})
    if g.get("error"):
        return _dumps({"error": g["error"]})
    labels = {n.get("id"): n.get("label") for n in (g.get("nodes") or [])}
    facts = [{
        "subject": labels.get(e.get("source"), e.get("source")),
        "rel": e.get("label"),
        "object": labels.get(e.get("target"), e.get("target")),
    } for e in (g.get("edges") or [])][:60]
    return _dumps({
        "tool": "real_graph", "domain": "real", "mode": "neighbors", "focus": focus,
        "graph": g, "facts": facts, "n": len(g.get("nodes") or []),
        "note": (f"真实企业图谱：{g.get('center', {}).get('label')} 为中心，"
                 f"{len(g.get('nodes') or [])} 个节点 / {len(g.get('edges') or [])} 条关系"),
    })


@server.tool(
    name="compare",
    description=(
        "把多个实体放在同一维度上横向对照（同名档案并排）。只给事实、不下结论。"
        "【何时用】2 个及以上实体的同维度对照（如「A、B、C 的客户数对比」）；names 用逗号/顿号隔开；dimension 按字段名/关系名收窄（空=全部一跳事实）。"
        "【何时不用】单实体全量档案→entity_facts(full=true)；单实体可算维度→assess；数值排名→metric_query / v5_sql。"
        "【返回】cols（每个实体一列）、table（可直接出表）、note；权限按当前账号过滤。"
    ),
)
async def compare(
    ctx: Context,
    names: Annotated[str, Field(description="多个实体名或编号，用逗号/顿号隔开")],
    dimension: Annotated[str, Field(description="可选：字段名/关系名，收窄对照维度；空=全部一跳事实")] = "",
) -> str:
    blocked = await _real_guard(ctx, "compare")
    if blocked:
        return blocked
    actor, err = await _actor_from_ctx(ctx)
    if err:
        return err
    import agent_tools as T

    return await _run_agent_tool(
        ctx, "compare", T.tool_compare, actor, names, actor["role"],
        dimension=dimension or "", employee_id=actor["employee_id"], preview=names,
    )


@server.tool(
    name="verify",
    description=(
        "只读核一个数：用表列聚合或指标语义层重算，和说法里的数字比对。只核对、不替用户下结论。"
        "【何时用】用户给了一个带数字的说法，要求核对/核验是否一致时。"
        "【参数】claim：要核的说法原样（必须含数字，如「2026 Q3 营业收入 4,964.5 万元」）；metric：表列 表名.列名（如 contract.total_amount）或指标 key/中文名（如 headcount / 在职员工人数）；where：可选等值条件（对象或 '列=值'）；op：表列模式的 count/sum/avg/min/max（默认 count）。"
        "【返回】ok(true/false/null)、claim_value、table_value、unit、diff、note；权限不足返回 error=denied。"
    ),
)
async def verify(
    ctx: Context,
    claim: Annotated[str, Field(description="要核对的说法原文（必须包含数字）")],
    metric: Annotated[str, Field(description="指标：表名.列名 或指标 key/中文名")],
    where: Annotated[dict[str, Any] | str | None, Field(description="可选等值过滤，对象或 '列=值'")] = None,
    op: Annotated[str, Field(description="表列模式聚合：count/sum/avg/min/max，默认 count")] = "count",
) -> str:
    blocked = await _real_guard(ctx, "verify")
    if blocked:
        return blocked
    actor, err = await _actor_from_ctx(ctx)
    if err:
        return err
    import agent_tools as T

    return await _run_agent_tool(
        ctx, "verify", T.tool_verify, actor, claim, metric, actor["role"],
        where=where, op=op, employee_id=actor["employee_id"], preview=metric[:120],
    )


@server.tool(
    name="assess",
    description=(
        "把一个实体（人/客户/合同/项目/GPU 集群/API 租户）能算的维度一次算完：跨表聚合给分维度数字（带来源说明）和 table。只给数、不下结论。"
        "【何时用】要看一个实体整体表现/多项指标时；先用 resolve_entity 认得实体。"
        "【何时不用】单个事实/档案→entity_facts；多实体同维度对照→compare；自定义统计→v5_sql。"
        "【返回】分维度数字 + table；权限不够的维度会标注限制，不泄露受保护字段。"
    ),
)
async def assess(
    ctx: Context,
    name: Annotated[str, Field(description="实体名或编号，如 字节跳动 / HT-0001 / GPU-CL-01")],
) -> str:
    blocked = await _real_guard(ctx, "assess")
    if blocked:
        return blocked
    actor, err = await _actor_from_ctx(ctx)
    if err:
        return err
    import agent_tools as T

    return await _run_agent_tool(
        ctx, "assess", T.tool_assess, actor, name, actor["role"],
        employee_id=actor["employee_id"], preview=name,
    )


@server.tool(
    name="link_query",
    description=(
        "按 schema 血缘做受控多跳关联查询（单链路 JOIN，只读、不写 SQL，1–5 跳）。"
        "【何时用】固定链路：客户→合同→订单→发票→回款、客户→项目→缺陷/里程碑、合同→回款、项目→缺陷/验收等。"
        "【参数】start：起点值（实体名/编号）；start_table：起点表（留空按 start 自动解析）；start_column：起点列（可选）；target：目标表名/中文名；path：直接给链路（如 \"customer->contract->order->invoice->receipt\"）；hops：未传 path 时最大跳数（默认 4）；filters：目标表等值/操作符过滤（跨表写 {\"表名.列名\": 值}）；columns：要返回的列（留空=全部可见列+中间表主键列）；limit：默认 20。"
        "【返回】path / joins / rows / table / n / note；链路任一表不在当前账号权限包会被拒绝（error=denied）。"
    ),
)
async def link_query(
    ctx: Context,
    start: Annotated[str, Field(description="起点值（实体名或编号）")] = "",
    start_table: Annotated[str, Field(description="起点表名，留空自动解析")] = "",
    start_column: Annotated[str, Field(description="起点列名，可选")] = "",
    target: Annotated[str, Field(description="目标表名或中文名")] = "",
    path: Annotated[str, Field(description="显式链路，如 customer->contract->order->invoice->receipt")] = "",
    hops: Annotated[int, Field(description="最大跳数，默认 4，最多 5")] = 4,
    filters: Annotated[dict[str, Any] | list[dict[str, Any]] | None, Field(description="过滤条件，跨表写 表名.列名: 值")] = None,
    columns: Annotated[str | list[str] | None, Field(description="要返回的列，可空")] = None,
    limit: Annotated[int, Field(description="返回行数上限，默认 20")] = 20,
) -> str:
    blocked = await _real_guard(ctx, "link_query")
    if blocked:
        return blocked
    actor, err = await _actor_from_ctx(ctx)
    if err:
        return err
    import agent_tools as T

    return await _run_agent_tool(
        ctx, "link_query", T.tool_link_query, actor, actor["role"],
        start=start or "", start_table=start_table or "", start_column=start_column or "",
        target=target or "", path=path or "", hops=hops, filters=filters,
        columns=columns, limit=limit, employee_id=actor["employee_id"],
        preview=f"{start}->{target} {path}"[:120],
    )


@server.tool(
    name="resolve_entity",
    description=(
        "把用户给的称呼解析成标准实体/候选/术语口径，歧义时供 clarify 点选。"
        "【何时用】查实体前先把「那个名字」对上号（名字/编号/术语，如 字节跳动、HT-0001、张伟）；context 给原句帮排序；kind 限定类别（employee/customer/contract 等）；limit 默认 8。"
        "【返回】status（resolved/ambiguous/term/not_found/denied）、entity（含 id/name/type/label_cn）、candidates、terms、note；status=ambiguous 时带 error=ambiguous 与 candidates——不要猜，先向用户确认或换更具体的名字。"
    ),
)
async def resolve_entity(
    ctx: Context,
    name: Annotated[str, Field(description="待解析的称呼、名字、编号或术语")],
    kind: Annotated[str, Field(description="可选类别过滤：employee/customer/contract/project 等")] = "",
    context: Annotated[str, Field(description="可选上下文原句，用于候选排序")] = "",
    limit: Annotated[int, Field(description="候选数量上限，默认 8，最多 12")] = 8,
) -> str:
    blocked = await _real_guard(ctx, "resolve_entity")
    if blocked:
        return blocked
    actor, err = await _actor_from_ctx(ctx)
    if err:
        return err
    import agent_tools as T

    return await _run_agent_tool(
        ctx, "resolve_entity", T.tool_resolve_entity, actor, name, actor["role"],
        kind=kind or "", context=context or "", limit=limit,
        employee_id=actor["employee_id"], preview=name,
    )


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


def _meta_snapshot() -> dict:
    """v5_meta 单行（数据版本指针，10_meta 写）；表没建/读不到就返回空。"""
    try:
        conn = _pg()
        try:
            with conn.cursor() as cur:
                cur.execute(
                    "SELECT data_version, built_at, chunk_count, doc_count, source_count FROM v5_meta WHERE id=1")
                row = cur.fetchone()
        finally:
            conn.close()
        if not row:
            return {}
        return {
            "data_version": row[0],
            "built_at": row[1].isoformat() if row[1] else None,
            "chunk_count": row[2],
            "doc_count": row[3],
            "source_count": row[4],
        }
    except Exception:  # noqa: BLE001
        return {}


def clear_caches(reason: str = "") -> dict:
    """清本进程内的结果/结构缓存 + 关掉缓存的 Kùzu 连接（数据/本体/授权变了之后用）。
    管线 10_meta 收尾会 POST /cache/clear 调它；也供测试直接调。失败项记进 errors，不影响其它。"""
    global _DB_TABLES_CACHE
    done: list[str] = []
    errors: list[str] = []
    try:
        _search_cache_clear(); done.append("search")
    except Exception as e:  # noqa: BLE001
        errors.append("search:" + str(e)[:60])
    try:
        with _GUARD_LOCK:
            _ACTOR_CACHE.clear()
        done.append("actor")
    except Exception as e:  # noqa: BLE001
        errors.append("actor:" + str(e)[:60])
    try:
        _DB_TABLES_CACHE = None; done.append("db_tables")
        import agent_tools as T
        with T._CACHE_LOCK:
            T._CACHE.clear()
        done.append("agent_tools")
    except Exception as e:  # noqa: BLE001
        errors.append("agent_tools:" + str(e)[:60])
    try:
        from retrieval import tables_v5 as TV
        TV.clear_cache(); done.append("tables_v5")
        from retrieval import graph_v5 as GV
        GV.clear_cache(); done.append("graph_v5")
        from retrieval import sales_scope as SS, docs_v5 as DV, policy as PL, actor as AC
        SS._CACHE.clear()
        DV._embed_query.cache_clear()
        PL.load_roles.cache_clear()
        AC._ontology_node_types.cache_clear()
        done.append("retrieval_misc")
    except Exception as e:  # noqa: BLE001
        errors.append("retrieval:" + str(e)[:60])
    try:
        if _kuzu_lock.acquire(timeout=5):
            try:
                _kuzu_close()
                done.append("kuzu_conn")
            finally:
                _kuzu_lock.release()
    except Exception as e:  # noqa: BLE001
        errors.append("kuzu:" + str(e)[:60])
    out = {"status": "ok", "cleared": done}
    if errors:
        out["errors"] = errors
    if reason:
        out["reason"] = str(reason)[:120]
    print("[cache] clear", reason or "", done, errors or "", flush=True)
    return out


@server.custom_route("/cache/clear", methods=["POST"])
async def cache_clear(request):
    from starlette.responses import JSONResponse

    return JSONResponse(clear_caches("http"))


@server.custom_route("/roles/rebuild", methods=["POST"])
async def roles_rebuild(request):
    """权限管理改了 v5_user_permissions 之后：重算每用户 v5_u_<uid> 的 GRANT + 清缓存。"""
    from starlette.responses import JSONResponse

    try:
        with _ROLES_REBUILD_LOCK:
            ensure_sql_roles()
        out = clear_caches("roles-rebuild")
        return JSONResponse({"status": "ok", "roles": "rebuilt", "cleared": out.get("cleared")})
    except Exception as e:  # noqa: BLE001
        return JSONResponse({"status": "error", "error": f"{type(e).__name__}: {str(e)[:200]}"},
                            status_code=500)


def _upsert_candidate_node(cid: str, name: str, ctype: str = "candidate") -> dict:
    """候选转正 → 写进 Kùzu 图：节点表名 = type（默认 candidate）；没有这张表就建最小表 (_key, name)。
    Kùzu 一个文件同时只能一个进程（本进程里也是）读写 → 先关掉本进程只读连接，开读写写完再关。"""
    import kuzu
    label = re.sub(r"[^a-z0-9_]", "", str(ctype or "").lower()) or "candidate"
    if _kuzu_lock.acquire(timeout=10):
        try:
            _kuzu_close()
        finally:
            _kuzu_lock.release()
    try:
        from retrieval import graph_v5 as GV
        GV.clear_cache()
    except Exception:  # noqa: BLE001
        pass
    path = GRAPH
    if not path.is_absolute() and Path.cwd().resolve() != ROOT.resolve():
        os.chdir(ROOT)
    db = kuzu.Database(str(path))
    conn = kuzu.Connection(db)
    try:
        res = conn.execute("CALL show_tables() RETURN *")
        have = set()
        while res.has_next():
            rr = res.get_next()
            have.add(str(rr[1]))
        if label not in have:
            conn.execute(f"CREATE NODE TABLE `{label}` (_key STRING, name STRING, PRIMARY KEY (_key))")
        chk = conn.execute(f"MATCH (n:`{label}` {{_key: $key}}) RETURN n._key", {"key": cid})
        if chk.has_next():
            conn.execute(f"MATCH (n:`{label}` {{_key: $key}}) SET n.name = $name", {"key": cid, "name": name})
        else:
            conn.execute(f"CREATE (n:`{label}` {{_key: $key, name: $name}})", {"key": cid, "name": name})
        return {"status": "ok", "label": label, "key": cid, "name": name}
    finally:
        try:
            conn.close()
        except Exception:  # noqa: BLE001
            pass
        try:
            db.close()
        except Exception:  # noqa: BLE001
            pass


@server.custom_route("/admin/candidate_node", methods=["POST"])
async def candidate_node(request):
    """候选转正写节点（{id, name, type?}）。调用方：experience admin.review_candidate。"""
    from starlette.responses import JSONResponse

    try:
        body = await request.json()
    except Exception:  # noqa: BLE001
        body = {}
    cid = str((body or {}).get("id") or "").strip()
    name = str((body or {}).get("name") or "").strip()
    ctype = str((body or {}).get("type") or "candidate").strip()
    if not cid or not name:
        return JSONResponse({"status": "error", "error": "缺少 id / name"}, status_code=400)
    try:
        out = await asyncio.to_thread(_upsert_candidate_node, cid, name, ctype)
        return JSONResponse(out)
    except Exception as e:  # noqa: BLE001
        return JSONResponse({"status": "error", "error": f"{type(e).__name__}: {str(e)[:200]}"},
                            status_code=500)


@server.custom_route("/health", methods=["GET"])
async def health(request):
    from starlette.responses import JSONResponse

    payload = {"status": "ok", "service": "v5-data"}
    payload.update(_meta_snapshot())
    return JSONResponse(payload)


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
                _search_cache_clear()     # 新 inbox 块进来了：清检索结果缓存（作者马上能搜到）
        except Exception as e:  # noqa: BLE001
            print("[ingest] error", type(e).__name__, str(e)[:200], flush=True)
        time.sleep(3)


def _warmup_models() -> None:
    """启动后后台预加载 bge-m3 / reranker。
    各自带模型锁（retrieve_v5._MODEL_LOCK / rerank_v5._LOCK）→ 第一条查询进来时不会重复加载。"""
    try:
        import rerank_v5
        import retrieve_v5

        retrieve_v5.embed_query("预热")
        rerank_v5.rerank("预热", [{"chunk_id": "warmup", "text": "预热"}], top_k=1)
        print("[warmup] bge-m3 + reranker loaded", flush=True)
    except Exception as e:  # noqa: BLE001
        print("[warmup] failed:", type(e).__name__, str(e)[:200], flush=True)


def main() -> None:
    token = _load_token()
    os.chdir(ROOT)          # 相对路径（Kùzu 图、data/ 等）都以项目根为准，启动时切一次，不在工作线程里 chdir
    try:
        ensure_permission_model()
    except Exception as e:  # noqa: BLE001
        print("[perm] init failed:", type(e).__name__, str(e)[:200], flush=True)
    try:
        ensure_sql_roles()
    except Exception as e:  # noqa: BLE001
        print("[sql-roles] init failed:", type(e).__name__, str(e)[:200], flush=True)
    try:
        ensure_real_sql_role()
    except Exception as e:  # noqa: BLE001
        print("[real-sql-role] init failed:", type(e).__name__, str(e)[:200], flush=True)
    threading.Thread(target=_ingest_loop, daemon=True, name="v5-ingest-worker").start()
    threading.Thread(target=_warmup_models, daemon=True, name="v5-warmup").start()
    threading.Thread(target=_kuzu_idle_loop, daemon=True, name="v5-kuzu-idle").start()
    app = server.streamable_http_app(
        streamable_http_path="/mcp",
        transport_security=TransportSecuritySettings(enable_dns_rebinding_protection=False),
    )
    import uvicorn

    uvicorn.run(_TokenGuard(app, token), host=HOST, port=PORT, log_level="info", lifespan="on")


if __name__ == "__main__":
    main()
