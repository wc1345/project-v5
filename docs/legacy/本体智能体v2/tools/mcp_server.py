# -*- coding: utf-8 -*-
"""mcp_server.py — MCP stdio 启动器（给不支持 cwd/env 的客户端用）

为什么需要：
    `python -m dsh.kg_mcp` 依赖“当前目录=项目根”才能 import dsh。
    Trae / Claude Desktop 等客户端通常不保证 cwd，也不一定传环境变量，
    这里用绝对路径把项目根塞进 sys.path，再从任意目录启动都成立。

用法（MCP 客户端配置里写这个脚本的绝对路径）：
    command: D:\\企业本体智能体\\ai企业\\.venv\\Scripts\\python.exe
    args:    ["D:\\企业本体智能体\\本体智能体v2\\tools\\mcp_server.py"]
    env:     {"KG_MCP_ROLE": "sales"}      # 可选，固定角色

本地调试：
    python tools/mcp_server.py             # 然后按 JSON-RPC 行喂 stdin
"""
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from dsh.kg_mcp import main  # noqa: E402

if __name__ == "__main__":
    sys.exit(main())
