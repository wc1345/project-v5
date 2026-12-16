"""V4 MCP 服务：把工具层挂出去，让 agent 通过 MCP 调。

为什么是 HTTP 不是 stdio
------------------------
`search_docs` 里写着 `rerank="auto"`，触发时会加载 bge-reranker（2.29 GB）。
同一个进程里模型常驻，第二次调用就是热的。stdio 每次起一个新进程，
每问一句都要重新把 2.29 GB 读一遍——几十秒，没法用。
所以启动时先热一次，之后一直热着。

身份为什么不在工具签名里
------------------------
放进签名等于让模型自己填。它填个「陈屿」，就看见了合同金额和毛利。
所以身份走**请求头** `X-Role`：模型能填工具参数，填不了 header。

一个服务管所有角色，不是一角色一实例。一实例一份 2.29 GB 模型，
四个角色就是九 GB 内存——那不算隔离，那叫把机器吃光。

没带 header 时按启动参数 `--role` 算，并在返回的自述里写明这次是默认身份，
免得「忘了带」和「带错了」长得一样。

这是 demo 的做法。将来接真登录，header 换成 token，工具层不用动。

用法
----
  python -m src_v4.mcp_server                  # 默认身份 陈屿，端口 8765
  python -m src_v4.mcp_server --port 8765
  客户端连的时候带 header：X-Role: 许白

传输：streamable-http（MCP 2.x 的新标准，sse 是旧的那套）
"""
import argparse
import sys
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))

from mcp.server.mcpserver import Context, MCPServer   # noqa: E402

import tools_v4 as T                                  # noqa: E402

DEFAULT_ROLE = "陈屿"        # 没带 X-Role 时按这个算
ROLES: dict = {}


def _role_of(ctx: Context | None) -> tuple[str, bool]:
    """返回 (角色, 是不是默认值)。header 优先，认不出就退回默认并标记。"""
    raw = ""
    if ctx is not None:
        try:
            h = ctx.headers or {}
            raw = (h.get("x-role") or h.get("X-Role") or "").strip()
        except Exception:
            raw = ""
        # header 只收 ascii，中文角色名必须 URL 编码过来
        # （httpx2 直接塞中文会抛 UnicodeEncodeError）
        if raw:
            try:
                from urllib.parse import unquote
                raw = unquote(raw)
            except Exception:
                pass
    if raw and raw in ROLES:
        return raw, False
    if raw:
        # 带了但不在白名单：不猜，退回默认并在自述里说明
        return DEFAULT_ROLE, True
    return DEFAULT_ROLE, True


def _allowed(role: str, tool: str) -> bool:
    """这个身份能不能调这个工具。白名单在 roles_v4.json 的 tools 字段。"""
    return tool in ((ROLES.get(role) or {}).get("tools") or [])


def _denied(tool: str, role: str) -> dict:
    return {"tool": tool, "role": role, "error": "denied", "n": 0,
            "note": f"这个身份没有 {tool} 这个工具。"}


def _prefix(role: str, is_default: bool) -> str:
    return "" if not is_default else f"（这次没带 X-Role，按默认身份 {role} 算）"


mcp = MCPServer(
    name="v4-tools",
    instructions=(
        "楔石智能 V4 知识库的六个查询工具。"
        "search_docs 检索原文片段，ask 把整个问题交给语义层（认实体+判意图+两跳），"
        "ask_kg 查某个已知实体名下的事实，describe 看图和文档的现状，"
        "find_rows 把含某个词的行**全都**捞出来（不受「只回几条」的限制），"
        "aggregate 按表里的列做合计/平均/最大最小/计数（要的是算术，不是检索）。"
        "可见范围由服务身份固定，工具里没有角色参数。"
        "每个返回带一句自述（命中几条、被挡了几条、为什么是空的），"
        "空结果不等于没有，先看自述。"
    ),
)


@mcp.tool()
def search_docs(q: str, k: int = 4, ctx: Context | None = None) -> dict:
    """检索原文片段。返回 hits 数组，每条带 doc（文档名）、section、text。

    q 里直接写编号（CT-2026-002、RSK-0001、PR#192）命中率最高。
    返回的 note 说明命中几条、来自几份文档；空结果时说明在你可见的几份里没有。
    """
    role, dft = _role_of(ctx)
    if not _allowed(role, "search_docs"):
        return _denied("search_docs", role)
    out = T.tool_search(q, role, k=k)
    out["role"], out["note"] = role, out["note"] + _prefix(role, dft)
    return out


