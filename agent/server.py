"""V5 本地 API 服务（替换 web/mock 的 8787 Node mock）。

提供 web/ 现有的 /api/auth、/api/agent、/api/graph 形状；浏览器只带登录
token，服务端解析角色后调用 V4 架构的 agent，MCP 请求头 X-Role 由服务端
自动注入，浏览器不能自己指定角色。
"""
from __future__ import annotations

import argparse
import json
import secrets
import threading
import time
import urllib.parse
from datetime import datetime, timezone
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any

from retrieval import docs_v5, graph_v5, tables_v5
from retrieval.policy import load_roles

from . import answer_adapter
from .auth import get_app_user, verify_password
from .collector import EvidenceCollector
from .config import (
    API_HOST,
    API_PORT,
    LLM_API_KEY,
    LLM_BASE,
    LLM_MODEL,
    MCP_URL,
    require_llm,
)

ROLE_LABELS = {key: cfg.get("role_label") or key for key, cfg in load_roles().items()}
SESSION_LOCK = threading.Lock()
SESSIONS: dict[str, dict[str, str]] = {}

CORS = {
    "Access-Control-Allow-Origin": "*",
    "Access-Control-Allow-Headers": "Content-Type, Authorization",
    "Access-Control-Allow-Methods": "GET, POST, OPTIONS",
}

TOOL_LABELS = {
    "describe": "正在核对图谱与文档目录",
    "search_docs": "正在检索原文",
    "ask_kg": "正在查图谱事实",
    "ask": "正在核对指标口径",
    "find_rows": "正在查表格明细",
    "aggregate": "正在做表格聚合",
    "verify": "正在按表重算核对",
    "profile": "正在取实体档案",
    "compare": "正在做同维度对照",
    "assess": "正在计算可评估维度",
    "semantic_query": "正在做语义查询",
    "link_query": "正在做关联查询",
    "resolve_entity": "正在解析实体与口径",
}


def _now() -> str:
    return datetime.now(timezone.utc).isoformat()


def _user_for(role: str) -> dict[str, str]:
    cfg = load_roles().get(role) or {}
    return {
        "username": role,
        "display": cfg.get("display") or ROLE_LABELS.get(role, role),
        "role": role,
        "roleLabel": cfg.get("role_label") or ROLE_LABELS.get(role, role),
    }


def _personal_user(app_user: dict[str, Any]) -> dict[str, str]:
    role = str(app_user.get("role_key") or "")
    return {
        "username": str(app_user.get("username") or ""),
        "display": str(app_user.get("display_name") or app_user.get("username") or ""),
        "role": role,
        "roleLabel": ROLE_LABELS.get(role, role),
        "employeeId": str(app_user.get("employee_id") or ""),
    }


def _read_body(handler: BaseHTTPRequestHandler) -> dict[str, Any]:
    size = int(handler.headers.get("Content-Length") or 0)
    if size > 2_000_000:
        raise ValueError("请求体过大")
    raw = handler.rfile.read(size) if size else b"{}"
    try:
        data = json.loads(raw.decode("utf-8") if isinstance(raw, bytes) else raw)
    except Exception as exc:
        raise ValueError("JSON 格式错误") from exc
    if not isinstance(data, dict):
        raise ValueError("请求体必须是对象")
    return data


def _run_agent(
    role: str,
    question: str,
    on_step,
    requested_mode: str | None = None,
    employee_id: str = "",
    history: Any = None,
) -> tuple[dict[str, Any], EvidenceCollector, str]:
    """LangChain 默认，异常时切手写版；collector 只保留最终运行的那一遍。"""
    mode = (requested_mode or "auto").lower()
    last_error: Exception | None = None
    history_list = history if isinstance(history, list) else []
    if mode in {"auto", "lc"}:
        collector = EvidenceCollector()
        try:
            require_llm()
            from . import lc_agent

            answer = lc_agent.ask(
                role,
                question,
                on_step=on_step,
                collector=collector,
                employee_id=employee_id,
                history=history_list,
            )
            return answer, collector, "lc"
        except Exception as exc:
            last_error = exc
            if mode == "lc":
                raise
            print(f"[agent] LangChain 版失败，切手写版兜底：{type(exc).__name__}: {exc}")
    collector = EvidenceCollector()
    require_llm()
    from . import agent_v4

    answer = agent_v4.ask(
        role,
        question,
        on_step=on_step,
        collector=collector,
        employee_id=employee_id,
        history=history_list,
    )
    if last_error is not None:
        print("[agent] 已由手写版完成本轮。")
    return answer, collector, "hand"


