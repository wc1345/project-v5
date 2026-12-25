#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""平台层体验接口服务（本地账号 + 本地模型配置 + V5 知识层）。

2026-12-24：登录/用户/部门/模型配置从砚台搬进本地（v5 PG 的 app_user / app_department；
模型配置在 platform/.env 的 V5_LLM_*），不再依赖砚台 5050。
web/ 的接口契约见 v5 仓库 docs/体验层接口契约.md。

启动（platform 目录下，用 E:\\项目\\.venv）：
    E:\\项目\\.venv\\Scripts\\python.exe -m experience.server
或：
    .\\experience\\start.ps1

接口：
    POST /api/auth/login            → {token, user}（本地 app_user + argon2 + JWT）
    GET  /api/auth/me               本地 JWT 验签 → user
    POST /api/auth/logout           204
    GET  /api/health                {ok, service, time, deps{auth,mcp,pg}}
    POST /api/agent/stream          SSE status / result / done
    POST /api/agent/ask             一次返回 AgentResult + requestId
    GET  /api/graph/search?q=       V5 图实体搜索
    GET  /api/graph/neighbors?focus=&depth=

环境变量（platform/.env 里的同名键也认）：
    V5_BFF_HOST/PORT    默认 127.0.0.1:8787
    V5_ROOT             默认 E:\\项目\\v5（借 retrieval.graph_v5 读图）
    V5_GRAPH_PATH       默认 v5_export/kuzu/v5.kuzu
    V5_ROLE_MAP         可选，JSON：{"uid": "boss|sales|rd|admin"}，覆盖默认角色映射
    V5_PG_*             v5 PG 连接（默认 127.0.0.1:5432 / 库 v5 / 用户 postgres）
    V5_LLM_BASE_URL / V5_LLM_API_KEY / V5_LLM_MODEL   模型配置（scenario._planner_cfg）
    V5_JWT_SECRET       本地登录 token 的签名密钥
