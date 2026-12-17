"""同步 MCP 客户端：沿用 V4 的一条常驻连接 + 私有 event loop。

新增一个可选的 collector：每次真正执行的工具调用都记录工具返回，供答案
适配器生成引用；agent 仍然只看到自己那套提示词/工具结果。
"""
from __future__ import annotations

import asyncio
import json
import time
from contextlib import AsyncExitStack
from typing import Any
from urllib.parse import quote

import httpx2
from mcp.client.session import ClientSession
from mcp.client.streamable_http import streamable_http_client

from .collector import EvidenceCollector
from .config import MCP_URL

DEFAULT_URL = MCP_URL


class ToolClient:
    def __init__(
        self,
        url: str = DEFAULT_URL,
        role: str = "boss",
        collector: EvidenceCollector | None = None,
        employee_id: str = "",
    ):
        self.url = url
        self.role = role
        self.collector = collector
        self.employee_id = employee_id
        self._loop = asyncio.new_event_loop()
        self._stack: AsyncExitStack | None = None
        self._session: ClientSession | None = None

    def connect(self) -> "ToolClient":
        self._loop.run_until_complete(self._connect())
        return self

    async def _connect(self) -> None:
        self._stack = AsyncExitStack()
        headers = {"X-Role": quote(self.role)}
        if self.employee_id:
            headers["X-Employee-Id"] = quote(self.employee_id)
        http_client = await self._stack.enter_async_context(
            httpx2.AsyncClient(
                headers=headers,
                timeout=180,
            )
        )
        read, write = await self._stack.enter_async_context(
            streamable_http_client(self.url, http_client=http_client)
        )
        self._session = await self._stack.enter_async_context(
            ClientSession(read, write)
        )
        await self._session.initialize()

    def call(self, name: str, args: dict[str, Any] | None = None) -> dict[str, Any]:
        if self._session is None:
            raise RuntimeError("还没 connect()")
        clean_args = dict(args or {})
        started = time.perf_counter()
        try:
            result = self._loop.run_until_complete(
                self._session.call_tool(name, clean_args)
            )
            parts = []
            for content in result.content:
                text = getattr(content, "text", None)
                if text:
                    parts.append(text)
            raw = "\n".join(parts)
            try:
                parsed = json.loads(raw)
            except Exception:
                parsed = {"_raw": raw}
            is_error = bool(
                getattr(result, "isError", False)
                or getattr(result, "is_error", False)
            )
            if is_error:
                if not isinstance(parsed, dict):
                    parsed = {"_raw": raw}
                if not parsed.get("error"):
                    parsed = {
                        "error": "tool_error",
                        "note": (raw or "工具调用失败")[:1000],
                    }
                if self.collector is not None:
                    self.collector.record(
                        name,
                        clean_args,
                        parsed,
                        round((time.perf_counter() - started) * 1000),
                        False,
                        str(parsed.get("error") or "tool_error"),
                    )
                return parsed
            if self.collector is not None:
                self.collector.record(
                    name,
                    clean_args,
                    parsed,
                    round((time.perf_counter() - started) * 1000),
                    True,
                )
            return parsed
        except Exception as exc:
            if self.collector is not None:
                self.collector.record(
                    name,
                    clean_args,
                    None,
                    round((time.perf_counter() - started) * 1000),
                    False,
                    f"{type(exc).__name__}: {exc}",
                )
            raise

    def tool_specs(self) -> list[dict[str, Any]]:
        if self._session is None:
            raise RuntimeError("还没 connect()")
        tools = self._loop.run_until_complete(self._session.list_tools())
        out = []
        for tool in tools.tools:
            schema = (
                getattr(tool, "inputSchema", None)
                or getattr(tool, "input_schema", None)
                or {}
            )
            out.append(
                {
                    "name": tool.name,
                    "description": tool.description or "",
                    "schema": schema,
                }
            )
        return out

    def tools(self) -> list[str]:
        return [spec["name"] for spec in self.tool_specs()]

    def close(self) -> None:
        if self._stack is None:
            return
        try:
            self._loop.run_until_complete(self._stack.aclose())
        except BaseException as exc:
            # anyio 在非自管 loop 上可能抛 ExceptionGroup（Python 3.11+ 才内建）；
            # 数据已经拿到，关闭阶段的这层噪音不影响查询结果。
            if type(exc).__name__ not in {"ExceptionGroup", "BaseExceptionGroup"}:
                if isinstance(exc, Exception):
                    pass
                else:
                    raise
        except Exception:
            pass
        finally:
            self._stack = None
            self._session = None
            if not self._loop.is_closed():
                self._loop.close()
