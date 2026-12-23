#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""main.py —— FastAPI 入口（路由 / 页面 / 启动）

引擎、NLU、图谱取数、可视化、认证已拆到 kg_* 模块：
    kg_config  角色与语义资产（中文标签、指标口径、权限）
    kg_store   取数（查找 / 遍历 / 聚合 / 排名）
    kg_nlu     问题解析（时间 / 实体 / 意图 / 多轮）
    kg_llm     LLM 兜底（NL→SQL，五道闸）
    kg_engine  问答引擎（规划器 / 严格模式 / 置信度 / 口径）
    kg_viz     多跳关系网与右栏载荷
    kg_auth    认证
    kg_session 会话缓存
本文件只保留 HTTP 层，graph_qa 等仍从 dsh.main 导出，兼容旧调用方。

启动：uvicorn dsh.main:app --host 0.0.0.0 --port 8010
"""
from __future__ import annotations

import json
import os
import queue
import sqlite3
import threading
import time
from datetime import datetime
from pathlib import Path

from fastapi import Depends, FastAPI, Header, HTTPException
from fastapi.encoders import jsonable_encoder
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import FileResponse, StreamingResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel, Field

from .kg_auth import (LoginRequest, issue_token, load_users, parse_token,
                      verify_password)
from .kg_config import (DISPLAY_RULES, METRICS, ROLE_CONFIG, ROLE_PERM_MAP,
                        _CFG_DIR, _ROLE_VAR, _STATIC_DIR, display_name, guard,
                        metric_for, perm_clause, rel_cn, type_cn, visible_types)
from .kg_engine import caliber_of, generate_answer, graph_qa, score_confidence
from .kg_llm import (CALIBER_NOTE_PREFIX, _exec_sql_readonly, _llm_anchor, _llm_chat,
                     _llm_prompt, _type_fields, _type_literals, _unknown_fields,
                     _validate_sql, llm_config, llm_fallback)
from .kg_nlu import (classify_intent, extract_entities, parse_question, parse_time)
from .kg_session import (_SESSION_MAX, _SESSION_TURNS, session_history, session_push,
                         session_reset)
from .kg_store import (DB_PATH, aggregate_metric, get_db, query_object, rank_objects,
                       search_object_by_name, walk_edges)
from .kg_agent_v2 import ask as agent_ask
from .kg_audit import log_ask
from .kg_tools import call_tool
from .kg_viz import MAX_BLOCKS, build_evidence_subgraph, build_path, build_subgraph, build_viz

app = FastAPI(title="AI企业知识图谱服务", version="1.0.0")

ROOT = Path(__file__).resolve().parents[1]

app.add_middleware(
    CORSMiddleware,
    allow_origins=["*"],
    allow_credentials=True,
    allow_methods=["*"],
    allow_headers=["*"],
)



class QARequest(BaseModel):
    question: str
    role: str = Field(default="boss", pattern="^(boss|rd|sales|admin)$")
    session_id: str | None = None
    chat_history: list[dict] = Field(default_factory=list)
    viz_type: str = Field(default="auto")  # auto | chart | table | flow | none


class APIRequest(BaseModel):
    session_id: str | None = None


class ToolCallRequest(BaseModel):
    """HTTP 工具调用：role 由登录 token 裁定，arguments 里的 role 会被覆盖。"""
    name: str
    arguments: dict = Field(default_factory=dict)


# ------------------------------------------------------------
# 认证依赖（必须定义在路由之前：FastAPI 的 Depends 默认参数在定义时求值）
# 具体实现见第 10 节，这里只做前置声明绑定
# ------------------------------------------------------------

def current_user(authorization: str | None = Header(default=None)) -> dict:
    """FastAPI 依赖：解析 Bearer token → {username, role, name}"""
    if os.environ.get("KG_DEV_NO_AUTH") == "1":
        role = os.environ.get("KG_DEV_ROLE", "boss")
        return {"username": "dev", "role": role, "name": f"开发模式({role})", "dev": True}
    if not authorization:
        raise HTTPException(401, "未登录：请在 Authorization 头带上 Bearer token")
    tok = authorization[7:].strip() if authorization.lower().startswith("bearer ") else authorization.strip()
    payload = parse_token(tok)
    if not payload:
        raise HTTPException(401, "登录已过期或 token 无效，请重新登录")
    return {"username": payload["sub"], "role": payload["role"], "name": payload.get("name", "")}

@app.get("/")
def root():
    return {
        "service": "AI企业知识图谱对话流服务",
        "version": "1.0.0",
        "db": DB_PATH,
        "endpoints": [
            {"path": "/login", "desc": "登录页（四角色账号）"},
            {"path": "/ui", "desc": "问答界面（干净首屏 + 右侧看板/关系网）"},
            {"path": "/api/auth/login", "desc": "登录换 token"},
            {"path": "/api/auth/me", "desc": "当前登录角色信息"},
            {"path": "/api/qa/ask", "desc": "通用问答（需 Bearer token）"},
            {"path": "/api/agent/ask", "desc": "智能体问答（快/慢路径，需 Bearer token）"},
            {"path": "/api/agent/stream", "desc": "智能体流式问答（SSE：route/step/tool/data/basis/done）"},
            {"path": "/api/graph/neighbors", "desc": "多跳关系网（自适应深度/折叠）"},
            {"path": "/api/graph/path", "desc": "两点最短路径（多跳推理）"},
            {"path": "/api/{role}/overview", "desc": "各角色看板数据"},
            {"path": "/api/graph/search", "desc": "图谱搜索（自由类型+关键词）"},
            {"path": "/api/tools/call", "desc": "受控工具调用（kg_search/kg_spec_query/kg_walk/kg_evidence）"},
            {"path": "/health", "desc": "服务健康检查"},
        ],
        "roles": list(ROLE_CONFIG.keys()),
    }


def _rag_counts() -> tuple[int | None, int | None]:
    """文档库计数（只读打开 rag.db）；表缺失或异常时返回 (None, None)。"""
    db = Path(os.environ.get("KG_RAG_DB") or (ROOT / "data" / "db" / "rag.db"))
    try:
        con = sqlite3.connect(f"file:{db.as_posix()}?mode=ro", uri=True, timeout=1)
        try:
            docs = con.execute("SELECT COUNT(*) FROM doc").fetchone()[0]
            chunks = con.execute("SELECT COUNT(*) FROM chunk").fetchone()[0]
            return int(docs), int(chunks)
        finally:
            con.close()
    except Exception:  # noqa: BLE001 —— 健康检查不因文档库异常而失败
        return None, None


def _vector_count() -> int | None:
    """向量库块数（pgvector 表 rag_chunk_vec）；连不上/超时就 null，最多等 1 秒。"""
    try:
        import psycopg

        from .kg_vector import _dsn
        dsn = _dsn()
        if not dsn:
            return None
        with psycopg.connect(dsn, connect_timeout=1,
                             options="-c statement_timeout=1000") as pg:
            with pg.cursor() as cur:
                cur.execute("SELECT COUNT(*) FROM rag_chunk_vec")
                row = cur.fetchone()
                return int(row[0]) if row else None
    except Exception:  # noqa: BLE001 —— 向量库不可用不影响健康检查
        return None


def _ontology_version() -> str | None:
    """本体版本号；读取失败返回 null。"""
    try:
        from .kg_ontology import ontology_version
        return ontology_version()
    except Exception:  # noqa: BLE001
        return None


def _agent_enabled() -> bool:
    """智能体（慢路径）当前是否默认开启。"""
    return os.environ.get("KG_AGENT", "1") == "1"


@app.get("/health")
def health():
    """健康检查：主库/文档库/向量库/本体/开关一览。

    外部依赖（文档库、向量库、本体文件）任何异常都降级为 null，不阻断健康检查。
    """
    obj_cnt = rel_cnt = None
    try:
        con = get_db()
        try:
            obj_cnt = con.execute("SELECT COUNT(*) FROM object_instance").fetchone()[0]
            rel_cnt = con.execute("SELECT COUNT(*) FROM relation_instance").fetchone()[0]
        finally:
            con.close()
    except Exception:  # noqa: BLE001
        pass
    docs, chunks = _rag_counts()
    return {
        "status": "ok",
        "objects": obj_cnt,
        "relations": rel_cnt,
        "docs": docs,
        "chunks": chunks,
        "vectors": _vector_count(),
        "ontology_version": _ontology_version(),
        "agent": _agent_enabled(),
        "llm_synth": os.environ.get("KG_LLM_SYNTH", "1") != "0",
        "embed_model": os.environ.get("EMBED_MODEL") or None,
    }


@app.post("/api/qa/ask")
def qa_ask(req: QARequest, user: dict = Depends(current_user)):
    """通用问答主入口。角色由登录 token 裁定，请求体里的 role 只作提示，不作数。

    多轮：优先用请求体带的 chat_history（无状态前端），否则取服务端 session 缓存。
    """
    role = user["role"]
    t0 = time.monotonic()
    history = req.chat_history or session_history(req.session_id)
    # P3：/api/qa/ask 也走 agent，规则引擎只在 agent 内部作为快路径/降级
    try:
        out = agent_ask(req.question, role, history)
        out.setdefault("entry", "agent")
    except Exception:
        out = graph_qa(req.question, role, history)
        out["entry"] = "graph_qa_fallback"
    session_push(req.session_id, req.question, out.get("answer", ""),
                 out.get("parsed_entities"))
    out["role"] = role
    out["role_label"] = ROLE_CONFIG[role]["label"]
    out["user"] = user.get("name", "")
    out["session_id"] = req.session_id
    out["history_used"] = len(history)
    if req.role and req.role != role:
        out["role_note"] = f"请求体 role={req.role} 已忽略，按登录角色 {role} 处理"
    out["request_id"] = log_ask(user, role, req.question, out,
                                latency_ms=int((time.monotonic() - t0) * 1000))
    return out


@app.post("/api/agent/ask")
def api_agent_ask(req: QARequest, user: dict = Depends(current_user)):
    """智能体问答入口：先分流快/慢路径，慢路径最多 3 步、20s，答案只来自工具返回。

    KG_AGENT=1 时启用慢路径（默认开启）；KG_AGENT=0 直接回退快路径（风险可回滚）。
    角色同样只认登录 token。
    """
    role = user["role"]
    t0 = time.monotonic()
    history = req.chat_history or session_history(req.session_id)
    if os.environ.get("KG_AGENT", "1") == "1":
        out = agent_ask(req.question, role, history)
        out.setdefault("entry", "agent")
    else:
        out = graph_qa(req.question, role, history)
        out["route"] = {"mode": "fast", "reason": "KG_AGENT=0 手动回退快路径"}
        out["trace"] = []
        out["states"] = ["FAST", "DECIDE"]
        out["steps"] = 0
        out["entry"] = "graph_qa"
    session_push(req.session_id, req.question, out.get("answer", ""),
                 out.get("parsed_entities"))
    out["role"] = role
    out["role_label"] = ROLE_CONFIG[role]["label"]
    out["user"] = user.get("name", "")
    out["session_id"] = req.session_id
    out["history_used"] = len(history)
    if req.role and req.role != role:
        out["role_note"] = f"请求体 role={req.role} 已忽略，按登录角色 {role} 处理"
    out["request_id"] = log_ask(user, role, req.question, out,
                                latency_ms=int((time.monotonic() - t0) * 1000))
    return out


def _sse(obj: dict) -> str:
    """编码一帧 SSE：event 名取 type，data 为完整 JSON（同一份数据两种取用方式）。"""
    return (f"event: {obj.get('type') or 'message'}\n"
            f"data: {json.dumps(jsonable_encoder(obj), ensure_ascii=False)}\n\n")


@app.post("/api/agent/stream")
def api_agent_stream(req: QARequest, user: dict = Depends(current_user)):
    """智能体流式问答（SSE）：route → plan → step/tool → data → basis → done。

    与 /api/agent/ask 是同一条链路：角色只认 token，答案仍只来自工具。
    浏览器用 fetch 读 text/event-stream；断流不影响已发生的查询与审计。
    """
    role = user["role"]
    history = req.chat_history or session_history(req.session_id)
    q: queue.Queue = queue.Queue()
    box: dict = {}

    def on_event(ev: dict) -> None:
        q.put(ev)

    def worker() -> None:
        t0 = time.monotonic()
        try:
            out = agent_ask(req.question, role, history, on_event=on_event)
            out.setdefault("entry", "agent")
        except Exception:  # noqa: BLE001
            try:
                out = graph_qa(req.question, role, history)
                out["entry"] = "graph_qa_fallback"
            except Exception as e:  # noqa: BLE001 —— 兜底也失败时仍需收尾，避免流挂住
                out = {"answer": "查询失败，请稍后重试。", "success": False,
                       "refused": True, "confidence": 0.0, "denied": False,
                       "entry": "error", "trace": [], "states": ["ERROR"],
                       "steps": 0,
                       "route": {"mode": "error", "reason": str(e)[:120]}}
        try:
            session_push(req.session_id, req.question, out.get("answer", ""),
                         out.get("parsed_entities"))
            out["role"] = role
            out["role_label"] = ROLE_CONFIG[role]["label"]
            out["user"] = user.get("name", "")
            out["session_id"] = req.session_id
            out["history_used"] = len(history)
            out["request_id"] = log_ask(user, role, req.question, out,
                                        latency_ms=int((time.monotonic() - t0) * 1000))
        except Exception:  # noqa: BLE001 —— 收尾失败也要发 done，不能让前端等
            pass
        finally:
            box["out"] = out
            q.put({"type": "__end__"})

    def gen():
        # 先发注释帧，让浏览器/代理立即收到响应头
        yield ": stream open\n\n"
        threading.Thread(target=worker, daemon=True).start()
        while True:
            ev = q.get()
            if ev.get("type") == "__end__":
                break
            yield _sse(ev)
        out = box.get("out") or {}
        yield _sse({
            "type": "data",
            "stage": "final",
            "answer": out.get("answer", ""),
            "visualization": out.get("visualization"),
            "confidence": out.get("confidence"),
            "success": out.get("success"),
            "refused": out.get("refused"),
            "denied": out.get("denied"),
            "answer_source": out.get("answer_source"),
            "synth": out.get("synth"),
            "route": out.get("route"),
            "steps": out.get("steps"),
            "elapsed_ms": out.get("elapsed_ms"),
        })
        yield _sse({"type": "basis", "stage": "final",
                    "evidence": out.get("evidence") or [],
                    "citations": out.get("citations") or []})
        yield _sse({
            "type": "done",
            "entry": out.get("entry"),
            "request_id": out.get("request_id"),
            "role": out.get("role"), "role_label": out.get("role_label"),
            "user": out.get("user"), "session_id": out.get("session_id"),
            "history_used": out.get("history_used"),
            "trace": out.get("trace") or [], "states": out.get("states") or [],
        })

    return StreamingResponse(gen(), media_type="text/event-stream",
                             headers={"Cache-Control": "no-cache",
                                      "X-Accel-Buffering": "no"})


@app.delete("/api/qa/session")
def qa_session_reset(req: APIRequest, user: dict = Depends(current_user)):
    """清空当前会话（换个话题时用）"""
    session_reset(req.session_id)
    return {"ok": True, "session_id": req.session_id}


@app.get("/api/{role}/overview")
def role_overview(role: str, user: dict = Depends(current_user)):
    """各角色看板总览数据（只能看自己的，防止 sales 拿 /api/boss/overview 越权）"""
    if role not in ROLE_CONFIG:
        raise HTTPException(400, f"Unknown role: {role}")
    if role != user["role"]:
        raise HTTPException(403, f"当前登录角色 {user['role']} 无权查看 {role} 的看板")

    con = get_db()
    try:
        overview = {}
        if role == "boss":
            # 营收趋势（2026 月度）
            rows = con.execute('''
                SELECT CAST(json_extract(properties, '$.month') AS INTEGER) AS m,
                       SUM(CAST(json_extract(properties, '$.total_amount') AS REAL)) AS t
                  FROM object_instance
                 WHERE object_type='revenue_monthly'
                   AND CAST(json_extract(properties, '$.year') AS INTEGER)=2026
                 GROUP BY m ORDER BY m
            ''').fetchall()
            overview["revenue_trend"] = [{"month": f"2026-{r['m']:02d}", "revenue": r["t"]} for r in rows]

            # 产品线下
            rows = con.execute('''
                SELECT json_extract(properties, '$.product_line') AS pl,
                       SUM(CAST(json_extract(properties, '$.total_amount') AS REAL)) AS total
                  FROM object_instance
                 WHERE object_type='revenue_monthly'
                   AND CAST(json_extract(properties, '$.year') AS INTEGER)=2026
                 GROUP BY pl ORDER BY total DESC LIMIT 8
            ''').fetchall()
            overview["product_lines"] = [{"name": r["pl"], "revenue": r["total"]} for r in rows]

            # 客户数
            overview["customer_count"] = con.execute(
                "SELECT COUNT(*) FROM object_instance WHERE object_type='customer'"
            ).fetchone()[0]

            # 订单数
            overview["order_count"] = con.execute(
                "SELECT COUNT(*) FROM object_instance WHERE object_type='order'"
            ).fetchone()[0]

        elif role == "rd":
            # 活跃 Bug 按严重度
            rows = con.execute('''
                SELECT json_extract(properties, '$.severity') AS s, COUNT(*) AS cnt
                  FROM object_instance
                 WHERE object_type='bug'
                   AND json_extract(properties, '$.status') NOT IN ('Closed','Cancelled')
                 GROUP BY s ORDER BY s
            ''').fetchall()
            overview["active_bugs_by_severity"] = [{"severity": r["s"], "count": r["cnt"]} for r in rows]

            # 模型
            rows = con.execute(
                "SELECT object_id, name FROM object_instance WHERE object_type='model'"
            ).fetchall()
            overview["models"] = [{"id": r["object_id"], "name": r["name"]} for r in rows]

            # 实验总数
            overview["experiment_count"] = con.execute(
                "SELECT COUNT(*) FROM object_instance WHERE object_type='experiment'"
            ).fetchone()[0]

        elif role == "sales":
            # Top 客户营收
            rows = con.execute('''
                SELECT c.name AS cust, SUM(CAST(o.properties->>'$.total_amount' AS REAL)) AS total
                  FROM relation_instance r
                  JOIN object_instance c ON c.object_type='customer' AND c.object_id=r.to_id
                  JOIN object_instance o ON o.object_type='order' AND o.object_id=r.from_id
                 WHERE r.relation_type='for'
                 GROUP BY c.object_id ORDER BY total DESC LIMIT 10
            ''').fetchall()
            overview["top_customers"] = [{"name": r["cust"], "revenue": r["total"]} for r in rows]

            # 合同总数
            overview["contract_count"] = con.execute(
                "SELECT COUNT(*) FROM object_instance WHERE object_type='contract'"
            ).fetchone()[0]

        elif role == "admin":
            # 员工数
            rows = con.execute('''
                SELECT d.name AS dept, COUNT(*) AS cnt
                  FROM object_instance e
                  JOIN relation_instance r ON r.from_type='employee' AND r.from_id=e.object_id AND r.relation_type='belongs_to'
                  JOIN object_instance d ON d.object_type='department' AND d.object_id=r.to_id
                 GROUP BY d.name ORDER BY cnt DESC
            ''').fetchall()
            overview["employee_by_dept"] = [{"dept": r["dept"], "count": r["cnt"]} for r in rows]

            # 资产总数
            overview["asset_count"] = con.execute(
                "SELECT COUNT(*) FROM object_instance WHERE object_type='asset'"
            ).fetchone()[0]

        return {"role": role, "config": ROLE_CONFIG[role], "overview": overview}
    finally:
        con.close()


@app.get("/api/graph/search")
def graph_search(object_type: str | None = None, keyword: str = "", limit: int = 20,
                 user: dict = Depends(current_user)):
    """图谱自由搜索（需登录；类型级 + 行级权限双过滤）"""
    role = user["role"]
    vis = visible_types(role)
    if object_type and object_type not in vis:
        raise HTTPException(403, f"当前角色无权查看「{object_type}」")
    if not vis:
        return []
    limit = max(1, min(int(limit), 100))
    con = get_db()
    try:
        types = sorted(vis)
        sql = ("SELECT object_type, object_id, name, properties FROM object_instance "
               f"WHERE object_type IN ({','.join('?' * len(types))})")
        params: list = list(types)
        if object_type:
            sql += " AND object_type=?"
            params.append(object_type)
        if keyword:
            sql += " AND (name LIKE ? OR properties LIKE ?)"
            params.extend([f"%{keyword}%", f"%{keyword}%"])
        clause, cparams = perm_clause(role)
        sql += f" AND {clause} ORDER BY object_type, object_id LIMIT ?"
        params.extend([*cparams, limit])
        rows = con.execute(sql, params).fetchall()
        return [{"type": r["object_type"], "id": r["object_id"], "name": r["name"],
                 "properties": json.loads(r["properties"] or "{}")} for r in rows]
    finally:
        con.close()


@app.get("/api/graph/walk")
def graph_walk(start_type: str, start_id: str, target_type: str | None = None,
               relation_type: str | None = None, max_hops: int = 3, limit: int = 50,
               user: dict = Depends(current_user)):
    """图谱从某节点出发遍历（需登录；类型级 + 行级权限双过滤）"""
    role = user["role"]
    vis = visible_types(role)
    if start_type not in vis:
        raise HTTPException(403, f"当前角色无权查看「{start_type}」")
    if target_type and target_type not in vis:
        raise HTTPException(403, f"当前角色无权查看「{target_type}」")
    limit = max(1, min(int(limit), 200))
    return walk_edges(start_type, start_id, target_type, relation_type, "out",
                      max_hops, limit, allowed_types=vis, role=role)


@app.post("/api/tools/call")
def tools_call(req: ToolCallRequest, user: dict = Depends(current_user)):
    """受控工具统一入口（MCP 同源的 4 个工具）。

    与 /api/qa/ask 同一原则：角色只认 token，请求体 arguments.role 一律忽略并覆盖。
    """
    args = dict(req.arguments or {})
    args["role"] = user["role"]
    out = call_tool(req.name, args)
    out["role"] = user["role"]
    return out

if _STATIC_DIR.exists():
    app.mount("/static", StaticFiles(directory=str(_STATIC_DIR)), name="static")


def _page(filename: str):
    p = _STATIC_DIR / filename
    if not p.exists():
        raise HTTPException(404, f"页面缺失：{filename}")
    return FileResponse(str(p), media_type="text/html; charset=utf-8")


@app.get("/login")
def page_login():
    return _page("login.html")


@app.get("/ui")
def page_ui():
    return _page("ui.html")

# ============================================================
# 认证路由（口令校验与令牌逻辑在 kg_auth）
# ============================================================

@app.get("/api/graph/neighbors")
def graph_neighbors(type: str, id: str, depth: int | None = None,
                    per_type: int | None = None, max_blocks: int = MAX_BLOCKS,
                    expand_type: str | None = None,
                    user: dict = Depends(current_user)):
    return build_subgraph((type, id), user["role"], depth, per_type, max_blocks, expand_type)


@app.get("/api/graph/path")
def graph_path(from_type: str, from_id: str, to_type: str, to_id: str,
               max_hops: int = 4, user: dict = Depends(current_user)):
    return build_path((from_type, from_id), (to_type, to_id), user["role"], max_hops)


@app.post("/api/auth/login")
def auth_login(req: LoginRequest):
    rec = verify_password(req.username.strip(), req.password)
    if not rec:
        raise HTTPException(401, "用户名或密码错误")
    token, exp = issue_token(rec)
    return {
        "token": token,
        "expires_at": datetime.fromtimestamp(exp).isoformat(timespec="seconds"),
        "role": rec["role"],
        "display": rec.get("display", rec["username"]),
        "username": rec["username"],
        "visible_types": sorted(visible_types(rec["role"])),
        "label": ROLE_CONFIG[rec["role"]]["label"],
        "emoji": ROLE_CONFIG[rec["role"]]["emoji"],
    }


@app.get("/api/auth/me")
def auth_me(user: dict = Depends(current_user)):
    return {
        **user,
        "label": ROLE_CONFIG[user["role"]]["label"],
        "emoji": ROLE_CONFIG[user["role"]]["emoji"],
        "visible_types": sorted(visible_types(user["role"])),
        "system_prompt": ROLE_CONFIG[user["role"]]["system_prompt"],
    }


@app.post("/api/auth/logout")
def auth_logout():
    # 无状态 token：客户端丢弃即可
    return {"ok": True}


if __name__ == "__main__":
    import uvicorn
    print(f"""
╔════════════════════════════════════════════════════════════╗
║   🤖 AI 技术企业知识图谱对话流服务                            ║
║                                                              ║
║   数据库：{DB_PATH}
║   启动：http://localhost:8010                               ║
║                                                              ║
║   角色：boss(老板) | rd(研发) | sales(销售) | admin(行政)      ║
║                                                              ║
║   DSH 对话调用示例：                                          ║
║   POST http://localhost:8010/api/qa/ask                     ║
║   {{"question": "Q3利润多少", "role": "boss"}}             ║
╚════════════════════════════════════════════════════════════╝
""")
    uvicorn.run(app, host="0.0.0.0", port=8010, reload=False)
