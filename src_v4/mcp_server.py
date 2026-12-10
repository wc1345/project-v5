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
        "楔石智能 V4 知识库的三个查询工具。"
        "search_docs 检索原文片段，ask_kg 查知识图谱事实，describe 看图和文档的现状。"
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