@mcp.tool()
def ask_kg(name: str, what: str = "", reverse: bool = False, ctx: Context | None = None) -> dict:
    """查知识图谱上某个实体的事实。返回 facts 数组，每条带出处。

    what 是收窄词，用原谓词（「职级」「金额」「汇报于」「毛利」），空着就查全部。
    查「谁签了这份合同」用 reverse=true。
    两跳要分两次调：先 reverse 拿合同编号，再拿编号查「金额」。
    note 里的「另有 N 条超出你的可见范围」表示被权限挡了，不是没有。
    """
    role, dft = _role_of(ctx)
    if not _allowed(role, "ask_kg"):
        return _denied("ask_kg", role)
    out = T.tool_kg(name, role, what=(what or None), reverse=reverse)
    out["role"], out["note"] = role, out["note"] + _prefix(role, dft)
    return out


@mcp.tool()
def ask(q: str, ctx: Context | None = None) -> dict:
    """把**整个问题**交给语义层：它认实体、判意图、必要时走两跳。

    什么时候用它，什么时候用 ask_kg：
      ask      你只知道问的是什么（「公司有哪些部门」「公司有多少人」「各职级多少人」
               「齐鲁重工这单签了多少钱」）。它会自己认名字、判断这是问哪一类，
               名字写错一个字也能认出来，认不出来会老实说「没认出主体」。
      ask_kg   你已经知道要查哪个实体（「齐鲁重装」「CT-2026-002」），查它名下的事实。

    返回：entities（认出来的主体，how=vec/fuzzy 的是猜的，note 里会写明）、
    intent（判成了哪一类）、rows（算出来的行）、note（怎么算的、猜了什么、有没有被挡）。
    返回空 rows 不等于图里没有，先读 note。
    """
    role, dft = _role_of(ctx)
    if not _allowed(role, "ask"):
        return _denied("ask", role)
    out = T.tool_ask(q, role)
    out["note"] = out.get("note", "") + _prefix(role, dft)
    return out


@mcp.tool()
def profile(name: str, ctx: Context | None = None) -> dict:
    """看一个实体的全部档案：一跳事实按关系类分组，每条带出处和日期。

    跟 ask_kg 的分工：ask_kg 平铺、默认 15 条，适合「查某一类」；
    profile 是「这个人 / 这家公司到底有什么」，一跳全量、按关系分组。
    问「许白名下都有什么」「这家客户都签了什么」用它。
    """
    role, dft = _role_of(ctx)
    if not _allowed(role, "profile"):
        return _denied("profile", role)
    out = T.tool_profile(name, role)
    out["role"], out["note"] = role, out["note"] + _prefix(role, dft)
    return out


@mcp.tool()
def compare(names: str, dimension: str = "", ctx: Context | None = None) -> dict:
    """把几个实体放在同一个维度上横向对照。

    names 用逗号隔开（「许白,沈予,王砚」），dimension 用原谓词收窄（「职级」「部门」）。
    要评估「这个人怎么样」时用它——同职级横着摆，才有参照。
    """
    role, dft = _role_of(ctx)
    if not _allowed(role, "compare"):
        return _denied("compare", role)
    out = T.tool_compare(names, dimension, role)
    out["role"], out["note"] = role, out["note"] + _prefix(role, dft)
    return out


@mcp.tool()
def verify(claim: str, metric: str, where: str = "", doc: str = "",
           op: str = "count", ctx: Context | None = None) -> dict:
    """只读地验一个数：拿去表里按列重算一遍，跟这个说法比。

    claim 是要验的说法原样（「90 人」「283 万」）；metric 是按哪一列算；
    where 写「列=值」收窄；op 是 count/sum/avg/min/max。
    返回 ok=true/false 和两边的数——对不上通常是口径不一样，不是谁在骗你。
    """
    role, dft = _role_of(ctx)
    if not _allowed(role, "verify"):
        return _denied("verify", role)
    out = T.tool_verify(claim, role, metric=metric, where=where,
                        doc=(doc or None), op=op)
    out["role"], out["note"] = role, out["note"] + _prefix(role, dft)
    return out


@mcp.tool()
def assess(name: str, ctx: Context | None = None) -> dict:
    """把一个人或一家客户「能算的维度」一次算完：签单、客户、跟进、风险、档案。

    问「某人最近表现如何」「这家客户怎么样」先调它。它给的是数，不是判断——
    签单份数/金额合计/时间跨度、名下客户数与状态分布、跟进条数与最近一次、
    风险行数与等级分布。profile 只列一跳事实（说得出「18 份合同」，
    说不出「合计 1205 万、最近一单在 12 月」），那些数要跨表聚合才出得来。
    好坏还得拿 compare 摆同职级参照。
    """
    role, dft = _role_of(ctx)
    if not _allowed(role, "assess"):
        return _denied("assess", role)
    out = T.tool_assess(name, role)
    out["role"], out["note"] = role, out["note"] + _prefix(role, dft)
    return out


