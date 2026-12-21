"""V5 工具服务：V4 的 MCP 骨架，暴露 describe / search_docs / ask_kg / ask / find_rows / aggregate / verify / profile / compare / assess / semantic_query / link_query / resolve_entity。

身份走请求头 X-Role，工具参数里没有 role；API 服务端只允许把登录 token
解析出的角色键放进这个头。没有 X-Role 时不默认成 boss。
"""
from __future__ import annotations

import argparse
import os
import sys
import threading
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
        "profile 看一个实体的全部一跳档案（属性+出入边按关系分组）；compare 把几个实体放到同一维度横向对照；"
        "assess 把一个实体能算的跨表维度一次算完（只给数，不下结论）；"
        "verify 按表列或指标重算一个数，和说法里的数字比对，返回 ok 与两边数值。"
        "semantic_query 按“指标 + 维度 + 期间 + 过滤”走白名单语义指标，支持日期区间、分组、合计和比率；"
        "link_query 按 schema 血缘做 1–5 跳受控关联查询（如客户→合同→订单→发票→回款、项目→缺陷/里程碑）；"
        "resolve_entity 把模糊称呼解析成标准实体/候选/术语口径，歧义时返回 candidates 供澄清点选。"
        "可见范围由请求头 X-Role 对应的角色卡决定，工具参数里没有角色。"
        "返回空结果时先读 note：看不到/被权限挡和确实不存在不是一回事。"
    ),
)


