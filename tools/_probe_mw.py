"""细看两个限流中间件和 AgentMiddleware 的钩子。"""
import inspect
import sys

sys.stdout.reconfigure(encoding="utf-8")

from langchain.agents.middleware import (
    AgentMiddleware,
    ModelCallLimitMiddleware,
    ToolCallLimitMiddleware,
    ToolErrorMiddleware,
    ToolRetryMiddleware,
)

for cls in (ToolCallLimitMiddleware, ModelCallLimitMiddleware, ToolRetryMiddleware,
            ToolErrorMiddleware):
    print(f"\n=== {cls.__name__}")
    print(inspect.signature(cls))
    doc = (cls.__doc__ or "").strip().splitlines()
    for line in doc[:14]:
        print("   ", line)

print("\n=== AgentMiddleware 钩子")
print([n for n in dir(AgentMiddleware) if not n.startswith("_")])
