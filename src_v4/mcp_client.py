"""同步的 MCP 客户端：给 agent 用。

agent 是同步的（requests + while 循环），MCP 是 async 的。这里用一条常驻连接
加一个私有的 event loop，把它包成同步接口。

为什么不每次调用新建连接：initialize 的往返比查询本身还慢，一轮 agent 要调
三四次工具，那样等于把 MCP 的开销翻了几倍。

身份走 header `X-Role`，URL 编码——HTTP header 只收 ascii，直接塞中文会抛
UnicodeEncodeError（httpx2 就是这么炸的）。

用法
----
  c = ToolClient(role="许白").connect()
  d = c.call("ask_kg", {"name": "CT-2026-002", "what": "金额"})
  c.close()
"""
import asyncio
import json
from contextlib import AsyncExitStack
from urllib.parse import quote

import httpx2
from mcp.client.session import ClientSession
from mcp.client.streamable_http import streamable_http_client

DEFAULT_URL = "http://127.0.0.1:8765/mcp"


class ToolClient:
    def __init__(self, url: str = DEFAULT_URL, role: str = "陈屿"):
        self.url = url
        self.role = role
        self._loop = asyncio.new_event_loop()
        self._stack: AsyncExitStack | None = None
        self._session: ClientSession | None = None

    # ── 连接
    def connect(self) -> "ToolClient":
        self._loop.run_until_complete(self._connect())
        return self

    async def _connect(self) -> None:
        self._stack = AsyncExitStack()
        hc = await self._stack.enter_async_context(
            httpx2.AsyncClient(headers={"X-Role": quote(self.role)}, timeout=120))
        r, w = await self._stack.enter_async_context(
            streamable_http_client(self.url, http_client=hc))
        self._session = await self._stack.enter_async_context(ClientSession(r, w))
        await self._session.initialize()

    # ── 调用
    def call(self, name: str, args: dict | None = None) -> dict:
        if self._session is None:
            raise RuntimeError("还没 connect()")
        res = self._loop.run_until_complete(self._session.call_tool(name, args or {}))
        parts = []
        for c in res.content:
            txt = getattr(c, "text", None)
            if txt:
                parts.append(txt)
        raw = "\n".join(parts)
        try:
            return json.loads(raw)
        except Exception:
            return {"_raw": raw}

    def tools(self) -> list[str]:
        if self._session is None:
            raise RuntimeError("还没 connect()")
        tl = self._loop.run_until_complete(self._session.list_tools())
        return [t.name for t in tl.tools]

    def close(self) -> None:
        """关连接。

        anyio 的 task group 在一个不是它自己管的 asyncio loop 里退出时会抛
        ExceptionGroup（"unhandled errors in a TaskGroup"）。数据这时候已经
        拿到了，异常里也没有信息量，所以在这一处咽掉。

        咽的是「关不干净」，不是「查询失败」——查询失败在 call() 里就会抛，
        不会走到这儿。
        """
        if self._stack is None:
            return
        try:
            self._loop.run_until_complete(self._stack.aclose())
        except BaseExceptionGroup:
            pass
        except Exception:
            pass
        finally:
            self._stack = None
            self._session = None
            if not self._loop.is_closed():
                self._loop.close()


if __name__ == "__main__":
    import sys
    role = sys.argv[1] if len(sys.argv) > 1 else "陈屿"
    c = ToolClient(role=role).connect()
    try:
        print("工具:", c.tools())
        d = c.call("describe")
        print(f"[{d.get('role')}] {d.get('note')}")
        d = c.call("ask_kg", {"name": "CT-2026-002", "what": "金额"})
        print(f"[{d.get('role')}] {d.get('note')}")
        for f in d.get("facts", []):
            print("   ", f["rel"], f["object"])
    finally:
        c.close()
