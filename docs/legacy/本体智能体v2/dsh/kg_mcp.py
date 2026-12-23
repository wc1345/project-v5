# -*- coding: utf-8 -*-
"""kg_mcp.py — 把图谱工具暴露成 MCP server（stdio，JSON-RPC 2.0）

用途：让 DeepSeek Harness / Claude Desktop 等 MCP 客户端把本服务当工具集调用，
由 harness 负责意图理解、多步编排、证据汇总，图谱服务只做受控取数。

启动：
  python -m dsh.kg_mcp            # 从 stdin/stdout 读写 JSON 行

客户端配置（MCP 连接）：
  command: D:\\企业本体智能体\\ai企业\\.venv\\Scripts\\python.exe
  args:    ["-m", "dsh.kg_mcp"]
  cwd:     D:\\企业本体智能体\\本体智能体v2
  env:     KG_MCP_ROLE=sales      # 可选：固定角色，见下

环境变量：
  KG_MCP_ROLE  固定角色（boss/rd/sales/admin）。设置后 tools/list 会去掉 role 参数，
               调用时强制使用该角色并忽略客户端传入的 role，避免本地工具被越权使用。

协议方法：initialize / notifications/initialized / notifications/cancelled /
          tools/list / tools/call / ping
"""
import json
import os
import sys
import time

from .kg_audit import log_tool
from .kg_tools import TOOLS, call_tool

# 支持版本协商：回显客户端版本；不认识的版本回最新的
SUPPORTED_PROTOCOLS = ("2024-11-05", "2025-03-26", "2025-06-18")
PROTOCOL = SUPPORTED_PROTOCOLS[-1]
SERVER_INFO = {"name": "kg-tools", "version": "1.1.0"}
_ROLES = frozenset(("boss", "rd", "sales", "admin"))


def _pinned_role() -> str | None:
    role = (os.environ.get("KG_MCP_ROLE") or "").strip().lower()
    return role if role in _ROLES else None


def _tools_for_client() -> list[dict]:
    """固定角色时去掉 role 参数，客户端（模型）就不需要也不允许指定角色。"""
    role = _pinned_role()
    if not role:
        return TOOLS
    out = []
    for t in TOOLS:
        schema = json.loads(json.dumps(t["inputSchema"]))
        (schema.get("properties") or {}).pop("role", None)
        schema["required"] = [k for k in (schema.get("required") or []) if k != "role"]
        out.append({**t, "inputSchema": schema})
    return out


def _reply(obj: dict) -> None:
    sys.stdout.write(json.dumps(obj, ensure_ascii=False) + "\n")
    sys.stdout.flush()


def _result(rid, result):
    _reply({"jsonrpc": "2.0", "id": rid, "result": result})


def _error(rid, code, message):
    _reply({"jsonrpc": "2.0", "id": rid, "error": {"code": code, "message": message}})


def _tool_result(out: dict) -> dict:
    """MCP 返回：text 给不认 structuredContent 的客户端，structured 给新客户端。"""
    payload = {
        "content": [{"type": "text",
                     "text": json.dumps(out, ensure_ascii=False)}],
        "isError": bool((out or {}).get("error")),
    }
    if isinstance(out, dict):
        payload["structuredContent"] = out
    return payload


def handle(req: dict) -> None:
    method = req.get("method")
    rid = req.get("id")

    if method == "initialize":
        want = (req.get("params") or {}).get("protocolVersion")
        version = want if want in SUPPORTED_PROTOCOLS else PROTOCOL
        _result(rid, {"protocolVersion": version,
                      "capabilities": {"tools": {}},
                      "serverInfo": SERVER_INFO})
    elif method in ("notifications/initialized", "notifications/cancelled"):
        return                                    # 通知无需响应
    elif method == "ping":
        _result(rid, {})
    elif method == "tools/list":
        _result(rid, {"tools": _tools_for_client()})
    elif method == "tools/call":
        params = req.get("params") or {}
        name = params.get("name")
        args = dict(params.get("arguments") or {})
        pinned = _pinned_role()
        if pinned:
            args["role"] = pinned                # 固定角色优先，忽略客户端传入
        elif args.get("role") not in _ROLES:
            _result(rid, _tool_result(
                {"error": "缺少合法 role；请传 role（boss/rd/sales/admin）"
                          "或在服务端设置 KG_MCP_ROLE"}))
            return
        t1 = time.monotonic()
        out = call_tool(name, args)
        ms = int((time.monotonic() - t1) * 1000)
        log_tool(str(args.get("role")), str(name), out, ms)
        _result(rid, _tool_result(out if isinstance(out, dict) else {"result": out}))
    else:
        if rid is not None:
            _error(rid, -32601, f"method not found: {method}")


def main() -> int:
    # Windows 默认按 GBK 解码 stdin，中文关键词会乱码（实测 kg_search 恒返回 0）
    for stream in (sys.stdin, sys.stdout):
        try:
            stream.reconfigure(encoding="utf-8")
        except Exception:  # noqa: BLE001
            pass
    for line in sys.stdin:
        line = line.strip()
        if not line:
            continue
        try:
            req = json.loads(line)
        except json.JSONDecodeError:
            _error(None, -32700, "parse error")
            continue
        handle(req if isinstance(req, dict) else {})
    return 0


if __name__ == "__main__":
    sys.exit(main())
