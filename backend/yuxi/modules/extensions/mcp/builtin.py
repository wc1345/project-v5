"""随代码发布的固定远程 MCP 连接定义。

知识库（knowledge）与 DeepWiki 两个内置 MCP 已随平台裁剪移除；这里保留空清单，
结构留给以后我们自己要加的内置 MCP（走代码发布、app-init 同步）。
"""

BUILTIN_MCP_MANIFEST = {"mcpServers": {}}
BUILTIN_MCP_DEFAULTS = {}


def builtin_mcp_available(slug: str) -> bool:
    """当前没有受部署开关限制的内置 MCP，所有库里的服务都按自身配置判断。"""
    return True
