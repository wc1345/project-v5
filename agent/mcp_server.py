"""V5 工具服务：V4 的 MCP 骨架，暴露 describe / search_docs / ask_kg / ask / find_rows / aggregate。

身份走请求头 X-Role，工具参数里没有 role；API 服务端只允许把登录 token
解析出的角色键放进这个头。没有 X-Role 时不默认成 boss。
"""
from __future__ import annotations

import argparse
import os
import sys
from pathlib import Path
from typing import Any
from urllib.parse import unquote

HERE = Path(__file__).resolve().parent
ROOT = HERE.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from mcp.server.mcpserver import Context, MCPServer  # noqa: E402

from agent import tools_v5 as T  # noqa: E402
from retrieval.policy import load_roles  # noqa: E402

DEFAULT_ROLE = ""
ROLES: dict = {}


def _role_of(ctx: Context | None) -> str:
    raw = ""
    if ctx is not None:
        try:
            headers = ctx.headers or {}
            raw = (headers.get("x-role") or headers.get("X-Role") or "").strip()
        except Exception:
            raw = ""
    if raw:
        raw = unquote(raw)
        if raw in ROLES:
            return raw
    if DEFAULT_ROLE and DEFAULT_ROLE in ROLES:
        return DEFAULT_ROLE
    return ""


def _employee_of(ctx: Context | None) -> str:
    raw = ""
    if ctx is not None:
        try:
            headers = ctx.headers or {}
            raw = (
                headers.get("x-employee-id")
                or headers.get("X-Employee-Id")
                or ""
            ).strip()
        except Exception:
            raw = ""
    return unquote(raw) if raw else ""


def _allowed(role: str, tool: str) -> bool:
    return role in ROLES and tool in ((ROLES.get(role) or {}).get("tools") or [])


def _denied(tool: str, role: str) -> dict:
    if not role:
        note = "请求没有有效的 X-Role；拒绝调用。"
    else:
        note = f"当前角色 {role} 没有 {tool} 这个工具。"
    return {"tool": tool, "role": role, "error": "denied", "n": 0, "note": note}


mcp = MCPServer(
    name="v5-tools",
    instructions=(
        "V5 知识库工具：describe 看图/文档目录和可见边界；"
        "search_docs 检索 v5_chunks 原文；ask_kg 查某个 V5 图谱实体的事实和关系。"
        "ask 把指标统计/排名/分布/比率问题交给 V5 语义层；可用指标随角色变化，角色没有权限时会拒绝。"
        "find_rows / aggregate 做单表只读明细和聚合，按角色表白名单开放；sales 需个人账号并自动按本人范围过滤；不要传 SQL。"
        "可见范围由请求头 X-Role 对应的角色卡决定，工具参数里没有角色。"
        "返回空结果时先读 note：看不到/被权限挡和确实不存在不是一回事。"
    ),
)


@mcp.tool()
def describe(table: str = "", ctx: Context | None = None) -> dict:
    """查看当前角色能看到的图谱类/关系和文档清单，以及数据层目录。

    这是现场查询的目录：图或文档有变化，它返回的就是新的。
    `docs_hidden` 告诉模型哪些文档存在但当前角色看不到，避免把“看不到”说成“没有”。
    通用表格工具可用时，可传 table（例如 contract）获取该表字段；字段名大小写敏感。
    """
    role = _role_of(ctx)
    if not _allowed(role, "describe"):
        return _denied("describe", role)
    out = T.tool_describe(role, table=table or "", employee_id=_employee_of(ctx))
    out["role"] = role
    return out


@mcp.tool()
def search_docs(q: str, k: int = 4, ctx: Context | None = None) -> dict:
    """检索 V5 文档原文片段（v5_chunks，按角色权限过滤）。

    q 里直接写编号（HT-0001、EMP-0001、HF-054）命中率最高。
    返回 hits，每条带 doc、section、text、chunk_id、source_file。只回相关度最高的几条。
    """
    role = _role_of(ctx)
    if not _allowed(role, "search_docs"):
        return _denied("search_docs", role)
    return T.tool_search(q, role, k=k, employee_id=_employee_of(ctx))