@mcp.tool()
def find_rows(contains: str, doc: str = "", limit: int = 20,
              ctx: Context | None = None) -> dict:
    """把正文里含 contains 的行/片段**一条不少**地捞出来（检索只回 k 条，这个不截）。

    问「一共有哪些」「所有涉及 X 的都列出来」时用它——比如「部署 SOP 对齐」有四个 PR，
    search_docs 一次只回几条，这个会把命中的全列出来。
    doc 可以限定在某一份文档里；不填就是所有你可见的文档。
    返回 rows 数组，每条带文档名、行号、出处（文件名#row=N）和原文。
    """
    role, dft = _role_of(ctx)
    if not _allowed(role, "find_rows"):
        return _denied("find_rows", role)
    out = T.tool_rows(contains, role, doc=(doc or None), limit=limit)
    out["role"] = role
    out["note"] = (out.get("note") or "") + _prefix(role, dft)
    return out


@mcp.tool()
def aggregate(metric: str, op: str = "sum", where: str = "", group_by: str = "",
              doc: str = "", ctx: Context | None = None) -> dict:
    """按表里的列算：合计/平均/最大最小/计数。算的是整张表的行，不是图上单条事实。

    metric 写列名的一部分就行（「毛利」能对上「毛利(万元)」），单位从列名里带回来。
    where 写「列=值」，多个用空格隔开（「产品线=KnowHub」）；group_by 给列名就分组算。
    例：{{"metric": "毛利", "group_by": "产品线"}}、{{"metric": "合同金额", "where": "客户名称=天工机床"}}。
    返回 值/单位/条数/来源（前几条出处）。没有可算的行时 error 会说明为什么。
    """
    role, dft = _role_of(ctx)
    if not _allowed(role, "aggregate"):
        return _denied("aggregate", role)
    out = T.tool_agg(metric, role, op=op, where=where, group_by=group_by,
                     doc=(doc or None))
    out["role"] = role
    out["note"] = (out.get("note") or "") + _prefix(role, dft)
    return out


@mcp.tool()
def describe(ctx: Context | None = None) -> dict:
    """图和文档现在长什么样：有哪些实体类、哪些谓词、你能看哪几份文档。

    这是目录，现查的。图里有新的它就变，所以没列到的≠没有。
    不确定「有没有这类东西可查」时先调它，比瞎猜强。
    """
    role, dft = _role_of(ctx)
    if not _allowed(role, "describe"):
        return _denied("describe", role)
    out = T.tool_describe(role)
    out["role"], out["note"] = role, out.get("note", "") + _prefix(role, dft)
    return out


def main() -> int:
    global DEFAULT_ROLE, ROLES
    ap = argparse.ArgumentParser()
    ap.add_argument("--role", default="陈屿", help="没带 X-Role 时的默认身份")
    ap.add_argument("--port", type=int, default=8765)
    ap.add_argument("--host", default="127.0.0.1")
    ap.add_argument("--no-warm", action="store_true", help="跳过精排模型预热（第一次查询会慢）")
    ap.add_argument("--log", default="", help="把 stdout/stderr 写进这个文件（开机自启用 pythonw 时没有控制台）")
    args = ap.parse_args()

    if args.log:
        # pythonw 没有控制台，日志得自己写；行缓冲，崩了也留得下最后一句
        f = open(args.log, "a", encoding="utf-8", buffering=1)
        sys.stdout = sys.stderr = f

    ROLES = T.load_roles()
    if args.role not in ROLES:
        print(f"没有这个角色：{args.role}（有 {'、'.join(ROLES)}）")
        return 1
    DEFAULT_ROLE = args.role

    print(f"默认身份：{DEFAULT_ROLE}　可认的角色：{'、'.join(ROLES)}")
    print("客户端带头 X-Role: <角色名> 就按那个身份查；不带就按默认。")
    if not args.no_warm:
        print("预热精排模型（2.29 GB）…")
        try:
            import rerank
            rerank._model()
            print("预热好了。")
        except Exception as e:
            print(f"预热失败（{type(e).__name__}: {e}）——服务照常起，第一次查询会慢。")

    print(f"MCP 服务在 http://{args.host}:{args.port}/mcp　（streamable-http）")
    mcp.run(transport="streamable-http", host=args.host, port=args.port)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