@mcp.tool()
def describe(
    table: str = "",
    page: int = 1,
    page_size: int = 20,
    include_docs: bool = True,
    ctx: Context | None = None,
) -> dict:
    """查看当前角色能看到的图谱类/关系和文档清单，以及数据层目录。

    这是现场查询的目录：图或文档有变化，它返回的就是新的。
    `docs_hidden` 告诉模型哪些文档存在但当前角色看不到，避免把“看不到”说成“没有”。
    文档清单默认只列第 1 页（每页 20 份）；可用 page/page_size 翻页，
    include_docs=false 只看计数不列文档名，降低上下文占用。
    通用表格工具可用时，可传 table（例如 contract）获取该表字段；字段名大小写敏感。
    """
    role = _role_of(ctx)
    if not _allowed(role, "describe"):
        return _denied("describe", role)
    out = T.tool_describe(
        role,
        table=table or "",
        employee_id=_employee_of(ctx),
        page=page,
        page_size=page_size,
        include_docs=include_docs,
    )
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
    order_by: str | None = None,
    descending: bool = False,
    ctx: Context | None = None,
) -> dict:
    """只读查询一张 V5 业务表的明细行（按角色表格白名单开放）。

    table 用 describe 返回的表名；where 是 {"列名": 等值}，例如 {"status": "执行中"}；
    columns 省略返回全部列；limit 自动限制在 1–50；order_by 是可选的可见排序列，
    descending=true 时按该列降序（空值排最后）。问“最近 / 最新 / 最大”的明细时，
    先用 describe(table=表名) 确认日期 / 数值列，再排序并取前 N 行，例如最近签约为
    order_by="sign_date", descending=true。返回 rows、table（可直接出表）、n 和来源。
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
        order_by=order_by,
        descending=descending,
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


@mcp.tool()
def profile(
    name: str,
    what: str = "",
    limit: int = 160,
    ctx: Context | None = None,
) -> dict:
    """看一个实体的全部档案：一跳事实（属性和出入边）按关系类分组。

    name 用实体名或编号（字节跳动、HT-0001、EMP-0001、GPU-CL-02）；what 可按字段/关系名收窄。
    跟 ask_kg 的分工：ask_kg 适合查某一类事实；profile 是「这家客户/这个人/这个项目到底有什么」，
    一跳全量、按关系分组。返回 entity、groups（每组带 rel/n/items）、note；
    实体不在可见范围返回 error=not_visible，同名候选多个返回 error=ambiguous。
    """
    role = _role_of(ctx)
    if not _allowed(role, "profile"):
        return _denied("profile", role)
    return T.tool_profile(
        name,
        role,
        what=what or "",
        limit=limit,
        employee_id=_employee_of(ctx),
    )


@mcp.tool()
def compare(
    names: str,
    dimension: str = "",
    ctx: Context | None = None,
) -> dict:
    """把几个实体放在同一维度上横向对照（同名档案并排）。

    names 用逗号/顿号隔开（如「字节跳动,美团,中国移动」或「EMP-0001,EMP-0004」）；
    dimension 用字段/关系名收窄（如「status」「职级」「部门」，空=全部一跳事实）。
    返回 cols（每个实体一列，含 entity/groups）、table（可直接出表）和 note。
    评估「谁更好/有什么不同」时用它摆出同维度参照；逐行比较对象缺失时看各列 error。
    """
    role = _role_of(ctx)
    if not _allowed(role, "compare"):
        return _denied("compare", role)
    return T.tool_compare(
        names,
        role,
        dimension=dimension or "",
        employee_id=_employee_of(ctx),
    )


@mcp.tool()
def verify(
    claim: str,
    metric: str,
    where: dict[str, Any] | str | None = None,
    op: str = "count",
    ctx: Context | None = None,
) -> dict:
    """只读地核一个数：用表列聚合或指标语义层重算，和说法里的数字比对。

    claim：要核的说法原样（须包含数字，如「2026 Q3 营业收入 4,964.5 万元」「在职员工 148 人」）；
    metric：用哪种口径重算——
      · 表列：`表名.列名`（如 contract.total_amount、receipt.amount）或只给表名配 op=count；
      · 指标：ask 的指标 key/中文名（如 headcount / 在职员工人数、revenue_by_line / 分产品线营收）。
    where：可选等值条件，对象 {"列": "值"} 或字符串 "列=值"；
    op：仅在表列模式使用，count/sum/avg/min/max。
    返回 ok(true/false/null)、claim_value、table_value、unit、diff 和 note；
    对不上通常是口径（列、where、期间、范围）不同，不是谁在造假。权限不足返回 error=denied。
    """
    role = _role_of(ctx)
    if not _allowed(role, "verify"):
        return _denied("verify", role)
    return T.tool_verify(
        claim,
        metric,
        role,
        where=where,
        op=op,
        employee_id=_employee_of(ctx),
    )


@mcp.tool()
def semantic_query(
    metric: str,
    period: str = "",
    dimension: str = "",
    filters: dict[str, Any] | list[dict[str, Any]] | None = None,
    limit: int = 20,
    ctx: Context | None = None,
) -> dict:
    """按“指标 + 维度 + 期间 + 过滤”查询 V5 白名单语义指标（只读、不写 SQL）。

    metric：指标 key / 中文名，例如 contract_amount、contract_count、order_amount、receipt_amount、
      receipt_overdue_rate、gross_margin、revenue_amount、headcount、budget_execution、api_usage、
      api_error_rate、gpu_utilization、project_count、bug_count、customer_count；
      可用指标随角色表权限变化，权限不足返回 error=denied。
    period：期间，如 2026、2026 Q3、2026-11、2026年11月、2026-01~2026-06；留空=全部期间。
    dimension：最多两个分组维度，可用中文别名（客户/产品线/业务线/状态/部门/月份/季度/集群/模型等）
      或表字段名；按时间序列可用「月份」或「季度」。
    filters：等值过滤对象（如 {"status": "执行中"}），也可写操作符：
      {"amount": {"op": "gte", "value": 100000}} 或 [{"column": "status", "op": "in", "value": ["执行中","已完成"]}]。
    返回 rows / table / chart / total / n / note；table 可直接出表，chart 可直接出图。
    """
    role = _role_of(ctx)
    if not _allowed(role, "semantic_query"):
        return _denied("semantic_query", role)
    return T.tool_semantic_query(
        role,
        metric,
        period=period or "",
        dimension=dimension or "",
        filters=filters,
        limit=limit,
        employee_id=_employee_of(ctx),
    )


@mcp.tool()
def link_query(
    start: str = "",
    start_table: str = "",
    start_column: str = "",
    target: str = "",
    path: str = "",
    hops: int = 4,
    filters: dict[str, Any] | list[dict[str, Any]] | None = None,
    columns: str | list[str] | None = None,
    limit: int = 20,
    ctx: Context | None = None,
) -> dict:
    """按 schema 血缘做受控多跳关联查询（单链路 JOIN，只读、不写 SQL）。

    适合固定链路：客户→合同→订单→发票→回款、客户→项目→缺陷/里程碑、合同→回款、项目→缺陷/验收等。
    start：起点值（实体名/编号，如 字节跳动、HT-0001）；留空表示按 start_table 全表过滤查。
    start_table：起点表（如 customer、contract、project），留空时按 start 实体解析；
      也可能传中文表名（客户/合同/项目/回款…）。
    target：目标表名/中文名（如 receipt、回款、bug），或直接传 path（如 "customer->contract->order->invoice->receipt"）。
    hops：未显式传 path 时允许的最大跳数 1–5（默认 4）。
    filters：目标表等值/操作符过滤；跨表过滤写成 {"表名.列名": 值}。
    columns：要返回的列；留空返回目标表全部可见列 + 链路各中间表主键列。
    返回 path / joins / rows / table / n / note；链路任一表不在当前角色白名单会被拒绝（error=denied）。
    """
    role = _role_of(ctx)
    if not _allowed(role, "link_query"):
        return _denied("link_query", role)
    return T.tool_link_query(
        role,
        start=start or "",
        start_table=start_table or "",
        start_column=start_column or "",
        target=target or "",
        path=path or "",
        hops=hops,
        filters=filters,
        columns=columns,
        limit=limit,
        employee_id=_employee_of(ctx),
    )


@mcp.tool()
def resolve_entity(
    name: str,
    kind: str = "",
    context: str = "",
    limit: int = 8,
    ctx: Context | None = None,
) -> dict:
    """把用户给的称呼解析成标准实体/候选/术语口径，歧义时供 clarify 点选。

    name：待解析的名字、编号或术语（如 字节跳动、HT-0001、毛利率、张伟）。
    kind：可选类别过滤，如 employee/员工、customer/客户、contract/合同。
    context：可选上下文原句，用于候选排序。
    返回 status（resolved / ambiguous / term / not_found / denied）、entity、candidates、terms、note；
    status=ambiguous 时带 error=ambiguous 与 candidates（id/name/label_cn/description），
    不要猜，先向用户确认或用 clarify 呈现可点选项。
    """
    role = _role_of(ctx)
    if not _allowed(role, "resolve_entity"):
        return _denied("resolve_entity", role)
    return T.tool_resolve_entity(
        name,
        role,
        kind=kind or "",
        context=context or "",
        limit=limit,
        employee_id=_employee_of(ctx),
    )


@mcp.tool()
def assess(
    name: str,
    ctx: Context | None = None,
) -> dict:
    """把一个实体（人/客户/合同/项目/GPU 集群/API 租户）能算的维度一次算完。

    先用 profile 认得实体，再按角色可查表白名单做跨表聚合：签单份数/金额/状态、
    订单、回款与逾期、项目/里程碑/任务/缺陷/验收、GPU 故障与收入、API 用量与事件等。
    返回 entity、dims（分维度数字，带来源说明）、table 和 note。
    这里只给数、不下结论；判断好坏请用 compare 摆同维度参照，或把数字交给模型分析。
    权限不够的维度会标注限制，不会泄露受保护字段。
    """
    role = _role_of(ctx)
    if not _allowed(role, "assess"):
        return _denied("assess", role)
    return T.tool_assess(name, role, employee_id=_employee_of(ctx))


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
    print("工具：describe / search_docs / ask_kg / ask / find_rows / aggregate / verify / profile / compare / assess / semantic_query / link_query / resolve_entity；身份用 X-Role 请求头；角色：" + "、".join(ROLES))

    def _warmup() -> None:
        try:
            from retrieval import docs_v5, graph_v5

            ok, reason = docs_v5.warmup()
            print(f"[预热] 向量模型：{'已加载' if ok else '不可用'}（{reason}）")
            graph_v5.warmup(("boss", "admin", "rd"))
            print("[预热] 图谱目录与实体索引完成")
        except Exception as exc:  # noqa: BLE001
            print(f"[预热] 失败（不影响服务）：{type(exc).__name__}: {exc}")

    threading.Thread(target=_warmup, name="v5-warmup", daemon=True).start()
    mcp.run(transport="streamable-http", host=args.host, port=args.port)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