@mcp.tool()
def ask_kg(
    name: str,
    what: str = "",
    reverse: bool = False,
    ctx: Context | None = None,
) -> dict:
    """查 V5 图谱中某个实体的事实（节点属性）和相邻关系。

    name 用实体名或编号（字节跳动、HT-0001、HF-054）；what 收窄字段/关系名；
    reverse=true 只查指向它的关系（例如“谁签了这份合同”）。
    返回 facts 数组，每条带 subject、rel、object、source；有歧义时 error=ambiguous 并给 candidates。
    """
    role = _role_of(ctx)
    if not _allowed(role, "ask_kg"):
        return _denied("ask_kg", role)
    return T.tool_kg(
        name,
        role,
        what=what or "",
        reverse=bool(reverse),
        employee_id=_employee_of(ctx),
    )


@mcp.tool()
def ask(q: str, ctx: Context | None = None) -> dict:
    """把指标统计/排名/分布/比率问题交给 V5 语义层。

    可用指标由当前角色决定（见 describe 和角色提示词；例如 boss 可用已接入的全部指标，
    admin 可用在职人数/预算执行，rd 可用 API 用量/GPU 利用率，sales 仅本人 Top 客户/合同状态）。
    返回 intent、entities、rows、table、chart、note；n 为行数。不支持的指标返回
    error=unsupported，不自由生成 SQL；当前角色/个人账号没有权限时返回 error=denied。
    """
    role = _role_of(ctx)
    if not _allowed(role, "ask"):
        return _denied("ask", role)
    return T.tool_ask(q, role, employee_id=_employee_of(ctx))


@mcp.tool()
def find_rows(
    table: str,
    where: dict[str, Any] | None = None,
    columns: list[str] | None = None,
    limit: int = 20,
    ctx: Context | None = None,
) -> dict:
    """只读查询一张 V5 业务表的明细行（按角色表格白名单开放）。

    table 用 describe 返回的表名；where 是 {"列名": 等值}，例如 {"status": "执行中"}；
    columns 省略返回全部列；limit 自动限制在 1–50。返回 rows、table（可直接出表）、n 和来源。
    仅单表等值筛选、不写 SQL、不跨表 JOIN。
    """
    role = _role_of(ctx)
    if not _allowed(role, "find_rows"):
        return _denied("find_rows", role)
    return T.tool_find_rows(
        role,
        table,
        where=where,
        columns=columns,
        limit=limit,
        employee_id=_employee_of(ctx),
    )


@mcp.tool()
def aggregate(
    table: str,
    column: str,
    op: str,
    where: dict[str, Any] | None = None,
    group_by: list[str] | None = None,
    limit: int = 20,
    ctx: Context | None = None,
) -> dict:
    """对一张 V5 业务表的单列做只读聚合（按角色表格白名单开放）。

    op 只能是 count / sum / avg / min / max；where 是 {"列名": 等值}；
    group_by 最多两个字段，结果按聚合值降序并自动限制 1–50 行。
    返回 rows、table、可能的 chart、n 和来源。不写 SQL；比率、跨表指标请用 ask 或说明不支持。
    """
    role = _role_of(ctx)
    if not _allowed(role, "aggregate"):
        return _denied("aggregate", role)
    return T.tool_aggregate(
        role,
        table,
        column,
        op,
        where=where,
        group_by=group_by,
        limit=limit,
        employee_id=_employee_of(ctx),
    )


def main() -> int:
    global DEFAULT_ROLE, ROLES
    ap = argparse.ArgumentParser()
    ap.add_argument("--host", default="127.0.0.1")
    ap.add_argument("--port", type=int, default=int(os.getenv("V5_MCP_PORT", "8765")))
    ap.add_argument("--role", default=os.getenv("V5_MCP_DEFAULT_ROLE", ""))
    args = ap.parse_args()
    ROLES = load_roles()
    if args.role and args.role not in ROLES:
        print(f"没有这个默认角色：{args.role}（有 {'、'.join(ROLES)}）")
        return 1
    DEFAULT_ROLE = args.role
    print(f"MCP 工具服务：http://{args.host}:{args.port}/mcp")
    print("工具：describe / search_docs / ask_kg / ask / find_rows / aggregate；身份用 X-Role 请求头；角色：" + "、".join(ROLES))
    mcp.run(transport="streamable-http", host=args.host, port=args.port)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
