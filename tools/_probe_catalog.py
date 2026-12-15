"""量一下「本体塞进目录」到底会让上下文长多少。三种塞法各算一遍字数。

只读：目录靠真跑一次 describe 拿（MCP 得起着），本体读文件。
"""
import json
import sys

sys.stdout.reconfigure(encoding="utf-8")
sys.path.insert(0, r"E:\项目\1\src_v4")

import agent_v4  # noqa: E402
from mcp_client import ToolClient  # noqa: E402

cli = ToolClient(url="http://127.0.0.1:8765/mcp", role="陈屿").connect()
cat = cli.call("describe", {})
cli.close()

现在 = agent_v4._catalog_text(cat)
print(f"现在的目录（每轮都发给模型）：{len(现在)} 字")
print(f"  样例：{现在[:160]}…\n")

o = json.load(open(r"E:\项目\1\data\v4\ontology_v4.json", encoding="utf-8"))

# 塞法 A：全量（类名 + 定义 + 反例 + 全部成员说法）
A = []
for r in o["relations"]:
    A.append(f"- {r['name']}（{r['en']}）：{r['definition']}｜不算：{r['counterexample']}"
             f"｜说法：{'、'.join(r['members'])}")
A = "\n".join(A)

# 塞法 B：紧凑（类名 + 三五个代表说法，不写定义和反例）
B = "｜".join(f"{r['name']}={r['members'][0]}" for r in o["relations"])

# 塞法 C：只给类名（词汇表那种）
C = "、".join(r["name"] for r in o["relations"])

print(f"塞法 A 全量（定义+反例+说法）：{len(A)} 字")
print(f"塞法 B 紧凑（类名=一个说法）：  {len(B)} 字")
print(f"塞法 C 只给类名：               {len(C)} 字")
print()
print("塞法 B 长这样：")
print(B)