"""
from __future__ import annotations

import base64
import hmac
import json
import os
import re
import sys
import threading
import time
import urllib.parse
import uuid
from datetime import datetime, timezone
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

from . import admin as ADM
from . import approval as APV
from . import auth
from . import blocks as B
from . import request_log as RL
from . import usage as U
from . import user_files as UF
from . import a2a as A2A

HERE = Path(__file__).resolve().parent
PLATFORM_ROOT = HERE.parent
_V5_ROOT_RAW = auth._setting("V5_ROOT", "")
V5_ROOT = Path(_V5_ROOT_RAW) if _V5_ROOT_RAW else Path(".")   # 缺 V5_ROOT 时 main() 直接退出（不默默猜）
os.environ.setdefault("V5_GRAPH_PATH", "v5_export/kuzu/v5.kuzu")

HOST = os.environ.get("V5_BFF_HOST", "127.0.0.1")
PORT = int(os.environ.get("V5_BFF_PORT", "8787"))
GRAPH_ROLE = os.environ.get("V5_GRAPH_ROLE", "boss")   # 图谱接口目前用 boss 视角全量

ROLE_LABELS = {"boss": "老板", "sales": "销售", "rd": "研发", "admin": "行政", "real": "员工"}
DEFAULT_ROLE_MAP = {
    "demo_sales": "sales",
    "demo_rd": "rd",
    "demo_hr": "admin",
}


def _env_role_map() -> dict[str, str]:
    raw = os.environ.get("V5_ROLE_MAP", "").strip()
    if not raw:
        return {}
    try:
        d = json.loads(raw)
        return {str(k): str(v) for k, v in d.items() if str(v) in ROLE_LABELS}
    except Exception:  # noqa: BLE001
        return {}


ROLE_OVERRIDES = {**DEFAULT_ROLE_MAP, **_env_role_map()}

# (yuxi uid, web sessionId) → yuxi session_id；进程内 + state/sessions.json 持久化
_SESSIONS: dict[tuple[str, str], str] = {}
_SESS_LOCK = threading.Lock()
_STATE_FILE = Path(os.environ.get("V5_BFF_STATE", str(HERE / "state" / "sessions.json")))
# 正在本进程里跑的 requestId（判断一条 running 记录是「还在跑」还是「上次进程留下的」）
_INFLIGHT: set[str] = set()
_CANCEL_REQUESTS: set[str] = set()
_REQ_LOCK = threading.Lock()


def _load_sessions() -> None:
    try:
        arr = json.loads(_STATE_FILE.read_text(encoding="utf-8"))
        for uid, web, sid in arr:
            _SESSIONS[(str(uid), str(web))] = str(sid)
    except Exception:  # noqa: BLE001
        pass


def _save_sessions() -> None:
    try:
        _STATE_FILE.parent.mkdir(parents=True, exist_ok=True)
        arr = [[u, w, s] for (u, w), s in list(_SESSIONS.items())]
        tmp = _STATE_FILE.with_name(_STATE_FILE.name + f".{os.getpid()}.{threading.get_ident()}.tmp")
        tmp.write_text(json.dumps(arr, ensure_ascii=False), encoding="utf-8")
        os.replace(tmp, _STATE_FILE)      # 原子替换：写到一半被杀不会变半截 JSON
    except Exception:  # noqa: BLE001
        pass


_load_sessions()


class YuxiError(Exception):
    def __init__(self, status: int, message: str):
        super().__init__(message)
        self.status = status
        self.message = message


def _me(token: str) -> dict:
    """本地 JWT → 用户行（uid/username/role/department_name）。无效/过期抛 YuxiError(401)。"""
    u = auth.user_from_token(token)
    if not u:
        raise YuxiError(401, "登录已过期，请重新登录")
    return u


# ---------------- 用户 / 角色映射 ----------------

def _has_hr_perm(uid: str) -> bool:
    try:
        conn = auth.v5_connect(options="-c statement_timeout=15000")
        try:
            with conn.cursor() as cur:
                cur.execute(
                    "SELECT 1 FROM v5_user_permissions up JOIN v5_permission_scopes s ON s.perm = up.perm "
                    "WHERE up.uid = %s AND s.scope = 'hr' LIMIT 1", (uid,))
                return cur.fetchone() is not None
        finally:
            conn.close()
    except Exception:  # noqa: BLE001
        return False


def _role_from_scopes(scopes: list[str]) -> str | None:
    """权限包 scope → 界面四角色；唯一一份在 retrieval/actor.role_from_scopes。
    匹配不上返回 None（fail-closed）。"""
    try:
        if str(V5_ROOT) not in sys.path:
            sys.path.insert(0, str(V5_ROOT))
        from retrieval.actor import role_from_scopes   # noqa: PLC0415
        return role_from_scopes(scopes)
    except Exception:  # noqa: BLE001
        return None


def _employee_id(uid: str) -> str:
    """员工绑定：先权限包 profiles（拟造公司），没有就查真实组织 real_employee.uid。"""
    emp = ""
    try:
        cfg = json.loads((V5_ROOT / "tools" / "permission_packages.json").read_text(encoding="utf-8"))
        emp = str(((cfg.get("profiles") or {}).get(uid) or {}).get("employee_id") or "")
    except Exception:  # noqa: BLE001
        emp = ""
    if emp:
        return emp
    try:
        conn = auth.real_v5_connect(options="-c statement_timeout=3000")
        try:
            with conn.cursor() as cur:
                cur.execute("SELECT employee_id FROM real_employee WHERE uid=%s", (str(uid),))
                r = cur.fetchone()
                return str(r[0]) if r else ""
        finally:
            conn.close()
    except Exception:  # noqa: BLE001
        return ""


def _web_role(y: dict) -> str:
    """统一用户 → web 角色：真实企业账号=real；模拟账号=boss/sales/rd/admin。"""
    if y.get("domain") == "real":
        return "real"
    wr = str(y.get("web_role") or y.get("role") or "")
    if wr in ROLE_LABELS:
        return wr
    uname = str(y.get("username") or y.get("uid") or "")
    uid = str(y.get("uid") or uname)
    for k in (uname, uid):
        if k in ROLE_OVERRIDES:
            return ROLE_OVERRIDES[k]
    if y.get("role") == "superadmin":
        return "boss"
    by_scope = _role_from_scopes(_user_scopes(uid))
    if by_scope:
        return by_scope
    return "admin" if _has_hr_perm(uid) else "sales"


def _web_user(y: dict) -> dict:
    uname = str(y.get("username") or y.get("uid") or "")
    uid = str(y.get("uid") or uname)
    role = _web_role(y)
    out = {
        "uid": uid,
        "username": uname,
        "display": str(y.get("display") or uname),
        "role": role,
        "roleLabel": ROLE_LABELS.get(role, role),
        "domain": str(y.get("domain") or "synthetic"),
    }
    emp = _employee_id(uid)
    if emp:
        out["employeeId"] = emp
    return out


def _user_scopes(uid: str) -> list[str]:
    """真实域 → ['real']；模拟域走 v5 原权限中间表。"""
    try:
        conn = auth.real_v5_connect(options="-c statement_timeout=15000")
        try:
            with conn.cursor() as cur:
                cur.execute(
                    "SELECT 1 FROM real_user_permissions up "
                    "JOIN real_permission_scopes s ON s.perm = up.perm "
                    "WHERE up.uid = %s AND s.scope = 'real' LIMIT 1", (str(uid),))
                if cur.fetchone():
                    return ["real"]
        finally:
            conn.close()
    except Exception:  # noqa: BLE001
        pass
    try:
        conn = auth.v5_connect(options="-c statement_timeout=15000")
        try:
            with conn.cursor() as cur:
                cur.execute(
                    "SELECT DISTINCT s.scope FROM v5_user_permissions up "
                    "JOIN v5_permission_scopes s ON s.perm = up.perm WHERE up.uid = %s ORDER BY s.scope",
                    (uid,))
                return [r[0] for r in cur.fetchall()]
        finally:
            conn.close()
    except Exception:  # noqa: BLE001
        return []


def _is_real_account(uid: str, y: dict | None = None) -> bool:
    """当前登录账号是否真实企业域（token domain 或 v5_real 独立授权）。"""
    if y and y.get("domain") == "real":
        return True
    try:
        conn = auth.real_v5_connect(options="-c statement_timeout=3000")
        try:
            with conn.cursor() as cur:
                cur.execute(
                    "SELECT 1 FROM real_user_permissions WHERE uid=%s AND perm='data:real' LIMIT 1",
                    (str(uid),),
                )
                return cur.fetchone() is not None
        finally:
            conn.close()
    except Exception:  # noqa: BLE001
        return False


def _data_version() -> str | None:
    """v5_meta.data_version（管线 10_meta 写的版本指针）；没有/读不到返回 None。"""
    try:
        conn = auth.v5_connect(options="-c statement_timeout=3000")
        try:
            with conn.cursor() as cur:
                cur.execute("select data_version from v5_meta where id=1")
                row = cur.fetchone()
                return str(row[0]) if row and row[0] else None
        finally:
            conn.close()
    except Exception:  # noqa: BLE001
        return None


def _internal_token() -> str:
    """内部调用用（清缓存）：跟 MCP 共用 X-V5-Token（环境变量或 ~/.v5_mcp_token）。"""
    t = os.environ.get("V5_MCP_TOKEN", "").strip()
    if t:
        return t
    try:
        p = Path.home() / ".v5_mcp_token"
        if p.exists():
            return p.read_text(encoding="utf-8").strip()
    except Exception:  # noqa: BLE001
        pass
    return ""


def _is_internal(headers) -> bool:
    want = _internal_token()
    got = (headers.get("X-V5-Token") or "").strip()
    return bool(want and got and hmac.compare_digest(want, got))


def clear_caches() -> list[str]:
    """清本进程的缓存（管线 10_meta 写完 v5_meta 后 POST /api/cache/clear 调）。"""
    cleared: list[str] = []
    try:
        from . import plan_graph
        try:
            plan_graph._TOOLS_CACHE.clear()
        except Exception:  # noqa: BLE001
            plan_graph._TOOLS_CACHE = {}
        cleared.append("tools")
    except Exception:  # noqa: BLE001
        pass
    try:
        from . import scenario
        scenario._CFG_CACHE = None
        scenario._SCHEMA_TEXT = None
        cleared.append("cfg+schema")
    except Exception:  # noqa: BLE001
        pass
    return cleared


def _health_deps() -> dict:
    """健康探针：auth（本地账号库）/ MCP / v5 PG 三样都报出来（前端/运维能看是哪一环挂了）。"""
    deps = {"auth": "down", "mcp": "down", "pg": "down"}
    try:
        deps["auth"] = "ok" if auth.ready() else "down"
    except Exception:  # noqa: BLE001
        pass
    try:
        import urllib.request as _ur
        tok = os.environ.get("V5_MCP_TOKEN", "").strip()
        if not tok:
            p = Path.home() / ".v5_mcp_token"
            if p.exists():
                tok = p.read_text(encoding="utf-8").strip()
        req = _ur.Request(os.environ.get("V5_MCP_HEALTH", "http://127.0.0.1:8771/health"),
                          headers={"X-V5-Token": tok})
        with _ur.urlopen(req, timeout=3) as r:
            j = json.loads(r.read().decode("utf-8", "replace"))
            deps["mcp"] = "ok" if j.get("status") == "ok" else str(j.get("status") or "down")
    except Exception:  # noqa: BLE001
        pass
    try:
        c = auth.v5_connect(options="-c statement_timeout=3000")
        try:
            with c.cursor() as cur:
                cur.execute("select 1")
                cur.fetchone()
            deps["pg"] = "ok"
        finally:
            c.close()
    except Exception:  # noqa: BLE001
        pass
    return deps


def _user_tables(uid: str) -> set[str]:
    """用户 → 权限中间表 → 可见表名集合（图接口按节点 type 套这份表名过滤）。"""
    try:
        conn = auth.v5_connect(options="-c statement_timeout=15000")
        try:
            with conn.cursor() as cur:
                cur.execute(
                    "SELECT DISTINCT t.table_name FROM v5_user_permissions up "
                    "JOIN v5_permission_tables t ON t.perm = up.perm WHERE up.uid = %s", (uid,))
                return {str(r[0]) for r in cur.fetchall()}
        finally:
            conn.close()
    except Exception:  # noqa: BLE001
        return set()


def _filter_graph(g, uid: str) -> dict | None:
    """把 boss 全量视角拿到的 GraphData 按该用户的可见表（=图节点 type）裁一遍。"""
    if not isinstance(g, dict) or g.get("error"):
        return None
    allowed = _user_tables(uid)
    if not allowed:
        return None
    nodes = [n for n in (g.get("nodes") or []) if n.get("type") in allowed]
    ids = {n.get("id") for n in nodes}
    center = g.get("center") or {}
    if not nodes or center.get("id") not in ids:
        return None
    edges = [e for e in (g.get("edges") or [])
             if e.get("source") in ids and e.get("target") in ids]
    out = dict(g)
    out["nodes"] = nodes
    out["edges"] = edges
    out["stats"] = {**(g.get("stats") or {}), "nodes": len(nodes), "edges": len(edges)}
    return out


def _extract_approval_draft(turn_items: list[dict], uid: str) -> dict | None:
    """从本地动作工具调用中提取审批草稿（approval_create_draft 输出），并回读完整详情。"""
    calls: dict[str, str] = {}
    for it in turn_items or []:
        if it.get("type") == "function_call" and it.get("name") in (
            "approval_create_draft", "approval_update_draft", "approval_submit", "approval_list"
        ):
            calls[str(it.get("call_id") or "")] = str(it.get("name") or "")
    draft_id = ""
    for it in turn_items or []:
        if it.get("type") != "function_call_output":
            continue
        name = calls.get(str(it.get("call_id") or ""), "")
        if name not in ("approval_create_draft", "approval_update_draft", "approval_submit"):
            continue
        out = B._parse_out(it.get("output"))
        if isinstance(out, dict) and out.get("id") and not out.get("error"):
            draft_id = str(out["id"])
            if name in ("approval_create_draft", "approval_update_draft"):
                break
    if not draft_id:
        return None
    try:
        detail = APV.get_request(uid, draft_id)
    except Exception:  # noqa: BLE001
        return None
    if not isinstance(detail, dict) or detail.get("error"):
        return None
    return detail


def _assemble_result(answer: str, turn_items: list[dict], uid: str, request_id: str,
                     mode: str = "yuxi-v5", unverified: list[str] | None = None,
                     usage: dict | None = None, question: str = "") -> dict:
    """回答文本 + turn_items → 前端要的 AgentResult（blocks / citations / graph / trace）。"""
    citations, sql_results = B.collect_from_tools(turn_items)
    answer_blocks = B.answer_to_blocks(answer)
    visuals = B.build_visual_blocks(sql_results, answer_blocks, question=question, answer=answer)
    if visuals:
        # 数据可视化统一由 SQL 结果出（chart + table）；回答文本里自带的表格块丢掉，避免「数据」tab 重复
        blocks = [b for b in answer_blocks if b.get("type") not in ("chart", "table")] + visuals
    else:
        blocks = answer_blocks
        if citations:
            # 没有数据表/图时，把前两个来源挂到第一段上，正文下会出现 [1][2] 引用 chip
            ids = [c["id"] for c in citations[:2]]
            for b in blocks:
                if b.get("type") == "paragraph":
                    b["refs"] = ids
                    break
    graph = _graph_from_turn(turn_items, answer, uid)
    # 真实域账号：问题没显式触发图谱工具时，按问题自动挂一个真实子图（组织/部门/岗位/人物/制度）
    if not graph and question and _is_real_account(uid):
        try:
            if str(V5_ROOT) not in sys.path:
                sys.path.insert(0, str(V5_ROOT))
            from retrieval import real_graph as RG  # noqa: PLC0415
            graph = RG.auto_subgraph(question, uid)
        except Exception:  # noqa: BLE001
            graph = None

    calls = [x for x in turn_items if x.get("type") == "function_call"]
    trace = [{"step": i + 1, "tool": c.get("name"), "ok": True} for i, c in enumerate(calls)][:20]

    prefix = "scn-" if str(mode).startswith("scenario") else "yuxi-"
    status = B.classify_status(answer, citations, unverified)
    result = {
        "id": prefix + uuid.uuid4().hex[:8],
        "status": status,
        "blocks": blocks,
        "citations": citations,
        "visualsInWorkbench": True,   # chart/table 只在右侧「数据」工作区展示，答案区只留文字
        "debug": {"trace": trace, "mode": mode, "requestId": request_id},
    }
    if unverified:
        result["debug"]["unverifiedNumbers"] = list(unverified)[:20]
    if usage:
        result["debug"]["usage"] = dict(usage)
    if graph:
        result["graph"] = graph
    scope = B.build_scope(answer, sql_results, citations)
    if scope:
        result["scope"] = scope
    # 审批草稿卡片（真实域任务模式）：agent 调用 approval_create_draft 后回填结构化草稿
    try:
        draft = _extract_approval_draft(turn_items, uid)
        if draft:
            result["approvalDraft"] = draft
    except Exception:  # noqa: BLE001
        pass
    # followUps（main 分支能力移植）
    try:
        follow_ups = B.build_follow_ups(question, answer, status, None)
        if follow_ups:
            result["followUps"] = follow_ups
    except Exception:  # noqa: BLE001
        pass
    # uiRecipe（main 分支能力移植；仅用于 OpenUI 布局提示）
    try:
        if visuals:
            from . import ui_recipe as UIR   # noqa: PLC0415
            opts = B.prepare_visual_options(sql_results, answer_blocks, question=question, answer=answer)
            has_graph = any(c.get("kind") == "graph" for c in citations)
            has_docs = any(c.get("kind") == "document" for c in citations)
            recipe = UIR.select_recipe(question, answer, status, opts, has_graph=has_graph, has_docs=has_docs)
            if not recipe:
                recipe = UIR.fallback_recipe(opts, status=status, has_graph=has_graph, has_docs=has_docs)
            if recipe:
                result["uiRecipe"] = recipe
    except Exception:  # noqa: BLE001
        pass
    return result




def _run_yuxi_question(token: str, uid: str, question: str, web_session_id: str,
                       on_status=None, timeout: float = 300, on_tick=None,
                       on_activity=None,
                       request_id: str | None = None, mode: str | None = None) -> tuple[dict, str]:
    """一整轮：先试计划-执行循环（失败回落砚台多轮链路）→ 取 items → AgentResult。

    request_id：这一整个请求的 id（外部可传：同一请求重入/续跑）；不传就新生成。
    请求台账：开始写 running，运行中更新 stage，成功写 result，失败写 error；
    同一个 request_id 已有线程在跑时直接 409（不并发跑两遍）。
    """
    request_id = str(request_id or ("req-" + uuid.uuid4().hex[:12]))
    with _REQ_LOCK:
        if request_id in _INFLIGHT:
            raise YuxiError(409, "这个请求还在处理中，请稍后凭 requestId 取结果")
        _INFLIGHT.add(request_id)

    def _status(label: str, detail: str | None = None) -> None:
        try:
            RL.update(request_id, stage=str(detail or ""), detail=label)
        except Exception:  # noqa: BLE001
            pass
        if on_status:
            on_status(label, detail)

    try:
        rec = RL.load(request_id)
        if (rec and str(rec.get("uid")) == str(uid) and rec.get("question") == question
                and rec.get("status") == "done" and rec.get("result")):
            return rec["result"], request_id          # 这个请求已经答过了：直接给结果，不重跑
        if rec is None or str(rec.get("uid")) != str(uid) or rec.get("question") != question:
            RL.prune()
            RL.create(request_id, uid, web_session_id, question)
            if mode:
                try:
                    RL.update(request_id, mode=str(mode))
                except Exception:  # noqa: BLE001
                    pass
        elif rec.get("status") == "failed":
            # 上一次是失败的：这次当全新一次尝试——旧的幂等键不能再用（砚台会去重回原轮）
            RL.update(request_id, idem={}, yuxi={"sessionId": None, "turnId": None})
        RL.update(request_id, status="running", stage="understand", detail="正在理解问题", error=None)
        _status("正在理解问题", "understand")

        # 配额闸（默认 V5_QUOTA_ENFORCE=0 = 只记账不拦人；要开限制才设 1）
        try:
            if U.should_block(str(uid)):
                raise YuxiError(429, "今日用量已达配额，明天再试")
        except YuxiError:
            raise
        except Exception:  # noqa: BLE001
            pass

        # 计划-执行循环（唯一引擎：LangGraph 版 plan_graph；classic 已移出项目备份）
        if os.environ.get("V5_PLAN_EXECUTE", "1") == "1":
            pe = None
            try:
                from . import plan_graph
                pe = plan_graph.run(str(uid), question, web_session_id, request_id=request_id, mode=mode,
                                    on_activity=on_activity)
            except Exception:  # noqa: BLE001
                pe = None
            if pe:
                _status("正在查询 V5 数据", "v5")
                usage = pe.get("usage") if isinstance(pe.get("usage"), dict) else None
                if usage is not None:
                    try:
                        rec_u = RL.load(request_id) or {}
                        if not rec_u.get("usageRecorded"):
                            U.record(str(uid), usage, request_id)
                            RL.update(request_id, usageRecorded=True)
                    except Exception:  # noqa: BLE001
                        pass
                if request_id in _CANCEL_REQUESTS:
                    raise YuxiError(499, "已停止生成")
                result = _assemble_result(
                    pe["answer"], pe["turn_items"], str(uid), request_id,
                    mode=str(pe.get("mode") or "plan-execute"),
                    unverified=pe.get("unverified"),
                    usage=usage,
                    question=question,
                )
                RL.update(request_id, status="done", stage="done", detail="已完成", result=result)
                return result, request_id

        # 固定的场景路由（默认关；要开得显式设 V5_SCENARIO_ROUTE=1）
        if os.environ.get("V5_SCENARIO_ROUTE", "0") == "1":
            sc = None
            try:
                from . import scenario
                sc = scenario.answer(str(uid), question, web_session_id)
            except Exception:  # noqa: BLE001
                sc = None
            if sc:
                _status("正在查询 V5 数据", "v5")
                result = _assemble_result(
                    sc["answer"], sc["turn_items"], str(uid), request_id,
                    mode="scenario-" + str(sc.get("scenario") or "?"),
                    question=question,
                )
                RL.update(request_id, status="done", stage="done", detail="已完成", result=result)
                return result, request_id

        # 砚台 agent 回落已切掉（2026-12-23）：plan-execute 规划失败就明确报错让用户重试，
        # 不再提交到砚台 /api/v1/agents/sessions 多轮循环。砚台只剩登录/账号/模型配置在用。
        raise YuxiError(502, "这次没规划出可用的查询计划，请重试一次（问题拆小一点也行）")
    except YuxiError as e:
        RL.update(request_id, status="failed", stage="failed", detail="失败", error=e.message)
        raise
    except Exception as e:  # noqa: BLE001
        RL.update(request_id, status="failed", stage="failed", detail="失败", error=f"{type(e).__name__}: {e}")
        raise
    finally:
        with _REQ_LOCK:
            _INFLIGHT.discard(request_id)
            _CANCEL_REQUESTS.discard(request_id)


def _resume_in_background(token: str, uid: str, rid: str, rec: dict) -> None:
    """断线/重启后凭 requestId 回来查结果的请求：没线程在跑就后台把它接着跑起来。"""
    def go() -> None:
        try:
            _run_yuxi_question(token, uid, str(rec.get("question") or ""),
                               str(rec.get("webSession") or "ui"), request_id=rid,
                               mode=rec.get("mode"))
        except Exception:  # noqa: BLE001  （失败已记进请求台账）
            pass
    threading.Thread(target=go, name=f"resume-{rid}", daemon=True).start()


def _guess_entity_from_answer(answer: str) -> str | None:
    """回答正文里出现过的注册表实体名（最长优先）；用于给工作区「图谱」找一个落点。"""
    try:
        conn = auth.v5_connect(options="-c statement_timeout=15000")
        try:
            with conn.cursor() as cur:
                cur.execute(
                    "SELECT name FROM entity_registry WHERE length(name) >= 2 AND strpos(%s, name) > 0 "
                    "ORDER BY length(name) DESC LIMIT 1", (answer or "",))
                row = cur.fetchone()
                return str(row[0]) if row else None
        finally:
            conn.close()
    except Exception:  # noqa: BLE001
        return None


def _graph_from_turn(turn_items: list[dict], answer: str, uid: str = "") -> dict | None:
    """这一轮碰过实体/图（resolve_entity / kuzu_* / describe(scope=graph)）时，找一个落点生成工作区「图谱」用的 GraphData。

    落点优先级：resolve_entity 的实体 → kuzu cypher 里的 _key → 回答里提到的实体名。
    没碰过图就不给（普通统计题不需要关系图）。
    """
    calls: dict[str, tuple[str, dict]] = {}
    for it in turn_items:
        if it.get("type") == "function_call":
            args = it.get("arguments")
            if isinstance(args, str):
                try:
                    args = json.loads(args)
                except Exception:  # noqa: BLE001
                    args = {}
            calls[it.get("call_id")] = (str(it.get("name") or ""), args if isinstance(args, dict) else {})
    focus = None
    graph_related = False
    for it in turn_items:
        if it.get("type") != "function_call_output":
            continue
        name, args = calls.get(it.get("call_id"), ("", {}))
        out = B._parse_out(it.get("output"))
        # 同学版图谱工具（ask_kg / profile / compare / assess / real_graph）自带 GraphData（已按权限过滤）
        if isinstance(out, dict) and isinstance(out.get("graph"), dict) and out["graph"].get("nodes"):
            g0 = out["graph"]
            if out.get("domain") == "real":
                return g0
            return _filter_graph(g0, uid) if uid else g0
        if name == "resolve_entity":
            graph_related = True
            ent = out.get("entity") if isinstance(out, dict) else None
            if isinstance(ent, dict):
                focus = focus or ent.get("name") or ent.get("id")
        elif name == "kuzu_query" or (name == "describe" and str(args.get("scope") or "").lower() == "graph"):
            graph_related = True
            if args:
                m = re.search(r"_key\s*=\s*['\"]([^'\"]+)['\"]", str(args.get("cypher") or ""))
                if m:
                    focus = focus or m.group(1)
            if not focus and isinstance(out, dict):
                for row in (out.get("rows") or [])[:2]:
                    for v in (row or []):
                        if isinstance(v, str) and re.match(r"^[A-Z]{2,}[A-Z0-9_-]*\d+$", v):
                            focus = v
                            break
                    if focus:
                        break
    if not graph_related or not uid:
        return None
    if not focus:
        focus = _guess_entity_from_answer(answer)
    if not focus:
        return None
    try:
        act = _actor_for(str(uid))
        if not act or not act.get("role"):
            return None
        g = _graph_as(act, "subgraph", str(focus), role=act["role"], depth=2,
                      employee_id=act.get("employee_id") or "")
        if isinstance(g, dict) and g.get("nodes") and not g.get("error"):
            return _filter_graph(g, uid)
    except Exception:  # noqa: BLE001
        pass
    return None


# ---------------- 图谱（借 v5 仓库的 retrieval/graph_v5，读同一份 v5 库 + Kuzu） ----------------

_GRAPH_MOD = None


def _graph():
    global _GRAPH_MOD
    if _GRAPH_MOD is None:
        if str(V5_ROOT) not in sys.path:
            sys.path.insert(0, str(V5_ROOT))
        os.chdir(V5_ROOT)
        from retrieval import graph_v5 as g   # noqa: PLC0415
        _GRAPH_MOD = g
    return _GRAPH_MOD


def _actor_for(uid: str):
    """V5 权限包 → 检索策略（role / tables / scopes / graph_labels / employee_id）。"""
    try:
        if str(V5_ROOT) not in sys.path:
            sys.path.insert(0, str(V5_ROOT))
        from retrieval import actor as actor_mod   # noqa: PLC0415
        return actor_mod.build_actor(uid)
    except Exception:  # noqa: BLE001
        return None


def _graph_as(act: dict, fn_name: str, *args, **kwargs):
    """在 actor 上下文里调 graph_v5（动态角色配置生效：图类型白名单 + 销售行级）。"""
    if str(V5_ROOT) not in sys.path:
        sys.path.insert(0, str(V5_ROOT))
    from retrieval import policy   # noqa: PLC0415
    token = policy.set_actor(act)
    try:
        return getattr(_graph(), fn_name)(*args, **kwargs)
    finally:
        policy.reset_actor(token)


# ---------------- HTTP ----------------

class Handler(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"

    def log_message(self, fmt, *args):
        pass

    def _json(self, code: int, obj) -> None:
        raw = json.dumps(obj, ensure_ascii=False).encode("utf-8")
        self.send_response(code)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(raw)))
        self.end_headers()
        self.wfile.write(raw)

    def _err(self, code: int, status: int, message: str, err_code: str = "ERROR") -> None:
        self._json(code, {"error": {"code": err_code, "message": message}})

    def _token(self) -> str:
        auth = self.headers.get("Authorization") or ""
        return auth[7:].strip() if auth.lower().startswith("bearer ") else ""

    def _boss_user(self) -> dict | None:
        """管理接口（权限管理 / 审核 / 候选转正）的闸：登录且 web 角色是 boss；不过就回错误、返 None。"""
        tok = self._token()
        if not tok:
            self._err(401, 401, "未登录", "UNAUTHORIZED")
            return None
        try:
            y = _me(tok)
        except YuxiError as e:
            self._err(401 if e.status == 401 else 502, e.status, e.message, "UNAUTHORIZED")
            return None
        if _web_role(y) != "boss":
            self._err(403, 403, "只有老板（boss）账号能调用管理接口", "FORBIDDEN")
            return None
        return y

    def _read_json(self) -> dict:
        n = int(self.headers.get("Content-Length") or 0)
        raw = self.rfile.read(n) if n else b"{}"
        return json.loads(raw.decode("utf-8") or "{}")

    def _sse(self, event: str, payload: dict) -> bool:
        try:
            self.wfile.write(
                f"event: {event}\ndata: {json.dumps(payload, ensure_ascii=False)}\n\n".encode("utf-8")
            )
            self.wfile.flush()
            return True
        except (BrokenPipeError, ConnectionResetError, OSError):
            return False

    def do_GET(self) -> None:
        parsed = urllib.parse.urlparse(self.path)
        path = parsed.path
        q = urllib.parse.parse_qs(parsed.query)
        try:
            if path == "/api/health":
                deps = _health_deps()
                body = {"ok": deps["auth"] == "ok" and deps["mcp"] == "ok" and deps["pg"] == "ok",
                        "service": "v5-experience", "deps": deps,
                        "time": datetime.now(timezone.utc).isoformat()}
                dv = _data_version()
                if dv:
                    body["dataVersion"] = dv
                self._json(200, body)
                return
            if path == "/api/auth/me":
                tok = self._token()
                if not tok:
                    self._err(401, 401, "未登录", "UNAUTHORIZED")
                    return
                try:
                    y = _me(tok)
                except YuxiError as e:
                    self._err(401 if e.status == 401 else 502, e.status, e.message, "UNAUTHORIZED")
                    return
                self._json(200, _web_user(y))
                return
            if path == "/api/usage":
                # 当前登录账号当天的模型用量 + 配额状态（默认只记账不限制）
                tok = self._token()
                if not tok:
                    self._err(401, 401, "未登录", "UNAUTHORIZED")
                    return
                try:
                    y = _me(tok)
                except YuxiError as e:
                    self._err(401 if e.status == 401 else 502, e.status, e.message, "UNAUTHORIZED")
                    return
                uid = str(y.get("uid") or y.get("username") or "")
                self._json(200, U.status(uid))
                return
            # ---- 每个账号自己的 agent：我是谁 / 我的收件箱 ----
            if path in ("/api/agent/me", "/api/agent/inbox"):
                tok = self._token()
                if not tok:
                    self._err(401, 401, "未登录", "UNAUTHORIZED")
                    return
                try:
                    y = _me(tok)
                except YuxiError as e:
                    self._err(401 if e.status == 401 else 502, e.status, e.message, "UNAUTHORIZED")
                    return
                uid = str(y.get("uid") or y.get("username") or "")
                from . import agent as AG   # noqa: PLC0415
                if y.get("domain") == "synthetic":
                    if path == "/api/agent/me":
                        self._json(200, {"uid": uid, "name": str(y.get("display") or y.get("username") or uid),
                                         "persona": "模拟数据问答（兼容）", "tools": [], "inboxNew": 0,
                                         "domain": "synthetic"})
                        return
                    st = (q.get("status") or ["new"])[0]
                    self._json(200, {"status": st, "items": []})
                    return
                if path == "/api/agent/me":
                    prof = AG.get_profile(uid)
                    names: list[str] = []
                    try:
                        from . import plan_graph   # noqa: PLC0415
                        names = [t["name"] for t in plan_graph._tools(uid)]
                    except Exception:  # noqa: BLE001
                        pass
                    self._json(200, {"uid": uid, "name": prof["name"], "persona": prof["persona"],
                                     "tools": names, "inboxNew": AG.inbox_new_count(uid), "domain": "real"})
                    return
                st = (q.get("status") or ["new"])[0]
                self._json(200, AG.list_inbox(uid, st))
                return
            # ---- 真实企业数据看板（组织 / 制度 / 审批统计；仅真实域账号） ----
            if path == "/api/real/overview":
                tok = self._token()
                if not tok:
                    self._err(401, 401, "未登录", "UNAUTHORIZED")
                    return
                try:
                    y = _me(tok)
                except YuxiError as e:
                    self._err(401 if e.status == 401 else 502, e.status, e.message, "UNAUTHORIZED")
                    return
                if y.get("domain") != "real":
                    self._err(403, 403, "模拟数据账号仅用于模拟数据问答，不支持真实数据看板", "FORBIDDEN")
                    return
                uid = str(y.get("uid") or y.get("username") or "")
                try:
                    conn = auth.real_v5_connect(options="-c statement_timeout=10000")
                    try:
                        with conn.cursor() as cur:
                            cur.execute("SELECT count(*) FROM real_employee WHERE status='在职'")
                            active = int(cur.fetchone()[0])
                            cur.execute("SELECT count(*) FROM real_employee")
                            total_emp = int(cur.fetchone()[0])
                            cur.execute(
                                "SELECT e.department, count(*), coalesce(d.head_emp,'') "
                                "FROM real_employee e LEFT JOIN real_department d ON d.name=e.department "
                                "WHERE e.status='在职' GROUP BY e.department, d.head_emp "
                                "ORDER BY count(*) DESC, e.department"
                            )
                            depts = []
                            for name, cnt, head_emp in cur.fetchall():
                                head_name = ""
                                if head_emp:
                                    cur.execute("SELECT display_name FROM real_employee WHERE employee_id=%s", (head_emp,))
                                    hr = cur.fetchone()
                                    head_name = hr[0] if hr else ""
                                depts.append({"name": name, "count": int(cnt), "head": head_name})
                            cur.execute(
                                "SELECT position, count(*) FROM real_employee WHERE status='在职' "
                                "GROUP BY position ORDER BY count(*) DESC, position"
                            )
                            positions = [{"name": r[0] or "未设置", "count": int(r[1])} for r in cur.fetchall()]
                            cur.execute(
                                "SELECT category, count(*), coalesce(sum(chunk_count),0) FROM real_documents "
                                "GROUP BY category ORDER BY count(*) DESC, category"
                            )
                            policy_cats = [{"category": r[0] or "未分类", "docs": int(r[1]),
                                            "chunks": int(r[2] or 0)} for r in cur.fetchall()]
                            cur.execute("SELECT count(*), coalesce(sum(chunk_count),0) FROM real_documents")
                            pd, pc = cur.fetchone()
                    finally:
                        conn.close()
                    approvals = APV.stats(uid, "")
                    self._json(200, {
                        "domain": "real",
                        "org": {
                            "totalEmployees": total_emp,
                            "activeEmployees": active,
                            "departments": depts,
                            "positions": positions,
                        },
                        "policies": {
                            "documents": int(pd or 0),
                            "chunks": int(pc or 0),
                            "categories": policy_cats,
                        },
                        "approvals": approvals,
                    })
                except Exception as e:  # noqa: BLE001
                    self._err(500, 500, f"真实看板数据加载失败：{type(e).__name__}: {e}")
                return

            # ---- agent 之间的任务（a2a task）：列表 ----
            if path == "/api/agent/a2a":
                tok = self._token()
                if not tok:
                    self._err(401, 401, "未登录", "UNAUTHORIZED")
                    return
                try:
                    y = _me(tok)
                except YuxiError as e:
                    self._err(401 if e.status == 401 else 502, e.status, e.message, "UNAUTHORIZED")
                    return
                if y.get("domain") != "real":
                    self._err(403, 403, "模拟数据账号没有 a2a 任务", "FORBIDDEN")
                    return
                uid = str(y.get("uid") or y.get("username") or "")
                try:
                    res = A2A.list_tasks(uid, (q.get("box") or ["inbox"])[0], (q.get("status") or [""])[0])
                except Exception as e:  # noqa: BLE001
                    self._err(500, 500, f"a2a 表不可用：{type(e).__name__}: {str(e)[:120]}", "ERROR")
                    return
                if res.get("error"):
                    self._err(400, 400, str(res["error"]), "BAD_REQUEST")
                    return
                self._json(200, res)
                return

            # ---- 用户文件（个人文件库）：列表 ----
            if path == "/api/files":
                tok = self._token()
                if not tok:
                    self._err(401, 401, "未登录", "UNAUTHORIZED")
                    return
                try:
                    y = _me(tok)
                except YuxiError as e:
                    self._err(401 if e.status == 401 else 502, e.status, e.message, "UNAUTHORIZED")
                    return
                if y.get("domain") != "real":
                    self._err(403, 403, "模拟数据账号没有真实用户文件库", "FORBIDDEN")
                    return
                uid = str(y.get("uid") or y.get("username") or "")
                try:
                    inc = (q.get("all") or ["0"])[0] in ("1", "true", "yes")
                    self._json(200, UF.list_files(uid, include_deleted=inc))
                except Exception as e:  # noqa: BLE001
                    self._err(500, 500, f"用户文件库不可用：{type(e).__name__}: {str(e)[:120]}", "ERROR")
                return
            # ---- 审批流程（报销试点）：列表 / 详情 ----
            if path == "/api/approvals" or path.startswith("/api/approvals/"):
                tok = self._token()
                if not tok:
                    self._err(401, 401, "未登录", "UNAUTHORIZED")
                    return
                try:
                    y = _me(tok)
                except YuxiError as e:
                    self._err(401 if e.status == 401 else 502, e.status, e.message, "UNAUTHORIZED")
                    return
                uid = str(y.get("uid") or y.get("username") or "")
                if y.get("domain") != "real":
                    self._err(403, 403, "模拟数据账号仅用于模拟数据问答，请切换真实岗位演示账号使用审批", "FORBIDDEN")
                    return
                is_boss = _web_role(y) == "boss"
                if path == "/api/approvals/stats":
                    res = APV.stats(uid, (q.get("box") or [""])[0])
                elif path == "/api/approvals":
                    box = (q.get("box") or ["mine"])[0]
                    res = APV.list_requests(uid, box, is_boss=is_boss)
                else:
                    rid = path[len("/api/approvals/"):].strip("/")
                    if not rid or "/" in rid:
                        self._err(404, 404, "not found", "NOT_FOUND")
                        return
                    res = APV.get_request(uid, rid, is_boss=is_boss)
                if res.get("error"):
                    msg = str(res["error"])
                    code = 404 if "没有" in msg else (403 if ("无权" in msg or "只有" in msg) else 400)
                    self._err(code, code, msg, "ERROR")
                    return
                self._json(200, res)
                return
            # ---- 管理接口（只有 boss 账号）：权限管理 / inbox 审核 / 候选转正 ----
            if path in ("/api/admin/permissions", "/api/admin/inbox", "/api/admin/candidates"):
                if not self._boss_user():
                    return
                if path == "/api/admin/permissions":
                    self._json(200, ADM.list_permissions())
                    return
                if path == "/api/admin/inbox":
                    st = (q.get("status") or ["pending"])[0]
                    self._json(200, ADM.list_inbox(st))
                    return
                st = (q.get("status") or ["candidate"])[0]
                self._json(200, ADM.list_candidates(st))
                return
            if path == "/api/agent/result":
                # 凭 requestId 取回结果（断线/重启后不用重新提问）：
                #   done → 整份 result；failed → error；pending/running → 进度（没线程在跑就后台续跑）
                tok = self._token()
                if not tok:
                    self._err(401, 401, "未登录", "UNAUTHORIZED")
                    return
                try:
                    y = _me(tok)
                except YuxiError as e:
                    self._err(401 if e.status == 401 else 502, e.status, e.message, "UNAUTHORIZED")
                    return
                uid = str(y.get("uid") or y.get("username") or "")
                rid = (q.get("requestId") or [""])[0].strip()
                if not rid:
                    self._err(400, 400, "缺少 requestId", "BAD_REQUEST")
                    return
                rec = RL.load(rid)
                if not rec or str(rec.get("uid")) != uid:
                    self._err(404, 404, "没有这个请求（或不是你的）", "NOT_FOUND")
                    return
                st = rec.get("status")
                if st == "done":
                    self._json(200, {"status": "done", "requestId": rid, "result": rec.get("result")})
                    return
                if st == "failed":
                    self._json(200, {"status": "failed", "requestId": rid, "error": rec.get("error")})
                    return
                if rid not in _INFLIGHT:
                    _resume_in_background(tok, uid, rid, rec)   # 上次进程中断留下的：后台接着跑
                self._json(200, {"status": "running", "requestId": rid,
                                 "stage": rec.get("stage") or "", "label": rec.get("detail") or ""})
                return
            if path == "/api/audit":
                # 真实域审计日志 / A2A 消息（仅总经理 / 首席科学家 / 执行董事 / 监事）
                tok = self._token()
                if not tok:
                    self._err(401, 401, "未登录", "UNAUTHORIZED")
                    return
                try:
                    y = _me(tok)
                except YuxiError as e:
                    self._err(401 if e.status == 401 else 502, e.status, e.message, "UNAUTHORIZED")
                    return
                if y.get("domain") != "real":
                    self._err(403, 403, "模拟数据账号不支持真实审计 / A2A", "FORBIDDEN")
                    return
                uid = str(y.get("uid") or y.get("username") or "")
                limit = int((q.get("limit") or ["100"])[0] or 100)
                res = APV.list_audit_a2a(uid, limit=min(limit, 300))
                if res.get("error"):
                    self._err(403, 403, str(res["error"]), "FORBIDDEN")
                    return
                self._json(200, res)
                return
            if path == "/api/policies/search":
                # 真实企业域制度检索（独立库 v5_real.real_chunks，必须真实域账号）
                tok = self._token()
                if not tok:
                    self._err(401, 401, "未登录", "UNAUTHORIZED")
                    return
                try:
                    y = _me(tok)
                except YuxiError as e:
                    self._err(401 if e.status == 401 else 502, e.status, e.message, "UNAUTHORIZED")
                    return
                if y.get("domain") != "real":
                    self._err(403, 403, "模拟数据账号仅用于模拟数据问答，不支持真实制度检索", "FORBIDDEN")
                    return
                uid = str(y.get("uid") or y.get("username") or "")
                query = str((q.get("q") or [""])[0]).strip()
                if not query:
                    self._json(200, {"items": [], "query": ""})
                    return
                try:
                    if str(V5_ROOT) not in sys.path:
                        sys.path.insert(0, str(V5_ROOT))
                    from retrieval import real_v5   # noqa: PLC0415
                    hits = real_v5.search(query, uid, k=5)
                    items = [{
                        "doc": h.get("title") or "真实制度",
                        "clause": h.get("chunk_id") or "",
                        "quote": h.get("text") or "",
                        "source": h.get("source_file") or "",
                        "routes": h.get("routes") or [],
                    } for h in hits]
                    self._json(200, {"items": items, "query": query})
                except PermissionError as e:
                    self._err(403, 403, str(e), "FORBIDDEN")
                except Exception as e:  # noqa: BLE001
                    self._err(500, 500, f"真实制度检索失败：{type(e).__name__}: {e}")
                return
            if path in ("/api/graph/search", "/api/graph/neighbors"):
                # 图接口也要登录（之前没鉴权）；具体角色过滤暂按 GRAPH_ROLE（默认 boss 全量）
                tok = self._token()
                if not tok:
                    self._err(401, 401, "未登录", "UNAUTHORIZED")
                    return
                try:
                    y = _me(tok)
                except YuxiError as e:
                    self._err(401 if e.status == 401 else 502, e.status, e.message, "UNAUTHORIZED")
                    return
                # 按我们 V5 的权限中间表：没有授权 scope 的账号不能看图
                uid = str(y.get("uid") or y.get("username") or "")
                if _is_real_account(uid, y):
                    # 真实企业账号：走独立 real.kuzu + ontology/real_ontology.json，不碰模拟图
                    try:
                        if str(V5_ROOT) not in sys.path:
                            sys.path.insert(0, str(V5_ROOT))
                        from retrieval import real_graph as RG  # noqa: PLC0415
                        if path == "/api/graph/search":
                            text = (q.get("q") or [""])[0]
                            res = RG.search_entities(text, uid, limit=60)
                            self._json(200, {"items": (res.get("items") or [])[:16]})
                            return
                        focus = (q.get("focus") or ["余工程师"])[0]
                        depth_raw = str((q.get("depth") or ["auto"])[0]).strip().lower()
                        expand_type = (q.get("expand_type") or [""])[0] or None
                        if depth_raw in ("", "auto", "0"):
                            depth = "auto"
                        else:
                            try:
                                depth = max(1, min(3, int(depth_raw)))
                            except ValueError:
                                depth = "auto"
                        res = RG.subgraph(focus, uid, depth=depth, expand_type=expand_type)
                        if res.get("error"):
                            self._json(404, {"detail": res["error"]})
                            return
                        self._json(200, res)
                    except PermissionError as e:
                        self._err(403, 403, str(e), "FORBIDDEN")
                    except Exception as e:  # noqa: BLE001
                        self._err(500, 500, f"真实图谱暂不可用：{type(e).__name__}: {e}")
                    return
                act = _actor_for(uid)
                if not act:
                    self._err(403, 403, "当前用户没有数据权限（v5_user_permissions 未授权）", "FORBIDDEN")
                    return
                if path == "/api/graph/search":
                    text = (q.get("q") or [""])[0]
                    try:
                        out = _graph_as(act, "search_entities", text, role=act["role"], limit=60,
                                        employee_id=act.get("employee_id") or "")
                    except Exception as e:  # noqa: BLE001
                        self._err(500, 500, f"图库暂不可用：{type(e).__name__}: {e}")
                        return
                    allowed = _user_tables(uid)
                    items = [it for it in (out.get("items") or []) if it.get("type") in allowed][:16]
                    self._json(200, {"items": items})
                    return
                focus = (q.get("focus") or ["字节跳动"])[0]
                depth_raw = str((q.get("depth") or ["2"])[0]).strip().lower()
                expand_type = (q.get("expand_type") or [""])[0] or None
                if depth_raw == "auto":
                    depth = "auto"
                else:
                    try:
                        depth = max(1, min(3, int(depth_raw)))
                    except ValueError:
                        depth = 2
                try:
                    out = _graph_as(act, "subgraph", focus, role=act["role"], depth=depth,
                                    expand_type=expand_type,
                                    employee_id=act.get("employee_id") or "")
                except Exception as e:  # noqa: BLE001
                    self._err(500, 500, f"图库暂不可用：{type(e).__name__}: {e}")
                    return
                if out.get("error"):
                    self._json(404, {"detail": out["error"]})
                    return
                filtered = _filter_graph(out, uid)
                if filtered is None:
                    self._json(404, {"detail": "没有找到这个实体（或当前账号无权查看）"})
                    return
                self._json(200, filtered)
                return
            self._err(404, 404, "not found", "NOT_FOUND")
        except Exception as e:  # noqa: BLE001
            self._err(500, 500, f"{type(e).__name__}: {e}")

    def do_POST(self) -> None:
        parsed = urllib.parse.urlparse(self.path)
        path = parsed.path
        try:
            if path == "/api/auth/login":
                body = self._read_json()
                u = auth.verify_login(str(body.get("username") or ""), str(body.get("password") or ""))
                if not u:
                    self._err(401, 401, "账号或密码不对", "INVALID_CREDENTIALS")
                    return
                self._json(200, {"token": auth.make_token(u), "user": _web_user(u)})
                return
            if path == "/api/auth/logout":
                self.send_response(204)
                self.send_header("Content-Length", "0")
                self.end_headers()
                return
            if path == "/api/cache/clear":
                # 内部钩子（跟 MCP 共用 X-V5-Token）：数据版本变了，清进程内缓存
                if not _is_internal(self.headers):
                    self._err(401, 401, "未授权", "UNAUTHORIZED")
                    return
                self._json(200, {"status": "ok", "cleared": clear_caches()})
                return
            # ---- agent 之间的任务：发 / 回 ----
            if path in ("/api/agent/a2a/send", "/api/agent/a2a/reply"):
                tok = self._token()
                if not tok:
                    self._err(401, 401, "未登录", "UNAUTHORIZED")
                    return
                try:
                    y = _me(tok)
                except YuxiError as e:
                    self._err(401 if e.status == 401 else 502, e.status, e.message, "UNAUTHORIZED")
                    return
                if y.get("domain") != "real":
                    self._err(403, 403, "模拟数据账号没有 a2a 任务", "FORBIDDEN")
                    return
                uid = str(y.get("uid") or y.get("username") or "")
                body = self._read_json()
                try:
                    if path == "/api/agent/a2a/send":
                        res = A2A.send(uid, str(body.get("to_uid") or body.get("toUid") or ""),
                                       str(body.get("intent") or "delegate.task"),
                                       str(body.get("title") or ""), body.get("payload"))
                    else:
                        res = A2A.reply(uid, body.get("task_id") if body.get("task_id") is not None else body.get("id"),
                                        str(body.get("action") or "done"), body.get("result"))
                except Exception as e:  # noqa: BLE001
                    self._err(500, 500, f"a2a 操作失败：{type(e).__name__}: {str(e)[:120]}", "ERROR")
                    return
                if res.get("error"):
                    self._err(400, 400, str(res["error"]), "ERROR")
                    return
                self._json(200, res)
                return
            # ---- 用户文件：上传 / 删除（个人文件库，仅真实域账号） ----
            if path in ("/api/files", "/api/files/delete"):
                tok = self._token()
                if not tok:
                    self._err(401, 401, "未登录", "UNAUTHORIZED")
                    return
                try:
                    y = _me(tok)
                except YuxiError as e:
                    self._err(401 if e.status == 401 else 502, e.status, e.message, "UNAUTHORIZED")
                    return
                if y.get("domain") != "real":
                    self._err(403, 403, "模拟数据账号没有真实用户文件库", "FORBIDDEN")
                    return
                try:
                    _n = int(self.headers.get("Content-Length") or 0)
                except Exception:  # noqa: BLE001
                    _n = 0
                if _n > 110 * 1024 * 1024:
                    self._err(413, 413, "请求太大（上传文件上限约 80MB）", "TOO_LARGE")
                    return
                uid = str(y.get("uid") or y.get("username") or "")
                body = self._read_json()
                try:
                    if path == "/api/files":
                        name = str(body.get("name") or "").strip()
                        if body.get("content_base64") is not None:
                            try:
                                data = base64.b64decode(str(body.get("content_base64") or ""))
                            except Exception:
                                self._err(400, 400, "content_base64 不是有效的 base64", "BAD_REQUEST")
                                return
                        else:
                            data = str(body.get("text") or "").encode("utf-8")
                            name = name or "上传文本.txt"
                        res = UF.add_file(uid, name, data)
                    else:
                        res = UF.delete_file(uid, str(body.get("name") or body.get("query") or ""),
                                             str(body.get("file_id") or ""))
                except Exception as e:  # noqa: BLE001
                    self._err(500, 500, f"用户文件库操作失败：{type(e).__name__}: {str(e)[:120]}", "ERROR")
                    return
                if res.get("error"):
                    if res.get("candidates"):
                        self._json(200, {"ok": False, **res})
                        return
                    self._err(400, 400, str(res["error"]), "ERROR")
                    return
                self._json(200, res)
                return
            if path == "/api/agent/inbox":
                tok = self._token()
                if not tok:
                    self._err(401, 401, "未登录", "UNAUTHORIZED")
                    return
                try:
                    y = _me(tok)
                except YuxiError as e:
                    self._err(401 if e.status == 401 else 502, e.status, e.message, "UNAUTHORIZED")
                    return
                uid = str(y.get("uid") or y.get("username") or "")
                body = self._read_json()
                if body.get("id") is None:
                    self._err(400, 400, "缺少 id", "BAD_REQUEST")
                    return
                from . import agent as AG   # noqa: PLC0415
                try:
                    res = AG.mark_inbox(uid, int(body.get("id")), body.get("action") or "read")
                except Exception as e:  # noqa: BLE001
                    self._err(400, 400, str(e)[:120], "BAD_REQUEST")
                    return
                if res.get("error"):
                    self._err(400, 400, res["error"], "BAD_REQUEST")
                    return
                self._json(200, res)
                return
            # ---- 停止生成（移植 main 的 /api/agent/cancel）----
            if path == "/api/agent/cancel":
                tok = self._token()
                if not tok:
                    self._err(401, 401, "未登录", "UNAUTHORIZED")
                    return
                try:
                    _me(tok)
                except YuxiError as e:
                    self._err(401 if e.status == 401 else 502, e.status, e.message, "UNAUTHORIZED")
                    return
                body = self._read_json()
                rid = str(body.get("requestId") or "").strip()
                if rid:
                    with _REQ_LOCK:
                        _CANCEL_REQUESTS.add(rid)
                self._json(200, {"ok": True, "cancelled": bool(rid), "requestId": rid,
                                 "note": "已标记取消；本轮在下一步完成时终止"})
                return
            # ---- 审批流程（报销试点）：建草稿 / 提交 / 审批 ----
            if path == "/api/approvals" or path.startswith("/api/approvals/"):
                tok = self._token()
                if not tok:
                    self._err(401, 401, "未登录", "UNAUTHORIZED")
                    return
                try:
                    y = _me(tok)
                except YuxiError as e:
                    self._err(401 if e.status == 401 else 502, e.status, e.message, "UNAUTHORIZED")
                    return
                uid = str(y.get("uid") or y.get("username") or "")
                if y.get("domain") != "real":
                    self._err(403, 403, "模拟数据账号仅用于模拟数据问答，请切换真实岗位演示账号使用审批", "FORBIDDEN")
                    return
                if path == "/api/approvals":
                    res = APV.create_draft(uid, self._read_json())
                else:
                    m = re.match(r"^/api/approvals/([^/]+)/(submit|decision|cancel|attachments|draft)$", path)
                    if not m:
                        self._err(404, 404, "not found", "NOT_FOUND")
                        return
                    rid, act = m.group(1), m.group(2)
                    if act == "submit":
                        res = APV.submit(uid, rid)
                    elif act == "draft":
                        body = self._read_json()
                        res = APV.update_draft(uid, rid, body)
                    elif act == "cancel":
                        res = APV.cancel(uid, rid)
                    elif act == "attachments":
                        body = self._read_json()
                        res = APV.add_attachment(uid, rid, str(body.get("name") or ""), str(body.get("kind") or ""))
                    else:
                        body = self._read_json()
                        res = APV.decide(uid, rid, body.get("action"), body.get("comment") or "")
                if res.get("error"):
                    msg = str(res["error"])
                    code = 404 if "没有这个" in msg else (403 if ("无权" in msg or "只能" in msg or "还没轮到" in msg) else 400)
                    self._err(code, code, msg, "ERROR")
                    return
                self._json(200, res)
                return
            if path in ("/api/admin/permissions", "/api/admin/inbox", "/api/admin/candidates"):
                y = self._boss_user()
                if not y:
                    return
                body = self._read_json()
                uid = str(y.get("uid") or y.get("username") or "")
                if path == "/api/admin/permissions":
                    res = ADM.set_permission(body.get("uid"), body.get("perm"), body.get("action"))
                    if res.get("error"):
                        self._err(400, 400, res["error"], "BAD_REQUEST")
                        return
                    if res.get("changed"):
                        res["mcp"] = ADM.rebuild_mcp_roles()
                        res["cleared"] = clear_caches()
                    self._json(200, res)
                    return
                if path == "/api/admin/inbox":
                    res = ADM.review_inbox(body.get("itemId"), body.get("action"), uid,
                                           body.get("note") or "", body.get("scope") or "")
                    if res.get("error"):
                        self._err(400, 400, res["error"], "BAD_REQUEST")
                        return
                    res["cleared"] = clear_caches()
                    res["mcp"] = ADM.clear_mcp_caches()
                    self._json(200, res)
                    return
                res = ADM.review_candidate(body.get("name"), body.get("action"), body.get("type") or "", uid)
                if res.get("error"):
                    self._err(400, 400, res["error"], "BAD_REQUEST")
                    return
                res["mcp"] = ADM.clear_mcp_caches()
                self._json(200, res)
                return
            if path == "/api/agent/stream":
                self._stream()
                return
            if path == "/api/agent/ask":
                tok = self._token()
                if not tok:
                    self._err(401, 401, "未登录", "UNAUTHORIZED")
                    return
                try:
                    y = _me(tok)
                    body = self._read_json()
                    q = str(body.get("question") or "").strip()
                    if not q:
                        self._err(400, 400, "问题不能为空", "EMPTY_QUESTION")
                        return
                    uid = str(y.get("uid") or y.get("username") or "")
                    rid_in = str(body.get("requestId") or "").strip()[:120] or None
                    if rid_in:
                        rec = RL.load(rid_in)
                        if rec and str(rec.get("uid")) != uid:
                            self._err(404, 404, "没有这个请求", "NOT_FOUND")
                            return
                    md = str(body.get("mode") or "").strip().lower()
                    md = md if md in ("task", "query") else None
                    res, rid = _run_yuxi_question(tok, uid, q, str(body.get("sessionId") or "ui"),
                                                  request_id=rid_in, mode=md)
                except YuxiError as e:
                    self._err(e.status, e.status, e.message)
                    return
                self._json(200, {**res, "requestId": rid})
                return
            self._err(404, 404, "not found", "NOT_FOUND")
        except Exception as e:  # noqa: BLE001
            try:
                self._err(500, 500, f"{type(e).__name__}: {e}")
            except Exception:  # noqa: BLE001
                pass

    def _sse_comment(self, text: str = ": keepalive\n\n") -> None:
        try:
            self.wfile.write(text.encode("utf-8"))
            self.wfile.flush()
        except (BrokenPipeError, ConnectionResetError, OSError):
            pass

    def _stream(self) -> None:
        tok = self._token()
        if not tok:
            self._err(401, 401, "未登录", "UNAUTHORIZED")
            return
        try:
            y = _me(tok)
            body = self._read_json()
            question = str(body.get("question") or "").strip()
            web_session = str(body.get("sessionId") or "ui")
            mode = str(body.get("mode") or "").strip().lower()
            mode = mode if mode in ("task", "query") else None
        except YuxiError as e:
            self._err(401 if e.status == 401 else 502, e.status, e.message)
            return
        uid = str(y.get("uid") or y.get("username") or "")
        request_id = str(body.get("requestId") or "").strip()[:120] or ("req-" + uuid.uuid4().hex[:12])
        rec0 = RL.load(request_id)
        if rec0 and str(rec0.get("uid")) != uid:
            self._err(404, 404, "没有这个请求", "NOT_FOUND")
            return
        self.send_response(200)
        self.send_header("Content-Type", "text/event-stream; charset=utf-8")
        self.send_header("Cache-Control", "no-cache, no-transform")
        self.send_header("Connection", "close")
        self.send_header("X-Accel-Buffering", "no")
        self.end_headers()
        self.close_connection = True
        if rec0 and rec0.get("status") == "done" and rec0.get("result"):
            # 这个 requestId 已经跑完过：直接回放结果（断线重连/重复提交不重跑）
            self._sse("result", {"type": "result", "result": rec0["result"]})
            self._sse("done", {"type": "done", "requestId": request_id})
            return
        if not question:
            self._sse("error", {"type": "error", "message": "问题不能为空", "code": "EMPTY_QUESTION"})
            self._sse("done", {"type": "done", "requestId": request_id})
            return

        def on_status(label: str, detail: str | None = None) -> None:
            self._sse("status", {"type": "status", "label": label, "detail": detail or ""})

        def on_activity(payload: dict) -> None:
            data = {"type": "activity", "requestId": request_id}
            if isinstance(payload, dict):
                data.update(payload)
            self._sse("activity", data)

        def on_tick() -> None:
            self._sse_comment(": keepalive\n\n")

        try:
            result, rid = _run_yuxi_question(tok, uid, question, web_session, on_status=on_status,
                                             on_tick=on_tick, on_activity=on_activity,
                                             request_id=request_id, mode=mode)
            # 不带 ui 字段 → 前端用本地 composer 从 blocks 生成 OpenUI
            self._sse("result", {"type": "result", "result": result})
            self._sse("done", {"type": "done", "requestId": rid})
        except YuxiError as e:
            self._sse("error", {"type": "error", "message": e.message, "code": str(e.status)})
            self._sse("done", {"type": "done", "requestId": request_id})
        except Exception as e:  # noqa: BLE001
            self._sse("error", {"type": "error", "message": f"{type(e).__name__}: {e}", "code": "INTERNAL"})
            self._sse("done", {"type": "done", "requestId": request_id})


def _acquire_singleton():
    """单实例锁：锁 experience/state/experience.lock（进程活着/被杀，OS 自动释放）。返回文件对象，进程活着要一直拿着。"""
    p = HERE / "state" / "experience.lock"
    p.parent.mkdir(parents=True, exist_ok=True)
    f = open(p, "a+b")
    try:
        f.seek(0)
        if os.name == "nt":
            import msvcrt
            msvcrt.locking(f.fileno(), msvcrt.LK_NBLCK, 1)
        else:
            import fcntl
            fcntl.flock(f.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
    except OSError:
        try:
            f.close()
        except Exception:  # noqa: BLE001
            pass
        raise SystemExit(f"8787 已有实例在跑（{p} 被占用），别重复起")
    return f


def main() -> int:
    if not auth._setting("V5_ROOT", ""):
        raise SystemExit("缺少 V5_ROOT：在 platform/.env 里设 V5_ROOT=<v5 仓库的路径>")
    _singleton = _acquire_singleton()   # noqa: F841 — 进程活着就一直拿着这把锁
    srv = ThreadingHTTPServer((HOST, PORT), Handler)
    print(f"[experience] http://{HOST}:{PORT}  (本地账号 + 本地模型配置；MCP 见 V5_MCP_URL)", flush=True)
    try:
        srv.serve_forever()
    except KeyboardInterrupt:
        pass
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