class Handler(BaseHTTPRequestHandler):
    server_version = "V5Agent/0.1"

    def log_message(self, fmt: str, *args: Any) -> None:
        return

    def _headers(self) -> dict[str, str]:
        return {
            "Cache-Control": "no-store",
            **CORS,
        }

    def _json(self, code: int, obj: Any) -> None:
        body = json.dumps(obj, ensure_ascii=False).encode("utf-8")
        self.send_response(code)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(body)))
        for key, value in self._headers().items():
            self.send_header(key, value)
        self.end_headers()
        self.wfile.write(body)

    def _error(self, code: int, status: int, message: str) -> None:
        self._json(status, {"error": {"code": code, "message": message}})

    def _bearer(self) -> str:
        header = self.headers.get("Authorization") or ""
        return header[7:] if header.startswith("Bearer ") else ""

    def _user(self) -> dict[str, str] | None:
        token = self._bearer()
        if not token:
            return None
        with SESSION_LOCK:
            return SESSIONS.get(token)

    def _require_user(self) -> dict[str, str] | None:
        user = self._user()
        if user is None:
            self._error("UNAUTHORIZED", 401, "登录已失效")
        return user

    def _send_sse(self, event: str, payload: dict[str, Any]) -> bool:
        try:
            self.wfile.write(
                f"event: {event}\ndata: {json.dumps(payload, ensure_ascii=False)}\n\n".encode("utf-8")
            )
            self.wfile.flush()
            return True
        except (BrokenPipeError, ConnectionResetError, OSError):
            return False

    def do_OPTIONS(self) -> None:
        self.send_response(204)
        for key, value in CORS.items():
            self.send_header(key, value)
        self.end_headers()

    def do_GET(self) -> None:
        parsed = urllib.parse.urlparse(self.path)
        path = parsed.path
        query = urllib.parse.parse_qs(parsed.query)
        if path == "/api/health":
            vector_ready, vector_reason = docs_v5.vector_status()
            self._json(
                200,
                {
                    "ok": True,
                    "service": "v5-agent",
                    "time": _now(),
                    "roles": list(ROLE_LABELS),
                    "llm_configured": bool(LLM_BASE and LLM_API_KEY),
                    "llm_model": LLM_MODEL,
                    "mcp": MCP_URL,
                    "vector_ready": vector_ready,
                    "vector_reason": vector_reason,
                },
            )
            return
        user = self._require_user()
        if user is None:
            return
        role = user["role"]
        if path == "/api/auth/me":
            self._json(200, user)
            return
        if path == "/api/graph/neighbors":
            focus = (query.get("focus") or ["字节跳动"])[0]
            depth_raw = (query.get("depth") or ["auto"])[0].strip().lower()
            if depth_raw in {"", "auto", "0"}:
                depth: int | None = None
            else:
                try:
                    depth = max(1, min(3, int(depth_raw)))
                except ValueError:
                    depth = None
            expand_type = (query.get("expand_type") or [""])[0].strip() or None
            try:
                data = graph_v5.subgraph(
                    focus,
                    role,
                    depth,
                    employee_id=str(user.get("employeeId") or ""),
                    expand_type=expand_type,
                )
                if "error" in data:
                    error = str(data["error"])
                    status = 403 if "可见范围" in error else 404
                    self._error("GRAPH_NOT_FOUND", status, error)
                    return
                self._json(200, data)
            except Exception as exc:
                self._error("GRAPH_ERROR", 500, f"{type(exc).__name__}: {exc}")
            return
        if path == "/api/graph/search":
            q = (query.get("q") or [""])[0]
            try:
                self._json(
                    200,
                    graph_v5.search_entities(
                        q,
                        role,
                        employee_id=str(user.get("employeeId") or ""),
                    ),
                )
            except Exception as exc:
                self._error("GRAPH_ERROR", 500, f"{type(exc).__name__}: {exc}")
            return
        self._error("NOT_FOUND", 404, "接口不存在")

    def do_POST(self) -> None:
        parsed = urllib.parse.urlparse(self.path)
        path = parsed.path
        if path == "/api/auth/login":
            self._login()
            return
        if path == "/api/auth/logout":
            token = self._bearer()
            if token:
                with SESSION_LOCK:
                    SESSIONS.pop(token, None)
            self.send_response(204)
            for key, value in CORS.items():
                self.send_header(key, value)
            self.end_headers()
            return
        user = self._require_user()
        if user is None:
            return
        if path == "/api/agent/ask":
            self._ask(user)
            return
        if path == "/api/agent/stream":
            self._stream(user)
            return
        self._error("NOT_FOUND", 404, "接口不存在")

    def _login(self) -> None:
        try:
            body = _read_body(self)
        except ValueError as exc:
            self._error("BAD_REQUEST", 400, str(exc))
            return
        username = str(body.get("username") or "").strip()
        password = str(body.get("password") or "")
        if not username or not password:
            self._error("INVALID_CREDENTIALS", 401, "账号或密码不对")
            return
        app_user = get_app_user(username)
        if app_user is not None:
            role = str(app_user.get("role_key") or "")
            if (
                app_user.get("status") != "active"
                or role not in ROLE_LABELS
                or not verify_password(password, str(app_user.get("password_hash") or ""))
            ):
                self._error("INVALID_CREDENTIALS", 401, "账号或密码不对")
                return
            user = _personal_user(app_user)
        elif username in ROLE_LABELS:
            user = _user_for(username)
        else:
            self._error("INVALID_CREDENTIALS", 401, "账号或密码不对")
            return
        token = f"v5-{username}-{secrets.token_urlsafe(18)}"
        with SESSION_LOCK:
            SESSIONS[token] = user
        self._json(200, {"token": token, "user": user})

    def _question(self) -> tuple[dict[str, Any] | None, str]:
        try:
            body = _read_body(self)
        except ValueError as exc:
            self._error("BAD_REQUEST", 400, str(exc))
            return None, ""
        question = str(body.get("question") or "").strip()
        if not question:
            self._error("EMPTY_QUESTION", 400, "问题不能为空")
            return None, ""
        return body, question

    def _ask(self, user: dict[str, str]) -> None:
        body, question = self._question()
        if body is None:
            return
        request_id = f"req-{int(time.time() * 1000)}-{secrets.token_hex(2)}"
        status_lock = threading.Lock()

        def on_step(event: dict[str, Any]) -> None:
            # 一次性接口不需要流式状态，但仍要让 on_step 可用。
            with status_lock:
                return

        try:
            answer, collector, mode = _run_agent(
                user["role"],
                question,
                on_step,
                str(body.get("mode") or "auto"),
                str(user.get("employeeId") or ""),
                body.get("history"),
            )
            result = answer_adapter.project(answer, collector, request_id, mode)
            self._json(200, {**result, "requestId": request_id})
        except Exception as exc:
            self._error("AGENT_ERROR", 500, f"{type(exc).__name__}: {exc}")

    def _stream(self, user: dict[str, str]) -> None:
        try:
            body = _read_body(self)
        except ValueError as exc:
            self._error("BAD_REQUEST", 400, str(exc))
            return
        question = str(body.get("question") or "").strip()
        request_id = f"req-{int(time.time() * 1000)}-{secrets.token_hex(2)}"
        self.send_response(200)
        self.send_header("Content-Type", "text/event-stream; charset=utf-8")
        self.send_header("Cache-Control", "no-cache, no-transform")
        self.send_header("Connection", "close")
        self.send_header("X-Accel-Buffering", "no")
        for key, value in CORS.items():
            self.send_header(key, value)
        self.end_headers()
        self.close_connection = True
        if not question:
            self._send_sse("error", {"type": "error", "message": "问题不能为空", "code": "EMPTY_QUESTION"})
            self._send_sse("done", {"type": "done", "requestId": request_id})
            return

        self._send_sse(
            "status",
            {"type": "status", "label": "正在理解问题", "detail": "understand"},
        )
        guard = threading.Lock()

        def on_step(event: dict[str, Any]) -> None:
            if event.get("type") != "step":
                return
            tool = str(event.get("tool") or "")
            label = TOOL_LABELS.get(tool, "正在核对证据")
            with guard:
                self._send_sse(
                    "status",
                    {"type": "status", "label": label, "detail": tool},
                )

        try:
            answer, collector, mode = _run_agent(
                user["role"],
                question,
                on_step,
                str(body.get("mode") or "auto"),
                str(user.get("employeeId") or ""),
                body.get("history"),
            )
            result = answer_adapter.project(answer, collector, request_id, mode)
            # 不带 ui 字段：体验层会本地 composeOpenUI；真实 agent 不推 ui 分片。
            self._send_sse("result", {"type": "result", "result": result})
            self._send_sse("done", {"type": "done", "requestId": request_id})
        except Exception as exc:
            self._send_sse(
                "error",
                {
                    "type": "error",
                    "message": f"{type(exc).__name__}: {exc}",
                    "code": "AGENT_ERROR",
                },
            )
            self._send_sse("done", {"type": "done", "requestId": request_id})


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--host", default=API_HOST)
    ap.add_argument("--port", type=int, default=API_PORT)
    args = ap.parse_args()
    print(f"V5 API: http://{args.host}:{args.port}")
    print(f"角色：{' / '.join(ROLE_LABELS)}；MCP：{MCP_URL}")
    print(f"LLM 配置：{'已配置' if LLM_BASE and LLM_API_KEY else '缺失（agent 接口会返回 500）'}")

    def _warmup() -> None:
        # API 进程只用图谱做会话实体识别，预热实体名索引；向量模型由 MCP 进程预热。
        try:
            graph_v5.warmup(())
        except Exception:
            pass

    threading.Thread(target=_warmup, name="v5-api-warmup", daemon=True).start()
    server = ThreadingHTTPServer((args.host, args.port), Handler)
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        server.server_close()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
