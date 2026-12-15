"""验 MCP 上 ask 工具在不在、能不能算。"""
import sys
from pathlib import Path

sys.stdout.reconfigure(encoding="utf-8", errors="replace")
sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "src_v4"))

from mcp_client import ToolClient

c = ToolClient(role="陈屿").connect()
print("工具：", c.tools())
for q in ["公司有哪些部门", "齐鲁重工这单签了多少钱"]:
    r = c.call("ask", {"q": q})
    print(f"\n== {q}")
    print("  意图:", r.get("intent"), "| 主体:", [e["name"] for e in r.get("entities") or []])
    print("  自述:", r.get("note"))
    for row in (r.get("rows") or [])[:3]:
        print("   ", row)
c.close()
