"""摸一下 langchain 1.5 总包里有什么：create_agent 的签名、中间件清单。"""
import inspect
import sys

sys.stdout.reconfigure(encoding="utf-8")

import langchain

print("langchain", langchain.__version__)

from langchain.agents import create_agent
print("\ncreate_agent", inspect.signature(create_agent))

import langchain.agents.middleware as mw
names = [n for n in dir(mw) if not n.startswith("_")]
print("\n中间件 / 类型：")
for n in names:
    obj = getattr(mw, n)
    kind = type(obj).__name__
    extra = ""
    if isinstance(obj, type):
        try:
            extra = str(inspect.signature(obj))[:110]
        except Exception:
            extra = ""
    print(f"  {n:34} {kind:10} {extra}")
