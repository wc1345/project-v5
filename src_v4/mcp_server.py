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
这里用启动参数定：`--role 陈屿`。这个实例只代表陈屿一个人，
工具里没有 role 参数，模型想换也换不了。

这是 demo 的做法。将来接真登录，换成从 token 认，工具层不用动。

用法
----
  python -m src_v4.mcp_server --role 陈屿 --port 8765
  （或者双击 run_mcp.bat）

传输：streamable-http（MCP 2.x 的新标准，sse 是旧的那套）
"""
import argparse
import sys
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))

from mcp.server.mcpserver import MCPServer        # noqa: E402

import tools_v4 as T                              # noqa: E402

ROLE = "陈屿"        # 启动参数覆盖；工具内部只认这个值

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
def search_docs(q: str, k: int = 4) -> dict:
    """检索原文片段。返回 hits 数组，每条带 doc（文档名）、section、text。

    q 里直接写编号（CT-2026-002、RSK-0001、PR#192）命中率最高。
    返回的 note 说明命中几条、来自几份文档；空结果时说明在你可见的几份里没有。
    """
    return T.tool_search(q, ROLE, k=k)


@mcp.tool()
def ask_kg(name: str, what: str = "", reverse: bool = False) -> dict:
    """查知识图谱上某个实体的事实。返回 facts 数组，每条带出处。

    what 是收窄词，用原谓词（「职级」「金额」「汇报于」「毛利」），空着就查全部。
    查「谁签了这份合同」用 reverse=true。
    两跳要分两次调：先 reverse 拿合同编号，再拿编号查「金额」。
    note 里的「另有 N 条超出你的可见范围」表示被权限挡了，不是没有。
    """
    return T.tool_kg(name, ROLE, what=(what or None), reverse=reverse)


@mcp.tool()
def describe() -> dict:
    """图和文档现在长什么样：有哪些实体类、哪些谓词、你能看哪几份文档。

    这是目录，现查的。库里有新的它就变，所以没列到的≠没有。
    不确定「有没有这类东西可查」时先调它，比瞎猜强。
    """
    return T.tool_describe(ROLE)


def main() -> int:
    global ROLE
    ap = argparse.ArgumentParser()
    ap.add_argument("--role", default="陈屿", help=f"服务身份（可选：{'、'.join(T.load_roles())}）")
    ap.add_argument("--port", type=int, default=8765)
    ap.add_argument("--host", default="127.0.0.1")
    ap.add_argument("--no-warm", action="store_true", help="跳过精排模型预热（第一次查询会慢）")
    args = ap.parse_args()

    if args.role not in T.load_roles():
        print(f"没有这个角色：{args.role}（有 {'、'.join(T.load_roles())}）")
        return 1
    ROLE = args.role

    print(f"身份：{ROLE}　标签：{T.tags_of(ROLE)}")
    if not args.no_warm:
        print("预热精排模型（2.29 GB，几十秒，之后一直热着）…")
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
