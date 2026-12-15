"""看一眼 ask 落空时返回什么形状，好决定「兜底查原文」怎么接。"""
import json
import sys
from pathlib import Path

sys.stdout.reconfigure(encoding="utf-8")
sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "src_v4"))

from mcp_client import ToolClient  # noqa: E402

cli = ToolClient(role="陈屿").connect()
for q in ["KVCache 是每个租户一份还是大家共用", "RSK-0001 是什么风险"]:
    r = cli.call("ask", {"q": q})
    print("=" * 30, q)
    print("键:", list(r.keys()))
    print(json.dumps(r, ensure_ascii=False)[:700])
cli.close()
