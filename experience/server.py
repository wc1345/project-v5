#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""平台层体验接口服务（web/ 前端 ↔ 砚台平台 / V5 图谱）。

web/ 的接口契约见 v5 仓库 docs/体验层接口契约.md；本服务把 web 要的 /api/* 转给
砚台平台（/api/auth/token + /api/v1/agents/sessions + items）+ 本地 V5 图谱。

启动（platform 目录下，用 E:\\项目\\.venv）：
    E:\\项目\\.venv\\Scripts\\python.exe -m experience.server
或：
    .\\experience\\start.ps1

接口：
    POST /api/auth/login            转砚台 /api/auth/token（表单）→ {token, user}
    GET  /api/auth/me               转砚台 /api/auth/me
    POST /api/auth/logout           204（砚台无服务端登出）
    GET  /api/health                {ok, service, time, yuxi}
    POST /api/agent/stream          建/复用砚台会话 → SSE status / result / done
    POST /api/agent/ask             一次返回 AgentResult + requestId
    GET  /api/graph/search?q=       V5 图实体搜索
    GET  /api/graph/neighbors?focus=&depth=

环境变量：
    V5_YUXI_BASE        默认 http://127.0.0.1:5050
    V5_BFF_HOST/PORT    默认 127.0.0.1:8787（web 的 vite 代理目标）
    V5_YUXI_AGENT       默认 v5（砚台里 V5 数据助手的 slug）
    V5_ROOT             默认 E:\\项目\\v5（借 retrieval.graph_v5 读图）
    V5_GRAPH_PATH       默认 E:\\v5_graph\\v5.kuzu
    V5_ROLE_MAP         可选，JSON：{"用户名": "boss|sales|rd|admin"}，覆盖默认角色映射
"""
from __future__ import annotations

import json
import os
import re
import sys
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
import uuid
from datetime import datetime, timezone
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

from . import blocks as B
from . import request_log as RL

HERE = Path(__file__).resolve().parent
PLATFORM_ROOT = HERE.parent
V5_ROOT = Path(os.environ.get("V5_ROOT", r"E:\项目\v5"))
os.environ.setdefault("V5_GRAPH_PATH", "v5_export/kuzu/v5.kuzu")

YUXI_BASE = os.environ.get("V5_YUXI_BASE", "http://127.0.0.1:5050").rstrip("/")
HOST = os.environ.get("V5_BFF_HOST", "127.0.0.1")
PORT = int(os.environ.get("V5_BFF_PORT", "8787"))
AGENT_SLUG = os.environ.get("V5_YUXI_AGENT", "v5")
GRAPH_ROLE = os.environ.get("V5_GRAPH_ROLE", "boss")   # 图谱接口目前用 boss 视角全量

ROLE_LABELS = {"boss": "老板", "sales": "销售", "rd": "研发", "admin": "行政"}
DEFAULT_ROLE_MAP = {
    "demo_sales": "sales",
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


def _yuxi(method: str, path: str, token: str | None = None, body: dict | None = None,
          form: dict | None = None, headers: dict | None = None, timeout: float = 60) -> dict:
    h = {"Accept": "application/json"}
    if token:
        h["Authorization"] = "Bearer " + token
    if headers:
        h.update(headers)
    data = None
    if form is not None:
        data = urllib.parse.urlencode(form).encode("utf-8")
        h["Content-Type"] = "application/x-www-form-urlencoded"
    elif body is not None:
        data = json.dumps(body, ensure_ascii=False).encode("utf-8")
        h["Content-Type"] = "application/json"
    req = urllib.request.Request(YUXI_BASE + path, data=data, headers=h, method=method)
    try:
        with urllib.request.urlopen(req, timeout=timeout) as r:
            raw = r.read()
            return json.loads(raw) if raw else {}
    except urllib.error.HTTPError as e:
        msg = f"HTTP {e.code}"
        try:
            d = json.loads(e.read())
            det = d.get("detail") or d.get("message") or d.get("error")
            if isinstance(det, list) and det:
                det = det[0].get("msg") if isinstance(det[0], dict) else str(det[0])
            if det:
                msg = str(det)
        except Exception:  # noqa: BLE001
            pass
        raise YuxiError(e.code, msg) from None
    except Exception as e:  # noqa: BLE001
        raise YuxiError(502, f"砚台不可达：{type(e).__name__}: {e}") from None


# ---------------- 用户 / 角色映射 ----------------

def _has_hr_perm(uid: str) -> bool:
    try:
        import psycopg2
        conn = psycopg2.connect(dbname="v5", user="postgres", host="127.0.0.1", connect_timeout=3,
                                     options="-c statement_timeout=15000")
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
    """权限包 scope → 界面四角色；没授权返回 None。"""
    s = set(scopes)
    if not s:
        return None
    if {"internal", "sales", "rd", "admin", "hr"} <= s:
        return "boss"
    if "rd" in s and "sales" not in s and "admin" not in s:
        return "rd"
    if "sales" in s:
        return "sales"
    if "admin" in s or "hr" in s:
        return "admin"
    return "sales"


def _employee_id(uid: str) -> str:
    """权限包 profiles 里的员工绑定（销售个人行级 / 前端 employeeId）。"""
    try:
        cfg = json.loads((V5_ROOT / "tools" / "permission_packages.json").read_text(encoding="utf-8"))
        return str(((cfg.get("profiles") or {}).get(uid) or {}).get("employee_id") or "")
    except Exception:  # noqa: BLE001
        return ""


def _web_role(y: dict) -> str:
    """Yuxi 用户 → web 的四角色（boss/sales/rd/admin）。只影响界面；数据权限由 MCP 侧裁定。"""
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
    out = {"username": uname, "display": uname, "role": role, "roleLabel": ROLE_LABELS[role]}
    emp = _employee_id(uid)
    if emp:
        out["employeeId"] = emp
    return out


def _yuxi_retry(method: str, path: str, token: str | None = None, body: dict | None = None,
                form: dict | None = None, headers: dict | None = None,
                timeout: float = 60, attempts: int = 3) -> dict:
    """_yuxi + 短重试：只对 5xx/断连（YuxiError.status >= 500）重试，4xx 直接抛。
    POST 重试必须由调用方传同一个 Idempotency-Key（砚台按 key 去重，不会重复执行）。"""
    last: YuxiError | None = None
    for i in range(max(1, attempts)):
        try:
            return _yuxi(method, path, token=token, body=body, form=form, headers=headers, timeout=timeout)
        except YuxiError as e:
            last = e
            if e.status < 500 or i == attempts - 1:
                raise
            time.sleep(0.6 * (i + 1))
    raise last or YuxiError(502, "砚台不可达")


def _yuxi_get(token: str, path: str, attempts: int = 3, timeout: float = 60) -> dict:
    """GET 请求带短重试：Yuxi/网络短暂抖动（502/503/504/断连）不一次就判死。"""
    return _yuxi_retry("GET", path, token=token, timeout=timeout, attempts=attempts)


def _me(token: str) -> dict:
    return _yuxi_get(token, "/api/auth/me", attempts=3, timeout=30)


def _user_scopes(uid: str) -> list[str]:
    """用户 → 权限中间表 → 可见 scope（internal / sales / rd / admin / hr ...）。没有授权就是空。"""
    try:
        import psycopg2
        conn = psycopg2.connect(dbname="v5", user="postgres", host="127.0.0.1", connect_timeout=3,
                                     options="-c statement_timeout=15000")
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


def _user_tables(uid: str) -> set[str]:
    """用户 → 权限中间表 → 可见表名集合（图接口按节点 type 套这份表名过滤）。"""
    try:
        import psycopg2
        conn = psycopg2.connect(dbname="v5", user="postgres", host="127.0.0.1", connect_timeout=3,
                                     options="-c statement_timeout=15000")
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


# ---------------- 问答：Yuxi 会话 → AgentResult ----------------

def _submit_question(token: str, uid: str, question: str, web_session_id: str,
                     request_id: str | None = None) -> tuple[str, str | None, str | None]:
    """提交问题，返回 (yuxi_session_id, 上一轮 turn_id, 新会话的首 turn_id)。

    幂等键（建会话、提交事件各一个）记在请求台账里：同一 requestId 跨进程重启再发时仍用同一个键，
    砚台按 key 去重，不会重复建会话或重复提问。
    """
    key = (uid, web_session_id)
    rec = RL.load(request_id) if request_id else None
    idem = dict((rec or {}).get("idem") or {})

    def _save_idem() -> None:
        if request_id:
            RL.update(request_id, idem=dict(idem))

    with _SESS_LOCK:
        sid = _SESSIONS.get(key)
    if not sid:
        # 同一个 Idempotency-Key 重试：砚台对重复 key 返回同一会话和回执，不会重复建会话
        ck = idem.get("create") or str(uuid.uuid4())
        idem["create"] = ck
        _save_idem()
        d = _yuxi_retry("POST", "/api/v1/agents/sessions", token=token,
                        body={"agent_id": AGENT_SLUG, "input": question},
                        headers={"Idempotency-Key": ck}, timeout=120, attempts=3)
        sid = d["id"]
        with _SESS_LOCK:
            _SESSIONS[key] = sid
        _save_sessions()
        tid = ((d.get("yuxi") or {}).get("current_turn") or {}).get("id")
        if request_id:
            RL.update(request_id, yuxi={"sessionId": sid, "turnId": tid})
        return sid, None, tid

    s = _yuxi_get(token, f"/api/v1/agents/sessions/{sid}", attempts=3, timeout=60)
    prev = ((s.get("yuxi") or {}).get("current_turn") or {}).get("id")
    ek = idem.get("event") or str(uuid.uuid4())
    idem["event"] = ek
    _save_idem()
    try:
        # 同一 key 重试：网络抖动/超时但砚台已收到时，重复提交不会多出一条消息
        _yuxi_retry("POST", f"/api/v1/agents/sessions/{sid}/events", token=token,
                    body={"events": [{"type": "agent.session.input.message",
                                      "input": [{"role": "user", "content": [{"type": "input_text", "text": question}]}]}]},
                    headers={"Idempotency-Key": ek}, timeout=120, attempts=3)
    except YuxiError as e:
        if e.status == 404:      # 砚台那边会话没了（比如平台重建）→ 清掉映射，重开个会话再提交
            with _SESS_LOCK:
                _SESSIONS.pop(key, None)
            _save_sessions()
            idem.pop("create", None)
            idem.pop("event", None)
            _save_idem()
            return _submit_question(token, uid, question, web_session_id, request_id)
        raise
    if request_id:
        RL.update(request_id, yuxi={"sessionId": sid, "turnId": None})
    return sid, prev, None


def _wait_turn(token: str, sid: str, prev_turn_id: str | None, first_turn_id: str | None,
               timeout: float = 300, on_tick=None) -> dict:
    """等这一轮跑完；返回 session 对象（附 _turn）。

    轮询遇到短暂连接失败（Yuxi/网络抖动）继续等，连续失败多次才报错；
    每 ~10 秒调一次 on_tick（给 SSE 发心跳，防代理/浏览器空闲断开）。
    """
    deadline = time.time() + timeout
    next_tick = time.time() + 10
    poll_errors = 0
    while time.time() < deadline:
        try:
            s = _yuxi_get(token, f"/api/v1/agents/sessions/{sid}", attempts=2, timeout=30)
            poll_errors = 0
        except YuxiError as e:
            if e.status < 500:
                raise
            poll_errors += 1
            if poll_errors >= 10:
                raise YuxiError(502, f"和砚台平台断了联系（{e.message}），请稍后重试") from None
            time.sleep(0.4)
            continue
        if on_tick and time.time() >= next_tick:
            try:
                on_tick()
            except Exception:  # noqa: BLE001
                pass
            next_tick = time.time() + 10
        ct = (s.get("yuxi") or {}).get("current_turn") or {}
        tid, st = ct.get("id"), ct.get("status")
        if ct.get("waitpoint"):
            raise YuxiError(409, "需要人工确认/审批，当前体验层不支持")
        terminal = st in ("completed", "failed", "cancelled", "error")
        if prev_turn_id is not None:
            # 多轮：等出现新的 turn（id 不同）并跑到终态
            done = tid != prev_turn_id and terminal
        else:
            done = terminal and bool(tid)
        if done:
            s["_turn"] = ct
            return s
        time.sleep(0.4)
    raise YuxiError(504, "等砚台回答超时（可能还在重试网络），请稍后再看或重试")


def _turn_error_detail(token: str, sid: str, turn_id: str) -> str:
    """读这一轮的失败原因（砚台 turn detail 的 error 字段），读不到就空串。"""
    try:
        d = _yuxi_get(token, f"/api/v1/agents/sessions/{sid}/turns/{turn_id}", attempts=2, timeout=20)
        err = d.get("error")
        if isinstance(err, dict):
            return str(err.get("message") or err.get("detail") or err.get("code") or err)[:200]
        return str(err or "")[:200]
    except Exception:  # noqa: BLE001
        return ""


def _friendly_turn_error(status: str, detail: str) -> str:
    low = (detail or "").lower()
    net = any(k in low for k in (
        "timeout", "timed out", "connection", "network", "connect", "502", "503", "504",
        "apiconnection", "apitimeout", "service unavailable", "remote protocol", "network is unreachable",
    ))
    if status == "cancelled":
        return "这一轮被取消了，还没答完；需要的话重新问一次"
    if net:
        return "模型服务刚才网络中断/超时了，这次没答完，请稍后重试"
    msg = "这次处理失败了，请稍后重试"
    if detail:
        msg += f"（{detail[:100]}）"
    return msg


def _turn_items(token: str, sid: str) -> list[dict]:
    items, after = [], None
    while True:
        p = f"/api/v1/agents/sessions/{sid}/items?limit=100&order=asc" + (f"&after={after}" if after else "")
        d = _yuxi_get(token, p, attempts=3, timeout=60)
        items.extend(d.get("data") or [])
        if not d.get("has_more"):
            return items
        after = d.get("last_id")


def _flat(o) -> str:
    if o is None:
        return ""
    if isinstance(o, str):
        return o
    if isinstance(o, list):
        return "\n".join(_flat(x) for x in o)
    if isinstance(o, dict):
        return str(o.get("text", "")) if "text" in o else json.dumps(o, ensure_ascii=False)
    return str(o)


def _assemble_result(answer: str, turn_items: list[dict], uid: str, request_id: str,
                     mode: str = "yuxi-v5") -> dict:
    """回答文本 + turn_items → 前端要的 AgentResult（blocks / citations / graph / trace）。"""
    citations, sql_results = B.collect_from_tools(turn_items)
    answer_blocks = B.answer_to_blocks(answer)
    visuals = B.build_visual_blocks(sql_results, answer_blocks)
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

    calls = [x for x in turn_items if x.get("type") == "function_call"]
    trace = [{"step": i + 1, "tool": c.get("name"), "ok": True} for i, c in enumerate(calls)][:20]

    prefix = "scn-" if str(mode).startswith("scenario") else "yuxi-"
    result = {
        "id": prefix + uuid.uuid4().hex[:8],
        "status": B.classify_status(answer, citations),
        "blocks": blocks,
        "citations": citations,
        "visualsInWorkbench": True,   # chart/table 只在右侧「数据」工作区展示，答案区只留文字
        "debug": {"trace": trace, "mode": mode, "requestId": request_id},
    }
    if graph:
        result["graph"] = graph
    scope = B.build_scope(answer, sql_results, citations)
    if scope:
        result["scope"] = scope
    return result




def _run_yuxi_question(token: str, uid: str, question: str, web_session_id: str,
                       on_status=None, timeout: float = 300, on_tick=None,
                       request_id: str | None = None) -> tuple[dict, str]:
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
        elif rec.get("status") == "failed":
            # 上一次是失败的：这次当全新一次尝试——旧的幂等键不能再用（砚台会去重回原轮）
            RL.update(request_id, idem={}, yuxi={"sessionId": None, "turnId": None})
        RL.update(request_id, status="running", stage="understand", detail="正在理解问题", error=None)
        _status("正在理解问题", "understand")

        # 计划-执行循环：同一个主模型先出工具计划 → 宿主直接执行 → 主模型作答（默认开；失败回落砚台）
        if os.environ.get("V5_PLAN_EXECUTE", "1") == "1":
            pe = None
            try:
                from . import plan_execute
                pe = plan_execute.run(str(uid), question, web_session_id, request_id=request_id)
            except Exception:  # noqa: BLE001
                pe = None
            if pe:
                _status("正在查询 V5 数据", "v5")
                result = _assemble_result(
                    pe["answer"], pe["turn_items"], str(uid), request_id,
                    mode=str(pe.get("mode") or "plan-execute"),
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
                )
                RL.update(request_id, status="done", stage="done", detail="已完成", result=result)
                return result, request_id

        rec_y = (RL.load(request_id) or {}).get("yuxi") or {}
        if rec_y.get("sessionId"):
            # 断点续跑且上次已把问题提交进砚台（有 sessionId）→ 不重复提交，直接等/取回这一轮
            sid, prev_turn, first_turn = str(rec_y["sessionId"]), None, None
        else:
            sid, prev_turn, first_turn = _submit_question(token, uid, question, web_session_id, request_id)
        _status("正在查询 V5 数据", "v5")
        s = _wait_turn(token, sid, prev_turn, first_turn, timeout=timeout, on_tick=on_tick)
        ct = s.get("_turn") or (s.get("yuxi") or {}).get("current_turn") or {}
        turn_id = ct.get("id")
        if turn_id:
            RL.update(request_id, yuxi={"sessionId": sid, "turnId": turn_id})
        if ct.get("status") and ct.get("status") != "completed":
            detail = _turn_error_detail(token, sid, str(turn_id or ""))
            raise YuxiError(502, _friendly_turn_error(str(ct.get("status")), detail))
        _status("正在整理答案", "compose")
        items = _turn_items(token, sid)
        turn_items = [x for x in items if (not turn_id or x.get("turn_id") == turn_id)]

        msgs = [x for x in turn_items if x.get("type") == "message" and x.get("role") == "assistant"]
        finals = [x for x in msgs if str(x.get("phase") or "") != "commentary"]
        pick = (finals or msgs)[-1] if (finals or msgs) else None
        answer = _flat((pick or {}).get("content")) if pick else ""
        if not answer.strip():
            raise YuxiError(502, "这次没有拿到模型回答（可能网络中断或执行失败），请稍后重试")

        result = _assemble_result(answer, turn_items, str(uid), request_id, mode="yuxi-v5")
        RL.update(request_id, status="done", stage="done", detail="已完成", result=result)
        return result, request_id
    except YuxiError as e:
        RL.update(request_id, status="failed", stage="failed", detail="失败", error=e.message)
        raise
    except Exception as e:  # noqa: BLE001
        RL.update(request_id, status="failed", stage="failed", detail="失败", error=f"{type(e).__name__}: {e}")
        raise
    finally:
        with _REQ_LOCK:
            _INFLIGHT.discard(request_id)


def _resume_in_background(token: str, uid: str, rid: str, rec: dict) -> None:
    """断线/重启后凭 requestId 回来查结果的请求：没线程在跑就后台把它接着跑起来。"""
    def go() -> None:
        try:
            _run_yuxi_question(token, uid, str(rec.get("question") or ""),
                               str(rec.get("webSession") or "ui"), request_id=rid)
        except Exception:  # noqa: BLE001  （失败已记进请求台账）
            pass
    threading.Thread(target=go, name=f"resume-{rid}", daemon=True).start()


def _guess_entity_from_answer(answer: str) -> str | None:
    """回答正文里出现过的注册表实体名（最长优先）；用于给工作区「图谱」找一个落点。"""
    try:
        import psycopg2
        conn = psycopg2.connect(dbname="v5", user="postgres", host="127.0.0.1", connect_timeout=3,
                                     options="-c statement_timeout=15000")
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
        # 同学版图谱工具（ask_kg / profile / compare / assess）自带 GraphData（已按权限过滤）
        if isinstance(out, dict) and isinstance(out.get("graph"), dict) and out["graph"].get("nodes"):
            g0 = out["graph"]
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
    if not graph_related:
        return None
    if not focus:
        focus = _guess_entity_from_answer(answer)
    if not focus:
        return None
    try:
        g = _graph().subgraph(str(focus), role=GRAPH_ROLE, depth=2)
        if uid:
            return _filter_graph(g, uid)
        if isinstance(g, dict) and g.get("nodes") and not g.get("error"):
            return g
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
                y = "down"
                try:
                    y = _yuxi("GET", "/api/system/ready", timeout=5).get("status", "ok")
                except Exception:  # noqa: BLE001
                    pass
                self._json(200, {"ok": y == "ready", "service": "v5-experience", "yuxi": y,
                                 "time": datetime.now(timezone.utc).isoformat()})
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
                try:
                    d = _yuxi_retry("POST", "/api/auth/token", form={
                        "username": str(body.get("username") or ""),
                        "password": str(body.get("password") or ""),
                    }, timeout=30, attempts=3)
                except YuxiError as e:
                    self._err(401, 401, "账号或密码不对" if e.status in (400, 401) else e.message,
                              "INVALID_CREDENTIALS")
                    return
                self._json(200, {"token": d.get("access_token", ""), "user": _web_user(d)})
                return
            if path == "/api/auth/logout":
                self.send_response(204)
                self.send_header("Content-Length", "0")
                self.end_headers()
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
                    res, rid = _run_yuxi_question(tok, uid, q, str(body.get("sessionId") or "ui"),
                                                  request_id=rid_in)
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

        def on_tick() -> None:
            self._sse_comment(": keepalive\n\n")

        try:
            result, rid = _run_yuxi_question(tok, uid, question, web_session, on_status=on_status,
                                             on_tick=on_tick, request_id=request_id)
            # 不带 ui 字段 → 前端用本地 composer 从 blocks 生成 OpenUI
            self._sse("result", {"type": "result", "result": result})
            self._sse("done", {"type": "done", "requestId": rid})
        except YuxiError as e:
            self._sse("error", {"type": "error", "message": e.message, "code": str(e.status)})
            self._sse("done", {"type": "done", "requestId": request_id})
        except Exception as e:  # noqa: BLE001
            self._sse("error", {"type": "error", "message": f"{type(e).__name__}: {e}", "code": "INTERNAL"})
            self._sse("done", {"type": "done", "requestId": request_id})


def main() -> int:
    srv = ThreadingHTTPServer((HOST, PORT), Handler)
    print(f"[experience] http://{HOST}:{PORT}  →  砚台 {YUXI_BASE}  (agent={AGENT_SLUG})", flush=True)
    try:
        srv.serve_forever()
    except KeyboardInterrupt:
        pass
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
