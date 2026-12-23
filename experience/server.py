#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""平台层体验接口服务（web/ 前端 ↔ Yuxi 平台 / V5 图谱）。

web/ 的接口契约见 v5 仓库 docs/体验层接口契约.md；本服务把 web 要的 /api/* 转给
Yuxi 平台（/api/auth/token + /api/v1/agents/sessions + items）+ 本地 V5 图谱。

启动（platform 目录下，用 E:\\项目\\.venv）：
    E:\\项目\\.venv\\Scripts\\python.exe -m experience.server
或：
    .\\experience\\start.ps1

接口：
    POST /api/auth/login            转 Yuxi /api/auth/token（表单）→ {token, user}
    GET  /api/auth/me               转 Yuxi /api/auth/me
    POST /api/auth/logout           204（Yuxi 无服务端登出）
    GET  /api/health                {ok, service, time, yuxi}
    POST /api/agent/stream          建/复用 Yuxi 会话 → SSE status / result / done
    POST /api/agent/ask             一次返回 AgentResult + requestId
    GET  /api/graph/search?q=       V5 图实体搜索
    GET  /api/graph/neighbors?focus=&depth=

环境变量：
    V5_YUXI_BASE        默认 http://127.0.0.1:5050
    V5_BFF_HOST/PORT    默认 127.0.0.1:8787（web 的 vite 代理目标）
    V5_YUXI_AGENT       默认 v5（Yuxi 里 V5 数据助手的 slug）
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
from . import ui_recipe as UIR

HERE = Path(__file__).resolve().parent
PLATFORM_ROOT = HERE.parent


def _load_root_env() -> None:
    """合并后的仓库：默认读取项目根 .env，便于直接启动体验层适配服务。"""
    path = PLATFORM_ROOT / ".env"
    if not path.exists():
        return
    for raw in path.read_text(encoding="utf-8-sig").splitlines():
        line = raw.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        key, value = line.split("=", 1)
        key = key.strip()
        if key:
            os.environ.setdefault(key, value.strip().strip('"').strip("'"))


_load_root_env()
V5_ROOT = Path(os.environ.get("V5_ROOT") or str(PLATFORM_ROOT))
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
        _STATE_FILE.write_text(json.dumps(arr, ensure_ascii=False), encoding="utf-8")
    except Exception:  # noqa: BLE001
        pass


_load_sessions()


class YuxiError(Exception):
    def __init__(self, status: int, message: str):
        super().__init__(message)
        self.status = status
        self.message = message


class QuestionCancelled(Exception):
    """用户在生成过程中主动停止了本轮问题。"""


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
        raise YuxiError(502, f"Yuxi 不可达：{type(e).__name__}: {e}") from None


# ---------------- 用户 / 角色映射 ----------------

def _has_hr_perm(uid: str) -> bool:
    try:
        import psycopg2
        conn = psycopg2.connect(dbname="v5", user="postgres", host="127.0.0.1", connect_timeout=3)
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


def _yuxi_get(token: str, path: str, attempts: int = 3, timeout: float = 60) -> dict:
    """GET 请求带短重试：Yuxi/网络短暂抖动（502/503/504/断连）不一次就判死。"""
    last: YuxiError | None = None
    for i in range(max(1, attempts)):
        try:
            return _yuxi("GET", path, token=token, timeout=timeout)
        except YuxiError as e:
            last = e
            if e.status < 500 or i == attempts - 1:
                raise
            time.sleep(0.6 * (i + 1))
    raise last or YuxiError(502, "Yuxi 不可达")


def _me(token: str) -> dict:
    return _yuxi_get(token, "/api/auth/me", attempts=3, timeout=30)


def _user_scopes(uid: str) -> list[str]:
    """用户 → 权限中间表 → 可见 scope（internal / sales / rd / admin / hr ...）。没有授权就是空。"""
    try:
        import psycopg2
        conn = psycopg2.connect(dbname="v5", user="postgres", host="127.0.0.1", connect_timeout=3)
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
        conn = psycopg2.connect(dbname="v5", user="postgres", host="127.0.0.1", connect_timeout=3)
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


# ---------------- 进行中的问题（供前端中断） ----------------

_ACTIVE_RUNS: dict[str, dict] = {}
_ACTIVE_RUNS_LOCK = threading.Lock()


def _register_run(request_id: str, uid: str, web_session: str) -> dict:
    run = {
        "requestId": request_id,
        "uid": uid,
        "webSession": web_session,
        "sid": None,
        "turnId": None,
        "cancel": threading.Event(),
        "startedAt": time.time(),
    }
    with _ACTIVE_RUNS_LOCK:
        _ACTIVE_RUNS[request_id] = run
    return run


def _update_run(request_id: str, **fields) -> None:
    with _ACTIVE_RUNS_LOCK:
        run = _ACTIVE_RUNS.get(request_id)
        if run:
            run.update(fields)


def _unregister_run(request_id: str) -> None:
    with _ACTIVE_RUNS_LOCK:
        _ACTIVE_RUNS.pop(request_id, None)


def _find_run(uid: str, request_id: str = "", web_session: str = "") -> dict | None:
    with _ACTIVE_RUNS_LOCK:
        if request_id:
            run = _ACTIVE_RUNS.get(request_id)
            if run and run.get("uid") == uid:
                return dict(run)
            return None
        matches = [
            run for run in _ACTIVE_RUNS.values()
            if run.get("uid") == uid
            and (not web_session or run.get("webSession") == web_session)
        ]
        if not matches:
            return None
        return dict(max(matches, key=lambda run: float(run.get("startedAt") or 0)))


def _mark_run_cancelled(request_id: str, uid: str) -> None:
    with _ACTIVE_RUNS_LOCK:
        run = _ACTIVE_RUNS.get(request_id)
        if run and run.get("uid") == uid:
            run["cancel"].set()


def _cancel_yuxi_turn(token: str, sid: str, turn_id: str) -> bool:
    """通知 Yuxi 取消指定轮次；409 视为已在取消/已结束，不报错。"""
    if not (token and sid and turn_id):
        return False
    try:
        _yuxi(
            "POST",
            f"/api/v1/agents/sessions/{sid}/events",
            token=token,
            body={"events": [{"type": "agent.session.input.cancel", "yuxi": {"turn_id": turn_id}}]},
            headers={"Idempotency-Key": str(uuid.uuid4())},
            timeout=20,
        )
        return True
    except YuxiError as e:
        return e.status == 409


def _signal_cancel(token: str, uid: str, request_id: str = "", web_session: str = "") -> dict:
    run = _find_run(uid, request_id, web_session)
    if not run:
        return {"ok": True, "cancelled": False, "reason": "not_running"}
    run["cancel"].set()
    sent = False
    sid, tid = run.get("sid"), run.get("turnId")
    if sid and tid:
        sent = _cancel_yuxi_turn(token, str(sid), str(tid))
    return {
        "ok": True,
        "cancelled": True,
        "requestId": run.get("requestId"),
        "yuxiCancelSent": sent,
    }


# ---------------- 问答：Yuxi 会话 → AgentResult ----------------

def _submit_question(token: str, uid: str, question: str, web_session_id: str) -> tuple[str, str | None, str | None]:
    """提交问题，返回 (yuxi_session_id, 上一轮 turn_id, 新会话的首 turn_id)。"""
    key = (uid, web_session_id)
    with _SESS_LOCK:
        sid = _SESSIONS.get(key)
    if not sid:
        d = _yuxi("POST", "/api/v1/agents/sessions", token=token,
                  body={"agent_id": AGENT_SLUG, "input": question},
                  headers={"Idempotency-Key": str(uuid.uuid4())}, timeout=120)
        sid = d["id"]
        with _SESS_LOCK:
            _SESSIONS[key] = sid
        _save_sessions()
        return sid, None, ((d.get("yuxi") or {}).get("current_turn") or {}).get("id")

    s = _yuxi("GET", f"/api/v1/agents/sessions/{sid}", token=token, timeout=60)
    prev = ((s.get("yuxi") or {}).get("current_turn") or {}).get("id")
    # 上一轮刚取消时，Yuxi 需要一点时间清理 turn；短暂重试，避免“取消后继续追问”报状态冲突
    deadline = time.time() + 12.0
    attempt = 0
    while True:
        try:
            _yuxi("POST", f"/api/v1/agents/sessions/{sid}/events", token=token,
                  body={"events": [{"type": "agent.session.input.message",
                                    "input": [{"role": "user", "content": [{"type": "input_text", "text": question}]}]}]},
                  headers={"Idempotency-Key": str(uuid.uuid4())}, timeout=120)
            break
        except YuxiError as e:
            if e.status == 404:
                with _SESS_LOCK:
                    _SESSIONS.pop(key, None)
                _save_sessions()
                return _submit_question(token, uid, question, web_session_id)
            msg = e.message or ""
            busy = e.status == 409 or any(
                key in msg for key in ("等待控制输入", "取消清理", "正在取消", "cancelling", "cancel cleanup")
            )
            if busy and time.time() < deadline:
                attempt += 1
                time.sleep(min(1.0, 0.35 * attempt))
                continue
            raise
    return sid, prev, None


_TOOL_ACTIVITY_LABELS = {
    "v5_search": "检索文档与原文",
    "v5_sql": "查询业务数据",
    "v5_schema": "查看表结构",
    "v5_entity_lookup": "解析实体",
    "resolve_entity": "解析实体",
    "describe": "查看数据目录",
    "metric_query": "查询指标",
    "ask": "查询指标",
    "semantic_query": "查询语义指标",
    "table_query": "查询表格数据",
    "find_rows": "查询表格明细",
    "aggregate": "做表格聚合",
    "link_query": "查询关联链路",
    "verify": "核对数字",
    "compare": "多实体对照",
    "assess": "计算实体维度",
    "profile": "查看实体档案",
    "entity_facts": "查询实体事实",
    "ask_kg": "查询图谱事实",
    "kuzu_query": "查询知识图谱",
    "kuzu_schema": "查看图谱结构",
    "v5_inbox_add": "写入知识库",
}


def _activity_preview(value, limit: int = 180) -> str:
    if value is None:
        return ""
    if isinstance(value, str):
        text = value
    else:
        try:
            text = json.dumps(value, ensure_ascii=False, default=str)
        except Exception:  # noqa: BLE001
            text = str(value)
    text = " ".join(str(text).split())
    return text if len(text) <= limit else text[:limit] + "…"


def _activity_args_preview(name: str, args) -> str:
    if isinstance(args, str):
        try:
            args = json.loads(args)
        except Exception:  # noqa: BLE001
            return _activity_preview(args)
    if not isinstance(args, dict):
        return _activity_preview(args)
    parts: list[str] = []
    for key in ("q", "query", "metric", "table", "name", "dimension", "period", "sql", "cypher"):
        value = args.get(key)
        if value in (None, ""):
            continue
        if key in ("q", "query", "sql", "cypher"):
            parts.append(_activity_preview(value, 120))
        else:
            parts.append(f"{key}={_activity_preview(value, 60)}")
        if len(parts) >= 3:
            break
    if not parts:
        for key, value in list(args.items())[:3]:
            if value not in (None, ""):
                parts.append(f"{key}={_activity_preview(value, 60)}")
    return " · ".join(parts)[:180]


def _activity_outcome(name: str, out) -> tuple[bool, str, int | None]:
    """把工具输出压成一句步骤摘要；只用于执行过程展示，不改变证据内容。"""
    parsed = B._parse_out(out)
    if isinstance(parsed, dict):
        err = parsed.get("error")
        if err:
            note = parsed.get("note") or parsed.get("message") or err
            return False, f"失败：{_activity_preview(note, 160)}", None
    if name == "v5_search":
        if isinstance(parsed, list):
            count = len(parsed)
        elif isinstance(parsed, dict):
            count = len(parsed.get("hits") or parsed.get("results") or parsed.get("items") or [])
        else:
            count = 0
        return True, (f"命中 {count} 条资料" if count else "没有命中资料"), count
    if isinstance(parsed, list):
        return True, f"返回 {len(parsed)} 条", len(parsed)
    if isinstance(parsed, dict):
        count = None
        rows = parsed.get("rows")
        if isinstance(rows, list):
            count = len(rows)
        elif isinstance(parsed.get("hits"), list):
            count = len(parsed["hits"])
        elif isinstance(parsed.get("facts"), list):
            count = len(parsed["facts"])
        elif parsed.get("n") is not None:
            try:
                count = int(parsed["n"])
            except (TypeError, ValueError):
                count = None
        elif parsed.get("row_count") is not None:
            try:
                count = int(parsed["row_count"])
            except (TypeError, ValueError):
                count = None
        if name == "v5_sql":
            return True, (f"返回 {count} 行" if count is not None else "查询完成"), count
        if name == "kuzu_query":
            return True, (f"返回 {count} 条图谱记录" if count is not None else "图谱查询完成"), count
        if name in {"entity_facts", "profile", "ask_kg"}:
            return True, (f"返回 {count} 条图谱事实" if count is not None else "图谱查询完成"), count
        if name in {"describe", "v5_schema", "kuzu_schema"}:
            note = parsed.get("note")
            return True, (_activity_preview(note, 120) if note else "已获取目录/结构"), count
        if name == "verify":
            if parsed.get("ok") is True:
                return True, "已重算，结果一致", count
            if parsed.get("ok") is False:
                return True, "已重算，结果不一致", count
            return True, "已完成重算", count
        if count is not None:
            if count == 0:
                return True, "没有返回结果", 0
            if name in {"metric_query", "ask", "semantic_query", "table_query", "find_rows",
                        "aggregate", "link_query", "compare", "assess", "resolve_entity"}:
                return True, f"返回 {count} 行", count
            return True, f"返回 {count} 条", count
        note = parsed.get("note") or parsed.get("summary")
        return True, (_activity_preview(note, 120) if note else "完成"), None
    return True, "完成", None


def _activity_message_text(item: dict) -> str:
    content = item.get("content")
    if isinstance(content, str):
        return content
    if isinstance(content, list):
        parts: list[str] = []
        for block in content:
            if isinstance(block, str):
                parts.append(block)
            elif isinstance(block, dict):
                btype = str(block.get("type") or "")
                if btype in {"output_text", "input_text", "text", ""}:
                    text = block.get("text") or block.get("content")
                    if isinstance(text, str):
                        parts.append(text)
        return "\n".join(parts)
    return ""


def _activity_reasoning(item: dict) -> str:
    yuxi = item.get("yuxi") if isinstance(item.get("yuxi"), dict) else {}
    raw = yuxi.get("reasoning")
    parts: list[str] = []

    def add(text) -> None:
        if isinstance(text, str) and text.strip() and text.strip() not in parts:
            parts.append(text.strip())

    if isinstance(raw, dict):
        def order(key):
            try:
                return int(str(key))
            except (TypeError, ValueError):
                return 9999

        for key in sorted(raw.keys(), key=order):
            add(raw.get(key))
    elif isinstance(raw, list):
        for value in raw:
            add(value)
    elif isinstance(raw, str):
        add(raw)
    content = item.get("content")
    if isinstance(content, list):
        for block in content:
            if isinstance(block, dict) and str(block.get("type") or "") in {"reasoning", "thinking"}:
                add(block.get("text") or block.get("reasoning") or block.get("thinking"))
    return "\n".join(parts).strip()


class _TurnActivity:
    """把 Yuxi 公开 items 映射成可展示的步骤事件；同一 stepId 的更新覆盖前一条。"""

    def __init__(self, emit):
        self.emit = emit
        self.steps: dict[str, dict] = {}
        self.order: list[str] = []
        self.seq = 0
        self.sig: dict[str, str] = {}
        self.perf: dict[str, float] = {}
        self.calls: dict[str, dict] = {}
        self.output_done: set[str] = set()

    def upsert(self, step_id: str, **fields) -> None:
        step = self.steps.get(step_id)
        if step is None:
            self.seq += 1
            step = {"stepId": step_id, "seq": self.seq, "status": "running", "kind": "phase", "label": "处理中"}
            self.steps[step_id] = step
            self.order.append(step_id)
        step.update({k: v for k, v in fields.items() if v is not None})
        if step.get("status") == "running" and step_id not in self.perf:
            self.perf[step_id] = time.perf_counter()
        if step.get("status") in {"done", "error"} and step.get("elapsedMs") is None:
            started = self.perf.pop(step_id, None)
            if started is not None:
                step["elapsedMs"] = max(0, round((time.perf_counter() - started) * 1000))
        step["ts"] = datetime.now(timezone.utc).isoformat()
        sig = json.dumps(
            {k: step.get(k) for k in ("kind", "status", "label", "tool", "detail", "reasoning", "elapsedMs")},
            ensure_ascii=False, sort_keys=True, default=str,
        )
        if self.sig.get(step_id) == sig:
            return
        self.sig[step_id] = sig
        if self.emit:
            self.emit({k: v for k, v in step.items() if v not in (None, "")})

    def phase(self, key: str, label: str, status: str = "running", detail: str = "") -> None:
        self.upsert(f"phase:{key}", kind="phase", label=label, status=status, detail=detail or None)

    def process(self, items: list[dict]) -> None:
        for item in items or []:
            if not isinstance(item, dict):
                continue
            itype = str(item.get("type") or "")
            if itype == "function_call":
                call_id = str(item.get("call_id") or item.get("id") or "")
                if not call_id:
                    continue
                name = str(item.get("name") or "工具")
                args = item.get("arguments")
                if isinstance(args, str):
                    try:
                        args = json.loads(args)
                    except Exception:  # noqa: BLE001
                        pass
                step_id = f"call:{call_id}"
                self.calls[call_id] = {"name": name, "step_id": step_id, "args": args}
                if call_id in self.output_done and step_id in self.steps:
                    continue
                self.upsert(
                    step_id, kind="tool", tool=name,
                    label=_TOOL_ACTIVITY_LABELS.get(name, name),
                    detail=_activity_args_preview(name, args),
                    status="running",
                )
            elif itype == "function_call_output":
                call_id = str(item.get("call_id") or "")
                call = self.calls.get(call_id) or {}
                name = str(call.get("name") or item.get("name") or "工具")
                step_id = str(call.get("step_id") or f"call:{call_id or item.get('id')}")
                self.output_done.add(call_id)
                if call and step_id not in self.steps:
                    self.upsert(
                        step_id, kind="tool", tool=name,
                        label=_TOOL_ACTIVITY_LABELS.get(name, name),
                        detail=_activity_args_preview(name, call.get("args")),
                        status="running",
                    )
                err_field = item.get("error")
                if err_field:
                    ok, summary, count = False, f"失败：{_activity_preview(err_field, 160)}", None
                else:
                    ok, summary, count = _activity_outcome(name, item.get("output"))
                item_status = str(item.get("status") or "completed")
                if item_status in {"failed", "incomplete", "error"}:
                    if ok:
                        summary = f"未完成：{summary}"
                    ok = False
                fields: dict = {
                    "kind": "tool", "tool": name,
                    "label": _TOOL_ACTIVITY_LABELS.get(name, name),
                    "status": "done" if ok else "error",
                    "detail": summary,
                }
                if count is not None:
                    fields["rows"] = count
                self.upsert(step_id, **fields)
            elif itype == "message" and item.get("role") == "assistant":
                mid = str(item.get("id") or "")
                text = _activity_message_text(item)
                reasoning = _activity_reasoning(item)
                phase = str(item.get("phase") or "commentary")
                status = "done" if str(item.get("status") or "") == "completed" else "running"
                if reasoning:
                    prior = self.steps.get(f"reasoning:{mid}") or {}
                    shown = reasoning if len(reasoning) <= 8000 else reasoning[:8000] + "…"
                    self.upsert(
                        f"reasoning:{mid}", kind="reasoning", label="模型思考",
                        reasoning=shown,
                        status="done" if prior.get("status") == "done" else status,
                    )
                if text.strip():
                    if phase == "final_answer":
                        self.upsert(
                            "answer", kind="answer",
                            label="正在生成回答" if status == "running" else "回答已生成",
                            status=status,
                        )
                    else:
                        self.upsert(
                            f"note:{mid}", kind="note", label="阶段说明",
                            detail=text.strip()[:800], status=status,
                        )

    def finish(self) -> None:
        for step_id in self.order:
            step = self.steps[step_id]
            if step.get("kind") in {"phase", "answer", "reasoning", "note"} and step.get("status") == "running":
                self.upsert(step_id, status="done")
        for step_id in self.order:
            step = self.steps[step_id]
            if step.get("kind") == "tool" and step.get("status") == "running":
                self.upsert(step_id, status="error", detail="未拿到工具结果（可能中断或超时）")

    def set_final_answer(self, text: str) -> None:
        """把最终回答标成「回答已生成」，并去掉流式阶段同文的「阶段说明」重复步骤。"""
        shown = text.strip() if len(text.strip()) <= 6000 else text.strip()[:6000] + "…"
        for step_id in list(self.order):
            step = self.steps.get(step_id)
            if step and step.get("kind") == "note" and step.get("detail") == shown:
                self.steps.pop(step_id, None)
                self.order.remove(step_id)
                self.sig.pop(step_id, None)
        self.upsert("answer", kind="answer", label="回答已生成", status="done")

    def trace(self) -> list[dict]:
        out: list[dict] = []
        for step_id in self.order:
            step = self.steps[step_id]
            if step.get("kind") != "tool":
                continue
            out.append({
                "step": len(out) + 1,
                "tool": str(step.get("tool") or "tool"),
                "ok": step.get("status") != "error",
                "rows": step.get("rows"),
                "ms": step.get("elapsedMs"),
                "note": str(step.get("detail") or "") if step.get("status") == "error" else "",
            })
        return out


def _wait_turn(token: str, sid: str, prev_turn_id: str | None, first_turn_id: str | None,
               timeout: float = 300, on_tick=None, on_progress=None,
               cancel_event: threading.Event | None = None, on_turn=None) -> dict:
    """等这一轮跑完；返回 session 对象（附 _turn）。

    轮询遇到短暂连接失败（Yuxi/网络抖动）继续等，连续失败多次才报错；
    每 ~10 秒调一次 on_tick（给 SSE 发心跳，防代理/浏览器空闲断开）；
    运行中按 turn 增量拉公开 items，通过 on_progress 推送步骤事件；
    收到 cancel_event 时通知 Yuxi 取消并尽快抛出 QuestionCancelled。
    """
    deadline = time.time() + timeout
    next_tick = time.time() + 10
    poll_errors = 0
    cancel_since: float | None = None
    cancel_sent_turn: str | None = None
    while time.time() < deadline:
        if cancel_event and cancel_event.is_set() and cancel_since is None:
            cancel_since = time.time()
        try:
            s = _yuxi_get(token, f"/api/v1/agents/sessions/{sid}", attempts=2, timeout=30)
            poll_errors = 0
        except YuxiError as e:
            if e.status < 500:
                raise
            poll_errors += 1
            if poll_errors >= 10:
                raise YuxiError(502, f"和 Yuxi 平台断了联系（{e.message}），请稍后重试") from None
            if cancel_event and cancel_event.is_set():
                if cancel_since is None:
                    cancel_since = time.time()
                if time.time() - cancel_since > 5:
                    raise QuestionCancelled()
                cancel_event.wait(1.2)
            else:
                time.sleep(1.2)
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
        new_turn = bool(tid) and (prev_turn_id is None or str(tid) != str(prev_turn_id))
        if on_turn and new_turn and tid:
            try:
                on_turn(str(tid))
            except Exception:  # noqa: BLE001
                pass
        if on_progress and new_turn:
            try:
                d = _yuxi_get(
                    token,
                    f"/api/v1/agents/sessions/{sid}/turns/{tid}/items?limit=100&order=asc",
                    attempts=1, timeout=15,
                )
                on_progress(str(tid), d.get("data") or [])
            except Exception:  # noqa: BLE001
                pass
        terminal = st in ("completed", "failed", "cancelled", "error")
        done = (new_turn and terminal) if prev_turn_id is not None else (terminal and bool(tid))
        if cancel_event and cancel_event.is_set() and not done:
            if new_turn and tid:
                if cancel_sent_turn != str(tid):
                    _cancel_yuxi_turn(token, sid, str(tid))
                    cancel_sent_turn = str(tid)
                raise QuestionCancelled()
            if cancel_since is not None and time.time() - cancel_since > 5:
                raise QuestionCancelled()
        if done:
            s["_turn"] = ct
            return s
        if cancel_event and cancel_event.is_set():
            cancel_event.wait(0.2)
        else:
            time.sleep(0.8)
    raise YuxiError(504, "等 Yuxi 回答超时（可能还在重试网络），请稍后再看或重试")


def _turn_error_detail(token: str, sid: str, turn_id: str) -> str:
    """读这一轮的失败原因（Yuxi turn detail 的 error 字段），读不到就空串。"""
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


def _turn_items(token: str, sid: str, turn_id: str | None = None) -> list[dict]:
    """读取会话/指定轮的公开 items。传 turn_id 时只取这一轮，避免把上一轮步骤混进来。"""
    base = (f"/api/v1/agents/sessions/{sid}/turns/{turn_id}/items"
            if turn_id else f"/api/v1/agents/sessions/{sid}/items")
    items, after = [], None
    while True:
        sep = "&" if "?" in base else "?"
        p = f"{base}{sep}limit=100&order=asc" + (f"&after={after}" if after else "")
        d = _yuxi("GET", p, token=token, timeout=60)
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


def _run_yuxi_question(token: str, uid: str, question: str, web_session_id: str,
                       on_status=None, timeout: float = 300, on_tick=None,
                       on_activity=None, request_id: str | None = None) -> tuple[dict, str]:
    request_id = request_id or ("req-" + uuid.uuid4().hex[:12])
    run = _register_run(request_id, uid, web_session_id)
    try:
        return _run_yuxi_question_inner(
            token, uid, question, web_session_id,
            on_status=on_status, timeout=timeout, on_tick=on_tick,
            on_activity=on_activity, request_id=request_id, run=run,
        )
    finally:
        _unregister_run(request_id)


def _run_yuxi_question_inner(token: str, uid: str, question: str, web_session_id: str,
                             on_status=None, timeout: float = 300, on_tick=None,
                             on_activity=None, request_id: str = "", run: dict | None = None) -> tuple[dict, str]:
    """一整轮：提交 → 等完成（边跑边推步骤）→ 取 items → citations/blocks → AgentResult。"""
    run = run or {}
    tracker = _TurnActivity(on_activity)
    tracker.phase("understand", "理解问题", "running")
    if on_status:
        on_status("正在理解问题", "understand")
    sid, prev_turn, first_turn = _submit_question(token, uid, question, web_session_id)
    _update_run(request_id, sid=sid)
    tracker.phase("understand", "理解问题", "done")
    tracker.phase("query", "查询 V5 数据", "running")
    if on_status:
        on_status("正在查询 V5 数据", "v5")

    def on_progress(_tid: str, progress_items: list[dict]) -> None:
        tracker.process(progress_items)

    def on_turn(turn_id: str) -> None:
        _update_run(request_id, turnId=turn_id)

    s = _wait_turn(
        token, sid, prev_turn, first_turn,
        timeout=timeout, on_tick=on_tick, on_progress=on_progress,
        cancel_event=run.get("cancel"), on_turn=on_turn,
    )
    if run.get("cancel") is not None and run["cancel"].is_set():
        raise QuestionCancelled()
    ct = s.get("_turn") or (s.get("yuxi") or {}).get("current_turn") or {}
    turn_id = ct.get("id")
    if ct.get("status") and ct.get("status") != "completed":
        tracker.phase("query", "查询 V5 数据", "error", "本轮没有正常完成")
        tracker.finish()
        detail = _turn_error_detail(token, sid, str(turn_id or ""))
        raise YuxiError(502, _friendly_turn_error(str(ct.get("status")), detail))
    tracker.phase("query", "查询 V5 数据", "done")
    if on_status:
        on_status("正在整理答案", "compose")
    items = _turn_items(token, sid, str(turn_id) if turn_id else None)
    turn_items = [x for x in items if (not turn_id or not x.get("turn_id") or x.get("turn_id") == turn_id)]
    tracker.process(turn_items)

    msgs = [x for x in turn_items if x.get("type") == "message" and x.get("role") == "assistant"]
    finals = [x for x in msgs if str(x.get("phase") or "") != "commentary"]
    pick = (finals or msgs)[-1] if (finals or msgs) else None
    answer = _flat((pick or {}).get("content")) if pick else ""
    if not answer.strip():
        tracker.finish()
        raise YuxiError(502, "这次没有拿到模型回答（可能网络中断或执行失败），请稍后重试")
    tracker.set_final_answer(answer)
    tracker.finish()

    citations, sql_results = B.collect_from_tools(turn_items)
    answer_blocks = B.answer_to_blocks(answer)
    status = B.classify_status(answer, citations)
    visual_options = B.prepare_visual_options(
        sql_results, answer_blocks, question=question, answer=answer
    )
    chart_blocks = list(visual_options.get("charts") or [])
    table_block = visual_options.get("table")
    has_visual = bool(chart_blocks or table_block)
    if on_status and has_visual:
        on_status("正在选择界面配方", "ui")
    has_graph = any(c.get("kind") == "graph" for c in citations)
    has_docs = any(c.get("kind") == "document" for c in citations)
    recipe = None
    resolved_block = None
    if has_visual:
        try:
            recipe = UIR.select_recipe(
                question, answer, status, visual_options,
                has_graph=has_graph, has_docs=has_docs,
            )
        except Exception:  # noqa: BLE001
            recipe = None
        if not recipe:
            recipe = UIR.fallback_recipe(
                visual_options, status=status, has_graph=has_graph, has_docs=has_docs,
            )
        resolved_block, recipe = UIR.resolve_visual(recipe, visual_options)
    else:
        recipe = {
            "visualComponent": None,
            "chartType": None,
            "visualPlacement": "workbench",
            "visualPosition": "end",
            "layoutTemplate": UIR.fallback_template(
                visual_options, status=status, has_graph=has_graph, has_docs=has_docs,
            ),
            "source": "fallback",
        }
    semantics = visual_options.get("semantics") or {}
    if recipe is not None and semantics.get("reason"):
        recipe["reason"] = semantics["reason"]
    metric_block = visual_options.get("metric")
    progress_block = visual_options.get("progress")
    visuals_in_workbench = True
    total_visuals = len(chart_blocks) + (1 if table_block else 0)
    if total_visuals:
        text_blocks = [b for b in answer_blocks if b.get("type") not in ("chart", "table")]
        if metric_block:
            text_blocks = [b for b in text_blocks if b.get("type") != "metrics"]
            insert_pos = next(
                (i + 1 for i, b in enumerate(text_blocks) if b.get("type") == "paragraph"),
                0,
            )
            text_blocks = text_blocks[:insert_pos] + [metric_block] + text_blocks[insert_pos:]
        if progress_block:
            text_blocks = [b for b in text_blocks if b.get("type") != "progress"]
            insert_pos = next(
                (i + 1 for i, b in enumerate(text_blocks) if b.get("type") == "metrics"),
                next((i + 1 for i, b in enumerate(text_blocks) if b.get("type") == "paragraph"), 0),
            )
            text_blocks = text_blocks[:insert_pos] + [progress_block] + text_blocks[insert_pos:]
        inline_ok = bool(
            resolved_block and recipe
            and recipe.get("visualPlacement") == "inline"
            and total_visuals == 1
        )
        if inline_ok:
            visuals_in_workbench = False
            if recipe.get("visualPosition") == "after_summary":
                insert_at = next(
                    (i + 1 for i, b in enumerate(text_blocks) if b.get("type") == "paragraph"),
                    len(text_blocks),
                )
                blocks = text_blocks[:insert_at] + [resolved_block] + text_blocks[insert_at:]
            else:
                blocks = text_blocks + [resolved_block]
        else:
            # 数据工作区保留「最多 2 个」组件：1–2 张图表，或 1 张图表 + 1 张数据表
            if recipe and recipe.get("visualPlacement") == "inline":
                recipe = {**recipe, "visualPlacement": "workbench"}
            workbench_blocks: list[dict] = []
            for index, chart_block in enumerate(chart_blocks):
                if (index == 0 and resolved_block
                        and resolved_block.get("type") == "chart"):
                    workbench_blocks.append(resolved_block)
                else:
                    workbench_blocks.append(chart_block)
            if table_block:
                workbench_blocks.append(
                    resolved_block
                    if resolved_block and resolved_block.get("type") == "table"
                    else table_block
                )
            chart_final = [b for b in workbench_blocks if b.get("type") == "chart"]
            if len(chart_final) > 1:
                B._diversify_chart_types(chart_final)
            blocks = text_blocks + workbench_blocks
    else:
        blocks = list(answer_blocks)
        if metric_block:
            blocks = [b for b in blocks if b.get("type") != "metrics"]
            insert_pos = next(
                (i + 1 for i, b in enumerate(blocks) if b.get("type") == "paragraph"),
                0,
            )
            blocks = blocks[:insert_pos] + [metric_block] + blocks[insert_pos:]
        if progress_block:
            blocks = [b for b in blocks if b.get("type") != "progress"]
            insert_pos = next(
                (i + 1 for i, b in enumerate(blocks) if b.get("type") == "metrics"),
                next((i + 1 for i, b in enumerate(blocks) if b.get("type") == "paragraph"), 0),
            )
            blocks = blocks[:insert_pos] + [progress_block] + blocks[insert_pos:]
        if citations:
            # 没有数据表/图时，把前两个来源挂到第一段上，正文下会出现 [1][2] 引用 chip
            ids = [c["id"] for c in citations[:2]]
            for b in blocks:
                if b.get("type") == "paragraph":
                    b["refs"] = ids
                    break
    graph = _graph_from_turn(turn_items, question, answer, uid)

    calls = [x for x in turn_items if x.get("type") == "function_call"]
    trace = tracker.trace()[:20] or [
        {"step": i + 1, "tool": c.get("name"), "ok": True}
        for i, c in enumerate(calls)
    ][:20]

    result = {
        "id": "yuxi-" + str(turn_id or uuid.uuid4().hex[:8]),
        "status": status,
        "blocks": blocks,
        "citations": citations,
        "visualsInWorkbench": visuals_in_workbench,
        "debug": {"trace": trace, "mode": "yuxi-v5", "requestId": request_id},
    }
    if recipe:
        result["uiRecipe"] = recipe
    if graph:
        result["graph"] = graph
    scope = B.build_scope(answer, sql_results, citations)
    if scope:
        result["scope"] = scope
    follow_ups = B.build_follow_ups(question, answer, status, semantics)
    if follow_ups:
        result["followUps"] = follow_ups
    return result, request_id


def _guess_entity_from_answer(answer: str) -> str | None:
    """回答正文里出现过的注册表实体名（最长优先）；用于给工作区「图谱」找一个落点。"""
    try:
        import psycopg2
        conn = psycopg2.connect(dbname="v5", user="postgres", host="127.0.0.1", connect_timeout=3)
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


def _graph_call(act: dict | None, fn_name: str, *args, **kwargs):
    if act:
        kwargs.setdefault("role", act["role"])
        kwargs.setdefault("employee_id", act.get("employee_id") or "")
        return _graph_as(act, fn_name, *args, **kwargs)
    kwargs.setdefault("role", GRAPH_ROLE)
    return getattr(_graph(), fn_name)(*args, **kwargs)


def _entities_in_text(text: str, act: dict | None, limit: int = 8) -> list[dict]:
    out: dict[str, dict] = {}
    q = (text or "").strip()
    if not q:
        return []
    try:
        # 先多取一些候选（mentioned_entities 按名字长度优先），再按在原文出现的位置排序截断
        mentions = _graph_call(act, "mentioned_entities", q, limit=max(limit * 8, 80))
        if isinstance(mentions, list):
            for item in mentions:
                if isinstance(item, dict) and item.get("id"):
                    out[str(item["id"])] = {
                        "id": str(item["id"]),
                        "type": str(item.get("type") or ""),
                        "name": str(item.get("name") or ""),
                        "label_cn": str(item.get("label_cn") or ""),
                    }
    except Exception:  # noqa: BLE001
        pass
    for entity_id in re.findall(r"(?<![A-Za-z0-9])[A-Za-z]{2,}-\d{3,}(?![\d-])", q):
        if entity_id.upper() in {key.upper() for key in out}:
            continue
        try:
            resolved = _graph_call(act, "resolve_entity", entity_id)
            best = resolved.get("found") if isinstance(resolved, dict) else None
            if best and best.get("id"):
                out[str(best["id"])] = {
                    "id": str(best["id"]),
                    "type": str(best.get("type") or ""),
                    "name": str(best.get("name") or ""),
                    "label_cn": str(best.get("label_cn") or ""),
                }
        except Exception:  # noqa: BLE001
            pass
    ordered = sorted(
        out.values(),
        key=lambda e: (q.find(str(e.get("name") or "")) if q.find(str(e.get("name") or "")) >= 0 else 10**9,
                       str(e.get("name") or "")),
    )
    return ordered[:limit]


def _collect_fact_pairs(obj, pairs: list[tuple[str, str, str]], depth: int = 0) -> None:
    if depth > 4 or len(pairs) >= 80:
        return
    if isinstance(obj, dict):
        if all(key in obj for key in ("subject", "rel", "object")):
            pairs.append((str(obj.get("subject")), str(obj.get("rel")), str(obj.get("object"))))
        for key in ("facts", "items", "groups", "rows", "cols", "nodes"):
            if key in obj and isinstance(obj.get(key), (list, dict)):
                _collect_fact_pairs(obj[key], pairs, depth + 1)
    elif isinstance(obj, list):
        for item in obj:
            _collect_fact_pairs(item, pairs, depth + 1)


def _extract_tool_entities(out: dict, tool_name: str = "", args: dict | None = None) -> list[dict]:
    found: list[dict] = []

    def add(value) -> None:
        if not isinstance(value, dict):
            return
        entity = value.get("entity") if isinstance(value.get("entity"), dict) else value
        eid = str(entity.get("id") or "")
        name = str(entity.get("name") or "")
        if eid or name:
            found.append({
                "id": eid,
                "name": name,
                "type": str(entity.get("type") or entity.get("label") or ""),
                "label_cn": str(entity.get("label_cn") or ""),
            })

    add(out.get("entity"))
    for key in ("entities", "cols"):
        value = out.get(key)
        if isinstance(value, list):
            for item in value:
                add(item)
    graph = out.get("graph")
    if isinstance(graph, dict):
        for node in graph.get("nodes") or []:
            if isinstance(node, dict) and node.get("id") and not node.get("agg"):
                found.append({
                    "id": str(node["id"]),
                    "name": str(node.get("label") or ""),
                    "type": str(node.get("type") or ""),
                    "label_cn": str(node.get("typeLabel") or ""),
                })
    # 表格类工具返回的实体行（如 table_query employee 的 15 个下属）
    table_name = str(out.get("table_name") or (args or {}).get("table") or "")
    if (tool_name in {"table_query", "find_rows", "aggregate"}
            or out.get("tool") in {"find_rows", "aggregate"}) and table_name:
        rows = out.get("rows")
        if isinstance(rows, list):
            for row in rows[:80]:
                if not isinstance(row, dict):
                    continue
                eid = ""
                for key in (f"{table_name}_id", "employee_id", "customer_id",
                            "contract_id", "project_id", "order_id", "id"):
                    if row.get(key) not in (None, ""):
                        eid = str(row.get(key))
                        break
                name = str(row.get("name") or row.get("customer_name")
                           or row.get("display") or row.get("title") or "")
                if not eid and not name:
                    continue
                found.append({
                    "id": eid,
                    "name": name or eid,
                    "type": table_name,
                    "label_cn": "",
                })
    return found


def _employee_relation_mode(question: str) -> str:
    """识别「某人的下属 / 上级」类问题，用于裁剪相关视图。"""
    q = (question or "").lower()
    if any(k in q for k in ("直属上级", "直接上级", "我的上级", "我的领导", "向谁汇报", "汇报给谁")):
        if not any(k in q for k in ("下属", "属下", "手下")):
            return "manager"
    if any(k in q for k in ("下属", "属下", "手下", "团队成员", "汇报给我", "向我汇报")):
        return "reports"
    return ""


def _employee_relation_graph(act: dict | None, entity: dict, mode: str) -> dict | None:
    """围绕员工实体只保留直系下属/直属上级关系（包含全部下属，不做折叠）。"""
    ref = str(entity.get("id") or entity.get("name") or "")
    if not ref:
        return None
    try:
        g = _graph_call(act, "subgraph", ref, depth=1, max_nodes=200, expand_type="employee")
    except Exception:  # noqa: BLE001
        return None
    if not isinstance(g, dict) or g.get("error") or not g.get("nodes"):
        return None
    center = g.get("center") or {}
    cid = str(center.get("id") or entity.get("id") or "")
    nodes_by_id = {
        str(n.get("id")): n for n in (g.get("nodes") or [])
        if isinstance(n, dict) and n.get("id")
    }
    if cid not in nodes_by_id:
        return None
    kept_ids = {cid}
    edges: list[dict] = []
    for edge in g.get("edges") or []:
        if not isinstance(edge, dict):
            continue
        eid = str(edge.get("id") or "")
        rel = eid.split("|")[1] if "|" in eid else ""
        if rel != "rel_employee_manager" and edge.get("label") != "直属上级":
            continue
        if mode == "reports":
            if str(edge.get("target")) != cid:
                continue
            other = str(edge.get("source"))
            label, source, target = "直属下属", cid, other
        else:
            if str(edge.get("source")) != cid:
                continue
            other = str(edge.get("target"))
            label, source, target = "直属上级", cid, other
        if other not in nodes_by_id or other in kept_ids:
            continue
        kept_ids.add(other)
        edges.append({
            "id": f"{source}|rel_employee_manager|{target}",
            "source": source,
            "target": target,
            "label": label,
        })
    if not edges:
        return None
    nodes: list[dict] = []
    center_node = dict(nodes_by_id[cid])
    center_node["depth"] = 0
    nodes.append(center_node)
    for nid in sorted(kept_ids - {cid}, key=lambda x: str(nodes_by_id[x].get("label") or x)):
        node = dict(nodes_by_id[nid])
        node["depth"] = 1
        nodes.append(node)
    return {
        "center": {
            "id": cid,
            "label": center_node.get("label") or center.get("label") or entity.get("name") or cid,
            "type": center_node.get("type") or "employee",
            "typeLabel": center_node.get("typeLabel") or "员工",
        },
        "nodes": nodes,
        "edges": edges,
        "stats": {"nodes": len(nodes), "edges": len(edges), "mode": "related"},
        "meta": {
            "mode": "related",
            "focus": cid,
            "availableModes": ["related", "full"],
            "relation": "直属下属" if mode == "reports" else "直属上级",
        },
    }


def _graph_from_turn(turn_items: list[dict], question: str, answer: str, uid: str = "") -> dict | None:
    """生成工作区「相关视图」图谱：只保留问题/回答/工具证据相关的节点与关系；全貌由前端按需另取。"""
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

    tool_entities: list[dict] = []
    fact_pairs: list[tuple[str, str, str]] = []
    kuzu_focus = None
    graph_used = False
    graph_tools = {
        "resolve_entity", "entity_facts", "profile", "ask_kg",
        "compare", "assess", "kuzu_query", "v5_entity_lookup",
    }
    for it in turn_items:
        if it.get("type") != "function_call_output":
            continue
        name, args = calls.get(it.get("call_id"), ("", {}))
        out = B._parse_out(it.get("output"))
        if name in graph_tools:
            graph_used = True
        if isinstance(out, dict):
            graph_out = out.get("graph")
            if isinstance(graph_out, dict) and graph_out.get("nodes"):
                graph_used = True
            tool_entities.extend(_extract_tool_entities(out, name, args))
            _collect_fact_pairs(out, fact_pairs)
        if name in ("v5_entity_lookup", "resolve_entity") and isinstance(out, dict):
            ent = out.get("entity") if isinstance(out.get("entity"), dict) else None
            ents = out.get("entities")
            if ent:
                kuzu_focus = kuzu_focus or ent.get("name") or ent.get("id")
            elif isinstance(ents, list) and ents and isinstance(ents[0], dict):
                kuzu_focus = kuzu_focus or ents[0].get("name") or ents[0].get("id")
        elif name in ("kuzu_query", "kuzu_schema"):
            if args:
                m = re.search(r"_key\s*=\s*['\"]([^'\"]+)['\"]", str(args.get("cypher") or ""))
                if m:
                    kuzu_focus = kuzu_focus or m.group(1)
            if not kuzu_focus and isinstance(out, dict):
                for row in (out.get("rows") or [])[:2]:
                    for value in (row or []):
                        if isinstance(value, str) and re.match(r"^[A-Z]{2,}[A-Z0-9_-]*\d+$", value):
                            kuzu_focus = value
                            break
                    if kuzu_focus:
                        break
    # 本轮没有用到知识图谱/图实体工具时，不生成相关视图
    if not graph_used:
        return None
    act = _actor_for(uid) if uid else None
    question_entities = _entities_in_text(question, act, limit=8)
    answer_entities = _entities_in_text(answer, act, limit=20)
    centers: list[dict] = []
    seen_centers: set[str] = set()
    for entity in [*question_entities, *tool_entities, *answer_entities]:
        eid = str(entity.get("id") or "")
        name = str(entity.get("name") or "")
        key = eid or name
        if not key or key in seen_centers:
            continue
        seen_centers.add(key)
        centers.append(entity)
    if not centers and kuzu_focus:
        centers = _entities_in_text(str(kuzu_focus), act, limit=1)
    if not centers:
        guess = _guess_entity_from_answer(answer or question)
        if guess:
            centers = _entities_in_text(guess, act, limit=1)
    if not centers:
        return None

    relation_mode = _employee_relation_mode(question)
    if relation_mode:
        emp = next(
            (e for e in centers
             if str(e.get("type") or "") == "employee" and (e.get("id") or e.get("name"))),
            None,
        )
        if emp:
            special = _employee_relation_graph(act, emp, relation_mode)
            if special:
                return _filter_graph(special, uid) if uid else special

    base_nodes: dict[str, dict] = {}
    base_edges: dict[str, dict] = {}
    center_ids: list[str] = []
    primary_entities = [*question_entities, *tool_entities]
    expand_pool = primary_entities or list(answer_entities)
    expansion: list[dict] = []
    seen_expand: set[str] = set()
    for entity in expand_pool:
        key = str(entity.get("id") or entity.get("name") or "")
        if not key or key in seen_expand:
            continue
        seen_expand.add(key)
        expansion.append(entity)
        if len(expansion) >= 3:
            break
    focus_type = str(centers[0].get("type") or "")
    neighbor_types: dict[str, int] = {}
    for entity in centers[1:]:
        etype = str(entity.get("type") or "")
        if etype and etype != focus_type:
            neighbor_types[etype] = neighbor_types.get(etype, 0) + 1
    expand_type = None
    if neighbor_types:
        best_type, best_count = max(neighbor_types.items(), key=lambda kv: kv[1])
        if best_count >= 2:
            expand_type = best_type
    for entity in expansion:
        ref = str(entity.get("id") or entity.get("name") or "")
        if not ref:
            continue
        try:
            g = _graph_call(
                act, "subgraph", ref, depth=1, max_nodes=160,
                expand_type=expand_type,
            )
        except Exception:  # noqa: BLE001
            continue
        if not isinstance(g, dict) or g.get("error") or not g.get("nodes"):
            continue
        for node in g.get("nodes") or []:
            if isinstance(node, dict) and node.get("id"):
                base_nodes[str(node["id"])] = dict(node)
        for edge in g.get("edges") or []:
            if isinstance(edge, dict) and edge.get("id"):
                base_edges[str(edge["id"])] = dict(edge)
        center = g.get("center") or {}
        if center.get("id"):
            center_ids.append(str(center["id"]))
    # 其余在回答里出现的实体至少作为节点展示（不继续展开邻居，控制节点数）
    for entity in centers:
        eid = str(entity.get("id") or "")
        if not eid or eid in base_nodes:
            continue
        base_nodes[eid] = {
            "id": eid,
            "label": str(entity.get("name") or eid),
            "type": str(entity.get("type") or ""),
            "typeLabel": str(entity.get("label_cn") or ""),
        }
    if not base_nodes:
        return None

    focus_id = str(centers[0].get("id") or "")
    if focus_id not in base_nodes:
        focus_id = center_ids[0] if center_ids and center_ids[0] in base_nodes else next(iter(base_nodes))

    first_para = (answer or "").strip().split("\n\n", 1)[0]
    text_all = f"{question}\n{first_para}"
    wanted_types: set[str] = set()
    try:
        for label, meta in (_graph()._node_types() or {}).items():
            cn = str((meta or {}).get("label_cn") or "")
            if (cn and len(cn) >= 2 and cn in text_all) or (label and label in text_all.lower()):
                wanted_types.add(str(label))
    except Exception:  # noqa: BLE001
        pass
    wanted_rel_labels: set[str] = set()
    type_labels_cn: set[str] = set()
    try:
        node_types = _graph()._node_types() or {}
        for meta in node_types.values():
            cn = str((meta or {}).get("label_cn") or "")
            if cn:
                type_labels_cn.add(cn)
        for rel_name, rel_cn in getattr(_graph(), "REL_ZH", {}).items():
            label = str(rel_cn or "")
            # 「客户」「产品线」这类既像节点类名又像关系名的泛化词不据此扩边，避免把无关邻居拉进来
            if len(label) >= 2 and label in text_all and label not in type_labels_cn:
                wanted_rel_labels.add(label)
    except Exception:  # noqa: BLE001
        pass

    keep_ids: set[str] = {focus_id}
    for entity in [*question_entities, *tool_entities, *answer_entities]:
        eid = str(entity.get("id") or "")
        if eid in base_nodes:
            keep_ids.add(eid)
        name = str(entity.get("name") or "")
        if len(name) >= 2:
            for nid, node in base_nodes.items():
                label = str(node.get("label") or "")
                if label and (label == name or label in name or name in label):
                    keep_ids.add(nid)
    for subject, _rel, obj_text in fact_pairs:
        for value in (subject, obj_text):
            if len(str(value)) < 2:
                continue
            for nid, node in base_nodes.items():
                label = str(node.get("label") or "")
                if label and (label == str(value) or label in str(value) or str(value) in label):
                    keep_ids.add(nid)
    for nid, node in base_nodes.items():
        if str(node.get("type") or "") in wanted_types:
            keep_ids.add(nid)
        label = str(node.get("label") or "")
        node_id = str(node.get("id") or "")
        if (len(label) >= 2 and label in text_all) or (len(node_id) >= 3 and node_id.upper() in text_all.upper()):
            keep_ids.add(nid)
    for edge in base_edges.values():
        if edge.get("label") in wanted_rel_labels and (
            edge.get("source") in keep_ids or edge.get("target") in keep_ids
        ):
            keep_ids.add(str(edge.get("source")))
            keep_ids.add(str(edge.get("target")))

    no_hints = (
        not wanted_types and not wanted_rel_labels and not fact_pairs
        and not tool_entities and not answer_entities and len(question_entities) <= 1
    )
    if (no_hints and len(base_nodes) > 1) or (len(keep_ids) == 1 and len(base_nodes) > 1):
        keep_ids = set(base_nodes.keys())

    kept_nodes: list[dict] = []
    for nid, node in base_nodes.items():
        if nid not in keep_ids:
            continue
        copied = dict(node)
        copied["depth"] = 0 if nid == focus_id else 1
        kept_nodes.append(copied)
    if not kept_nodes:
        return None
    kept_nodes.sort(key=lambda item: (0 if str(item.get("id")) == focus_id else 1, str(item.get("label") or "")))
    focus_node = base_nodes.get(focus_id) or kept_nodes[0]
    kept_ids = {str(item.get("id")) for item in kept_nodes}
    kept_edges = [
        edge for edge in base_edges.values()
        if str(edge.get("source")) in kept_ids and str(edge.get("target")) in kept_ids
    ]
    out = {
        "center": {
            "id": str(focus_node.get("id")),
            "label": focus_node.get("label") or focus_id,
            "type": focus_node.get("type") or "",
            "typeLabel": focus_node.get("typeLabel") or "",
        },
        "nodes": kept_nodes,
        "edges": kept_edges,
        "stats": {
            "nodes": len(kept_nodes),
            "edges": len(kept_edges),
            "mode": "related",
            "question_entities": [str(item.get("name") or item.get("id")) for item in question_entities[:5]],
        },
        "meta": {
            "mode": "related",
            "focus": str(focus_node.get("id")),
            "availableModes": ["related", "full"],
            "questionEntities": [str(item.get("name") or item.get("id")) for item in question_entities[:5]],
        },
    }
    if uid:
        return _filter_graph(out, uid)
    return out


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
                mode = str((q.get("mode") or [""])[0]).strip().lower() or "full"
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
                filtered["meta"] = {
                    "mode": mode,
                    "focus": str((filtered.get("center") or {}).get("id") or ""),
                    "availableModes": ["related", "full"],
                }
                if filtered.get("stats") is not None:
                    filtered["stats"]["mode"] = mode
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
                    d = _yuxi("POST", "/api/auth/token", form={
                        "username": str(body.get("username") or ""),
                        "password": str(body.get("password") or ""),
                    }, timeout=30)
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
            if path == "/api/agent/cancel":
                tok = self._token()
                if not tok:
                    self._err(401, 401, "未登录", "UNAUTHORIZED")
                    return
                try:
                    y = _me(tok)
                    body = self._read_json()
                except YuxiError as e:
                    self._err(401 if e.status == 401 else 502, e.status, e.message, "UNAUTHORIZED")
                    return
                uid = str(y.get("uid") or y.get("username") or "")
                out = _signal_cancel(
                    tok, uid,
                    str(body.get("requestId") or ""),
                    str(body.get("sessionId") or ""),
                )
                self._json(200, out)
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
                    res, rid = _run_yuxi_question(tok, str(y.get("uid") or y.get("username")),
                                                  q, str(body.get("sessionId") or "ui"))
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
        request_id = "req-" + uuid.uuid4().hex[:12]
        self.send_response(200)
        self.send_header("Content-Type", "text/event-stream; charset=utf-8")
        self.send_header("Cache-Control", "no-cache, no-transform")
        self.send_header("Connection", "close")
        self.send_header("X-Accel-Buffering", "no")
        self.end_headers()
        self.close_connection = True
        uid = str(y.get("uid") or y.get("username") or "")

        def send_event(event: str, payload: dict) -> bool:
            ok = self._sse(event, payload)
            if not ok:
                _mark_run_cancelled(request_id, uid)
            return ok

        send_event("start", {"type": "start", "requestId": request_id})
        if not question:
            self._sse("error", {"type": "error", "message": "问题不能为空", "code": "EMPTY_QUESTION"})
            self._sse("done", {"type": "done", "requestId": request_id})
            return

        def on_status(label: str, detail: str | None = None) -> None:
            send_event("status", {"type": "status", "label": label, "detail": detail or ""})

        def on_tick() -> None:
            self._sse_comment(": keepalive\n\n")

        def on_activity(payload: dict) -> None:
            send_event("activity", {"type": "activity", "requestId": request_id, **payload})

        try:
            result, rid = _run_yuxi_question(
                tok, uid, question, web_session,
                on_status=on_status, on_tick=on_tick, on_activity=on_activity,
                request_id=request_id,
            )
            # 不带 ui 字段 → 前端用本地 composer 从 blocks 生成 OpenUI
            self._sse("result", {"type": "result", "result": result})
            self._sse("done", {"type": "done", "requestId": rid})
        except QuestionCancelled:
            self._sse("cancelled", {"type": "cancelled", "requestId": request_id, "message": "已停止生成"})
            self._sse("done", {"type": "done", "requestId": request_id})
        except YuxiError as e:
            self._sse("error", {"type": "error", "message": e.message, "code": str(e.status)})
            self._sse("done", {"type": "done", "requestId": request_id})
        except Exception as e:  # noqa: BLE001
            self._sse("error", {"type": "error", "message": f"{type(e).__name__}: {e}", "code": "INTERNAL"})
            self._sse("done", {"type": "done", "requestId": request_id})


def main() -> int:
    srv = ThreadingHTTPServer((HOST, PORT), Handler)
    print(f"[experience] http://{HOST}:{PORT}  →  Yuxi {YUXI_BASE}  (agent={AGENT_SLUG})", flush=True)
    try:
        srv.serve_forever()
    except KeyboardInterrupt:
        pass
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
